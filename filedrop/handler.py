"""HTTP routes and bounded, cancellable streaming."""
import json
import mimetypes
import os
import re
import io
import time
from http.server import BaseHTTPRequestHandler
from urllib.parse import parse_qs, quote, urlsplit
from .config import CHUNK
from .state import TransferCancelled
from .network import human_size
from .assets import load_asset, CONTENT_TYPES
from .security import compare_pin
from .multipart import MultipartSaver, parse_boundary, MultipartError
from .archive import build_zip
from .connection import CancellableSocketIO

class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    @property
    def state(self):
        return self.server.state

    def log_message(self, *args):
        pass

    def setup(self):
        self.connection = self.request
        with self.server.clients_lock:
            self.cancel_event = self.server.clients[self.connection]
        self.rfile = io.BufferedReader(CancellableSocketIO(self.connection, self.cancel_event))
        self.wfile = CancellableSocketIO(self.connection, self.cancel_event)

    def handle(self):
        try:
            super().handle()
        except OSError:
            pass

    def _headers(self, status, ctype, length, extra=None):
        self.responded = True
        self.close_connection = True
        self.send_response(status)
        self.send_header("Connection", "close")
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(length))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        for key, value in (extra or {}).items():
            self.send_header(key, value)
        self.end_headers()

    def send_bytes(self, body, content_type="text/html; charset=utf-8",
                   status=200, extra=None):
        self._headers(status, content_type, len(body), extra)
        self.wfile.write(body)

    def send_json(self, obj, status=200, extra=None):
        self.send_bytes(json.dumps(obj, ensure_ascii=False).encode("utf-8"),
                        "application/json; charset=utf-8", status, extra)

    def error(self, message, status=400):
        self.send_json({"error": message}, status)

    def authorized(self):
        if not self.state.pin:
            return True
        for part in self.headers.get("Cookie", "").split(";"):
            k, _, v = part.strip().partition("=")
            if k == "fd_auth" and self.state.tokens.valid(v):
                return True
        return False

    def _query(self):
        return parse_qs(urlsplit(self.path).query)

    def _length(self):
        raw = self.headers.get("Content-Length", "")
        if not raw.isascii() or not raw.isdecimal():
            raise ValueError("Отсутствует корректный размер запроса")
        return int(raw)

    def _read_json(self):
        length = self._length()
        if length > 1024 * 1024:
            raise ValueError("Слишком большой текст запроса")
        raw = self.rfile.read(length)
        if len(raw) != length:
            raise ValueError("Неполный запрос")
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise ValueError("Ожидается объект JSON")
        return data

    def _dispatch(self, routes, public):
        self.responded = False
        self.close_connection = True
        try:
            path = urlsplit(self.path).path
            action = routes.get(path)
            if action is None:
                self.error("Не найдено", 404)
            elif path not in public and not self.authorized():
                self.error("auth", 401)
            elif self.server.stopping:
                self.error("Сессия завершается", 503)
            else:
                action()
        except TransferCancelled:
            # A cancel can already have closed the socket.
            if not self.responded:
                try:
                    self.error("Передача отменена", 409)
                except OSError:
                    pass
        except (ValueError, MultipartError) as e:
            if not self.responded:
                try:
                    self.error(str(e), 400)
                except OSError:
                    pass
        except (BrokenPipeError, ConnectionError, TimeoutError):
            pass
        except OSError as e:
            if not self.responded:
                try:
                    self.error(f"Ошибка файла: {e}", 500)
                except OSError:
                    pass

    def do_GET(self):
        routes = {
            "/": lambda: self._asset("index.html"),
            "/index.html": lambda: self._asset("index.html"),
            "/style.css": lambda: self._asset("style.css"),
            "/app.js": lambda: self._asset("app.js"),
            "/api/auth-required": lambda: self.send_json(
                {"required": bool(self.state.pin), "authorized": self.authorized()}),
            "/api/files": self.handle_list_files,
            "/api/notes": lambda: self.send_json({"text": self.state.notes}),
            "/dl": self.handle_download,
            "/preview": lambda: self.handle_download(True),
            "/dl-zip": self.handle_zip,
        }
        self._dispatch(routes, {"/", "/index.html", "/style.css", "/app.js",
                                "/api/auth-required"})

    def do_POST(self):
        self._dispatch({
            "/api/login": self.handle_login,
            "/upload": self.handle_upload,
            "/api/delete": self.handle_delete,
            "/api/notes": self.handle_set_notes,
            "/dl-zip": self.handle_zip_post,
        }, {"/api/login"})

    def _asset(self, name):
        self.send_bytes(load_asset(name), CONTENT_TYPES[os.path.splitext(name)[1]])

    def handle_list_files(self):
        self.send_json({"files": [{"name": e.name, "size": e.size,
            "human": human_size(e.size), "mtime": int(e.mtime)}
            for e in self.state.store.list()]})

    def _stream(self, file, length, op):
        remaining = length
        while remaining:
            op.check()
            data = file.read(min(CHUNK, remaining))
            if not data:
                raise OSError("Файл изменился во время передачи")
            self.wfile.write(data)
            remaining -= len(data)
            op.advance(len(data))

    def handle_download(self, inline=False):
        entry = self.state.store.get(self._query().get("name", [""])[0])
        if not entry:
            return self.error("Файл не найден", 404)
        try:
            file = entry.path.open("rb")
        except FileNotFoundError:
            return self.error("Файл не найден", 404)
        with file:
            size = os.fstat(file.fileno()).st_size
            start, end = 0, size - 1
            header = self.headers.get("Range")
            extra = {"Accept-Ranges": "bytes"}
            if header:
                match = re.fullmatch(r"bytes=(\d*)-(\d*)", header)
                if match and size:
                    a, b = match.groups()
                    if a:
                        start, end = int(a), min(int(b), end) if b else end
                    elif b and int(b):
                        start = max(0, size - int(b))
                    else:
                        match = None
                if not match or not size or start > end or start >= size:
                    return self.send_bytes(b"", "application/octet-stream", 416,
                                           {"Content-Range": f"bytes */{size}"})
                extra["Content-Range"] = f"bytes {start}-{end}/{size}"
            length = end - start + 1
            ctype = mimetypes.guess_type(entry.name)[0] or "application/octet-stream"
            safe_inline = ctype in {"image/png", "image/jpeg", "image/gif", "image/webp",
                                    "image/bmp", "audio/mpeg", "audio/ogg", "audio/wav",
                                    "video/mp4", "video/webm", "text/plain"}
            if inline and not safe_inline:
                ctype = "text/plain; charset=utf-8" if ctype.startswith("text/") or ctype in {
                    "application/json", "application/xml", "image/svg+xml"} else "application/octet-stream"
            if not inline:
                ctype = "application/octet-stream"
            disp = "inline" if inline else "attachment"
            extra["Content-Disposition"] = f"{disp}; filename*=UTF-8''{quote(entry.name, safe='')}"
            with self.state.transfers.track("Скачивание: " + entry.name, length, self.cancel_event) as op:
                self._headers(206 if header else 200, ctype, length, extra)
                file.seek(start)
                self._stream(file, length, op)

    def handle_zip(self):
        self._zip(self._query().get("name", []))

    def handle_zip_post(self):
        length = self._length()
        if length > 1024 * 1024:
            return self.error("Слишком длинный список файлов")
        raw = self.rfile.read(length)
        if len(raw) != length:
            return self.error("Неполный запрос")
        self._zip(parse_qs(raw.decode("utf-8")).get("name", []))

    def _zip(self, names):
        names = list(dict.fromkeys(names))
        entries = [self.state.store.get(n) for n in names]
        if not entries or any(e is None for e in entries):
            return self.error("Файлы не найдены", 404)
        with self.state.transfers.track("Создание ZIP", sum(e.size for e in entries),
                                        self.cancel_event) as op:
            with build_zip(entries, op) as tmp:
                size = tmp.seek(0, os.SEEK_END)
                tmp.seek(0)
                op.label, op.total, op.done = "Скачивание ZIP", size, 0
                op.started = time.monotonic()
                self._headers(200, "application/zip", size,
                              {"Content-Disposition": 'attachment; filename="filedrop.zip"'})
                self._stream(tmp, size, op)

    def handle_login(self):
        key = self.client_address[0]
        if self.state.limiter.blocked(key):
            return self.send_json({"ok": False, "locked": True}, 429)
        pin = str(self._read_json().get("pin", ""))
        if self.state.pin and compare_pin(pin, self.state.pin):
            self.state.limiter.reset(key)
            token = self.state.tokens.issue()
            self.send_json({"ok": True}, extra={
                "Set-Cookie": f"fd_auth={token}; Path=/; HttpOnly; SameSite=Lax"})
        else:
            self.state.limiter.fail(key)
            self.send_json({"ok": False}, 401)

    def handle_upload(self):
        ctype = self.headers.get("Content-Type", "")
        boundary = parse_boundary(ctype)
        if not ctype.lower().startswith("multipart/form-data") or not boundary:
            return self.error("Ожидается multipart/form-data")
        length = self._length()
        with self.state.transfers.track("Получение файлов", length, self.cancel_event) as op:
            saved = MultipartSaver(self.rfile, length, boundary, self.state.store, op).parse()
            if not saved:
                return self.error("Файлы не выбраны")
            self.state.changed()
            self.send_json({"ok": True, "files": [{"name": e.name, "size": e.size} for e in saved]})

    def handle_delete(self):
        name = self._read_json().get("name")
        # Do not delete a temporary source while another transfer uses it.
        with self.state.transfers.lock:
            if not self.state.transfers.accepting or self.state.transfers.active:
                return self.error("Дождитесь окончания передачи", 409)
            if not isinstance(name, str) or not self.state.store.remove(name):
                return self.error("Файл не найден", 404)
        self.state.changed()
        self.send_json({"ok": True})

    def handle_set_notes(self):
        self.state.notes = str(self._read_json().get("text", ""))[:100000]
        if self.state.on_notes_changed:
            self.state.on_notes_changed()
        self.send_json({"ok": True})

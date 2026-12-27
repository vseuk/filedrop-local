"""Bounded streaming multipart parser with transaction-like publication.

All file parts are staged first, and published only after the final boundary
and the declared body length have been verified.
"""
import re
from email.message import Message
from pathlib import Path

from .config import CHUNK
from .storage import stage_file

class MultipartError(Exception):
    pass

def parse_boundary(content_type):
    msg = Message()
    msg["Content-Type"] = content_type
    value = msg.get_param("boundary")
    if not isinstance(value, str) or not re.fullmatch(r"[ -~]{1,70}", value):
        return None
    return value.encode("ascii")

class MultipartSaver:
    def __init__(self, rfile, length, boundary, store, operation):
        self.rfile = rfile
        self.remaining = length
        self.delim = b"--" + boundary
        self.store = store
        self.operation = operation
        self.folder = store.target()
        self.buf = b""

    def _grow(self):
        self.operation.check()
        if self.remaining == 0:
            return False
        read = getattr(self.rfile, "read1", self.rfile.read)
        chunk = read(min(CHUNK, self.remaining))
        if not chunk:
            raise MultipartError("Передача прервана")
        self.remaining -= len(chunk)
        self.buf += chunk
        self.operation.advance(len(chunk))
        return True

    def _need(self, n):
        while len(self.buf) < n:
            if not self._grow():
                raise MultipartError("Неполный multipart-запрос")

    def _line(self):
        while b"\r\n" not in self.buf:
            if len(self.buf) > 65536 or not self._grow():
                raise MultipartError("Некорректный заголовок файла")
        line, _, self.buf = self.buf.partition(b"\r\n")
        if len(line) > 65536:
            raise MultipartError("Слишком длинный заголовок")
        return line

    def _filename(self):
        name = None
        count = 0
        while True:
            line = self._line()
            count += len(line) + 2
            if count > 65536:
                raise MultipartError("Слишком большие заголовки части")
            if not line:
                return name
            key, sep, value = line.partition(b":")
            if sep and key.lower() == b"content-disposition":
                msg = Message()
                msg["Content-Disposition"] = value.decode("utf-8", "replace").strip()
                name = msg.get_filename()

    def _body(self, out):
        marker = b"\r\n" + self.delim
        keep = len(marker) + 2
        while True:
            pos = self.buf.find(marker)
            if pos >= 0:
                self._need(pos + keep)
                suffix = self.buf[pos+len(marker):pos+keep]
                if suffix in (b"\r\n", b"--"):
                    if out:
                        out.write(self.buf[:pos])
                    self.buf = self.buf[pos+2:]
                    return
                # A boundary-like byte sequence inside a file is just data.
                if out:
                    out.write(self.buf[:pos+2])
                self.buf = self.buf[pos+2:]
                continue
            if len(self.buf) > keep:
                if out:
                    out.write(self.buf[:-keep])
                self.buf = self.buf[-keep:]
            if not self._grow():
                raise MultipartError("Файл получен не полностью")

    def parse(self):
        staged, published = [], []
        try:
            if self._line() != self.delim:
                raise MultipartError("Не найден начальный разделитель")
            while True:
                name = self._filename()
                if name is None:
                    self._body(None)
                else:
                    part = stage_file(self.folder)
                    staged.append((part.name, name))
                    with part:
                        self._body(part)
                self._need(len(self.delim)+2)
                if not self.buf.startswith(self.delim):
                    raise MultipartError("Неверный разделитель")
                tail = self.buf[len(self.delim):len(self.delim)+2]
                self.buf = self.buf[len(self.delim)+2:]
                if tail == b"--":
                    # The closing delimiter must end the body or a CRLF line.
                    if self.buf or self.remaining:
                        self._need(2)
                        if not self.buf.startswith(b"\r\n"):
                            raise MultipartError("Неверное завершение запроса")
                    self.buf = b""
                    while self.remaining:
                        self._grow()
                        self.buf = b""
                    break
                if tail != b"\r\n":
                    raise MultipartError("Неверный разделитель")
            self.operation.check()
            with self.store.lock:
                try:
                    for part, name in staged:
                        self.operation.check()
                        published.append(self.store.publish(part, name, self.folder))
                except BaseException:
                    for entry in published:
                        self.store.rollback(entry)
                    raise
            return published
        finally:
            for part, _ in staged:
                Path(part).unlink(missing_ok=True)

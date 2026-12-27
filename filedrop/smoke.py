"""Exercise the actual distribution (no dependency on the development tests)."""
import json
import os
import tempfile
import traceback
from pathlib import Path
from http.client import HTTPConnection
from . import __version__
from .server import start_server
from .state import SessionState
from .storage import SessionStore

def http_smoke():
    store = SessionStore()
    server, port = start_server("127.0.0.1", 0, SessionState(store))
    assert server
    try:
        def request(path, data=None, headers=None):
            connection = HTTPConnection("127.0.0.1", port, timeout=10)
            try:
                connection.request("POST" if data is not None else "GET",
                                   path, body=data, headers=headers or {})
                with connection.getresponse() as response:
                    assert response.status == 200
                    return response.read()
            finally:
                connection.close()
        for path in ("/", "/style.css", "/app.js"):
            assert request(path)
        payload = b"FileDrop smoke test"
        body = (b'--probe\r\nContent-Disposition: form-data; name="file"; filename="probe.txt"\r\n\r\n'
                + payload + b'\r\n--probe--\r\n')
        assert json.loads(request("/upload", body, {"Content-Type":"multipart/form-data; boundary=probe"}))["ok"]
        assert request("/dl?name=probe.txt") == payload
        assert store.unsaved()
    finally:
        assert server.stop()
        store.close()
    assert not store.temp.exists()

def gui_smoke():
    from .gui import FileDropAppCTk
    from types import SimpleNamespace
    app = FileDropAppCTk(auto_start=False)
    try:
        app.ip_var.set("127.0.0.1")
        app.port = 0
        app._start_main()
        app.root.update()
        assert app.httpd and app.qr_image
        assert app.dnd_available, "Native TkDND did not initialize"
        assert app.qr_label.winfo_ismapped()
        assert app.progress.winfo_ismapped(), "Transfer bar clipped"
        for name, opener in (("settings_win", app.open_settings),
                             ("files_win", app.open_files), ("notes_win", app.open_notes)):
            opener()
            app.root.update()
            window = getattr(app, name)
            assert window.winfo_exists()
            app.root.tk.call(window.protocol("WM_DELETE_WINDOW"))
            app.root.update()
            opener()
            app.root.update()
            assert getattr(app, name).winfo_exists()
        with tempfile.TemporaryDirectory() as folder:
            file = Path(folder, "имя файла.txt")
            file.write_text("test", encoding="utf-8")
            # Tcl list syntax used by native TkDND, including spaces.
            event = SimpleNamespace(data="{"+str(file)+"}")
            assert app.on_drop(event) == "copy"
            assert app.store.get(file.name).path == file.resolve()
            app.store.remove(file.name)
            assert file.exists()
    finally:
        if app.httpd:
            assert app.httpd.stop()
        app.store.close()
        app.root.destroy()
    assert not app.store.temp.exists()

def run(gui, report=None):
    result = {"version": __version__, "http": False, "gui": False, "ok": False}
    try:
        http_smoke()
        result["http"] = True
        if gui:
            gui_smoke()
            result["gui"] = True
        import sys
        if getattr(sys, "frozen", False):
            assert not (Path(sys.executable).parent / "data").exists(), "Unexpected data directory"
        assert not Path("data").is_dir() or not getattr(sys, "frozen", False), "Unexpected data directory"
        result["ok"] = True
    except Exception:
        result["error"] = traceback.format_exc()
    if report:
        Path(report).write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8")
    elif not result["ok"] and os.sys.stderr:
        print(result["error"], file=os.sys.stderr)
    return 0 if result["ok"] else 1

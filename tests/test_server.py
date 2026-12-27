import concurrent.futures
import io
import json
import os
import socket
import tempfile
import threading
import time
import unittest
import urllib.parse
import urllib.request
import urllib.error
import zipfile
from pathlib import Path
from unittest.mock import patch

from filedrop.assets import ASSETS, load_asset
from filedrop.config import CHUNK
from filedrop.connection import POLL_INTERVAL
from filedrop.network import list_local_ips
from filedrop.server import start_server
from filedrop.state import SessionState
from filedrop.storage import SessionStore

BOUNDARY = "----filedrop-test"
def body(parts):
    return b"".join(
        (f'--{BOUNDARY}\r\nContent-Disposition: form-data; name="file"; filename="{name}"\r\n'
         'Content-Type: application/octet-stream\r\n\r\n').encode("utf-8") + data + b"\r\n"
        for name, data in parts) + f"--{BOUNDARY}--\r\n".encode()

class ServerTests(unittest.TestCase):
    def setUp(self):
        self.store = SessionStore()
        self.state = SessionState(self.store)
        self.server, port = start_server("127.0.0.1", 0, self.state)
        self.base = f"http://127.0.0.1:{port}"
        self.port = port
        self.addCleanup(self.store.close)
        self.addCleanup(self.server.stop)

    def request(self, path, data=None, headers=None):
        req = urllib.request.Request(self.base+path, data=data, headers=headers or {})
        return urllib.request.urlopen(req, timeout=10)

    def upload(self, *parts, raw=None):
        return json.load(self.request("/upload", body(parts) if raw is None else raw,
                    {"Content-Type": f"multipart/form-data; boundary={BOUNDARY}"}))

    def download(self, name, headers=None):
        return self.request("/dl?"+urllib.parse.urlencode({"name":name}), headers=headers)

    def post(self, path, data, headers=None):
        return self.request(path, json.dumps(data).encode(), {"Content-Type":"application/json", **(headers or {})})

    def test_assets_and_binding(self):
        self.assertEqual(self.server.server_address[0], "127.0.0.1")
        for asset in ASSETS:
            with self.request("/"+asset) as response:
                self.assertEqual(response.read(), load_asset(asset))
            self.assertIs(load_asset(asset), load_asset(asset))

    def test_unicode_semicolon_multi_and_empty(self):
        data = b"abc"+("Привет"*100).encode()
        result = self.upload(("фото; 你好.txt",data),("empty.txt",b""))
        self.assertEqual([x["name"] for x in result["files"]],["фото; 你好.txt","empty.txt"])
        self.assertEqual(self.download("фото; 你好.txt").read(),data)
        self.assertEqual(self.download("empty.txt").read(), b"")
        self.assertEqual(len(json.load(self.request("/api/files"))["files"]),2)

    def test_large_and_boundary_like_data(self):
        payload = b"a"*(CHUNK-160)+b"\r\n--"+BOUNDARY.encode()+b"XX"+os.urandom(CHUNK*3)
        self.upload(("test.bin",payload))
        self.assertEqual(self.download("test.bin").read(),payload)

    def test_bad_multipart_no_partial_publication(self):
        raw=body([("first.txt",b"one"),("second.txt",b"two")])
        for truncated in (raw[:-12],raw[:-2]+b"XY"):
            with self.assertRaises(urllib.error.HTTPError) as err:
                self.upload(raw=truncated)
            self.assertEqual(err.exception.code,400)
            self.assertEqual(self.store.list(),[])
            self.assertEqual(list(self.store.temp.iterdir()),[])

    def test_disconnect_and_cancel(self):
        raw=body([("file.bin",b"a"*(CHUNK*3))])
        def begin():
            sock=socket.create_connection(("127.0.0.1",self.port),timeout=5)
            sock.sendall((f"POST /upload HTTP/1.1\r\nHost: localhost\r\n"
                f"Content-Type: multipart/form-data; boundary={BOUNDARY}\r\n"
                f"Content-Length: {len(raw)}\r\n\r\n").encode()+raw[:CHUNK+100])
            self.wait_for(lambda:bool(self.state.transfers.snapshot()))
            return sock
        with begin() as sock:
            sock.shutdown(socket.SHUT_WR)
            sock.recv(4096)
        self.wait_for(lambda:not self.state.transfers.snapshot())
        self.assertEqual(list(self.store.temp.iterdir()),[])
        with begin() as sock:
            # Wait until a part actually exists, so cleanup is exercised even
            # if the request header arrived before the rest of the payload.
            self.wait_for(lambda:bool(list(self.store.temp.glob("*.part"))))
            self.state.transfers.cancel_all()
            self.wait_for(lambda:not self.state.transfers.snapshot())
            try:
                self.assertEqual(sock.recv(4096),b"")
            except (ConnectionResetError, ConnectionAbortedError):
                # TCP may reset when the server closes with unread data.
                pass
        self.assertEqual(self.store.list(),[])
        self.assertEqual(list(self.store.temp.iterdir()),[])

    def test_slow_upload_survives_poll_timeouts(self):
        raw=body([("slow.txt",b"data")])
        with socket.create_connection(("127.0.0.1",self.port),timeout=5) as sock:
            sock.sendall((f"POST /upload HTTP/1.1\r\nHost: localhost\r\n"
                f"Content-Type: multipart/form-data; boundary={BOUNDARY}\r\n"
                f"Content-Length: {len(raw)}\r\n\r\n").encode())
            self.wait_for(lambda:bool(self.state.transfers.snapshot()))
            sock.sendall(raw[:10])
            time.sleep(POLL_INTERVAL*3)
            sock.sendall(raw[10:])
            import http.client
            with http.client.HTTPResponse(sock) as response:
                response.begin()
                self.assertEqual(response.status,200)
                self.assertTrue(json.load(response)["ok"])
        self.assertEqual(self.download("slow.txt").read(),b"data")

    def test_ranges(self):
        self.upload(("range.txt",b"0123456789"))
        for header,expected,content_range in [
            ("bytes=-3",b"789","bytes 7-9/10"),
            ("bytes=4-",b"456789","bytes 4-9/10"),
            ("bytes=2-4",b"234","bytes 2-4/10"),
            ("bytes=-99",b"0123456789","bytes 0-9/10")]:
            with self.download("range.txt",{"Range":header}) as response:
                self.assertEqual(response.status,206)
                self.assertEqual(response.headers["Content-Range"],content_range)
                self.assertEqual(response.read(),expected)
        for header in ("bytes=10-","bytes=-0","bytes=4-2","bytes=0-1,4-5"):
            with self.assertRaises(urllib.error.HTTPError) as err:
                self.download("range.txt",{"Range":header})
            self.assertEqual(err.exception.code,416)

    def test_parallel_names(self):
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            names=list(pool.map(lambda i:self.upload(("same.txt",str(i).encode()))["files"][0]["name"],range(12)))
        self.assertEqual(len(set(n.casefold() for n in names)),12)
        self.assertEqual({e.path.read_text() for e in self.store.list()},set(map(str,range(12))))
        self.assertFalse(list(self.store.temp.glob("*.part")))

    def test_existing_names_and_cancelled_save(self):
        self.upload(("same.txt",b"received"))
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)
            (path/"SAME.txt").write_bytes(b"existing")
            entry=self.store.get("same.txt")
            from filedrop.state import TransferCancelled
            def cancel(_):
                raise TransferCancelled()
            with self.assertRaises(TransferCancelled):
                self.store.save(entry,path,progress=cancel)
            self.assertFalse(entry.saved)
            self.assertEqual(list(path.iterdir()),[path/"SAME.txt"])
            saved=self.store.save(entry,path)
            self.assertEqual(saved.name,"same_1.txt")
            self.assertEqual(saved.read_bytes(),b"received")
            self.assertEqual((path/"SAME.txt").read_bytes(),b"existing")

    def test_active_delete_and_pause_admission(self):
        self.upload(("one.txt",b"one"))
        with self.state.transfers.track("test",100):
            with self.assertRaises(urllib.error.HTTPError) as err:
                self.post("/api/delete",{"name":"one.txt"})
            self.assertEqual(err.exception.code,409)
            self.assertIsNotNone(self.store.get("one.txt"))
        self.state.transfers.cancel_all(closing=True)
        with self.assertRaises(urllib.error.HTTPError) as err:
            self.upload(("two.txt",b"two"))
        self.assertEqual(err.exception.code,409)
        self.assertEqual([e.name for e in self.store.list()],["one.txt"])

    def test_port_collision(self):
        second, port = start_server("127.0.0.1", self.port, SessionState(self.store))
        try:
            self.assertTrue(second)
            self.assertNotEqual(port,self.port)
        finally:
            if second: second.stop()

    def test_zip_compression_and_selection(self):
        jpg=os.urandom(5000)
        self.upload(("a.txt",b"a"*10000),("b.jpg",jpg))
        content=self.request("/dl-zip?name=a.txt&name=b.jpg").read()
        with zipfile.ZipFile(io.BytesIO(content)) as z:
            self.assertEqual(z.getinfo("a.txt").compress_type,zipfile.ZIP_DEFLATED)
            self.assertEqual(z.getinfo("b.jpg").compress_type,zipfile.ZIP_STORED)
            self.assertEqual(z.read("b.jpg"),jpg)
            self.assertEqual(z.read("a.txt"),b"a"*10000)
        data=urllib.parse.urlencode([("name","a.txt"),("name","b.jpg")]).encode()
        with zipfile.ZipFile(io.BytesIO(self.request("/dl-zip",data).read())) as z:
            self.assertEqual(z.namelist(),["a.txt","b.jpg"])

    def test_storage_switch_and_explicit_add(self):
        self.upload(("received.txt",b"original"))
        original=self.store.get("received.txt")
        with tempfile.TemporaryDirectory() as folder:
            folder=Path(folder)
            existing=folder/"existing.txt";existing.write_text("untouched")
            (folder/"received.txt").write_text("another")
            self.store.set_destination(folder)
            self.upload(("received.txt",b"new"))
            self.assertEqual(original.path.read_bytes(),b"original")
            self.assertEqual(len(self.store.list()),2)
            self.assertIsNone(self.store.get("existing.txt"))
            dest=self.store.save(original,folder)
            self.assertEqual(dest.read_bytes(),b"original")
            self.assertTrue(original.saved)
            added=self.store.import_file(existing)
            # Windows TEMP can use an 8.3 alias (RUNNER~1); compare file identity.
            self.assertTrue(added.path.samefile(existing))
            self.assertTrue(added.saved)
            self.post("/api/delete",{"name":added.name}).close()
            self.assertEqual(existing.read_text(),"untouched")
            self.store.set_destination()
            self.assertEqual(original.path.read_bytes(),b"original")
            self.assertFalse(self.store.unsaved())
            self.store.close()
            self.assertFalse(self.store.temp.exists())
            self.assertEqual(dest.read_bytes(),b"original")

    def test_pin_and_notes(self):
        self.state.pin="1234"
        with self.assertRaises(urllib.error.HTTPError) as err:self.request("/api/files")
        self.assertEqual(err.exception.code,401)
        with self.post("/api/login",{"pin":"1234"}) as response:
            cookie=response.headers["Set-Cookie"].split(";")[0]
        self.post("/api/notes",{"text":"Привет"},{"Cookie":cookie}).close()
        self.assertEqual(json.load(self.request("/api/notes",headers={"Cookie":cookie}))["text"],"Привет")

    def test_stop_active_request(self):
        with socket.create_connection(("127.0.0.1",self.port),timeout=5) as sock:
            sock.sendall((f"POST /upload HTTP/1.1\r\nHost: localhost\r\n"
                f"Content-Type: multipart/form-data; boundary={BOUNDARY}\r\n"
                "Content-Length: 100000000\r\n\r\n").encode())
            self.wait_for(lambda:bool(self.state.transfers.snapshot()))
            self.assertTrue(self.server.stop())
        self.assertFalse(self.state.transfers.snapshot())
        self.assertEqual(list(self.store.temp.iterdir()),[])

    def test_stop_idle_connection(self):
        # A client may connect without sending any HTTP request at all.
        with socket.create_connection(("127.0.0.1",self.port),timeout=5) as sock:
            self.wait_for(lambda:bool(self.server.clients))
            self.assertTrue(self.server.stop())
            self.assertEqual(sock.recv(4096),b"")
        self.assertFalse(self.server.clients)

    def test_cancel_stalled_download(self):
        with tempfile.TemporaryDirectory() as folder:
            large=Path(folder,"large.bin")
            with large.open("wb") as file:
                file.truncate(64*1024*1024)
            self.store.import_file(large)
            with socket.socket() as sock:
                sock.setsockopt(socket.SOL_SOCKET,socket.SO_RCVBUF,4096)
                sock.settimeout(5)
                sock.connect(("127.0.0.1",self.port))
                sock.sendall(b"GET /dl?name=large.bin HTTP/1.1\r\nHost: localhost\r\n\r\n")
                self.wait_for(lambda:bool(self.state.transfers.snapshot()))
                time.sleep(POLL_INTERVAL*2)
                self.assertTrue(self.state.transfers.snapshot())
                self.state.transfers.cancel_all()
                self.wait_for(lambda:not self.state.transfers.snapshot())
            self.assertEqual(large.stat().st_size,64*1024*1024)

    def test_network_fallback(self):
        with patch("filedrop.network._primary_ip",return_value=None), patch("filedrop.network._adapter_ips",return_value=[]), patch("socket.getaddrinfo",side_effect=OSError):
            self.assertEqual(list_local_ips(),["127.0.0.1"])

    def wait_for(self,predicate):
        limit=time.monotonic()+5
        while not predicate():
            self.assertLess(time.monotonic(),limit,"timed out")
            time.sleep(.02)

if __name__=="__main__":
    unittest.main()

"""HTTP server bound to the selected local IPv4 address."""
import socket
import threading
import os
from http.server import ThreadingHTTPServer

from .assets import preload_assets
from .config import MAX_PORT_TRIES
from .handler import Handler

class FileDropHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = os.name != "nt"
    daemon_threads = True

    def __init__(self, address, state):
        self.state = state
        self.clients = set()
        self.clients_lock = threading.Condition()
        self.stopping = False
        super().__init__(address, Handler)

    def server_bind(self):
        if os.name == "nt" and hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()

    def process_request(self, request, client_address):
        request.settimeout(30)
        with self.clients_lock:
            if self.stopping:
                self.shutdown_request(request)
                return
            self.clients.add(request)
        try:
            super().process_request(request, client_address)
        except BaseException:
            with self.clients_lock:
                self.clients.discard(request)
                self.clients_lock.notify_all()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            with self.clients_lock:
                self.clients.discard(request)
                self.clients_lock.notify_all()

    def stop(self):
        """Stop accepts, interrupt idle/active sockets, then wait for handlers."""
        with self.clients_lock:
            already_stopping = self.stopping
            self.stopping = True
        if not already_stopping:
            self.shutdown()
            self.server_close()
        with self.clients_lock:
            for client in tuple(self.clients):
                try:
                    client.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
            return self.clients_lock.wait_for(lambda: not self.clients, timeout=10)

def start_server(ip, port, state, tries=MAX_PORT_TRIES):
    preload_assets()
    for candidate in range(port, min(port + tries, 65536)):
        try:
            httpd = FileDropHTTPServer((ip, candidate), state)
        except OSError:
            continue
        threading.Thread(target=httpd.serve_forever,
                         kwargs={"poll_interval": 0.1}, daemon=True).start()
        return httpd, httpd.server_port
    return None, None

"""Cancellable socket I/O for HTTP, independent of cross-thread shutdown.

Socket.makefile() cannot safely resume a buffered read after a timeout.
Wrap the socket directly and retry short waits until the idle deadline.
Only the handler thread closes the socket; other threads signal an event.
"""
import io
import time

POLL_INTERVAL = 0.25
IDLE_TIMEOUT = 30.0


class CancellableSocketIO(io.RawIOBase):
    def __init__(self, sock, cancelled):
        super().__init__()
        self.sock = sock
        self.cancelled = cancelled

    def readable(self):
        return True

    def writable(self):
        return True

    def _check(self):
        if self.cancelled.is_set():
            raise ConnectionAbortedError("Connection cancelled")

    def _call(self, func, buffer):
        deadline = time.monotonic() + IDLE_TIMEOUT
        while True:
            self._check()
            try:
                count = func(buffer)
            except TimeoutError:
                self._check()
                if time.monotonic() >= deadline:
                    raise
                continue
            self._check()
            return count

    def readinto(self, buffer):
        return self._call(self.sock.recv_into, buffer)

    def write(self, data):
        # HTTP expects an unbuffered writer that accepts the complete chunk.
        with memoryview(data) as view:
            offset = 0
            while offset < len(view):
                count = self._call(self.sock.send, view[offset:])
                if not count:
                    raise ConnectionAbortedError("Socket closed")
                offset += count
            return offset

"""Shared in-memory session state and cooperative transfer cancellation."""
import contextlib
import threading
import time
import uuid
from .security import RateLimiter, TokenStore

class TransferCancelled(Exception):
    pass

class Transfer:
    def __init__(self, label, total, interrupt=None):
        self.id = uuid.uuid4().hex
        self.label = label
        self.total = total
        self.done = 0
        self.started = time.monotonic()
        self.cancelled = threading.Event()
        self.interrupt = interrupt

    def check(self):
        if self.cancelled.is_set():
            raise TransferCancelled("Передача отменена")

    def advance(self, count):
        self.check()
        self.done += count

    def cancel(self):
        self.cancelled.set()
        if self.interrupt:
            self.interrupt()

class Transfers:
    def __init__(self):
        self.lock = threading.RLock()
        self.active = {}
        self.accepting = True

    @contextlib.contextmanager
    def track(self, label, total, interrupt=None, internal=False):
        op = Transfer(label, total, interrupt)
        with self.lock:
            if not self.accepting and not internal:
                raise TransferCancelled("Сессия завершается")
            self.active[op.id] = op
        try:
            yield op
        finally:
            with self.lock:
                self.active.pop(op.id, None)

    def snapshot(self):
        with self.lock:
            return [(op.label, op.done, op.total, time.monotonic()-op.started)
                    for op in self.active.values()]

    def cancel_all(self, closing=False):
        with self.lock:
            if closing:
                self.accepting = False
            ops = list(self.active.values())
        for op in ops:
            op.cancel()

class SessionState:
    def __init__(self, store):
        self.store = store
        self.pin = None
        self.tokens = TokenStore()
        self.limiter = RateLimiter()
        self.notes = ""
        self.transfers = Transfers()
        self.on_changed = None
        self.on_notes_changed = None

    def changed(self):
        if self.on_changed:
            self.on_changed()

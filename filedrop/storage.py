"""Session manifest and collision-safe, atomic file publication."""
import os
import tempfile
import threading
from dataclasses import dataclass
from pathlib import Path

from .config import CHUNK
from .paths import create_temporary_folder, cleanup_temporary_folder
from .security import sanitize_filename

def stage_file(folder):
    return tempfile.NamedTemporaryFile(
        dir=folder, prefix=".filedrop-", suffix=".part", delete=False)

def free_name(folder, name, reserved=()):
    stem, ext = os.path.splitext(sanitize_filename(name))
    reserved = set(reserved) | {p.name.casefold() for p in Path(folder).iterdir()}
    n = 0
    while True:
        suffix = f"_{n}" if n else ""
        candidate = stem + suffix + ext
        while len(candidate.encode("utf-8")) > 240:
            stem = stem[:-1]
            candidate = stem + suffix + ext
        if candidate.casefold() not in reserved and not os.path.lexists(Path(folder) / candidate):
            return candidate
        n += 1

def publish_no_replace(part, target):
    # Windows rename refuses an existing destination; POSIX link does likewise.
    if os.name == "nt":
        os.rename(part, target)
    else:
        os.link(part, target)
        os.unlink(part)

@dataclass
class FileEntry:
    name: str
    path: Path
    size: int
    mtime: float
    temporary: bool
    saved: bool

class SessionStore:
    def __init__(self):
        self.temp = Path(create_temporary_folder()).resolve()
        self.destination = self.temp
        self.lock = threading.RLock()
        self.entries = {}

    def set_destination(self, directory=None):
        target = Path(directory).resolve() if directory else self.temp
        if not target.is_dir():
            raise OSError("Папка не существует")
        if target != self.temp and self.temp in target.parents:
            raise OSError("Выберите папку вне временной сессии")
        with tempfile.TemporaryFile(dir=target):
            pass
        with self.lock:
            self.destination = target

    def target(self):
        with self.lock:
            return self.destination

    def list(self):
        with self.lock:
            result = []
            for entry in self.entries.values():
                try:
                    stat = entry.path.stat()
                    if not entry.path.is_file():
                        continue
                    entry.size, entry.mtime = stat.st_size, stat.st_mtime
                    result.append(entry)
                except OSError:
                    continue
            return sorted(result, key=lambda e: e.mtime, reverse=True)

    def get(self, name):
        with self.lock:
            if not isinstance(name, str):
                return None
            entry = self.entries.get(name)
            return entry if entry and entry.path.is_file() else None

    def unsaved(self):
        return [e for e in self.list() if not e.saved]

    def publish(self, part, raw_name, destination, local=False):
        destination = Path(destination)
        with self.lock:
            while True:
                name = free_name(destination, raw_name, {n.casefold() for n in self.entries})
                path = destination / name
                try:
                    publish_no_replace(part, path)
                except FileExistsError:
                    continue
                stat = path.stat()
                entry = FileEntry(name, path, stat.st_size, stat.st_mtime,
                                  destination == self.temp, local or destination != self.temp)
                self.entries[name] = entry
                return entry

    def import_file(self, source, check=lambda: None, progress=lambda n: None):
        source = Path(source).resolve(strict=True)
        if not source.is_file():
            raise OSError("Выберите файл, а не папку")
        # Share the original read-only; no second copy of large local files.
        with self.lock:
            check()
            if source == self.temp or self.temp in source.parents:
                raise OSError("Файл уже находится во временной папке")
            for entry in self.entries.values():
                if entry.path == source:
                    return entry
            name = free_name(self.temp, source.name, {n.casefold() for n in self.entries})
            stat = source.stat()
            entry = FileEntry(name, source, stat.st_size, stat.st_mtime, False, True)
            self.entries[name] = entry
            return entry

    def save(self, entry, folder, requested_name=None, check=lambda: None,
             progress=lambda n: None):
        folder = Path(folder).resolve()
        if folder == self.temp or self.temp in folder.parents:
            raise OSError("Выберите папку вне временной сессии")
        # A persistent original is already saved if it is in this folder.
        if not entry.temporary and entry.path.parent == folder and not requested_name:
            progress(entry.size)
            return entry.path
        part = stage_file(folder)
        try:
            with part, entry.path.open("rb") as src:
                while True:
                    check()
                    chunk = src.read(CHUNK)
                    if not chunk:
                        break
                    part.write(chunk)
                    progress(len(chunk))
            check()
            with self.lock:
                while True:
                    target = folder / free_name(folder, requested_name or entry.name)
                    try:
                        publish_no_replace(part.name, target)
                        break
                    except FileExistsError:
                        continue
                entry.saved = True
            return target
        finally:
            Path(part.name).unlink(missing_ok=True)

    def remove(self, name):
        """Unshare; delete only a session-owned temporary copy."""
        with self.lock:
            entry = self.entries.get(name)
            if not entry:
                return False
            if entry.temporary:
                entry.path.unlink(missing_ok=True)
            self.entries.pop(name)
            return True

    def rollback(self, entry):
        with self.lock:
            entry.path.unlink(missing_ok=True)
            self.entries.pop(entry.name, None)

    def close(self):
        cleanup_temporary_folder(self.temp)

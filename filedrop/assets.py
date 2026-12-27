"""Read bundled web resources once; nothing is extracted beside the program."""
from functools import lru_cache
from pathlib import Path
from .paths import resource_path

ASSETS = ("index.html", "style.css", "app.js")
CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
}

@lru_cache(maxsize=3)
def load_asset(name):
    if name not in ASSETS:
        raise ValueError("Unknown web resource")
    return Path(resource_path("web", name)).read_bytes()

def preload_assets():
    for name in ASSETS:
        load_asset(name)

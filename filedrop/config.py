"""Session-only preferences. No config file is written."""
DEFAULT_PORT = 8080
MAX_PORT_TRIES = 20
CHUNK = 256 * 1024
DEFAULTS = {"port": DEFAULT_PORT, "folder": "", "temporary_folder": True,
            "pin_on_start": False}

def load_config():
    return dict(DEFAULTS)

"""Build a temporary downloadable ZIP, skipping redundant compression."""
import tempfile
import zipfile
from pathlib import Path
from .config import CHUNK

COMPRESS = {".txt", ".csv", ".log", ".json", ".xml", ".md", ".html",
            ".css", ".js", ".py", ".ini", ".yaml", ".yml", ".svg", ".bmp"}

def build_zip(entries, operation):
    tmp = tempfile.SpooledTemporaryFile(max_size=8 * 1024 * 1024)
    try:
        with zipfile.ZipFile(tmp, "w", allowZip64=True) as zf:
            for entry in entries:
                operation.check()
                info = zipfile.ZipInfo.from_file(entry.path, entry.name)
                info.compress_type = (zipfile.ZIP_DEFLATED
                                      if Path(entry.name).suffix.lower() in COMPRESS
                                      else zipfile.ZIP_STORED)
                if info.compress_type == zipfile.ZIP_DEFLATED:
                    info._compresslevel = 1  # fast compression for LAN transfers
                with entry.path.open("rb") as src, zf.open(info, "w", force_zip64=True) as dst:
                    while True:
                        operation.check()
                        data = src.read(CHUNK)
                        if not data:
                            break
                        dst.write(data)
                        operation.advance(len(data))
        tmp.seek(0)
        return tmp
    except BaseException:
        tmp.close()
        raise

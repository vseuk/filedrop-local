"""Bundled assets and a disposable, disk-backed session."""
import os
import shutil
import sys
import tempfile

def resource_path(*parts):
    base = sys._MEIPASS if getattr(sys, "frozen", False) else os.path.dirname(__file__)
    return os.path.join(base, *parts)

def create_temporary_folder():
    return tempfile.mkdtemp(prefix="filedrop-")

def cleanup_temporary_folder(folder):
    if folder and os.path.exists(folder):
        shutil.rmtree(folder)

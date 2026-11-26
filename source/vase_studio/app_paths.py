"""Writable user destinations for the portable Windows application."""
from pathlib import Path
import os
import sys


def user_documents():
    if os.name == 'nt':
        try:
            import ctypes
            buffer = ctypes.create_unicode_buffer(32768)
            if ctypes.windll.shell32.SHGetFolderPathW(None, 5, None, 0, buffer) == 0:
                return Path(buffer.value)
        except Exception:
            pass
    return Path.home() / 'Documents'


def export_directory(source=None):
    """Keep exports outside bundled read-only resources, near ordinary input."""
    resource_root = Path(__file__).resolve().parents[1]
    if source:
        parent = Path(source).resolve().parent
        try:
            parent.relative_to(resource_root)
            bundled = True
        except ValueError:
            bundled = False
        if not getattr(sys, 'frozen', False) or not bundled:
            return str(parent)
    output = user_documents() / 'Vase Studio' / '导出'
    output.mkdir(parents=True, exist_ok=True)
    return str(output)

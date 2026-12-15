"""Temporary copy of a PDF that holds inserted pages until it is saved.

Pages are only ever appended, so existing page indices never change. PDFView
tracks the order in which they are shown and saved.
"""

import atexit
import os
import shutil
import tempfile

import fitz  # PyMuPDF
from gi.repository import GLib

from inlinea.document import passwords

_own_dirs = set()
_stale_checked = False


def _root() -> str:
    return os.path.join(GLib.get_user_cache_dir(), "inlinea", "work")


def _process_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _remove_stale_dirs():
    """Clean up after runs that exited without removing their copies."""
    try:
        names = os.listdir(_root())
    except FileNotFoundError:
        return
    for name in names:
        pid = name.split("-")[0]
        if pid.isdigit() and not _process_alive(int(pid)):
            shutil.rmtree(os.path.join(_root(), name), ignore_errors=True)


def create_dir() -> str:
    """Create a private directory, prefixed with our PID for stale cleanup."""
    global _stale_checked
    if not _stale_checked:
        _remove_stale_dirs()
        _stale_checked = True
    os.makedirs(_root(), mode=0o700, exist_ok=True)
    path = tempfile.mkdtemp(prefix=f"{os.getpid()}-", dir=_root())
    _own_dirs.add(path)
    return path


def remove_dir(path: str):
    shutil.rmtree(path, ignore_errors=True)
    _own_dirs.discard(path)


@atexit.register
def _remove_own_dirs():
    for path in list(_own_dirs):
        remove_dir(path)


def append_pages(source_path: str, work_path: str, pages: fitz.Document) -> range:
    """Write source_path plus `pages` to work_path and return the new indices.

    The two paths may be the same: work_path is replaced atomically.
    """
    fd, tmp_path = tempfile.mkstemp(suffix=".pdf", dir=os.path.dirname(work_path))
    os.close(fd)
    try:
        password = passwords.password_for(source_path)
        with passwords.open_pdf(source_path) as doc:
            first = len(doc)
            doc.insert_pdf(pages)
            added = range(first, len(doc))
            doc.save(tmp_path, encryption=fitz.PDF_ENCRYPT_KEEP)
        os.replace(tmp_path, work_path)
        if password is not None:
            passwords.remember(work_path, password)  # it is encrypted too
    finally:
        if os.path.exists(tmp_path):
            os.unlink(tmp_path)
    return added

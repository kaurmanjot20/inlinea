import logging

import gi
gi.require_version('Poppler', '0.18')
from gi.repository import Poppler, Gio, GLib

from inlinea.document.passwords import password_for

log = logging.getLogger(__name__)

def load_document(file: Gio.File, password: str = None) -> Poppler.Document:
    uri = file.get_uri()
    if password is None:
        password = password_for(file.get_path())
    try:
        document = Poppler.Document.new_from_file(uri, password)
        return document
    except GLib.Error as e:
        # A locked or wrongly unlocked PDF is expected, not a problem to report
        encrypted = e.matches(Poppler.error_quark(), Poppler.Error.ENCRYPTED)
        log.log(logging.DEBUG if encrypted else logging.WARNING,
                "Could not open %s: %s", uri, e.message)
        return None


def needs_password(file: Gio.File) -> bool:
    try:
        Poppler.Document.new_from_file(file.get_uri(), password_for(file.get_path()))
    except GLib.Error as e:
        return e.matches(Poppler.error_quark(), Poppler.Error.ENCRYPTED)
    return False

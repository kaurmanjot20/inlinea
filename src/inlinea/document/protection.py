"""What a PDF's protection allows, and how to carry it over to a copy.

Honouring the restrictions is voluntary: they are not strong security, and
the app has to apply them itself.
"""

import logging
import secrets
from dataclasses import dataclass

import fitz  # PyMuPDF

from inlinea.document.passwords import open_pdf, password_for

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Permissions:
    annotate: bool = True  # add, change and remove annotations
    pages: bool = True     # insert, delete and reorder pages

    @classmethod
    def from_flags(cls, flags):
        # "Assemble" grants page changes even without general modification
        return cls(
            annotate=bool(flags & fitz.PDF_PERM_ANNOTATE),
            pages=bool(flags & (fitz.PDF_PERM_MODIFY | fitz.PDF_PERM_ASSEMBLE)),
        )


def read_permissions(path: str) -> Permissions:
    """A file's permissions; nothing is allowed if they can't be read."""
    try:
        with open_pdf(path) as doc:
            return Permissions.from_flags(doc.permissions)
    except Exception:
        log.warning("Could not read the permissions of %s", path, exc_info=True)
        return Permissions(annotate=False, pages=False)


def protection_of(path: str) -> dict:
    """Options for fitz's save() that protect a new file the way `path` is.

    Empty if `path` is not encrypted.
    """
    password = password_for(path) or ""
    with fitz.open(path) as doc:
        # authenticate() sets bit 4 when given the owner password
        is_owner = bool(password) and bool(doc.authenticate(password) & 4)
        if not doc.metadata.get("encryption"):
            return {}
        permissions = doc.permissions
    # The original owner password is only known if the user typed it. Otherwise
    # a random one keeps anyone from lifting the restrictions with what we set.
    return {
        "encryption": fitz.PDF_ENCRYPT_AES_256,
        "user_pw": password,
        "owner_pw": password if is_owner else secrets.token_urlsafe(24),
        "permissions": permissions,
    }

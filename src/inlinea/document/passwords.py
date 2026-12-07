"""Passwords of the PDFs opened in this run.

Held in memory only: they are never written to the session file or the logs.
"""

import os

import fitz  # PyMuPDF

_passwords = {}


def remember(path: str, password: str):
    _passwords[os.path.realpath(path)] = password


def password_for(path: str):
    """The password entered for this file, or None."""
    return _passwords.get(os.path.realpath(path))


def open_pdf(path: str) -> fitz.Document:
    """fitz.open() that unlocks a protected file the user has unlocked."""
    doc = fitz.open(path)
    if doc.needs_pass and not doc.authenticate(password_for(path) or ""):
        doc.close()
        raise ValueError("The PDF needs its password")
    return doc

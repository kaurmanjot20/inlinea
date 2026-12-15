"""Keeps Poppler from drawing the annotations that Inlinea draws itself."""

import gi
gi.require_version('Poppler', '0.18')
from gi.repository import Poppler

_ALWAYS_OURS = (
    Poppler.AnnotType.HIGHLIGHT,
    Poppler.AnnotType.UNDERLINE,
    Poppler.AnnotType.FREE_TEXT,
)


def hide_editable_annots(page: Poppler.Page):
    """Remove them from this in-memory document; the file is not changed.

    Must match the types pdf_storage loads: an outline-only square is not one
    of them, so Poppler draws it. A stamp is one only if Inlinea made it (it
    names its own annotations when saving), as it shows pasted images itself.
    """
    for mapping in page.get_annot_mapping():
        annot = mapping.annot
        kind = annot.get_annot_type()
        if kind in _ALWAYS_OURS or (
                kind == Poppler.AnnotType.SQUARE and annot.get_interior_color()) or (
                kind == Poppler.AnnotType.STAMP
                and (annot.get_name() or "").startswith("inlinea-")):
            page.remove_annot(annot)

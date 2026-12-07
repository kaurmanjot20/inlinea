"""Conversion between page positions as shown and as PyMuPDF stores them.

The app works in the coordinates of the page as displayed (Poppler's), with
rotation applied. PyMuPDF reads and writes annotations on the unrotated page.
Positions in the app are (x, y, width, height).
"""

import fitz  # PyMuPDF


def to_view(page, rect: fitz.Rect) -> tuple:
    shown = (fitz.Rect(rect) * page.rotation_matrix).normalize()
    return (shown.x0, shown.y0, shown.width, shown.height)


def _shown_rect(xywh) -> fitz.Rect:
    x, y, w, h = xywh
    return fitz.Rect(x, y, x + w, y + h)


def rect_from_view(page, xywh) -> fitz.Rect:
    return (_shown_rect(xywh) * page.derotation_matrix).normalize()


def quad_from_view(page, xywh) -> fitz.Quad:
    """Keeps which corner is top left as shown, so that an underline stays
    under the text on a rotated page.
    """
    return _shown_rect(xywh).quad * page.derotation_matrix

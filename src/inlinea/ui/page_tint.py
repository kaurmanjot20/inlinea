"""Pastel page colours for reading.

The tint is painted over pages as they are drawn on screen. It is never
written to the PDF, so saving and exporting are unaffected.
"""

import logging
import os
from functools import lru_cache

import cairo
import fitz  # PyMuPDF
from gi.repository import Gio

from inlinea.document.passwords import open_pdf

log = logging.getLogger(__name__)

# (id, menu label, colour). These colour the page itself, so they are fixed
# rather than taken from the system theme.
TINTS = (
    ("original", "Original", None),
    ("cream", "Cream", "#F8F1DC"),
    ("pink", "Pastel Pink", "#F8E5E9"),
    ("lavender", "Lavender", "#EDE7F6"),
    ("mint", "Mint Green", "#E4F1E6"),
    ("blue", "Soft Blue", "#E4EEF7"),
    ("brown", "Light Brown", "#EFE3D3"),
)

# Images covering this much of a page are taken to be a scan or a background,
# which should be tinted like any other page.
SCAN_COVERAGE = 0.85


def tint_rgb(tint_id):
    """Return the colour as an (r, g, b) tuple of floats, or None."""
    colour = next((c for i, _, c in TINTS if i == tint_id), None)
    if colour is None:
        return None
    return tuple(int(colour[i:i + 2], 16) / 255 for i in (1, 3, 5))


def _union_area(rects):
    """Area covered by (x0, y0, x1, y1) rects, counting overlaps once."""
    xs = sorted({x for r in rects for x in (r[0], r[2])})
    area = 0.0
    for left, right in zip(xs, xs[1:]):
        spans = sorted((r[1], r[3]) for r in rects if r[0] <= left and r[2] >= right)
        covered, end = 0.0, float("-inf")
        for top, bottom in spans:
            if bottom > end:
                covered += bottom - max(top, end)
                end = bottom
        area += covered * (right - left)
    return area


@lru_cache(maxsize=512)
def _photo_rects(path, mtime_ns, size, page_index):
    # mtime_ns and size are only there to expire entries when the file changes.
    # PyMuPDF is used because Poppler's image positions are wrong on rotated
    # and cropped pages.
    with open_pdf(path) as doc:
        page = doc[page_index]
        bounds = page.rect
        rects = []
        for info in page.get_image_info():
            rect = fitz.Rect(info["bbox"]) * page.rotation_matrix
            rect = rect.normalize() & bounds
            if not rect.is_empty:
                rects.append((rect.x0, rect.y0, rect.x1, rect.y1))

    # Measured together, since scans are often split into strips
    if rects and _union_area(rects) >= SCAN_COVERAGE * bounds.width * bounds.height:
        return ()
    return tuple(rects)


def photo_rects(uri, page_index):
    """Areas of a page, in points, that should keep their original colours."""
    try:
        path = Gio.File.new_for_uri(uri).get_path()
        stat = os.stat(path)
        return _photo_rects(path, stat.st_mtime_ns, stat.st_size, page_index)
    except Exception:
        log.warning("Could not find images on page %d", page_index + 1, exc_info=True)
        return ()


def paint_tint(context, colour, width, height, scale, keep):
    """Multiply `colour` over a width x height page, skipping the `keep` rects.

    Multiplying turns white into the colour and leaves black text black. The
    rects are in points and are multiplied by `scale`.
    """
    context.save()
    context.rectangle(0, 0, width, height)
    context.clip()
    context.set_fill_rule(cairo.FillRule.EVEN_ODD)
    # One clip per image: successive clips also handle overlapping images
    for x0, y0, x1, y1 in keep:
        context.rectangle(0, 0, width, height)
        context.rectangle(x0 * scale, y0 * scale, (x1 - x0) * scale, (y1 - y0) * scale)
        context.clip()
    context.set_operator(cairo.Operator.MULTIPLY)
    context.set_source_rgb(*colour)
    context.paint()
    context.restore()

"""Builders for pages to insert into a document.

Each returns a PyMuPDF document with only the new pages. Sizes are in points.
"""

import io

import cairo
import fitz  # PyMuPDF
import gi
gi.require_version('GdkPixbuf', '2.0')
gi.require_version('Pango', '1.0')
gi.require_version('PangoCairo', '1.0')
from gi.repository import GdkPixbuf, Pango, PangoCairo

MAX_MARGIN = 54.0
COLUMN_GAP = 18.0
# Assumes 96 DPI when working out an image's natural size
POINTS_PER_PIXEL = 72.0 / 96.0


def _margin(width: float, height: float) -> float:
    return min(MAX_MARGIN, min(width, height) * 0.09)


def blank_page(width: float, height: float) -> fitz.Document:
    doc = fitz.open()
    doc.new_page(width=width, height=height)
    return doc


def image_page(image_path: str, width: float, height: float) -> fitz.Document:
    """Centre an image within the margins, scaling down only."""
    pixbuf = GdkPixbuf.Pixbuf.new_from_file(image_path)
    file_info = GdkPixbuf.Pixbuf.get_file_info(image_path)[0]
    kind = file_info.get_name() if file_info else ""
    orientation = pixbuf.get_option("orientation")

    if kind in ("jpeg", "png") and orientation in (None, "1"):
        # Embed as is to avoid re-encoding
        with open(image_path, "rb") as f:
            data = f.read()
    else:
        # Re-encode to apply EXIF rotation or convert the format
        pixbuf = pixbuf.apply_embedded_orientation()
        if kind == "jpeg":
            _, data = pixbuf.save_to_bufferv("jpeg", ["quality"], ["95"])
        else:
            _, data = pixbuf.save_to_bufferv("png", [], [])
        data = bytes(data)

    margin = _margin(width, height)
    natural_w = pixbuf.get_width() * POINTS_PER_PIXEL
    natural_h = pixbuf.get_height() * POINTS_PER_PIXEL
    scale = min(1.0, (width - 2 * margin) / natural_w,
                (height - 2 * margin) / natural_h)
    w, h = natural_w * scale, natural_h * scale
    x, y = (width - w) / 2, (height - h) / 2

    doc = fitz.open()
    page = doc.new_page(width=width, height=height)
    page.insert_image(fitz.Rect(x, y, x + w, y + h), stream=data)
    return doc


def text_pages(text: str, width: float, height: float,
               columns: int = 1, font_size: float = 11.0) -> fitz.Document:
    """Flow plain text into columns, adding pages as needed.

    Whitespace is preserved. Pango is used because PyMuPDF's HTML layout left
    Hindi and Punjabi text blank.
    """
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\0", "")
    text = text.rstrip()
    if not text:
        raise ValueError("There is no text to add")

    margin = _margin(width, height)
    gap = COLUMN_GAP if columns > 1 else 0.0
    column_w = (width - 2 * margin - gap * (columns - 1)) / columns
    column_h = height - 2 * margin

    buffer = io.BytesIO()
    surface = cairo.PDFSurface(buffer, width, height)
    context = cairo.Context(surface)

    layout = PangoCairo.create_layout(context)
    font = Pango.FontDescription("Sans")
    font.set_absolute_size(font_size * Pango.SCALE)
    layout.set_font_description(font)
    layout.set_width(int(column_w * Pango.SCALE))
    layout.set_wrap(Pango.WrapMode.WORD_CHAR)
    layout.set_text(text, -1)

    lines = layout.get_iter()
    column = 0
    column_top = None  # layout y of the first line in the current column
    while True:
        line = lines.get_line_readonly()
        _, extents = lines.get_line_extents()
        y = extents.y / Pango.SCALE
        line_h = extents.height / Pango.SCALE

        if column_top is None:
            column_top = y
        elif y + line_h - column_top > column_h and y > column_top:
            column += 1
            column_top = y
            if column == columns:
                context.show_page()
                column = 0

        context.move_to(
            margin + column * (column_w + gap) + extents.x / Pango.SCALE,
            margin + lines.get_baseline() / Pango.SCALE - column_top)
        PangoCairo.show_layout_line(context, line)

        if not lines.next_line():
            break

    context.show_page()
    surface.finish()
    return fitz.open("pdf", buffer.getvalue())

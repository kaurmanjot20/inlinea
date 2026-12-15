
import io
import logging
import os

import cairo
import fitz  # PyMuPDF
import gi
gi.require_version('Poppler', '0.18')
from gi.repository import Gio, Poppler

from inlinea.document import image_render
from inlinea.document.annot_filter import hide_editable_annots
from inlinea.document.passwords import password_for
from inlinea.document.protection import protection_of
from inlinea.document.text_render import draw_text
from inlinea.utils.files import atomic_write

log = logging.getLogger(__name__)

def export_flattened_pdf(original_pdf_path, annotation_store, output_path, page_order=None):
    """Write a flattened copy. Returns False on failure.

    The copy has the same password and restrictions as the source. The source is never overwritten, and a failed export leaves any existing
    file at output_path as it was.
    """
    try:
        if os.path.realpath(output_path) == os.path.realpath(original_pdf_path):
            raise ValueError("Export can't overwrite the file it reads from")

        # Encodes characters such as # and % that a URI gives other meanings
        uri = Gio.File.new_for_path(original_pdf_path).get_uri()
        document = Poppler.Document.new_from_file(uri, password_for(original_pdf_path))
        n_pages = document.get_n_pages()

        # page_order may leave pages out; natural order if not provided
        render_order = page_order if page_order else list(range(n_pages))
        if any(not 0 <= i < n_pages for i in render_order):
            raise ValueError("page_order refers to a page that does not exist")

        # Built in memory, so a protected document is never on disk without
        # its protection
        flattened = io.BytesIO()
        _write_pages(document, annotation_store, flattened, render_order)
        protection = protection_of(original_pdf_path)

        with atomic_write(output_path, original_pdf_path) as tmp_path:
            if protection:
                with fitz.open("pdf", flattened.getvalue()) as copy:
                    copy.save(tmp_path, garbage=3, deflate=True, **protection)
            else:
                with open(tmp_path, "wb") as out:
                    out.write(flattened.getvalue())
        return True

    except Exception:
        log.exception("Export to %s failed", output_path)
        return False


def _write_pages(document, annotation_store, target, render_order):
    surface = cairo.PDFSurface(target, 595, 842)
    context = cairo.Context(surface)

    for orig_page_num in render_order:
        page = document.get_page(orig_page_num)
        w, h = page.get_size()

        surface.set_size(w, h)

        hide_editable_annots(page)
        context.save()
        page.render_for_printing_with_options(context, Poppler.PrintFlags.MARKUP_ANNOTS)
        context.restore()

        page_anns = annotation_store.get_for_page(orig_page_num)
        if page_anns:
            draw_annotations(context, page_anns)

        surface.show_page()

    surface.finish()


def draw_annotations(c, annotations):
    for ann in annotations:
        r, g, b, a = ann.color

        if ann.type == 'highlight':
            # Use MULTIPLY operator to match native PDF highlight appearance
            c.set_operator(cairo.OPERATOR_MULTIPLY)
            c.set_source_rgba(r, g, b, 0.5)
            for rect in ann.rects:
                x, y, w, h = rect
                c.rectangle(x, y, w, h)
                c.fill()
            c.set_operator(cairo.OPERATOR_OVER)

        elif ann.type == 'underline':
            c.set_source_rgba(r, g, b, 1.0)
            c.set_line_width(1.5)
            for rect in ann.rects:
                x, y, w, h = rect
                c.move_to(x, y + h)
                c.line_to(x + w, y + h)
                c.stroke()

        elif ann.type == 'text':
            if not ann.rects: continue
            draw_text(c, ann)

        elif ann.type == 'image':
            if ann.rects and ann.image_data:
                image_render.draw_image(c, ann)

        elif ann.type == 'square':
            c.set_operator(cairo.OPERATOR_MULTIPLY)
            c.set_source_rgba(r, g, b, 0.5)
            for rect in ann.rects:
                x, y, w, h = rect
                c.rectangle(x, y, w, h)
                c.fill()
            c.set_operator(cairo.OPERATOR_OVER)

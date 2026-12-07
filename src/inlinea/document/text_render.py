"""Layout of text notes, shared by everything that draws or measures one."""

import cairo
import gi
gi.require_version('Pango', '1.0')
gi.require_version('PangoCairo', '1.0')
from gi.repository import Pango, PangoCairo


def text_layout(context, ann) -> Pango.Layout:
    """A layout of the note's text, wrapped to its box, in page units."""
    layout = PangoCairo.create_layout(context)
    layout.set_text(ann.content, -1)
    layout.set_width(int(ann.rects[0][2] * Pango.SCALE))
    layout.set_wrap(Pango.WrapMode.WORD_CHAR)

    description = ann.font_family
    if ann.bold:
        description += " Bold"
    if ann.italic:
        description += " Italic"
    description += f" {ann.font_size}"
    layout.set_font_description(Pango.FontDescription(description))
    return layout


def measuring_layout(ann) -> Pango.Layout:
    """A layout for measuring a note when nothing is being drawn."""
    surface = cairo.ImageSurface(cairo.FORMAT_ARGB32, 1, 1)
    return text_layout(cairo.Context(surface), ann)


def fit_text_box(ann, width: str = "grow"):
    """Resize a note's box to its text. Call after editing it, never to draw it.

    width: "grow" widens the box if the text needs it, "shrink" fits it to the
    text, and "keep" leaves it as set.
    """
    if not ann.rects:
        return
    x, y, w, _ = ann.rects[0]
    _, logical = measuring_layout(ann).get_extents()
    text_w = logical.width / Pango.SCALE
    if width == "shrink":
        w = text_w
    elif width == "grow" and ann.content:
        w = max(w, text_w)
    ann.rects[0] = (x, y, w, logical.height / Pango.SCALE)

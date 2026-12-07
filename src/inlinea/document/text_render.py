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

    description = Pango.FontDescription()
    description.set_family(ann.font_family)
    if ann.bold:
        description.set_weight(Pango.Weight.BOLD)
    if ann.italic:
        description.set_style(Pango.Style.ITALIC)
    # Absolute, so that size 14 is 14 PDF points, as saved in the file. A
    # point size would be scaled up by the screen's 96 DPI.
    description.set_absolute_size(ann.font_size * Pango.SCALE)
    layout.set_font_description(description)
    return layout


def draw_text(context, ann, layout=None):
    """Draw a note in its colour, with its underline."""
    x, y = ann.rects[0][0], ann.rects[0][1]
    layout = layout or text_layout(context, ann)
    context.set_source_rgba(*(ann.color or (0, 0, 0, 1)))
    context.move_to(x, y)
    PangoCairo.show_layout(context, layout)

    if ann.underline:
        # Drawn by hand: Pango's own underline can be uneven when scaled
        context.set_line_width(ann.font_size / 15.0)
        line_y = y
        for line in layout.get_lines_readonly():
            extents = line.get_extents()[1]
            width, height = extents.width / Pango.SCALE, extents.height / Pango.SCALE
            context.move_to(x, line_y + height * 0.9)  # slightly below the baseline
            context.line_to(x + width, line_y + height * 0.9)
            context.stroke()
            line_y += height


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

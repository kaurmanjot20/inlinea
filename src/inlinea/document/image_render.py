"""Drawing and geometry for pasted images, which are rotated about their centre.

An image annotation keeps its box in `rects[0]` as (x, y, width, height) and
its turn in `rotation`, in degrees clockwise as shown. The box is the image
before it is turned.
"""

import io
import math

import cairo

MAX_BAKED_PIXELS = 4096  # longest side of the picture written into a PDF


def surface_of(ann) -> cairo.ImageSurface:
    """The decoded picture, kept on the annotation so it is read only once."""
    cached = getattr(ann, "_surface_cache", None)
    if cached is None or cached[0] is not ann.image_data:
        surface = cairo.ImageSurface.create_from_png(io.BytesIO(ann.image_data))
        cached = (ann.image_data, surface)
        ann._surface_cache = cached
    return cached[1]


def draw_image(c, ann, alpha: float = 1.0, centre=None):
    """Paint the image into a context that is in page units, optionally with
    its centre moved to `centre` (used for the image that follows the cursor).
    """
    x, y, w, h = ann.rects[0]
    if centre is not None:
        x, y = centre[0] - w / 2, centre[1] - h / 2
    _paint(c, surface_of(ann), x, y, w, h, ann.rotation, alpha)


def _paint(c, surface, x, y, w, h, degrees, alpha=1.0):
    if w <= 0 or h <= 0:
        return
    c.save()
    c.translate(x + w / 2, y + h / 2)
    c.rotate(math.radians(degrees))
    c.translate(-w / 2, -h / 2)
    c.scale(w / surface.get_width(), h / surface.get_height())
    c.set_source_surface(surface, 0, 0)
    c.get_source().set_filter(cairo.FILTER_BEST)
    c.paint_with_alpha(alpha)
    c.restore()


def rotate_point(px, py, cx, cy, degrees):
    """Turn a point about (cx, cy), clockwise as shown."""
    a = math.radians(degrees)
    dx, dy = px - cx, py - cy
    return (cx + dx * math.cos(a) - dy * math.sin(a),
            cy + dx * math.sin(a) + dy * math.cos(a))


def corners(rect, degrees):
    """The four corners, top left first and clockwise, after turning."""
    x, y, w, h = rect
    cx, cy = x + w / 2, y + h / 2
    return [rotate_point(px, py, cx, cy, degrees)
            for px, py in ((x, y), (x + w, y), (x + w, y + h), (x, y + h))]


def bounds(rect, degrees):
    """(x, y, width, height) of the smallest upright box around the turned image."""
    pts = corners(rect, degrees)
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    return (min(xs), min(ys), max(xs) - min(xs), max(ys) - min(ys))


def contains(rect, degrees, px, py, tolerance=0.0):
    """Whether a point is on the turned image."""
    x, y, w, h = rect
    cx, cy = x + w / 2, y + h / 2
    lx, ly = rotate_point(px, py, cx, cy, -degrees)
    return (x - tolerance <= lx <= x + w + tolerance
            and y - tolerance <= ly <= y + h + tolerance)


def bake(png: bytes, w: float, h: float, degrees: float):
    """The picture turned and cropped to its bounding box, as a PNG.

    A PDF stamp can't hold a turned picture, so this is what other viewers
    show. Returns (png bytes, bounding width, bounding height in page units).
    """
    source = cairo.ImageSurface.create_from_png(io.BytesIO(png))
    _, _, bw, bh = bounds((0, 0, w, h), degrees)
    per_unit = source.get_width() / w  # keep the picture's own sharpness
    per_unit = min(per_unit, MAX_BAKED_PIXELS / max(bw, bh))
    out = cairo.ImageSurface(cairo.FORMAT_ARGB32,
                             max(1, math.ceil(bw * per_unit)),
                             max(1, math.ceil(bh * per_unit)))
    c = cairo.Context(out)
    c.scale(per_unit, per_unit)
    _paint(c, source, (bw - w) / 2, (bh - h) / 2, w, h, degrees)
    data = io.BytesIO()
    out.write_to_png(data)
    return data.getvalue(), bw, bh

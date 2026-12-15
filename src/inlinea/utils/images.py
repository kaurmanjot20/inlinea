"""Reading pictures from the clipboard and from files, as PNG for the PDF."""

import logging

import gi
gi.require_version('Gdk', '4.0')
gi.require_version('GdkPixbuf', '2.0')
from gi.repository import Gdk, GdkPixbuf, Gio

log = logging.getLogger(__name__)

MAX_SIDE = 2400  # larger pictures are scaled down, to keep the PDF and the page light


def is_image_file(gfile: Gio.File) -> bool:
    try:
        info = gfile.query_info("standard::content-type", Gio.FileQueryInfoFlags.NONE, None)
    except Exception:
        return False
    return (info.get_content_type() or "").startswith("image/")


def png_from_texture(texture: Gdk.Texture):
    """(PNG bytes, width, height) of a picture, scaled down if it is very large."""
    data = texture.save_to_png_bytes().get_data()
    width, height = texture.get_width(), texture.get_height()
    if max(width, height) <= MAX_SIDE:
        return data, width, height

    loader = GdkPixbuf.PixbufLoader.new_with_type("png")
    loader.write(data)
    loader.close()
    pixbuf = loader.get_pixbuf()
    ratio = MAX_SIDE / max(width, height)
    width, height = max(1, round(width * ratio)), max(1, round(height * ratio))
    pixbuf = pixbuf.scale_simple(width, height, GdkPixbuf.InterpType.BILINEAR)
    ok, scaled = pixbuf.save_to_bufferv("png", [], [])
    return scaled, width, height


def png_from_file(gfile: Gio.File):
    """Like png_from_texture, for an image file; None if it can't be read."""
    try:
        return png_from_texture(Gdk.Texture.new_from_file(gfile))
    except Exception:
        log.warning("Could not read %s as a picture", gfile.get_path(), exc_info=True)
        return None

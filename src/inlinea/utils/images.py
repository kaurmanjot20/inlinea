"""Reading pictures from the clipboard and from files, as PNG for the PDF."""

import logging
import os

import gi
gi.require_version('Gdk', '4.0')
gi.require_version('GdkPixbuf', '2.0')
from gi.repository import Gdk, GdkPixbuf, Gio, GLib

log = logging.getLogger(__name__)

IMAGE_SUFFIXES = (".png", ".jpg", ".jpeg", ".webp", ".bmp")
SCREENSHOT_WORDS = ("screenshot", "screen shot", "screen_shot", "capture")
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


def read_clipboard_pictures(clipboard: Gdk.Clipboard, done):
    """Find the pictures on the clipboard, then call done(list of (png, w, h)).

    done gets an empty list if there are none. Only what is on the clipboard
    now can be read; a clipboard manager's older items are its own.
    """
    def finish(pictures):
        done([p for p in pictures if p])

    def from_text(_clipboard, result):
        try:
            text = clipboard.read_text_finish(result)
        except GLib.Error:
            return finish([])
        # Some clipboard managers hand over a copied file as its path or link
        lines = (text or "").strip().splitlines()
        line = lines[0].strip().strip('"') if lines else ""
        if line.startswith("file://"):
            gfile = Gio.File.new_for_uri(line)
        elif os.path.isabs(line):
            gfile = Gio.File.new_for_path(line)
        else:
            return finish([])
        if gfile.query_exists(None) and is_image_file(gfile):
            return finish([png_from_file(gfile)])
        finish([])

    def from_texture(_clipboard, result):
        try:
            texture = clipboard.read_texture_finish(result)
        except GLib.Error:
            return clipboard.read_text_async(None, from_text)
        finish([png_from_texture(texture)] if texture else [])

    def from_files(_clipboard, result):
        try:
            files = clipboard.read_value_finish(result).get_files()
        except GLib.Error:
            return finish([])
        finish([png_from_file(f) for f in files if is_image_file(f)])

    if clipboard.get_formats().contain_gtype(Gdk.FileList):
        clipboard.read_value_async(Gdk.FileList, GLib.PRIORITY_DEFAULT, None, from_files)
    else:
        clipboard.read_texture_async(None, from_texture)


def screenshot_folders():
    """Where screenshots usually end up (GNOME and KDE use Pictures/Screenshots)."""
    pictures = (GLib.get_user_special_dir(GLib.UserDirectory.DIRECTORY_PICTURES)
                or os.path.expanduser("~/Pictures"))
    desktop = (GLib.get_user_special_dir(GLib.UserDirectory.DIRECTORY_DESKTOP)
               or os.path.expanduser("~/Desktop"))
    return [os.path.join(pictures, "Screenshots"), pictures, desktop]


def recent_screenshots(count: int, folders=None):
    """The newest screenshot files, newest first, as [(path, modified time)].

    A folder named Screenshots counts in full; in other folders only files
    whose names say they are screenshots, so photos aren't picked up.
    """
    found = {}
    for folder in (folders if folders is not None else screenshot_folders()):
        is_screenshot_folder = os.path.basename(folder).lower() == "screenshots"
        try:
            entries = list(os.scandir(folder))
        except OSError:
            continue
        for entry in entries:
            name = entry.name.lower()
            if not name.endswith(IMAGE_SUFFIXES) or not entry.is_file():
                continue
            if not is_screenshot_folder and not any(w in name for w in SCREENSHOT_WORDS):
                continue
            try:
                found[entry.path] = entry.stat().st_mtime
            except OSError:
                continue
    newest = sorted(found.items(), key=lambda item: item[1], reverse=True)
    return newest[:count]


def thumbnail_texture(path: str, size: int = 96):
    """A small preview of an image file, or None if it can't be read."""
    try:
        pixbuf = GdkPixbuf.Pixbuf.new_from_file_at_scale(path, size, size, True)
        return Gdk.Texture.new_for_pixbuf(pixbuf)
    except GLib.Error:
        return None


def thumbnail_texture_from_png(png: bytes, size: int = 96):
    """A small preview of PNG data, or None if it can't be read."""
    try:
        loader = GdkPixbuf.PixbufLoader.new_with_type("png")
        loader.write(png)
        loader.close()
        pixbuf = loader.get_pixbuf()
        ratio = min(size / pixbuf.get_width(), size / pixbuf.get_height(), 1.0)
        pixbuf = pixbuf.scale_simple(max(1, round(pixbuf.get_width() * ratio)),
                                     max(1, round(pixbuf.get_height() * ratio)),
                                     GdkPixbuf.InterpType.BILINEAR)
        return Gdk.Texture.new_for_pixbuf(pixbuf)
    except GLib.Error:
        return None

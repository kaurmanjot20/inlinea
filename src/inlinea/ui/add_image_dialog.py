"""The "Add Image" choice: a picture from the clipboard, or one from a file."""

import time

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Adw, Gdk, Gio, GLib, Gtk

from inlinea.utils import images

RECENT_SCREENSHOTS = 6  # how many of the newest screenshot files to offer


def show_add_image_dialog(parent, on_picture, on_problem):
    """Ask where the picture comes from.

    on_picture((png, width, height)) gets the one that was chosen;
    on_problem(text) is told when a chosen file can't be read.
    """
    dialog = Adw.MessageDialog(transient_for=parent, heading="Add Image",
                               body="Choose where the image comes from.")
    dialog.set_size_request(420, -1)  # wide enough for three previews to a row
    state = {"closed": False}

    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)

    heading = Gtk.Label(label="From the clipboard", xalign=0)
    heading.add_css_class("heading")
    box.append(heading)

    status = Gtk.Label(label="Looking at the clipboard…", xalign=0)
    status.add_css_class("dim-label")
    box.append(status)
    clipboard_shelf = _shelf()
    box.append(clipboard_shelf)

    recent_heading = Gtk.Label(label="Recent screenshots", xalign=0)
    recent_heading.add_css_class("heading")
    box.append(recent_heading)
    recent_status = Gtk.Label(xalign=0, wrap=True)
    recent_status.add_css_class("dim-label")
    recent_status.set_visible(False)
    box.append(recent_status)
    recent_shelf = _shelf()
    box.append(recent_shelf)

    # Many thumbnails scroll instead of making the dialog taller than the screen
    scroller = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER,
                                  propagate_natural_height=True, max_content_height=360)
    scroller.set_child(box)

    browse = Gtk.Button()
    browse.set_child(Adw.ButtonContent(icon_name="document-open-symbolic",
                                       label="Browse files…"))

    def choose(picture):
        dialog.close()
        on_picture(picture)

    def choose_file(path):
        picture = images.png_from_file(Gio.File.new_for_path(path))
        if picture:
            choose(picture)
        else:
            dialog.close()
            on_problem("That file couldn't be read as an image")

    def show_clipboard(pictures):
        if state["closed"]:
            return
        if not pictures:
            status.set_text("No image on the clipboard")
            return
        status.set_visible(False)
        clipboard_shelf.set_visible(True)
        for picture in pictures:
            texture = images.thumbnail_texture_from_png(picture[0])
            if texture:
                _add_to_shelf(clipboard_shelf, 
                    _thumbnail(texture, f"{picture[1]} × {picture[2]}", lambda p=picture: choose(p)))

    def show_screenshots():
        recent = images.recent_screenshots(RECENT_SCREENSHOTS)
        if not recent:
            recent_status.set_text("No screenshots found in your Pictures folder")
            recent_status.set_visible(True)
            return
        recent_shelf.set_visible(True)
        pending = list(recent)

        def add_next():  # one at a time, so many large files don't freeze the dialog
            if state["closed"] or not pending:
                return False
            path, modified = pending.pop(0)
            texture = images.thumbnail_texture(path)
            if texture:
                _add_to_shelf(recent_shelf, 
                    _thumbnail(texture, _ago(modified), lambda p=path: choose_file(p)))
            return True

        GLib.idle_add(add_next)

    outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
    outer.append(scroller)
    outer.append(browse)  # stays in view however many thumbnails there are

    dialog.connect("response", lambda *_a: state.update(closed=True))
    dialog.set_extra_child(outer)
    dialog.add_response("cancel", "Cancel")
    # Uses the system accent colour, like the insert-page dialog
    dialog.set_response_appearance("cancel", Adw.ResponseAppearance.SUGGESTED)
    dialog.set_close_response("cancel")

    browse.connect("clicked", lambda _b: (dialog.close(), _browse_files(parent, on_picture, on_problem)))
    dialog.present()

    images.read_clipboard_pictures(dialog.get_clipboard(), show_clipboard)
    show_screenshots()


PER_ROW = 3


def _shelf():
    """Small previews, three to a row."""
    grid = Gtk.Grid(column_homogeneous=True, row_spacing=6, column_spacing=6, visible=False)
    grid.count = 0
    return grid


def _add_to_shelf(shelf, widget):
    widget.set_halign(Gtk.Align.START)  # a lone preview isn't stretched across the row
    shelf.attach(widget, shelf.count % PER_ROW, shelf.count // PER_ROW, 1, 1)
    shelf.count += 1


def _ago(modified: float) -> str:
    seconds = max(0, time.time() - modified)
    if seconds < 90:
        return "just now"
    if seconds < 3600:
        return f"{round(seconds / 60)} min ago"
    if seconds < 86400:
        return f"{round(seconds / 3600)} h ago"
    return f"{round(seconds / 86400)} d ago"


def _thumbnail(texture, caption_text, on_chosen):
    preview = Gtk.Picture.new_for_paintable(texture)
    preview.set_content_fit(Gtk.ContentFit.CONTAIN)
    preview.set_size_request(96, 72)

    caption = Gtk.Label(label=caption_text)
    caption.add_css_class("caption")
    caption.add_css_class("dim-label")

    content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
    content.append(preview)
    content.append(caption)

    button = Gtk.Button()
    button.set_child(content)
    button.add_css_class("flat")
    button.set_tooltip_text("Use this image")
    button.connect("clicked", lambda _b: on_chosen())
    return button


def _browse_files(parent, on_picture, on_problem):
    pictures = Gtk.FileFilter()
    pictures.set_name("Images")
    pictures.add_pixbuf_formats()
    filters = Gio.ListStore.new(Gtk.FileFilter)
    filters.append(pictures)

    chooser = Gtk.FileDialog(title="Choose an Image")
    chooser.set_filters(filters)
    chooser.set_default_filter(pictures)

    def chosen(_chooser, result):
        try:
            gfile = chooser.open_finish(result)
        except GLib.Error:
            return  # closed without choosing
        picture = images.png_from_file(gfile)
        if picture:
            on_picture(picture)
        else:
            on_problem("That file couldn't be read as an image")

    chooser.open(parent, None, chosen)

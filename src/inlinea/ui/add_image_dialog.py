"""The "Add Image" choice: a picture from the clipboard, or one from a file."""

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Adw, Gdk, Gio, GLib, Gtk

from inlinea.utils import images


def show_add_image_dialog(parent, on_picture, on_problem):
    """Ask where the picture comes from.

    on_picture((png, width, height)) gets the one that was chosen;
    on_problem(text) is told when a chosen file can't be read.
    """
    dialog = Adw.MessageDialog(transient_for=parent, heading="Add Image",
                               body="Choose where the image comes from.")
    state = {"closed": False}

    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)

    heading = Gtk.Label(label="From the clipboard", xalign=0)
    heading.add_css_class("heading")
    box.append(heading)

    status = Gtk.Label(label="Looking at the clipboard…", xalign=0)
    status.add_css_class("dim-label")
    box.append(status)

    shelf = Gtk.FlowBox(selection_mode=Gtk.SelectionMode.NONE, homogeneous=True,
                        max_children_per_line=3, min_children_per_line=1,
                        row_spacing=8, column_spacing=8, visible=False)
    box.append(shelf)

    browse = Gtk.Button()
    browse.set_child(Adw.ButtonContent(icon_name="document-open-symbolic",
                                       label="Browse files…"))
    box.append(browse)

    def choose(picture):
        dialog.close()
        on_picture(picture)

    def show_clipboard(pictures):
        if state["closed"]:
            return
        if not pictures:
            status.set_text("No image on the clipboard")
            return
        status.set_visible(False)
        shelf.set_visible(True)
        for picture in pictures:
            shelf.append(_thumbnail(picture, choose))

    def open_browser(_button):
        dialog.close()
        _browse_files(parent, on_picture, on_problem)

    browse.connect("clicked", open_browser)
    dialog.connect("response", lambda *_a: state.update(closed=True))

    dialog.set_extra_child(box)
    dialog.add_response("cancel", "Cancel")
    # Uses the system accent colour, like the insert-page dialog
    dialog.set_response_appearance("cancel", Adw.ResponseAppearance.SUGGESTED)
    dialog.set_close_response("cancel")
    dialog.present()

    images.read_clipboard_pictures(dialog.get_clipboard(), show_clipboard)


def _thumbnail(picture, on_chosen):
    png, width, height = picture
    texture = Gdk.Texture.new_from_bytes(GLib.Bytes.new(png))
    preview = Gtk.Picture.new_for_paintable(texture)
    preview.set_content_fit(Gtk.ContentFit.CONTAIN)
    preview.set_size_request(120, 90)

    caption = Gtk.Label(label=f"{width} × {height}")
    caption.add_css_class("caption")
    caption.add_css_class("dim-label")

    content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
    content.append(preview)
    content.append(caption)

    button = Gtk.Button()
    button.set_child(content)
    button.add_css_class("flat")
    button.set_tooltip_text("Use this image")
    button.connect("clicked", lambda _b: on_chosen(picture))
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

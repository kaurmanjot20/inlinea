"""Cards for choosing what to insert and for pasting text."""

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Gtk, Adw

CHOICES = (
    ("image", "insert-image-symbolic", "Add image"),
    ("blank", "document-new-symbolic", "Add blank page"),
    ("text", "edit-paste-symbolic", "Paste text"),
)


def show_insert_dialog(parent, on_choice):
    """Ask what to insert; calls on_choice('image' | 'blank' | 'text')."""
    dialog = Adw.MessageDialog(transient_for=parent, heading="Insert Page",
                               body="What would you like to add here?")
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)

    def choose(_button, kind):
        dialog.close()
        on_choice(kind)

    for kind, icon, label in CHOICES:
        button = Gtk.Button()
        content = Adw.ButtonContent(icon_name=icon, label=label)
        button.set_child(content)
        button.connect('clicked', choose, kind)
        box.append(button)

    dialog.set_extra_child(box)
    dialog.add_response("cancel", "Cancel")
    # Uses the system accent colour
    dialog.set_response_appearance("cancel", Adw.ResponseAppearance.SUGGESTED)
    dialog.set_close_response("cancel")
    dialog.present()


class PasteTextDialog(Adw.Window):
    """Text box with layout options; calls on_done(text, columns, font_size).

    The window stays open if on_done returns False, so the text is not lost.
    """

    def __init__(self, parent, on_done):
        super().__init__(transient_for=parent, modal=True, title="Paste Text")
        self.set_default_size(620, 520)
        self._on_done = on_done

        header = Adw.HeaderBar()
        header.set_show_start_title_buttons(False)
        header.set_show_end_title_buttons(False)
        btn_cancel = Gtk.Button(label="Cancel")
        btn_cancel.connect('clicked', lambda _b: self.close())
        header.pack_start(btn_cancel)
        self.btn_done = Gtk.Button(label="Done")
        self.btn_done.add_css_class('suggested-action')
        self.btn_done.set_sensitive(False)
        self.btn_done.connect('clicked', self._on_done_clicked)
        header.pack_end(self.btn_done)

        self.text_view = Gtk.TextView()
        self.text_view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        for side in ('left', 'right', 'top', 'bottom'):
            getattr(self.text_view, f'set_{side}_margin')(8)
        self.text_view.get_buffer().connect('changed', self._on_text_changed)

        scrolled = Gtk.ScrolledWindow()
        scrolled.set_vexpand(True)
        scrolled.set_child(self.text_view)
        scrolled.add_css_class('card')

        self.btn_single = Gtk.ToggleButton(label="Single column")
        self.btn_single.set_active(True)
        self.btn_double = Gtk.ToggleButton(label="Double column")
        self.btn_double.set_group(self.btn_single)
        columns = Gtk.Box()
        columns.add_css_class('linked')
        columns.append(self.btn_single)
        columns.append(self.btn_double)

        self.font_size = Gtk.SpinButton.new_with_range(6, 36, 1)
        self.font_size.set_value(11)

        options = Gtk.Box(spacing=8)
        options.append(columns)
        spacer = Gtk.Box()
        spacer.set_hexpand(True)
        options.append(spacer)
        options.append(Gtk.Label(label="Font size"))
        options.append(self.font_size)

        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        for side in ('start', 'end', 'top', 'bottom'):
            getattr(body, f'set_margin_{side}')(12)
        body.append(scrolled)
        body.append(options)

        view = Adw.ToolbarView()
        view.add_top_bar(header)
        view.set_content(body)
        self.set_content(view)
        self.text_view.grab_focus()

    def get_text(self):
        buffer = self.text_view.get_buffer()
        return buffer.get_text(buffer.get_start_iter(), buffer.get_end_iter(), False)

    def _on_text_changed(self, _buffer):
        self.btn_done.set_sensitive(bool(self.get_text().strip()))

    def _on_done_clicked(self, _button):
        columns = 2 if self.btn_double.get_active() else 1
        if self._on_done(self.get_text(), columns, self.font_size.get_value()) is not False:
            self.close()

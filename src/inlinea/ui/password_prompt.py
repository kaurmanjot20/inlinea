import gi
gi.require_version('Gtk', '4.0')
from gi.repository import Gtk


class PasswordPrompt(Gtk.Box):
    """Shown over a tab until its PDF is unlocked."""

    def __init__(self, try_password):
        """try_password(text) returns True if it opened the PDF."""
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        self.set_halign(Gtk.Align.CENTER)
        self.set_valign(Gtk.Align.CENTER)
        self._try_password = try_password

        title = Gtk.Label(label="This PDF is password protected")
        title.add_css_class("title-3")

        self.entry = Gtk.PasswordEntry(show_peek_icon=True)
        self.entry.set_property("placeholder-text", "Password")
        self.entry.connect("activate", self._on_submit)

        button = Gtk.Button(label="Unlock")
        button.add_css_class("suggested-action")
        button.set_halign(Gtk.Align.CENTER)
        button.connect("clicked", self._on_submit)

        self.error = Gtk.Label(label="Wrong password")
        self.error.add_css_class("error")
        self.error.set_visible(False)

        for widget in (title, self.entry, button, self.error):
            self.append(widget)
        self.connect("map", lambda _w: self.entry.grab_focus())

    def _on_submit(self, _widget):
        if not self._try_password(self.entry.get_text()):
            self.error.set_visible(True)
            self.entry.set_text("")
            self.entry.grab_focus()

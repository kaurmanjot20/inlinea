"""The "Page x / n" display. Clicking x turns it into a box to type a page in."""

import gi
gi.require_version('Gtk', '4.0')
from gi.repository import Gtk, GObject


class PageIndicator(Gtk.Box):
    __gsignals__ = {
        # The page number (1-based) the person asked for, already within the document
        'page-requested': (GObject.SignalFlags.RUN_FIRST, None, (int,)),
    }

    def __init__(self):
        super().__init__(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        self._current = 0
        self._total = 0
        self._editing = False

        self._prefix = Gtk.Label(label="Page")
        self._prefix.add_css_class("numeric")

        self._button = Gtk.Button()
        self._button.add_css_class("flat")
        self._button.add_css_class("numeric")
        self._button.set_tooltip_text("Go to page")
        self._button.connect("clicked", self._start_editing)

        self._entry = Gtk.Entry()
        self._entry.add_css_class("numeric")
        self._entry.set_width_chars(4)
        self._entry.set_max_width_chars(6)
        self._entry.set_alignment(0.5)
        self._entry.set_input_purpose(Gtk.InputPurpose.DIGITS)
        self._entry.connect("activate", lambda _e: self._finish(commit=True))
        self._entry.connect("changed", self._keep_digits)
        focus = Gtk.EventControllerFocus()
        focus.connect("leave", lambda _c: self._finish(commit=True))
        self._entry.add_controller(focus)
        keys = Gtk.EventControllerKey()
        keys.connect("key-pressed", self._on_key)
        self._entry.add_controller(keys)

        self._stack = Gtk.Stack()
        self._stack.add_named(self._button, "shown")
        self._stack.add_named(self._entry, "editing")

        self._suffix = Gtk.Label()
        self._suffix.add_css_class("numeric")
        self._message = Gtk.Label()  # "Loading..." and the like
        self._message.add_css_class("numeric")

        for widget in (self._prefix, self._stack, self._suffix, self._message):
            self.append(widget)
        self.clear()

    # ---- what is shown ----

    def set_pages(self, current: int, total: int):
        """Show page `current` (1-based) of `total`."""
        self._current, self._total = current, total
        self._button.set_label(str(current))
        self._suffix.set_text(f"/ {total}")
        self._show_numbers(True)

    def set_message(self, text: str):
        self._total = 0
        self._cancel_editing()
        self._message.set_text(text)
        self._show_numbers(False)
        self._message.set_visible(bool(text))

    def clear(self):
        self.set_message("")

    def _show_numbers(self, visible: bool):
        for widget in (self._prefix, self._stack, self._suffix):
            widget.set_visible(visible)
        if visible:
            self._message.set_visible(False)

    # ---- typing a page ----

    def _start_editing(self, _button):
        if not self._total:
            return
        self._editing = True
        self._entry.set_text(str(self._current))
        self._stack.set_visible_child_name("editing")
        self._entry.grab_focus()
        self._entry.select_region(0, -1)

    def _keep_digits(self, entry):
        text = entry.get_text()
        digits = "".join(ch for ch in text if ch.isdigit())
        if digits != text:
            entry.set_text(digits)
            entry.set_position(-1)

    def _on_key(self, _controller, keyval, _keycode, _state):
        from gi.repository import Gdk
        if keyval == Gdk.KEY_Escape:
            self._finish(commit=False)
            return True
        return False

    def _cancel_editing(self):
        self._editing = False
        self._stack.set_visible_child_name("shown")

    def _finish(self, commit: bool):
        if not self._editing:  # leaving the box after Enter also lands here
            return
        text = self._entry.get_text().strip()
        self._cancel_editing()
        if commit and text and self._total:
            page = max(1, min(self._total, int(text)))
            if page != self._current:
                self.emit('page-requested', page)

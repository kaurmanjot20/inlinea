"""The "+" button shown between thumbnails in the sidebar."""

import gi
gi.require_version('Gtk', '4.0')
from gi.repository import Gtk, Gdk

HIT_DISTANCE = 14  # the gaps are too narrow to hover reliably


class ThumbnailInsertGap:
    """A single floating button, so the grid layout is left untouched.

    The overlay wraps the scrolled grid, so positions are relative to the
    visible area and the button is hidden when the list scrolls.
    """

    SIZE = 28
    LINE = 4  # thick enough to see, and to click

    def __init__(self, sidebar, overlay):
        self.sidebar = sidebar
        self.overlay = overlay
        self.position = None
        self._neighbours = []

        self.line = Gtk.Box()
        self.line.add_css_class('insert-page-line')
        self.line.set_cursor(Gdk.Cursor.new_from_name('pointer'))
        click = Gtk.GestureClick()
        click.connect('released', lambda *_args: self._on_clicked(None))
        self.line.add_controller(click)

        self.button = Gtk.Button(icon_name="list-add-symbolic")
        self.button.set_tooltip_text("Insert page here")
        self.button.add_css_class('circular')
        self.button.add_css_class('suggested-action')
        self.button.add_css_class('thumb-insert')
        self.button.set_focus_on_click(False)
        self.button.connect('clicked', self._on_clicked)

        for widget in (self.line, self.button):
            widget.set_halign(Gtk.Align.START)
            widget.set_valign(Gtk.Align.START)
            widget.set_visible(False)
            overlay.add_overlay(widget)

        motion = Gtk.EventControllerMotion()
        motion.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        motion.connect('motion', self._on_motion)
        motion.connect('leave', lambda _c: self.hide())
        overlay.add_controller(motion)

    def _mark_neighbours(self, position):
        """Keep the pages either side of the gap from lighting up."""
        for cell in self._neighbours:
            cell.remove_css_class('gap-neighbour')
        self._neighbours = []
        if position is None:
            return
        for box in self.sidebar._item_boxes:
            if box._list_item is not None and box._list_item.get_position() in (position - 1, position):
                cell = box.get_parent()
                cell.add_css_class('gap-neighbour')
                self._neighbours.append(cell)

    def hide(self):
        self.position = None
        self._mark_neighbours(None)
        self.line.set_visible(False)
        self.button.set_visible(False)

    def _on_clicked(self, _button):
        position = self.position
        self.hide()
        if position is not None:
            self.sidebar.emit('insert-page-requested', position)

    def _on_motion(self, controller, x, y):
        dragging = controller.get_current_event_state() & Gdk.ModifierType.BUTTON1_MASK
        if dragging or not self.sidebar.can_insert():
            self.hide()
            return
        gap = self._gap_at(x, y)
        if gap is None:
            self.hide()
        else:
            self._show(*gap)

    def _visible_cells(self):
        """Yield (position, bounds) for the thumbnails currently on screen."""
        for box in self.sidebar._item_boxes:
            if box._list_item is None or not box.get_mapped():
                continue
            ok, rect = box.get_parent().compute_bounds(self.overlay)
            if ok:
                yield (box._list_item.get_position(), (
                    rect.get_x(), rect.get_y(),
                    rect.get_width(), rect.get_height()))

    def _gap_at(self, x, y):
        """Return (insert_index, left, top, width, height) of the line, or None."""
        side_by_side = self.sidebar.grid_view.get_max_columns() > 1
        best = None
        for position, (left, top, width, height) in self._visible_cells():
            for after in (0, 1):
                if side_by_side:  # two columns: gaps are the left/right edges
                    if not top <= y <= top + height:
                        continue
                    edge = left + after * width
                    distance = abs(x - edge)
                    line = (edge - self.LINE / 2, top, self.LINE, height)
                else:
                    edge = top + after * height
                    distance = abs(y - edge)
                    line = (left, edge - self.LINE / 2, width, self.LINE)
                if distance <= HIT_DISTANCE and (best is None or distance < best[0]):
                    best = (distance, position + after, *line)
        return best[1:] if best else None

    def _show(self, position, left, top, width, height):
        self.position = position
        self._mark_neighbours(position)
        self.line.set_size_request(int(width), int(height))
        self.line.set_margin_start(max(0, int(left)))
        self.line.set_margin_top(max(0, int(top)))

        # Centre on the line, but keep the button inside the visible area
        def clamp(value, limit):
            return int(max(0, min(value, limit - self.SIZE)))

        self.button.set_margin_start(
            clamp(left + (width - self.SIZE) / 2, self.overlay.get_width()))
        self.button.set_margin_top(
            clamp(top + (height - self.SIZE) / 2, self.overlay.get_height()))
        self.line.set_visible(True)
        self.button.set_visible(True)

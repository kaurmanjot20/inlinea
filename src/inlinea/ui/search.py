"""Text search within one document."""

import time

from gi.repository import GLib

# How long to search before letting the window handle input again
_SLICE_SECONDS = 0.015


class DocumentSearch:
    """Searches a few pages at a time, so the window stays responsive."""

    def __init__(self, view):
        self.view = view
        self.on_changed = lambda: None  # set by the window
        self.query = ""
        self.matches = {}  # page number -> [(x, y, width, height)]
        self.current = None  # (page number, index into its matches)
        self._pending = []
        self._source = 0
        self._jump = True

    @property
    def searching(self):
        return bool(self._source)

    def start(self, query, jump=True):
        """Search from the current page onwards; jump shows the first match."""
        self.clear()
        self.query, self._jump = query, jump
        if query and self.view.document:
            order, first = self.view.page_order, self.view.current_page_index
            self._pending = order[first:] + order[:first]
            self._source = GLib.idle_add(self._step)
        self.on_changed()

    def refresh(self):
        """Search again after pages were moved, added, removed or renumbered."""
        if self.query:
            self.start(self.query, jump=False)

    def clear(self):
        if self._source:
            GLib.source_remove(self._source)
            self._source = 0
        self.query, self.matches, self.current, self._pending = "", {}, None, []
        self.view.redraw_pages()
        self.on_changed()

    def results(self):
        """Every match as (page number, index), in the order pages are shown."""
        return [(page, i) for page in self.view.page_order
                for i in range(len(self.matches.get(page, ())))]

    def move(self, step):
        results = self.results()
        if not results:
            return
        if self.current in results:
            self.current = results[(results.index(self.current) + step) % len(results)]
        else:
            self.current = results[0]
        self._show_current()
        self.on_changed()

    def _show_current(self):
        page, index = self.current
        self.view.show_area(page, self.matches[page][index])
        self.view.redraw_pages()

    def _step(self):
        deadline = time.monotonic() + _SLICE_SECONDS
        while self._pending and time.monotonic() < deadline:
            number = self._pending.pop(0)
            page = self.view.document.get_page(number)
            height = page.get_size()[1]
            # Poppler measures from the bottom of the page
            rects = [(r.x1, height - r.y2, r.x2 - r.x1, r.y2 - r.y1)
                     for r in page.find_text(self.query)]
            if rects:
                self.matches[number] = rects
                if self.current is None:
                    self.current = (number, 0)
                    if self._jump:
                        self._show_current()
                self.view.redraw_pages()
        if not self._pending:
            self._source = 0
        self.on_changed()
        return bool(self._pending)

    def status(self):
        if not self.query:
            return ""
        results = self.results()
        if not results:
            return "Searching…" if self.searching else "No results"
        position = results.index(self.current) + 1 if self.current in results else 0
        more = "+" if self.searching else ""
        return f"{position} of {len(results)}{more}"

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
gi.require_version('Graphene', '1.0')
from gi.repository import Gtk, Gdk, Gio, GObject, Adw, GLib, Graphene

from inlinea.document.engine import dispatch_render_job, RenderContext, RenderPriority
import cairo

class ThumbnailObject(GObject.Object):
    def __init__(self, document, uri, page_number):
        super().__init__()
        self.document = document
        self.uri = uri
        self.page_number = page_number
        self.surface = None
        self._bound = False
        self._render_token = None
        self._draw_area = None
        self._page_w = 0
        self._thumb_w = 60

class ThumbnailSidebar(Gtk.Box):
    __gsignals__ = {
        'page-selected': (GObject.SignalFlags.RUN_FIRST, None, (int,)),
        'pages-reordered': (GObject.SignalFlags.RUN_FIRST, None, (GObject.TYPE_PYOBJECT,)),
        'reset-order-requested': (GObject.SignalFlags.RUN_FIRST, None, ()),
        'undo-move-requested': (GObject.SignalFlags.RUN_FIRST, None, ()),
        'redo-move-requested': (GObject.SignalFlags.RUN_FIRST, None, ()),
    }

    def __init__(self):
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.set_size_request(200, -1)
        self._programmatic_update = False
        self._render_started = False

        self.scrolled = Gtk.ScrolledWindow()
        self.scrolled.set_vexpand(True)
        self.scrolled.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.append(self.scrolled)

        undo_btn = Gtk.Button(icon_name="edit-undo-symbolic")
        undo_btn.set_tooltip_text("Undo page move")
        undo_btn.connect('clicked', lambda _b: self.emit('undo-move-requested'))
        redo_btn = Gtk.Button(icon_name="edit-redo-symbolic")
        redo_btn.set_tooltip_text("Redo page move")
        redo_btn.connect('clicked', lambda _b: self.emit('redo-move-requested'))
        reset_btn = Gtk.Button(label="Reset order")
        reset_btn.set_tooltip_text("Restore the original page order")
        reset_btn.set_hexpand(True)
        reset_btn.connect('clicked', lambda _b: self.emit('reset-order-requested'))

        # Shown only while reorder mode is on.
        self.reorder_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        self.reorder_bar.set_margin_top(4)
        self.reorder_bar.set_margin_bottom(4)
        self.reorder_bar.set_margin_start(6)
        self.reorder_bar.set_margin_end(6)
        for b in (undo_btn, redo_btn, reset_btn):
            b.add_css_class('flat')
            self.reorder_bar.append(b)
        self.append(self.reorder_bar)

        self.store = Gio.ListStore(item_type=ThumbnailObject)
        self.selection_model = Gtk.SingleSelection(model=self.store)
        self.selection_model.connect("notify::selected", self.on_selection_changed)

        factory = Gtk.SignalListItemFactory()
        factory.connect("setup", self.on_setup)
        factory.connect("bind", self.on_bind)
        factory.connect("unbind", self.on_unbind)

        self.grid_view = Gtk.GridView(model=self.selection_model, factory=factory)
        self.grid_view.set_max_columns(1)
        self.grid_view.set_min_columns(1)
        self.grid_view.set_single_click_activate(True)
        self.grid_view.add_css_class('thumbnail-grid')
        self.grid_view.connect("activate", self.on_activate)

        self.scrolled.set_child(self.grid_view)

        # Drag state
        self._drag_source_box = None
        # Current insertion indicator: (box, side) where side is 'before'/'after'
        self._drag_insert_box = None
        self._drag_insert_side = None

        # DragSource and DropTarget live on the grid_view, NOT on individual item
        # boxes. Placing them on item children is unreliable because GTK4's internal
        # GtkListItemWidget wrapper intercepts events before the child widget sees them,
        # even with CAPTURE phase. GridView-level controllers see all pointer events
        # unconditionally; we use grid_view.pick() to identify which item is under
        # the cursor.
        drag_src = Gtk.DragSource(actions=Gdk.DragAction.MOVE)
        drag_src.connect('prepare', self._on_drag_prepare)
        drag_src.connect('drag-begin', self._on_drag_begin)
        drag_src.connect('drag-end', self._on_drag_end)
        self.grid_view.add_controller(drag_src)
        self._drag_src = drag_src


        drop_tgt = Gtk.DropTarget.new(GObject.TYPE_INT, Gdk.DragAction.MOVE)
        drop_tgt.connect('drop', self._on_drag_drop)
        drop_tgt.connect('motion', self._on_drag_motion)
        drop_tgt.connect('leave', self._on_drag_leave)
        self.grid_view.add_controller(drop_tgt)
        self._drop_tgt = drop_tgt

        # Reordering is opt-in: the window turns it on via the toolbar toggle.
        self.set_reorder_enabled(False)

        self._current_scale = 0.2

    def set_reorder_enabled(self, enabled):
        """Enable or disable drag-and-drop page reordering."""
        self._reorder_enabled = enabled
        self.reorder_bar.set_visible(enabled)
        self._drag_src.set_propagation_phase(
            Gtk.PropagationPhase.BUBBLE if enabled else Gtk.PropagationPhase.NONE)
        self._drop_tgt.set_propagation_phase(
            Gtk.PropagationPhase.BUBBLE if enabled else Gtk.PropagationPhase.NONE)
        if enabled:
            self.add_css_class('reorder-mode')
            self.grid_view.set_cursor_from_name('grab')
        else:
            self.grid_view.set_cursor(None)
            self.remove_css_class('reorder-mode')
            if self._drag_source_box:
                self._drag_source_box.remove_css_class('thumbnail-dragging')
                self._drag_source_box = None
            self._clear_insert_indicator()

    def set_order(self, order):
        """Show the pages in `order` (original page numbers) without emitting signals.

        Pages may be added to or left out of the list.
        """
        if self.store.get_n_items() == 0:
            return  # Not loaded yet; load_document() is given the order then.
        by_page = {self.store.get_item(i).page_number: self.store.get_item(i)
                   for i in range(self.store.get_n_items())}
        items = [by_page.get(n) or ThumbnailObject(self.document, self.uri, n)
                 for n in order]
        self.store.splice(0, self.store.get_n_items(), items)

    def set_dual_mode(self, enabled):
        cols = 2 if enabled else 1
        self.grid_view.set_min_columns(cols)
        self.grid_view.set_max_columns(cols)

    def load_document(self, document, uri, order=None):
        self.store.remove_all()
        self._render_started = False
        if not document:
            return

        self.document = document
        self.uri = uri
        if order is None:
            order = range(document.get_n_pages())

        for i in order:
            self.store.append(ThumbnailObject(self.document, self.uri, i))

        # Delay thumbnail rendering by 2s so main-view pages load first
        GLib.timeout_add(2000, self._start_rendering)

    def select_page(self, index):
        if index != self.selection_model.get_selected():
            self._programmatic_update = True
            try:
                self.selection_model.set_selected(index)
                n_items = self.store.get_n_items()
                if hasattr(self.grid_view, 'scroll_to') and index < n_items:
                    self.grid_view.scroll_to(index, Gtk.ListScrollFlags.NONE, None)
                elif n_items > 0:
                    vadj = self.scrolled.get_vadjustment()
                    fraction = index / max(1, n_items - 1)
                    max_val = vadj.get_upper() - vadj.get_page_size()
                    vadj.set_value(fraction * max(0, max_val))
            finally:
                self._programmatic_update = False

    def on_selection_changed(self, model, param):
        pass

    def on_activate(self, list_view, position):
        self.emit('page-selected', position)

    # --- Factory Methods ---

    def on_setup(self, factory, list_item):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        box.set_margin_top(6)
        box.set_margin_bottom(6)
        box.set_margin_start(6)
        box.set_margin_end(6)
        box.add_css_class('thumb-item')

        da = Gtk.DrawingArea()
        da.set_size_request(60, 80)
        da.set_halign(Gtk.Align.CENTER)
        da.add_css_class('thumb-preview')

        label = Gtk.Label()
        label.set_css_classes(["thumb-number"])

        box.append(da)
        box.append(label)

        # _list_item is set in on_bind so the grid_view-level drag handlers can
        # find item position via pick() -> _find_item_box().
        box._list_item = None
        box._pos_handler = 0

        list_item.set_child(box)

    def on_bind(self, factory, list_item):
        box = list_item.get_child()
        if not box:
            return

        box._list_item = list_item

        da = box.get_first_child()
        label = da.get_next_sibling()

        thumbnail_obj = list_item.get_item()
        thumbnail_obj._bound = True

        # Label shows the item's sequential position in the list (1-based), NOT the
        # original physical page number. After a reorder the displayed number stays
        # 1..n in order, while the thumbnail content moves to its new slot.
        # Track position changes so the number stays correct when pages are reordered.
        label.set_text(f"{list_item.get_position() + 1}")
        box._pos_handler = list_item.connect(
            'notify::position', self._on_item_position_changed, label
        )

        # Get page dimensions for aspect ratio
        temp_page = thumbnail_obj.document.get_page(thumbnail_obj.page_number)
        w, h = temp_page.get_size()
        aspect = w / h if h != 0 else 1
        thumb_w = 60
        thumb_h = int(thumb_w / aspect)
        da.set_size_request(thumb_w, thumb_h)

        da.set_draw_func(self.draw_thumbnail, thumbnail_obj)

        # Store refs for deferred rendering
        thumbnail_obj._draw_area = da
        thumbnail_obj._page_w = w
        thumbnail_obj._thumb_w = thumb_w

        # If already rendered, just redraw. Otherwise dispatch render.
        if thumbnail_obj.surface is not None:
            da.queue_draw()
        elif self._render_started:
            self._dispatch_thumb_render(thumbnail_obj)

    def _start_rendering(self):
        """Called after 2s delay to begin thumbnail renders."""
        self._render_started = True
        for i in range(self.store.get_n_items()):
            item = self.store.get_item(i)
            if (item and item._bound and item.surface is None
                    and item._draw_area and item._page_w > 0):
                self._dispatch_thumb_render(item)
        return False

    def _dispatch_thumb_render(self, t_obj):
        """Dispatch a single thumbnail render job to the engine."""
        if t_obj._render_token:
            t_obj._render_token[0] = True

        t_obj._render_token = [False]
        scale = t_obj._thumb_w / t_obj._page_w if t_obj._page_w > 0 else 0.1

        draw_area = t_obj._draw_area

        def _on_thumb_done(surface, context):
            if not t_obj._bound or t_obj._render_token is None or t_obj._render_token[0]:
                return
            if surface is not None:
                t_obj.surface = surface
                if draw_area and draw_area.get_parent():
                    draw_area.queue_draw()

        ctx = RenderContext(scale=scale)
        dispatch_render_job(
            t_obj.uri, t_obj.page_number, ctx,
            RenderPriority.THUMBNAIL, _on_thumb_done, t_obj._render_token
        )

    def _on_item_position_changed(self, list_item, pspec, label):
        label.set_text(f"{list_item.get_position() + 1}")

    def on_unbind(self, factory, list_item):
        item = list_item.get_item()
        if item:
            item._bound = False
            if item._render_token:
                item._render_token[0] = True
                item._render_token = None

        box = list_item.get_child()
        if box:
            box._list_item = None
            handler = getattr(box, '_pos_handler', 0)
            if handler:
                list_item.disconnect(handler)
                box._pos_handler = 0
            box.remove_css_class('thumbnail-dragging')
            box.remove_css_class('insert-before')
            box.remove_css_class('insert-after')
            da = box.get_first_child()
            if da:
                da.set_draw_func(None)

    def draw_thumbnail(self, da, c, w, h, thumbnail_obj):
        if thumbnail_obj.surface:
            c.set_source_surface(thumbnail_obj.surface, 0, 0)
            c.paint()
        else:
            c.set_source_rgb(0.92, 0.92, 0.92)
            c.paint()

    # --- Drag-and-Drop ---

    def _find_item_box(self, widget):
        """Walk up from widget to the thumbnail box (the one that has _list_item set)."""
        while widget is not None and widget is not self.grid_view:
            if hasattr(widget, '_list_item') and widget._list_item is not None:
                return widget
            widget = widget.get_parent()
        return None

    def _on_drag_prepare(self, source, x, y):
        hit = self.grid_view.pick(x, y, Gtk.PickFlags.DEFAULT)
        box = self._find_item_box(hit)
        if box is None:
            self._drag_source_box = None
            return None
        self._drag_source_box = box
        pos = box._list_item.get_position()
        value = GObject.Value()
        value.init(GObject.TYPE_INT)
        value.set_int(pos)
        return Gdk.ContentProvider.new_for_value(value)

    def _on_drag_begin(self, source, drag):
        box = self._drag_source_box
        if box is None:
            return
        paintable = Gtk.WidgetPaintable.new(box)
        source.set_icon(paintable, box.get_width() // 2, box.get_height() // 2)
        box.add_css_class('thumbnail-dragging')

    def _on_drag_end(self, source, drag, delete_data):
        if self._drag_source_box:
            self._drag_source_box.remove_css_class('thumbnail-dragging')
            self._drag_source_box = None
        self._clear_insert_indicator()

    def _clear_insert_indicator(self):
        if self._drag_insert_box:
            self._drag_insert_box.remove_css_class('insert-before')
            self._drag_insert_box.remove_css_class('insert-after')
        self._drag_insert_box = None
        self._drag_insert_side = None

    def _compute_insert(self, x, y):
        """Return (box, side, insert_index) for the gap nearest the cursor.

        side is 'before' or 'after' relative to box; insert_index is the target
        position in the ListStore (0..n) where the dragged item should land.
        """
        hit = self.grid_view.pick(x, y, Gtk.PickFlags.DEFAULT)
        box = self._find_item_box(hit)
        if box is None or box._list_item is None:
            return None, None, None

        pos = box._list_item.get_position()

        # Transform the cursor (in grid_view coords) into box-local coords.
        cursor = Graphene.Point()
        cursor.x = x
        cursor.y = y
        ok, local = self.grid_view.compute_point(box, cursor)

        # In dual-column mode the insertion gap is the vertical edge (left/right);
        # otherwise it is the horizontal edge (top/bottom).
        dual = self.grid_view.get_max_columns() >= 2
        if dual:
            mid = box.get_width() / 2
            after = (local.x >= mid) if ok else False
        else:
            mid = box.get_height() / 2
            after = (local.y >= mid) if ok else False

        side = 'after' if after else 'before'
        insert_index = pos + 1 if after else pos
        return box, side, insert_index

    def _on_drag_motion(self, target, x, y):
        box, side, _ = self._compute_insert(x, y)

        if box is not self._drag_insert_box or side != self._drag_insert_side:
            self._clear_insert_indicator()
            if box is not None:
                box.add_css_class(f'insert-{side}')
                self._drag_insert_box = box
                self._drag_insert_side = side

        return Gdk.DragAction.MOVE

    def _on_drag_leave(self, target, *_):
        self._clear_insert_indicator()

    def _on_drag_drop(self, target, value, x, y):
        _, _, insert_index = self._compute_insert(x, y)
        self._clear_insert_indicator()

        if insert_index is None:
            return False

        try:
            src_pos = int(value)
        except (TypeError, ValueError):
            return False

        self._do_reorder(src_pos, insert_index)
        return True

    def _do_reorder(self, src_pos, insert_index):
        """Move item from src_pos to an insertion point (0..n)."""
        n = self.store.get_n_items()
        if src_pos < 0 or src_pos >= n or insert_index < 0 or insert_index > n:
            return

        # Dropping into the gap immediately before or after the source is a no-op.
        if insert_index == src_pos or insert_index == src_pos + 1:
            return

        item = self.store.get_item(src_pos)
        self.store.remove(src_pos)
        # Removing an earlier item shifts later insertion points down by one.
        target = insert_index if insert_index <= src_pos else insert_index - 1
        self.store.insert(target, item)

        new_order = [self.store.get_item(i).page_number for i in range(self.store.get_n_items())]
        self.emit('pages-reordered', new_order)

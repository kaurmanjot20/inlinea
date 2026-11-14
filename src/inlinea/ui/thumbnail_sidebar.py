import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Gtk, Gdk, Gio, GObject, Adw, GLib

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
        self.grid_view.connect("activate", self.on_activate)

        self.scrolled.set_child(self.grid_view)

        # Drag state
        self._drag_source_box = None
        self._drag_hover_box = None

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

        drop_tgt = Gtk.DropTarget.new(GObject.TYPE_INT, Gdk.DragAction.MOVE)
        drop_tgt.connect('drop', self._on_drag_drop)
        drop_tgt.connect('motion', self._on_drag_motion)
        drop_tgt.connect('leave', self._on_drag_leave)
        self.grid_view.add_controller(drop_tgt)

        self._current_scale = 0.2

    def set_dual_mode(self, enabled):
        cols = 2 if enabled else 1
        self.grid_view.set_min_columns(cols)
        self.grid_view.set_max_columns(cols)

    def load_document(self, document, uri):
        self.store.remove_all()
        self._render_started = False
        if not document:
            return

        self.document = document
        self.uri = uri
        n_pages = document.get_n_pages()

        for i in range(n_pages):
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
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        box.set_margin_top(4)
        box.set_margin_bottom(4)
        box.set_margin_start(4)
        box.set_margin_end(4)

        da = Gtk.DrawingArea()
        da.set_size_request(60, 80)
        da.set_halign(Gtk.Align.CENTER)

        label = Gtk.Label()
        label.set_css_classes(["caption"])

        box.append(da)
        box.append(label)

        # _list_item is set in on_bind so the grid_view-level drag handlers can
        # find item position via pick() -> _find_item_box().
        box._list_item = None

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

        label.set_text(f"{thumbnail_obj.page_number + 1}")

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
            box.remove_css_class('thumbnail-drag-over')
            box.remove_css_class('thumbnail-dragging')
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
        if self._drag_hover_box:
            self._drag_hover_box.remove_css_class('thumbnail-drag-over')
            self._drag_hover_box = None

    def _on_drag_motion(self, target, x, y):
        hit = self.grid_view.pick(x, y, Gtk.PickFlags.DEFAULT)
        box = self._find_item_box(hit)

        if box is not self._drag_hover_box:
            if self._drag_hover_box:
                self._drag_hover_box.remove_css_class('thumbnail-drag-over')
            if box is not None and box is not self._drag_source_box:
                box.add_css_class('thumbnail-drag-over')
                self._drag_hover_box = box
            else:
                self._drag_hover_box = None

        return Gdk.DragAction.MOVE

    def _on_drag_leave(self, target, *_):
        if self._drag_hover_box:
            self._drag_hover_box.remove_css_class('thumbnail-drag-over')
            self._drag_hover_box = None

    def _on_drag_drop(self, target, value, x, y):
        if self._drag_hover_box:
            self._drag_hover_box.remove_css_class('thumbnail-drag-over')
            self._drag_hover_box = None

        hit = self.grid_view.pick(x, y, Gtk.PickFlags.DEFAULT)
        box = self._find_item_box(hit)
        if box is None or box._list_item is None:
            return False

        try:
            src_pos = int(value)
        except (TypeError, ValueError):
            return False

        dst_pos = box._list_item.get_position()
        if src_pos != dst_pos:
            self._do_reorder(src_pos, dst_pos)
        return True

    def _do_reorder(self, src_pos, dst_pos):
        n = self.store.get_n_items()
        if src_pos < 0 or src_pos >= n or dst_pos < 0 or dst_pos >= n:
            return

        item = self.store.get_item(src_pos)
        self.store.remove(src_pos)
        self.store.insert(dst_pos, item)

        new_order = [self.store.get_item(i).page_number for i in range(self.store.get_n_items())]
        self.emit('pages-reordered', new_order)

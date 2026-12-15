import gi
gi.require_version('Gtk', '4.0')
from gi.repository import Gtk, Adw, GLib, Gdk, GObject, Gio
import logging
import os
import threading
import bisect

from inlinea.document.loading import load_document, needs_password
from inlinea.document import passwords
from inlinea.document.engine import invalidate_document
from inlinea.document import working_copy
from inlinea.document.protection import Permissions, read_permissions
from inlinea.ui.page_view import PDFPageView
from inlinea.document.store import Annotation, AnnotationStore
from inlinea.utils import images
from inlinea.ui.password_prompt import PasswordPrompt
from inlinea.ui.search import DocumentSearch


log = logging.getLogger(__name__)


class SaveBlocked(Exception):
    """The document can't be written yet; the message says why."""


class PageSlot:
    __slots__ = ['page_number', 'base_w', 'base_h']

    def __init__(self, page_index, base_w, base_h):
        self.page_number = page_index
        self.base_w = base_w
        self.base_h = base_h


class LazyPageContainer(Gtk.Box):

    def __init__(self, document, page_index, store, scale, base_w, base_h, uri):
        super().__init__()
        self.document = document
        self.page_number = page_index
        self.store = store
        self.scale = scale
        self.uri = uri

        self.page_view = None
        self.is_loaded = False
        self.is_loading = False

        class DummyDA:
            selected_annotation = None
            def queue_draw(self): pass
        self.dummy_da = DummyDA()

        self.base_w = base_w
        self.base_h = base_h

        self.placeholder = Gtk.Box()
        self.placeholder.set_size_request(int(self.base_w * scale), int(self.base_h * scale))
        self.placeholder.add_css_class('page-placeholder')
        self.append(self.placeholder)

    def update_scale(self, scale):
        self.scale = scale
        if self.page_view:
            self.page_view.update_scale(scale)
        else:
            self.placeholder.set_size_request(int(self.base_w * scale), int(self.base_h * scale))

    def load_async(self, tool_name=None):
        if self.is_loaded or self.is_loading: return
        self.is_loading = True
        GLib.idle_add(self._do_load, tool_name)

    def _do_load(self, tool_name):
        if not self.is_loading: return  
        if self.is_loaded: return
        self.is_loaded = True
        self.is_loading = False

        page = self.document.get_page(self.page_number)
        self.base_w, self.base_h = page.get_size()

        self.page_view = PDFPageView(page, self.page_number, self.store, self.uri)
        self.page_view.update_scale(self.scale)
        if tool_name:
            self.page_view.activate_tool(tool_name)

        self.remove(self.placeholder)
        self.append(self.page_view)


    def unload(self):
        if self.is_loading:
            self.is_loading = False
            return

        if not self.is_loaded or not self.page_view:
            return
        if hasattr(self.page_view, 'drawing_area') and self.page_view.drawing_area:
            self.page_view.drawing_area.set_draw_func(None)
            self.page_view.drawing_area.surface = None
        self.remove(self.page_view)
        self.page_view = None
        self.is_loaded = False
        self.is_loading = False
        self.placeholder.set_size_request(int(self.base_w * self.scale), int(self.base_h * self.scale))
        self.append(self.placeholder)

    def prepare_for_removal(self):
        self.unset_state_flags(Gtk.StateFlags.ACTIVE)
        if self.page_view:
            self.page_view.unset_state_flags(Gtk.StateFlags.ACTIVE)
            if hasattr(self.page_view, 'drawing_area') and self.page_view.drawing_area:
                self.page_view.drawing_area.unset_state_flags(Gtk.StateFlags.ACTIVE)

    @property
    def drawing_area(self):
        return self.page_view.drawing_area if self.page_view else self.dummy_da

    @property
    def editor_popover(self):
        return self.page_view.editor_popover if self.page_view else None

    def set_tool(self, tool_name):
        if self.page_view:
            self.page_view.activate_tool(tool_name)

    def set_text_mode(self, enabled):
        if self.page_view:
            self.page_view.set_text_mode(enabled)

    def activate_tool(self, tool_name):
        if self.page_view:
            self.page_view.activate_tool(tool_name)


class PDFView(Gtk.ScrolledWindow):
    __gsignals__ = {
        'page-changed': (GObject.SignalFlags.RUN_FIRST, None, (int,)),
        'zoom-changed': (GObject.SignalFlags.RUN_FIRST, None, (float,)),
        'document-loaded': (GObject.SignalFlags.RUN_FIRST, None, ())
    }

    def __init__(self, file):
        super().__init__()
        self.file = file
        # File that pages are read from (display, thumbnails, save, export).
        # self.file stays the user's document: title, session and save target.
        self.render_path = file.get_path()
        self.document = None
        self.store = AnnotationStore()
        self.permissions = Permissions()  # read when the file is loaded
        self.scale = 1.0
        self.min_scale = 0.1
        self.max_scale = 4.0

        self._gesture_start_scale = 1.0
        self._focal_point = (0, 0)

        self.set_vexpand(True)
        self.set_hexpand(True)
        self.set_focusable(True)
        self.set_can_focus(True)

        self.page_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        self.page_box.set_halign(Gtk.Align.CENTER)
        self.page_box.set_margin_top(20)
        self.page_box.set_margin_bottom(20)

        self.viewport = Gtk.Viewport()
        self.viewport.set_scroll_to_focus(False)
        self.viewport.set_child(self.page_box)

        self.vadjustment = self.get_vadjustment()
        self.vadjustment.connect("value-changed", self.on_scroll_changed)

        self.overlay = Gtk.Overlay()
        self.overlay.set_child(self.viewport)

        self.spinner = Gtk.Spinner()
        self.spinner.set_halign(Gtk.Align.CENTER)
        self.spinner.set_valign(Gtk.Align.CENTER)
        self.spinner.set_size_request(48, 48)

        self.spinner_box = Gtk.Box()
        self.spinner_box.set_halign(Gtk.Align.CENTER)
        self.spinner_box.set_valign(Gtk.Align.CENTER)
        self.spinner_box.append(self.spinner)

        self.overlay.add_overlay(self.spinner_box)

        self.set_child(self.overlay)

        # Disable auto-scroll on the implicit Viewport created by ScrolledWindow
        implicit_viewport = self.get_child()
        if hasattr(implicit_viewport, 'set_scroll_to_focus'):
             implicit_viewport.set_scroll_to_focus(False)

        self.page_slots = []
        self._active_containers = {}
        self._visible_range = (0, 0)
        self._top_spacer = Gtk.Box()
        self._bottom_spacer = Gtk.Box()
        self._page_offsets = []
        self._total_content_height = 0
        self._in_rebuild = False
        self._suppress_scroll = False
        self._rebuild_count = 0

        self.current_page_index = 0
        self.page_order = []
        self.saved_page_count = 0
        # Undo history for page changes, separate from annotation undo.
        # Each entry is a (page_order, deleted_pages) snapshot.
        self._order_undo = []
        self._order_redo = []
        # (page, page_order at deletion), kept until the file is saved
        self.deleted_pages = []
        self._work_dir = None  # created on the first page insert
        # Saving rewrites all annotations, so pages can't be changed until
        # the existing ones have been read.
        self.annotations_loaded = False
        self._annotations_failed = False
        self._password_prompt = None  # shown while the PDF is locked
        self.search = DocumentSearch(self)
        # A pasted picture held by the pointer until it is placed on a page
        self.pending_image = None
        self.on_image_refused = None  # called with a message when a paste can't be used

        self.sidebar = None
        self.page_tint = 'original'  # display only, never saved to the PDF
        self.is_dual_mode = False
        self.is_continuous = True
        self._pointer_pos = None

        key_ctrl = Gtk.EventControllerKey()
        key_ctrl.connect("key-pressed", self.on_key_pressed)
        self.add_controller(key_ctrl)

        zoom_gesture = Gtk.GestureZoom()
        zoom_gesture.connect("begin", self.on_zoom_begin)
        zoom_gesture.connect("scale-changed", self.on_zoom_scale_changed)
        zoom_gesture.connect("end", self.on_zoom_end)
        self.add_controller(zoom_gesture)

        scroll_controller = Gtk.EventControllerScroll()
        scroll_controller.set_flags(Gtk.EventControllerScrollFlags.VERTICAL)
        scroll_controller.connect("scroll", self.on_scroll)
        self.add_controller(scroll_controller)

        motion_ctrl = Gtk.EventControllerMotion()
        motion_ctrl.connect("motion", self.on_pointer_motion)
        motion_ctrl.connect("enter", self.on_pointer_motion)
        motion_ctrl.connect("leave", self.on_pointer_leave)
        self.add_controller(motion_ctrl)

        self.load_pdf()

    # ========== STATE ==========

    @property
    def render_uri(self):
        return Gio.File.new_for_path(self.render_path).get_uri()

    def has_page_changes(self):
        """True if the pages shown differ from the pages in the saved file.

        Compared against the saved page count, so that a longer or shorter
        page list counts as a change even when it is in ascending order.
        """
        return self.page_order != list(range(self.saved_page_count))

    def has_unsaved_changes(self):
        return self.store.is_dirty or self.has_page_changes()

    # ========== LOADING ==========

    def load_pdf(self):
        self.spinner.start()
        self.spinner_box.set_visible(True)

        try:
            file_path = self.file.get_path()
            render_file = Gio.File.new_for_path(self.render_path)
            self.document = load_document(render_file)

            if not self.document and needs_password(render_file):
                self._show_password_prompt()
                return

            if not self.document:
                raise Exception("Failed to load PDF via Poppler")

            self.permissions = read_permissions(self.render_path)
            self.store.read_only = not self.permissions.annotate
            if not self.permissions.annotate:
                self.tool_name = None  # chosen before the file was read

            self._n_pages = self.document.get_n_pages()

            # Real sizes for every page: scroll positions, page numbers and
            # jumps are worked out from them before the pages are loaded
            for i in range(self._n_pages):
                self.page_slots.append(PageSlot(i, *self.document.get_page(i).get_size()))

            self.page_order = list(range(self._n_pages))
            self.saved_page_count = self._n_pages

            self._recompute_page_offsets()
            self._setup_page_box()

            self.spinner.stop()
            self.spinner_box.set_visible(False)

            self.emit('document-loaded')

            GLib.idle_add(self._fit_to_width)

            self._start_annotation_load(file_path)

        except Exception as e:
            log.exception("Failed to load %s", self.file.get_path())
            self.spinner.stop()
            self.spinner_box.set_visible(False)
            self.show_error(f"Failed to load PDF: {e}")

    def _show_password_prompt(self):
        self.spinner.stop()
        self.spinner_box.set_visible(False)
        self._password_prompt = PasswordPrompt(self._unlock)
        self.overlay.add_overlay(self._password_prompt)

    def _unlock(self, password):
        if not load_document(Gio.File.new_for_path(self.render_path), password):
            return False
        passwords.remember(self.render_path, password)
        self.overlay.remove_overlay(self._password_prompt)
        self._password_prompt = None
        self.load_pdf()
        return True

    def _setup_page_box(self):
        child = self.page_box.get_first_child()
        while child:
            nc = child.get_next_sibling()
            self.page_box.remove(child)
            child = nc

        self._active_containers = {}
        self._visible_range = (0, 0)

        # Pre-create ALL containers. Each starts as a lightweight placeholder.
        # This ensures the Box DOM never changes during scrolling, eliminating scroll jumps.
        for slot in self.page_slots:
            container = LazyPageContainer(
                self.document, slot.page_number, self.store, self.scale,
                slot.base_w, slot.base_h, self.render_uri
            )
            self._active_containers[slot.page_number] = container

        self._rebuild_page_box_layout()

        # Eagerly load first few pages
        initial_count = min(6, len(self.page_slots))
        tool_name = getattr(self, 'tool_name', None)
        for slot in self.page_slots[:initial_count]:
            c = self._active_containers[slot.page_number]
            c.is_loading = True
            c._do_load(tool_name)

        self._visible_range = (0, max(initial_count, 1))
        self._initial_load = True
        GLib.idle_add(self._process_lazy_load)
        GLib.timeout_add(1000, lambda: setattr(self, '_initial_load', False) or False)

    def _rebuild_page_box_layout(self):
        """Re-parent all containers into the page_box for current view mode.
        Called once at setup and whenever dual mode is toggled."""
        # Detach all containers from their current parents
        for container in self._active_containers.values():
            parent = container.get_parent()
            if parent:
                if parent == self.page_box:
                    self.page_box.remove(container)
                else:
                    parent.remove(container)
                    if parent.get_parent() == self.page_box:
                        self.page_box.remove(parent)

        # Clear any leftover children (old row boxes, spacers, etc)
        child = self.page_box.get_first_child()
        while child:
            nc = child.get_next_sibling()
            self.page_box.remove(child)
            child = nc

        # Rebuild layout in page_slots order (may differ from physical page order after reorder)
        if self.is_dual_mode:
            i = 0
            while i < len(self.page_slots):
                row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=20)
                row.set_halign(Gtk.Align.CENTER)
                row.append(self._active_containers[self.page_slots[i].page_number])
                if i + 1 < len(self.page_slots):
                    row.append(self._active_containers[self.page_slots[i + 1].page_number])
                self.page_box.append(row)
                i += 2
        else:
            for slot in self.page_slots:
                self.page_box.append(self._active_containers[slot.page_number])

    def _recompute_page_offsets(self):
        spacing = 10
        margin_top = 20
        offsets = []
        y = margin_top

        if self.is_dual_mode:
            for i in range(0, len(self.page_slots), 2):
                row_h = int(self.page_slots[i].base_h * self.scale)
                if i + 1 < len(self.page_slots):
                    row_h = max(row_h, int(self.page_slots[i + 1].base_h * self.scale))
                offsets.append(y)
                if i + 1 < len(self.page_slots):
                    offsets.append(y)
                y += row_h + spacing
        else:
            for slot in self.page_slots:
                offsets.append(y)
                page_h = int(slot.base_h * self.scale)
                y += page_h + spacing

        self._page_offsets = offsets
        self._total_content_height = y

    # ========== VIRTUAL SCROLL ==========

    def _rebuild_visible_range(self, start_idx, end_idx):
        if (start_idx, end_idx) == self._visible_range:
            return  # No change
        if self._in_rebuild:  # Prevent re-entry
            return

        self._in_rebuild = True
        try:
            self._do_rebuild_visible_range(start_idx, end_idx)
        finally:
            self._in_rebuild = False

    def _do_rebuild_visible_range(self, start_idx, end_idx):
        # No DOM changes needed — all containers are already in the Box.
        # Just control loading/unloading.
        self._suppress_scroll = True

        load_buffer = 2  # Extra pages to keep loaded beyond visible range
        unload_beyond = 10  # Unload pages this far from visible range

        for visual_idx, slot in enumerate(self.page_slots):
            container = self._active_containers[slot.page_number]
            in_range = start_idx <= visual_idx < end_idx
            in_buffer = (start_idx - load_buffer) <= visual_idx < (end_idx + load_buffer)
            far_away = visual_idx < (start_idx - unload_beyond) or visual_idx >= (end_idx + unload_beyond)

            if in_range or in_buffer:
                container.update_scale(self.scale)
            elif far_away and container.is_loaded:
                container.unload()

        self._visible_range = (start_idx, end_idx)
        self._suppress_scroll = False

    # ========== ANNOTATION LOADING ==========

    def _start_annotation_load(self, file_path):
        thread = threading.Thread(target=self._load_annotations_thread, args=(file_path,), daemon=True)
        thread.start()

    def _load_annotations_thread(self, file_path):
        from inlinea.document.pdf_storage import load_annotations_from_pdf
        try:
            loaded = load_annotations_from_pdf(file_path)
        except Exception:
            log.exception("Could not read annotations from %s", file_path)
            GLib.idle_add(self._on_annotations_failed)
            return
        GLib.idle_add(self._on_annotations_loaded, loaded)

    def _on_annotations_loaded(self, loaded):
        self.store.adopt_loaded(loaded)
        self.annotations_loaded = True
        for container in self._active_containers.values():
            if container.is_loaded:
                container.drawing_area.queue_draw()
        return False

    def _on_annotations_failed(self):
        self._annotations_failed = True
        window = self.get_root()
        if hasattr(window, 'toast_overlay'):
            window.toast_overlay.add_toast(Adw.Toast.new(self.save_blocker()))
        return False

    # ========== FIT / ZOOM ==========

    def _fit_to_width(self):
        viewport_width = self.get_allocated_width()
        if viewport_width <= 1 or not self.document:
            return False

        first_page = self.document.get_page(0)
        page_width, _ = first_page.get_size()

        fit_scale = (viewport_width - 40) / page_width
        self._set_scale_and_scroll(self._clamp_scale(fit_scale))

        return False

    def _clamp_scale(self, scale):
        return max(self.min_scale, min(self.max_scale, scale))

    def _get_viewport_center_focal(self):
        return (self.get_allocated_width() / 2, self.get_allocated_height() / 2)

    def _set_scale_and_scroll(self, scale):
        target_index = self.current_page_index
        self.scale = scale
        self._gesture_start_scale = scale
        self._suppress_scroll = True
        self._apply_zoom()
        self._recompute_page_offsets()
        # Rebuild visible range with new scale
        self._visible_range = (0, 0)  # Force rebuild
        self._process_lazy_load()
        self._suppress_scroll = False
        GLib.idle_add(self.scroll_to_page, target_index)

    def _iter_all_page_views(self):
        return iter(self._active_containers.values())

    def set_tool(self, tool_name):
        # Tools are chosen window-wide, so ignore them where not allowed
        if not self.permissions.annotate:
            tool_name = None
        self.tool_name = tool_name
        for container in self._active_containers.values():
            container.activate_tool(tool_name)

    def annotate_selection(self, type):
        """Annotate any text still selected on a page."""
        for container in self._active_containers.values():
            if container.page_view:
                container.page_view.annotate_selection(type)

    # ========== PASTED IMAGES ==========

    def paste_image(self, report_empty=False):
        """Ctrl+V: pick up a picture from the clipboard, if there is one.
        With report_empty, say so when there isn't (a button was pressed)."""
        if not self.document:
            return
        self._report_empty = report_empty
        clipboard = self.get_clipboard()
        if clipboard.get_formats().contain_gtype(Gdk.FileList):
            clipboard.read_value_async(
                Gdk.FileList, GLib.PRIORITY_DEFAULT, None, self._on_clipboard_files)
        else:
            clipboard.read_texture_async(None, self._on_clipboard_texture)

    def _on_clipboard_texture(self, clipboard, result):
        try:
            texture = clipboard.read_texture_finish(result)
        except GLib.Error:
            # Not picture data. Some clipboard managers hand over a file as text.
            clipboard.read_text_async(None, self._on_clipboard_text)
            return
        if texture:
            self.hold_image(images.png_from_texture(texture))

    def _on_clipboard_text(self, clipboard, result):
        try:
            text = clipboard.read_text_finish(result)
        except GLib.Error:
            self._nothing_to_paste()
            return
        lines = (text or "").strip().splitlines()
        if not lines:
            self._nothing_to_paste()
            return
        line = lines[0].strip().strip('"')
        if line.startswith("file://"):
            gfile = Gio.File.new_for_uri(line)
        elif os.path.isabs(line):
            gfile = Gio.File.new_for_path(line)
        else:
            self._nothing_to_paste()
            return
        picture = None
        if gfile.query_exists(None) and images.is_image_file(gfile):
            picture = images.png_from_file(gfile)
        if picture:
            self.hold_image(picture)
        else:
            self._nothing_to_paste()

    def _on_clipboard_files(self, clipboard, result):
        try:
            files = clipboard.read_value_finish(result).get_files()
        except GLib.Error:
            self._nothing_to_paste()
            return
        picture = next((images.png_from_file(f) for f in files if images.is_image_file(f)), None)
        if picture:
            self.hold_image(picture)
        else:
            self._nothing_to_paste()

    def _nothing_to_paste(self):
        if getattr(self, '_report_empty', False) and self.on_image_refused:
            self.on_image_refused("No image on the clipboard")

    def default_image_size(self, pixels, page_number=None):
        """The size in page units to give a new picture: as it would print at
        screen resolution, but never more than half the page across."""
        if page_number is None:
            page_number = self.page_order[self.current_page_index] if self.page_order else 0
        page_w, page_h = self.document.get_page(page_number).get_size()
        w, h = pixels[0] * 0.75, pixels[1] * 0.75
        shrink = min(1.0, page_w * 0.5 / w, page_h * 0.5 / h)
        return max(16.0, w * shrink), max(16.0, h * shrink)

    def hold_image(self, picture):
        """Let a picture follow the pointer until a page is clicked."""
        if self.store.read_only:
            if self.on_image_refused:
                self.on_image_refused("This PDF doesn't allow annotating")
            return
        png, px_w, px_h = picture
        w, h = self.default_image_size((px_w, px_h))
        held = Annotation.create('image', 0, [(0, 0, w, h)], color=(0, 0, 0, 1))
        held.image_data = png
        self.set_tool(None)
        self.pending_image = held
        self.set_cursor(Gdk.Cursor.new_from_name("crosshair", None))

    def take_pending_image(self):
        """The held picture, which is no longer held."""
        held = self.pending_image
        self.cancel_image_placement()
        return held

    def cancel_image_placement(self):
        self.pending_image = None
        self.set_cursor(None)
        for container in self._active_containers.values():
            if container.page_view:
                container.page_view.drawing_area.ghost = None
                container.page_view.drawing_area.queue_draw()

    def handle_escape(self):
        self.cancel_image_placement()
        self.set_tool(None)
        for container in self._active_containers.values():
            if container.drawing_area.selected_annotation:
                container.drawing_area.selected_annotation = None
                container.drawing_area.queue_draw()
            if hasattr(container, 'editor_popover') and container.editor_popover:
                container.editor_popover.popdown()

    def set_text_mode(self, enabled):
        for container in self._active_containers.values():
            container.set_text_mode(enabled)
        if enabled:
            self.page_box.grab_focus()

    def set_page_tint(self, tint_id):
        self.page_tint = tint_id
        for container in self._active_containers.values():
            if container.page_view:
                container.page_view.drawing_area.queue_draw()
        if self.sidebar:
            self.sidebar.set_page_tint(tint_id)

    def redraw_pages(self):
        for container in self._active_containers.values():
            if container.page_view:
                container.page_view.drawing_area.queue_draw()

    def show_area(self, page_num, rect):
        """Scroll so that (x, y, width, height) on a page is in view."""
        if page_num not in self.page_order:
            return
        index = self.page_order.index(page_num)
        x, y, w, h = rect
        vadj = self.vadjustment
        vadj.set_value(self._page_offsets[index] + (y + h / 2) * self.scale
                       - vadj.get_page_size() / 2)
        # Pages are centred, so measure sideways from the page itself
        container = self._active_containers[page_num]
        found, bounds = container.compute_bounds(self.overlay)
        hadj = self.get_hadjustment()
        if found and hadj.get_upper() > hadj.get_page_size():
            hadj.set_value(bounds.get_x() + (x + w / 2) * self.scale
                           - hadj.get_page_size() / 2)

    def reload_page(self, page_index: int):
        if page_index in self._active_containers:
            self._active_containers[page_index].drawing_area.queue_draw()

    def show_error(self, message):
        label = Gtk.Label(label=f"Error: {message}")
        self.page_box.append(label)

    # ========== ZOOM HANDLERS ==========

    def on_zoom_begin(self, gesture, sequence):
        self._gesture_start_scale = self.scale
        _, x, y = gesture.get_bounding_box_center()
        self._focal_point = (x, y)

    def on_zoom_scale_changed(self, gesture, scale):
        new_scale = self._clamp_scale(self._gesture_start_scale * scale)
        if abs(new_scale - self.scale) < 0.001:
            return
        self._zoom_around_focal(new_scale, self._focal_point)

    def on_zoom_end(self, gesture, sequence):
        self._gesture_start_scale = self.scale

    def on_pointer_motion(self, controller, x, y):
        self._pointer_pos = (x, y)

    def on_pointer_leave(self, controller):
        self._pointer_pos = None

    def _zoom_around_focal(self, new_scale, focal):
        if abs(new_scale - self.scale) < 0.001:
            return

        hadj = self.get_hadjustment()
        vadj = self.get_vadjustment()
        old_scroll_x = hadj.get_value()
        old_scroll_y = vadj.get_value()

        # Document coordinate under the cursor
        doc_x = old_scroll_x + focal[0]
        doc_y = old_scroll_y + focal[1]

        ratio = new_scale / self.scale

        self.scale = new_scale
        self._suppress_scroll = True
        self._apply_zoom()
        self._recompute_page_offsets()

        # Where that same document point ends up after zoom
        new_doc_x = doc_x * ratio
        new_doc_y = doc_y * ratio

        new_scroll_x = max(0, new_doc_x - focal[0])
        new_scroll_y = max(0, new_doc_y - focal[1])

        # With all containers in the Box, GTK knows the total height.
        # Ensure upper bounds are sufficient before setting value.
        vadj.set_upper(max(vadj.get_upper(), new_scroll_y + vadj.get_page_size() + 100))
        hadj.set_upper(max(hadj.get_upper(), new_scroll_x + hadj.get_page_size() + 100))

        hadj.set_value(new_scroll_x)
        vadj.set_value(new_scroll_y)
        self._suppress_scroll = False

    def _apply_zoom(self):
        """Apply current scale to all containers (updates placeholder sizes for layout)."""
        for container in self._active_containers.values():
            container.update_scale(self.scale)
        self.emit('zoom-changed', self.scale)

    # ========== SCROLL & LAZY LOAD ==========

    def on_scroll_changed(self, adjustment):
        if self._in_rebuild or self._suppress_scroll:
            return
        if not self._page_offsets:
            return

        vp_h = self.vadjustment.get_page_size()
        if vp_h <= 1:
            return

        scroll_y = adjustment.get_value()
        center_y = scroll_y + (vp_h / 2)

        idx = bisect.bisect_right(self._page_offsets, center_y) - 1
        found_index = max(0, min(idx, len(self.page_slots) - 1))

        if found_index != self.current_page_index:
            self.current_page_index = found_index
            self.emit('page-changed', found_index)

        if getattr(self, '_lazy_load_source', 0):
            GLib.source_remove(self._lazy_load_source)
        self._lazy_load_source = GLib.timeout_add(16, self._process_lazy_load)

    def _process_lazy_load(self):
        self._lazy_load_source = 0
        self._lazy_load_pending = False
        if self._in_rebuild:  
            return False
        if not self.get_parent() or not self.document: return False
        if not self._page_offsets: return False

        vp_y = self.vadjustment.get_value()
        vp_h = self.vadjustment.get_page_size()

        if vp_h <= 1:
            return False

        # Predictive scroll tracking
        if not hasattr(self, '_last_vp_y'):
            self._last_vp_y = vp_y
        scroll_down = vp_y >= self._last_vp_y
        self._last_vp_y = vp_y

        overscan_top = 4
        overscan_bot = 4
        if scroll_down:
            overscan_bot = 6
            overscan_top = 2
        else:
            overscan_top = 6
            overscan_bot = 2

        # 1 vp_h buffer is basically 1 screen up and down
        visible_start = max(0, vp_y)
        visible_end = vp_y + vp_h

        base_start_idx = bisect.bisect_right(self._page_offsets, visible_start) - 1
        base_start_idx = max(0, base_start_idx)

        base_end_idx = bisect.bisect_right(self._page_offsets, visible_end)
        base_end_idx = min(base_end_idx + 1, len(self.page_slots))

        start_idx = max(0, base_start_idx - overscan_top)
        end_idx = min(len(self.page_slots), base_end_idx + overscan_bot)

        # limit visible pages (must be high enough to cover overscan)
        max_pages = 24 if self.is_dual_mode else 20
        if end_idx - start_idx > max_pages:
            end_idx = start_idx + max_pages

        self._rebuild_visible_range(start_idx, end_idx)

        # Stagger page loading: load ONE page at a time 
        self._schedule_next_page_load()
        return False

    def _schedule_next_page_load(self):
        if not getattr(self, '_page_load_pending', False):
            self._page_load_pending = True
            # Fast initial load, staggered subsequent loads
            delay = 5 if getattr(self, '_initial_load', False) else 50
            GLib.timeout_add(delay, self._load_next_page)

    def _load_next_page(self):
        self._page_load_pending = False
        if not self.get_parent() or not self.document:
            return False

        tool_name = getattr(self, 'tool_name', None)
        start, end = self._visible_range

        # Find the first unloaded container in visible range (by visual position)
        for i in range(start, end):
            if i >= len(self.page_slots):
                break
            page_num = self.page_slots[i].page_number
            container = self._active_containers.get(page_num)
            if container and not container.is_loaded and not container.is_loading:
                container.load_async(tool_name)
                # Fast gap for initial batch, normal gap for scrolling
                gap = 10 if getattr(self, '_initial_load', False) else 50
                GLib.timeout_add(gap, self._load_next_page)
                return False

        # All visible pages loaded; clear initial flag
        self._initial_load = False
        return False

    def scroll_to_page(self, index):
        if index < 0 or index >= len(self.page_slots):
            return
        if index < len(self._page_offsets):
            target_y = self._page_offsets[index]
            self.vadjustment.set_value(target_y)
            self.current_page_index = index

    # ========== PUBLIC ZOOM METHODS ==========

    def zoom_in(self):
        self._zoom_around_focal(self._clamp_scale(self.scale * 1.1), self._get_viewport_center_focal())

    def zoom_out(self):
        self._zoom_around_focal(self._clamp_scale(self.scale / 1.1), self._get_viewport_center_focal())

    def zoom_reset(self):
        if self.is_dual_mode:
            self._fit_two_pages()
        else:
            self._fit_to_width()

    def _fit_two_pages(self):
        viewport_width = self.get_allocated_width()
        viewport_height = self.get_allocated_height()
        if viewport_width <= 1 or not self.document: return False

        first_page = self.document.get_page(0)
        page_width, page_height = first_page.get_size()

        target_w = (2 * page_width) + 20
        target_h = page_height + 20

        scale_x = (viewport_width - 40) / target_w
        scale_y = (viewport_height - 40) / target_h

        self._set_scale_and_scroll(self._clamp_scale(min(scale_x, scale_y)))
        return False

    # ========== VIEW MODES & LAYOUT ==========

    def set_dual_page_mode(self, enabled):
        if self.is_dual_mode == enabled:
            return
        self.is_dual_mode = enabled
        self._suppress_scroll = True
        self._rebuild_page_box_layout()
        self._recompute_page_offsets()
        # Force rebuild of visible range
        self._visible_range = (0, 0)
        self._process_lazy_load()
        self._suppress_scroll = False

        if enabled:
            GLib.timeout_add(100, self._fit_two_pages)

    def reorder_pages(self, new_order, record=True):
        """Apply a new page order (list of original page numbers by visual position)."""
        self._set_page_state(new_order, self.deleted_pages, record)

    def _set_page_state(self, new_order, deleted, record=True):
        """Apply a page order and bin contents.

        Returns the new undo entry, or None if nothing was recorded.
        """
        if not self.permissions.pages:
            return None
        new_order, deleted = list(new_order), list(deleted)
        if new_order == self.page_order and deleted == self.deleted_pages:
            return None
        entry = None
        if record:
            entry = (list(self.page_order), list(self.deleted_pages))
            self._order_undo.append(entry)
            self._order_redo.clear()
        self.page_order = new_order
        self.deleted_pages = deleted
        self._clear_hidden_page_state()
        self.page_slots = [
            PageSlot(page_num, self._active_containers[page_num].base_w,
                     self._active_containers[page_num].base_h)
            for page_num in new_order
        ]
        self.current_page_index = max(
            0, min(self.current_page_index, len(self.page_slots) - 1))
        self._suppress_scroll = True
        self._rebuild_page_box_layout()
        self._recompute_page_offsets()
        self._visible_range = (0, 0)
        self._process_lazy_load()
        self._suppress_scroll = False
        self.search.refresh()
        if self.store.on_dirty_changed:
            GLib.idle_add(self.store.on_dirty_changed, self.store.is_dirty)
        self.emit('page-changed', self.current_page_index)
        return entry

    def _clear_hidden_page_state(self):
        for page_num, container in self._active_containers.items():
            page_view = container.page_view
            if page_num in self.page_order or not page_view:
                continue
            page_view.hide_text_toolbar()
            page_view.popover.popdown()
            area = page_view.drawing_area
            area.set_editing_mode(False)
            area.selected_region = None
            area.selected_annotation = None

    def undo_page_order(self):
        """Return True if there was a page change to undo."""
        if not self._order_undo:
            return False
        self._order_redo.append((list(self.page_order), list(self.deleted_pages)))
        self._apply_state(self._order_undo.pop())
        return True

    def redo_page_order(self):
        """Return True if there was a page change to redo."""
        if not self._order_redo:
            return False
        self._order_undo.append((list(self.page_order), list(self.deleted_pages)))
        self._apply_state(self._order_redo.pop())
        return True

    def undo_if_latest(self, entry):
        """For the undo toast, which must not revert a later change."""
        if entry is not None and self._order_undo and self._order_undo[-1] is entry:
            return self.undo_page_order()
        return False

    # ========== ADD / DELETE PAGES ==========

    def can_edit_pages(self):
        return bool(self.permissions.pages and self.document and self.page_slots
                    and self.annotations_loaded)

    def page_size_for(self, position):
        """New pages match the previous page, or the next one at the start."""
        neighbour = self.page_order[max(0, position - 1)]
        return self.document.get_page(neighbour).get_size()

    def insert_pages(self, pages, position):
        """Insert a PyMuPDF document's pages at a visual position.

        Returns the undo entry.
        """
        if not self.can_edit_pages():
            raise RuntimeError("The document is not ready for new pages")
        if self._work_dir is None:
            self._work_dir = working_copy.create_dir()
        work_path = os.path.join(self._work_dir, "working.pdf")
        added = working_copy.append_pages(self.render_path, work_path, pages)

        self.render_path = work_path
        uri = self.render_uri
        invalidate_document(uri)
        self.document = load_document(Gio.File.new_for_path(work_path))
        if not self.document:
            raise RuntimeError("Could not read the document with the new pages")

        # Pages were appended, so existing indices and containers stay valid
        for page_num in added:
            width, height = self.document.get_page(page_num).get_size()
            self._active_containers[page_num] = LazyPageContainer(
                self.document, page_num, self.store, self.scale,
                width, height, uri)
        if self.sidebar:
            self.sidebar.set_source(self.document, uri)

        position = max(0, min(position, len(self.page_order)))
        new_order = self.page_order[:position] + list(added) + self.page_order[position:]
        entry = self._set_page_state(new_order, self.deleted_pages)
        self._sync_sidebar()
        GLib.idle_add(self._show_inserted_page, position)
        return entry

    def _show_inserted_page(self, position):
        self.scroll_to_page(position)
        return False

    def delete_page(self, page_num):
        """Move a page to the bin.

        Returns the undo entry, or None if the page can't be deleted.
        """
        if (not self.can_edit_pages() or len(self.page_order) <= 1
                or page_num not in self.page_order):
            return None
        deleted = self.deleted_pages + [(page_num, tuple(self.page_order))]
        entry = self._set_page_state(
            [p for p in self.page_order if p != page_num], deleted)
        self._sync_sidebar()
        return entry

    def restore_page(self, page_num):
        """Restore a page after its closest former predecessor still shown."""
        record = next((r for r in self.deleted_pages if r[0] == page_num), None)
        if record is None:
            return False
        old_order = record[1]
        position = 0
        for earlier in reversed(old_order[:old_order.index(page_num)]):
            if earlier in self.page_order:
                position = self.page_order.index(earlier) + 1
                break
        new_order = list(self.page_order)
        new_order.insert(position, page_num)
        self._set_page_state(new_order, [r for r in self.deleted_pages if r is not record])
        self._sync_sidebar()
        return True

    def request_insert_page(self, position):
        window = self.get_root()
        if hasattr(window, 'show_insert_dialog'):
            window.show_insert_dialog(self, position)

    def request_delete_page(self, page_num):
        window = self.get_root()
        if hasattr(window, 'delete_page'):
            window.delete_page(self, page_num)

    def discard_working_copy(self):
        if self._work_dir:
            working_copy.remove_dir(self._work_dir)
            self._work_dir = None

    def _sync_sidebar(self):
        if self.sidebar:
            self.sidebar.set_order(self.page_order)
            self.sidebar.set_deleted([r[0] for r in self.deleted_pages])

    def reset_page_order(self):
        """Restore the original page order (undoable).

        Pages that are not in the saved file are kept, each staying after the
        page it currently follows.
        """
        originals = sorted(p for p in self.page_order if p < self.saved_page_count)
        added_after = {}  # original page (None = start) -> added pages following it
        anchor = None
        for page_num in self.page_order:
            if page_num < self.saved_page_count:
                anchor = page_num
            else:
                added_after.setdefault(anchor, []).append(page_num)

        new_order = list(added_after.get(None, []))
        for page_num in originals:
            new_order.append(page_num)
            new_order.extend(added_after.get(page_num, []))

        self.reorder_pages(new_order)
        self._sync_sidebar()

    def _apply_state(self, state):
        order, deleted = state
        self._set_page_state(order, deleted, record=False)
        self._sync_sidebar()

    # ========== SAVING ==========

    def save_blocker(self):
        """Why the document can't be written yet, or None if it can.

        Writing before the existing annotations are read would lose them.
        """
        if self._password_prompt:
            return "Enter the PDF's password first"
        if self.annotations_loaded:
            return None
        if self._annotations_failed:
            return "Couldn't read this file's annotations, so saving is off"
        return "Still reading annotations. Try again in a moment"

    def is_own_file(self, path):
        return os.path.realpath(path) == os.path.realpath(self.file.get_path())

    def save(self, target=None):
        """Write the document to `target`, or over its own file.

        Only saving over its own file marks the document as saved. Raises on
        failure, leaving the unsaved changes in place.
        """
        reason = self.save_blocker()
        if reason:
            raise SaveBlocked(reason)
        for container in self._active_containers.values():
            if container.page_view:
                container.page_view.drawing_area.finish_empty_note()
        target = target or self.file.get_path()
        in_place = self.is_own_file(target)
        self.store.save_to_pdf(self.render_path, target,
                               page_order=self.page_order or None,
                               mark_saved=in_place)
        if in_place:
            self._sync_after_save()

    def _sync_after_save(self):
        """Call after the reordered document was saved over its own file.

        The file on disk now holds pages in self.page_order, so every internal
        index (Poppler document, render cache, annotations, slots) must be
        renumbered to match; otherwise the next save would reorder twice.
        """
        order = self.page_order
        if not order or not self.has_page_changes():
            return

        # Annotations on pages left out of the saved file must go, or they
        # would show up on whichever page now has that index.
        self.store.keep_pages({orig: i for i, orig in enumerate(order)})

        self.render_path = self.file.get_path()
        uri = self.render_uri
        invalidate_document(uri)
        self.document = load_document(Gio.File.new_for_path(self.render_path))

        # page_slots is already in visual order; just renumber.
        self.page_slots = [PageSlot(i, s.base_w, s.base_h) for i, s in enumerate(self.page_slots)]
        self.page_order = list(range(len(self.page_slots)))
        self.saved_page_count = len(self.page_slots)
        self._order_undo.clear()
        self._order_redo.clear()
        self.deleted_pages = []
        self.discard_working_copy()

        self._suppress_scroll = True
        self._setup_page_box()
        self._recompute_page_offsets()
        self._visible_range = (0, 0)
        self._process_lazy_load()
        self._suppress_scroll = False

        self.search.refresh()  # page numbers changed

        if self.sidebar and self.document:
            self.sidebar.load_document(self.document, uri)
            self.sidebar.select_page(self.current_page_index)

    def set_continuous_scroll(self, enabled):
        if self.is_continuous == enabled:
            return
        self.is_continuous = enabled
        if not enabled:
            self.scroll_to_page(self.current_page_index)



    # ========== KEYBOARD & SCROLL ==========

    def on_key_pressed(self, controller, keyval, keycode, state):
        is_ctrl = state & Gdk.ModifierType.CONTROL_MASK

        if keyval in (Gdk.KEY_Delete, Gdk.KEY_BackSpace, Gdk.KEY_Escape):
            for container in self._active_containers.values():
                if container.page_view and container.page_view.on_key_pressed(controller, keyval, keycode, state):
                    return True

        if self.is_continuous:
            step = 50
            page_step = self.get_allocated_height() * 0.9

            vadj = self.get_vadjustment()
            hadj = self.get_hadjustment()

            if keyval == Gdk.KEY_Up:
                vadj.set_value(vadj.get_value() - step)
                return True
            elif keyval == Gdk.KEY_Down:
                vadj.set_value(vadj.get_value() + step)
                return True
            elif keyval == Gdk.KEY_Left:
                hadj.set_value(hadj.get_value() - step)
                return True
            elif keyval == Gdk.KEY_Right:
                hadj.set_value(hadj.get_value() + step)
                return True
            elif keyval == Gdk.KEY_Page_Up:
                vadj.set_value(vadj.get_value() - page_step)
                return True
            elif keyval == Gdk.KEY_Page_Down:
                vadj.set_value(vadj.get_value() + page_step)
                return True
            return False

        if keyval in [Gdk.KEY_Up, Gdk.KEY_Left]:
            self.navigate_page(-1)
            return True
        elif keyval in [Gdk.KEY_Down, Gdk.KEY_Right]:
            self.navigate_page(1)
            return True
        elif keyval == Gdk.KEY_Page_Up:
            self.navigate_page(-1 if not self.is_dual_mode else -2)
            return True
        elif keyval == Gdk.KEY_Page_Down:
            self.navigate_page(1 if not self.is_dual_mode else 2)
            return True
        return False

    def navigate_page(self, delta):
        new_index = self.current_page_index + delta
        new_index = max(0, min(len(self.page_slots) - 1, new_index))
        self.scroll_to_page(new_index)
        return False

    def on_scroll(self, controller, dx, dy):
        state = controller.get_current_event_state()

        if state & Gdk.ModifierType.CONTROL_MASK:
            focal = self._pointer_pos if self._pointer_pos is not None else self._get_viewport_center_focal()

            new_scale = self._clamp_scale(self.scale * (1.1 if dy < 0 else 1 / 1.1))
            self._zoom_around_focal(new_scale, focal)
            return True

        if not self.is_continuous:
            if dy > 0:
                self.navigate_page(1)
            elif dy < 0:
                self.navigate_page(-1)
            return True

        return False

    def clear_all_selections(self, except_page_index=None):
        for container in self._active_containers.values():
            if except_page_index is not None and container.page_number == except_page_index:
                continue
            if container.page_view:
                container.page_view.drawing_area.selected_region = None
                container.page_view.drawing_area.selected_annotation = None
                container.page_view.drawing_area.queue_draw()
                # Also popdown common popover
                if hasattr(container.page_view, 'popover'):
                    container.page_view.popover.popdown()

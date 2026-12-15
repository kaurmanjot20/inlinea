import logging

import cairo
import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Poppler', '0.18')
from gi.repository import Gtk, Gdk, GLib, GObject, Poppler

from inlinea.document.store import Annotation, AnnotationStore
from inlinea.ui.text_dialog import TextAnnotationDialog
from inlinea.document.text_render import fit_text_box
from inlinea.utils import images

from inlinea.ui.pdf_drawing_area import PDFDrawingArea
from inlinea.ui.text_toolbar import TextFormattingToolbar

log = logging.getLogger(__name__)


class PDFPageView(Gtk.Overlay):

    def __init__(self, page, page_number, store: AnnotationStore, uri: str):
        super().__init__()
        self.page = page
        self.page_number = page_number
        self.store = store
        self.uri = uri
        self.scale = 1.0
        self.text_mode = False 
        self.current_tool = None 
        self._pressed_link = None  # opened on release, unless dragged
        
        self.drawing_area = PDFDrawingArea(page, self.scale, store, self.uri, self.page_number)
        self.set_child(self.drawing_area)
        
        
        self.update_size()
        
        self.setup_gestures_on_drawing_area()
        
        self.resize_gesture = Gtk.GestureDrag()
        self.resize_gesture.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        self.resize_gesture.set_button(1) 
        self.resize_gesture.connect("drag-begin", self.on_resize_drag_begin)
        self.resize_gesture.connect("drag-update", self.on_resize_drag_update)
        self.resize_gesture.connect("drag-end", self.on_resize_drag_end)
        self.add_controller(self.resize_gesture)

        click_gesture = Gtk.GestureClick()
        click_gesture.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        click_gesture.set_button(0)
        click_gesture.connect("pressed", self.on_click_pressed)
        self.add_controller(click_gesture)
        
        click_gesture.group(self.resize_gesture)

        # Pictures dragged in from a file manager or another app
        drop = Gtk.DropTarget.new(GObject.TYPE_NONE, Gdk.DragAction.COPY)
        drop.set_gtypes([Gdk.FileList, Gdk.Texture])
        drop.connect("drop", self._on_images_dropped)
        self.add_controller(drop)

        self.setup_popover()
        self.color_popover = None
        self.text_toolbar = None
        
        key_controller = Gtk.EventControllerKey()
        key_controller.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        key_controller.connect("key-pressed", self.on_key_pressed)
        self.add_controller(key_controller)


    def set_text_mode(self, enabled):
        if enabled:
            self.activate_tool('text')
        else:
            self.activate_tool(None)

    def update_size(self):
        w, h = self.page.get_size()
        scaled_w = int(w * self.scale)
        scaled_h = int(h * self.scale)
        
        self.drawing_area.set_content_width(scaled_w)
        self.drawing_area.set_content_height(scaled_h)
        self.drawing_area.update_scale(self.scale)

    def update_scale(self, new_scale):
        old_scale = self.scale
        self.scale = new_scale
        self.update_size()
        if new_scale != old_scale:
            self._rescale_selection(new_scale / old_scale)

    def _rescale_selection(self, ratio):
        """Keep a text selection on the same text after a zoom change.

        The selection is held in widget coordinates, so without this it would
        be drawn, and annotated, in the wrong place.
        """
        area = self.drawing_area
        if not area.selected_region:
            return
        area.selection_start = tuple(v * ratio for v in area.selection_start)
        area.selection_end = tuple(v * ratio for v in area.selection_end)
        self.update_selection_from_drag()
        area.queue_draw()
        self.popover.popdown()

    def preview_scale(self, new_scale):
        w, h = self.page.get_size()
        scaled_w = int(w * new_scale)
        scaled_h = int(h * new_scale)
        self.drawing_area.set_content_width(scaled_w)
        self.drawing_area.set_content_height(scaled_h)
        self.drawing_area.queue_draw()

    def on_annotation_update(self, ann):
        self.store.is_dirty = True

    def open_text_editor(self, ann):
        # Enter in-place editing mode
        self.drawing_area.set_editing_mode(True)
        self.show_text_toolbar(ann)

    def show_text_toolbar(self, ann):
        if self.text_toolbar:
            self.text_toolbar.popdown()
            self.text_toolbar.unparent()
            self.text_toolbar = None
            
        if not ann or ann.type != 'text':
            return
            
        self.text_toolbar = TextFormattingToolbar(self, ann, self.store, self.on_text_updated)
        self.text_toolbar.update_position(self.scale)
        self.text_toolbar.popup()

    def hide_text_toolbar(self):
        if self.text_toolbar:
            self.text_toolbar.popdown()
            self.text_toolbar.unparent()
            self.text_toolbar = None

    def on_text_updated(self, ann):
        fit_text_box(ann)
        self.drawing_area.queue_draw()
        self.store.is_dirty = True

    def on_key_pressed(self, controller, keyval, keycode, state):
        if keyval == Gdk.KEY_Escape:
            if self.current_tool:
                self.activate_tool(None)
                root = self.get_native()
                if hasattr(root, 'update_ribbon_tool_state'):
                    root.update_ribbon_tool_state(None)
                return True
                
            if self.drawing_area.selected_annotation:
                self.drawing_area.selected_annotation = None
                self.drawing_area.set_editing_mode(False)
                self.hide_text_toolbar()
                self.drawing_area.queue_draw()
                return True
                
        if keyval == Gdk.KEY_Delete or keyval == Gdk.KEY_BackSpace:
            # Don't delete annotation if we're currently typing inside it
            if self.drawing_area.editing_mode:
                return False
                
            if self.drawing_area.selected_annotation:
                ann = self.drawing_area.selected_annotation
                self.store.remove(ann.id)
                self.drawing_area.selected_annotation = None
                self.hide_text_toolbar()
                self.drawing_area.queue_draw()
                return True
                
        return False

    def copy_selected_text(self):
        if not self.drawing_area.selection_start or not self.drawing_area.selection_end:
            return False

        x1, y1 = self.drawing_area.selection_start
        x2, y2 = self.drawing_area.selection_end

        pdf_scale = 1.0 / self.scale
        rect = Poppler.Rectangle()
        rect.x1 = min(x1, x2) * pdf_scale
        rect.y1 = min(y1, y2) * pdf_scale
        rect.x2 = max(x1, x2) * pdf_scale
        rect.y2 = max(y1, y2) * pdf_scale

        try:
            text = self.page.get_selected_text(Poppler.SelectionStyle.GLYPH, rect)
        except Exception:
            log.warning("Could not copy the selected text", exc_info=True)
            return False
        if not text or not text.strip():
            return False

        clipboard = self.get_clipboard()
        clipboard.set(text)
        return True

    def on_resize_drag_begin(self, gesture, start_x, start_y):
        handled = self.drawing_area.handle_drag_begin(start_x, start_y)
        if handled:
            gesture.set_state(Gtk.EventSequenceState.CLAIMED)
            self.hide_text_toolbar()
        else:
            gesture.set_state(Gtk.EventSequenceState.DENIED)

    def _open_link(self, uri):
        from inlinea.utils.links import is_safe_url
        if not is_safe_url(uri):
            return
        try:
            Gtk.UriLauncher.new(uri).launch(self.get_root(), None, None)
        except Exception:
            log.warning("Could not open %s", uri, exc_info=True)

    def handle_click_logic(self, x, y):
        if hasattr(self.drawing_area, 'pdf_links') and self.drawing_area.pdf_links:
            pdf_x = x / self.scale
            pdf_y = y / self.scale
            for link in self.drawing_area.pdf_links:
                for r in link['rects']:
                    if r[0] <= pdf_x <= r[0] + r[2] and r[1] <= pdf_y <= r[1] + r[3]:
                        # With a tool chosen, the press belongs to the tool
                        if self.current_tool in (None, 'select'):
                            self._pressed_link = link['uri']
                            return

        if self.current_tool == 'text':
            self.create_text_annotation_at_click(x, y)
            return

        self.popover.popdown()
        # Moving, editing and deleting all start by selecting an annotation
        hit_ann = None
        if not self.store.read_only:
            hit_ann = self.store.find_annotation_at(self.page_number, x/self.scale, y/self.scale)
        
        if hit_ann:
            prev_selected = self.drawing_area.selected_annotation
            self.drawing_area.selected_annotation = hit_ann
            self.drawing_area.selected_region = None
            if hit_ann.type == 'text':
                self.show_text_toolbar(hit_ann)
                # If clicking a text annotation, we don't automatically enter edit mode 
                # (double-click does that). If we were already in edit mode on another 
                # annotation, we exit it.
                if self.drawing_area.editing_mode:
                    if hit_ann != prev_selected:
                        self.drawing_area.set_editing_mode(False)
                    else:
                        self.drawing_area.set_cursor_from_click(x, y)
            else:
                self.hide_text_toolbar()
                self.drawing_area.set_editing_mode(False)
            self.drawing_area.queue_draw()
            self.drawing_area.grab_focus()
        else:
            if self.drawing_area.selected_annotation and not self.drawing_area.is_point_on_handle(x, y):
                 self.drawing_area.selected_annotation = None
                 self.hide_text_toolbar()
                 self.drawing_area.set_editing_mode(False)
                 self.drawing_area.queue_draw()
            self.drawing_area.grab_focus()

    def on_resize_drag_update(self, gesture, offset_x, offset_y):
        self.drawing_area.handle_drag_update(offset_x, offset_y)

    def on_resize_drag_end(self, gesture, offset_x, offset_y):
        # Also fires for a plain click. handle_drag_end records a real change,
        # which marks the store dirty, so don't mark it here.
        self.drawing_area.handle_drag_end(offset_x, offset_y)
        
        ann = self.drawing_area.selected_annotation
        if ann and ann.type == 'text':
             self.show_text_toolbar(ann)

    def place_image(self, png, width, height, centre_x, centre_y):
        """Add a picture, centred here but kept on the page, and select it."""
        page_w, page_h = self.page.get_size()
        left = min(max(centre_x - width / 2, 0), max(page_w - width, 0))
        top = min(max(centre_y - height / 2, 0), max(page_h - height, 0))
        ann = Annotation.create(type='image', page_index=self.page_number,
                                rects=[(left, top, width, height)], color=(0, 0, 0, 1))
        ann.image_data = png
        self.store.add(ann)
        self.drawing_area.selected_annotation = ann
        self.hide_text_toolbar()
        self.drawing_area.queue_draw()
        self.drawing_area.grab_focus()

    def _on_images_dropped(self, target, value, x, y):
        pv = self._get_pdf_view()
        if self.store.read_only or pv is None:
            return False
        if isinstance(value, Gdk.FileList):
            pictures = [images.png_from_file(f) for f in value.get_files()
                        if images.is_image_file(f)]
        else:
            pictures = [images.png_from_texture(value)]
        pictures = [p for p in pictures if p]
        for i, (png, px_w, px_h) in enumerate(pictures):
            width, height = pv.default_image_size((px_w, px_h), self.page_number)
            offset = i * 20  # several pictures don't land exactly on top of each other
            self.place_image(png, width, height,
                             x / self.scale + offset, y / self.scale + offset)
        return bool(pictures)

    def on_click_pressed(self, gesture, n_press, x, y):
        pv = self._get_pdf_view()
        if pv is not None and pv.pending_image is not None:
            # A picture is waiting to be placed: this click decides where
            if gesture.get_current_button() == 1:
                held = pv.take_pending_image()
                pv.clear_all_selections(except_page_index=self.page_number)
                width, height = held.rects[0][2:]
                self.place_image(held.image_data, width, height, x / self.scale, y / self.scale)
            else:
                pv.cancel_image_placement()
            gesture.set_state(Gtk.EventSequenceState.CLAIMED)
            return

        # Clear selections on other pages
        if pv:
            pv.clear_all_selections(except_page_index=self.page_number)

        self._pressed_link = None
        self.handle_click_logic(x, y)
        
        if n_press == 2:
             ann = self.drawing_area.selected_annotation
             if ann:
                 if ann.type == 'text':
                      self.open_text_editor(ann)
                 elif ann.type in ('highlight', 'underline', 'square'):
                      self._open_color_dialog()

    def create_text_annotation_at_point(self, x, y):
        pdf_x = x / self.scale
        pdf_y = y / self.scale
        
        rects = [(pdf_x, pdf_y, 150, 40)]
        
        ann = Annotation.create(type='text', page_index=self.page_number, rects=rects, color=(0,0,0,1))
        ann.content = ""
        ann.style = "standard"
        fit_text_box(ann)
        
        self.store.add(ann)
        
        self.drawing_area.selected_annotation = ann
        self.drawing_area.queue_draw()
        self.open_text_editor(ann)

    def setup_gestures_on_drawing_area(self):
        drag = Gtk.GestureDrag.new()
        drag.set_button(1)  
        drag.set_propagation_phase(Gtk.PropagationPhase.BUBBLE)  
        drag.connect("drag-begin", self.on_drag_begin)
        drag.connect("drag-update", self.on_drag_update)
        drag.connect("drag-end", self.on_drag_end)
        self.add_controller(drag) 

    def on_drag_begin(self, gesture, start_x, start_y):
        if self.drawing_area._resizing_handle:
            gesture.set_state(Gtk.EventSequenceState.DENIED)
            return

        # Clear selections on other pages
        pv = self._get_pdf_view()
        if pv:
            pv.clear_all_selections(except_page_index=self.page_number)

        self.drawing_area.selection_start = (start_x, start_y)
        self.drawing_area.selection_end = (start_x, start_y)
        self.drawing_area.selected_region = None
        self.popover.popdown()
        
        if self.current_tool == 'area':
             self.drawing_area.temp_rect = (start_x, start_y, 0, 0)
             
        self.drawing_area.queue_draw()
        self.drawing_area.grab_focus()

    def on_drag_update(self, gesture, offset_x, offset_y):
        if not self.drawing_area.selection_start:
            return
        start_x, start_y = self.drawing_area.selection_start
        self.drawing_area.selection_end = (start_x + offset_x, start_y + offset_y)
        
        if self.current_tool == 'area':
             w = offset_x
             h = offset_y
             self.drawing_area.temp_rect = (start_x, start_y, w, h)
        else:
             self.update_selection_from_drag()
             
        self.drawing_area.queue_draw()

    def on_drag_end(self, gesture, offset_x, offset_y):
         # Also fires for a plain click, which is when a link should open
         link, self._pressed_link = self._pressed_link, None
         if link and offset_x ** 2 + offset_y ** 2 < 5 ** 2:
             self._open_link(link)
             return
         if not self.drawing_area.selection_start:
            return
         self.on_drag_update(gesture, offset_x, offset_y)
         
         if self.current_tool in ['highlight', 'underline'] and self.drawing_area.selected_region:
             self.create_annotation_from_selection(self.current_tool)
             return
             
         if self.current_tool == 'area':
             self.create_area_annotation()
             self.drawing_area.temp_rect = None
             self.drawing_area.queue_draw()
             return

         if self.drawing_area.selected_region:
             self.show_popover_for_selection()

    def create_area_annotation(self):
        if not self.drawing_area.temp_rect: return
        
        x, y, w, h = self.drawing_area.temp_rect
        
        if w < 0:
            x += w
            w = -w
        if h < 0:
            y += h
            h = -h
            
        if w < 5 or h < 5: return 
        
        pdf_x = x / self.scale
        pdf_y = y / self.scale
        pdf_w = w / self.scale
        pdf_h = h / self.scale
        
        rects = [(pdf_x, pdf_y, pdf_w, pdf_h)]
        
        color = self.store.default_area_color + (0.4,)
        
        ann = Annotation.create(type='square', page_index=self.page_number, rects=rects, color=color)
        self.store.add(ann)
        
        self.drawing_area.selected_annotation = ann
        self.drawing_area.queue_draw()

    def update_selection_from_drag(self):
        if not self.drawing_area.selection_start: return
        
        x1, y1 = self.drawing_area.selection_start
        x2, y2 = self.drawing_area.selection_end
        
        rx, ry = min(x1, x2), min(y1, y2)
        rw, rh = abs(x1 - x2), abs(y1 - y2)
        
        pdf_scale = 1.0 / self.scale
        rect = Poppler.Rectangle()
        rect.x1, rect.y1 = rx * pdf_scale, ry * pdf_scale
        rect.x2, rect.y2 = (rx + rw) * pdf_scale, (ry + rh) * pdf_scale
        
        self.drawing_area.selected_region = self.page.get_selected_region(
            self.scale, Poppler.SelectionStyle.GLYPH, rect
        )

    def setup_popover(self):
        self.popover = Gtk.Popover()
        self.popover.set_parent(self.drawing_area) 
        
        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=5)
        box.set_margin_top(5)
        box.set_margin_bottom(5)
        box.set_margin_start(5)
        box.set_margin_end(5)
        
        btn_copy = Gtk.Button(icon_name="edit-copy-symbolic")
        btn_copy.set_tooltip_text("Copy Text")
        btn_copy.connect("clicked", self.on_copy_clicked)

        btn_highlight = Gtk.Button(icon_name="document-edit-symbolic") 
        btn_highlight.set_tooltip_text("Highlight")
        btn_highlight.connect("clicked", self.on_highlight_clicked)
        
        btn_underline = Gtk.Button(icon_name="format-text-underline-symbolic")
        btn_underline.set_tooltip_text("Underline")
        btn_underline.connect("clicked", self.on_underline_clicked)
        
        btn_text = Gtk.Button(icon_name="insert-text-symbolic")
        btn_text.connect("clicked", self.on_text_clicked)
        
        self._annotate_buttons = (btn_highlight, btn_underline, btn_text)

        box.append(btn_copy)
        box.append(btn_highlight)
        box.append(btn_underline)
        box.append(btn_text)
        self.popover.set_child(box)

        popover_key = Gtk.EventControllerKey()
        popover_key.connect("key-pressed", self._on_popover_key_pressed)
        self.popover.add_controller(popover_key)

    def activate_tool(self, tool_name):
        self.current_tool = tool_name
        
        if tool_name == 'text':
            cursor = Gdk.Cursor.new_from_name("text", None)
            self.set_cursor(cursor)
        elif tool_name in ('highlight', 'underline'):
            cursor = Gdk.Cursor.new_from_name("text", None)
            self.set_cursor(cursor)
        elif tool_name == 'area':
            cursor = Gdk.Cursor.new_from_name("crosshair", None)
            self.set_cursor(cursor)
        else:
            self.set_cursor(None)

    def _open_color_dialog(self):
        ann = self.drawing_area.selected_annotation
        if not ann:
            return

        dialog = Gtk.ColorDialog()
        dialog.set_title("Pick a Color")
        dialog.set_with_alpha(False)

        r, g, b, a = ann.color
        initial = Gdk.RGBA()
        initial.red, initial.green, initial.blue, initial.alpha = r, g, b, 1.0

        window = self.get_root()
        dialog.choose_rgba(window, initial, None, self._on_color_dialog_finish)

    def _on_color_dialog_finish(self, dialog, result):
        try:
            rgba = dialog.choose_rgba_finish(result)
        except GLib.Error:
            return  

        ann = self.drawing_area.selected_annotation
        if not ann:
            return

        new_color = (rgba.red, rgba.green, rgba.blue, ann.color[3])
        if ann.color == new_color:
            return

        self.store.record_color_change(ann.id, ann.color)
        ann.color = new_color

        if ann.type == 'highlight':
            self.store.default_highlight_color = (rgba.red, rgba.green, rgba.blue)
        elif ann.type == 'underline':
            self.store.default_underline_color = (rgba.red, rgba.green, rgba.blue)
        elif ann.type == 'square':
            self.store.default_area_color = (rgba.red, rgba.green, rgba.blue)

        self.store.is_dirty = True
        self.drawing_area.queue_draw()

    def on_copy_clicked(self, btn):
        self.copy_selected_text()
        self.popover.popdown()

    def _on_popover_key_pressed(self, controller, keyval, keycode, state):
        ctrl = state & Gdk.ModifierType.CONTROL_MASK
        if ctrl and keyval == Gdk.KEY_c:
            self.copy_selected_text()
            self.popover.popdown()
            return True
        return False

    def on_highlight_clicked(self, btn):
        self.create_annotation_from_selection('highlight')
        self.popover.popdown()

    def on_underline_clicked(self, btn):
        self.create_annotation_from_selection('underline')
        self.popover.popdown()
        
    def on_text_clicked(self, btn):
        self.popover.popdown()
        self.create_text_annotation_at_selection()
        
    def create_text_annotation_at_click(self, x, y):
        pdf_x = x / self.scale
        pdf_y = y / self.scale
        
        rects = [(pdf_x, pdf_y, 100, 20)] 
        
        ann = Annotation.create(type='text', page_index=self.page_number, rects=rects)
        ann.content = ""
        ann.style = "standard"
        fit_text_box(ann)
        
        self.store.add(ann)
        
        self.drawing_area.selected_annotation = ann
        self.drawing_area.queue_draw()
        self.open_text_editor(ann)

    def create_text_annotation_at_selection(self):
        if not self.drawing_area.selected_region: return
        
        x, y = self.drawing_area.selection_start
        
        pdf_x = x / self.scale
        pdf_y = y / self.scale
        
        rects = [(pdf_x, pdf_y, 100, 20)] 
        
        ann = Annotation.create(type='text', page_index=self.page_number, rects=rects)
        ann.content = ""
        ann.style = "standard"
        fit_text_box(ann)
        
        self.store.add(ann)
        
        # Clear selection
        self.drawing_area.selected_region = None
        # Typing goes to the selected annotation
        self.drawing_area.selected_annotation = ann
        self.drawing_area.queue_draw()
        self.open_text_editor(ann)

    def show_popover_for_selection(self):
        if not self.drawing_area.selected_region: return
        region = self.drawing_area.selected_region
        num_rects = region.num_rectangles()
        if num_rects == 0: return
        
        min_x, min_y = float('inf'), float('inf')
        max_x, max_y = float('-inf'), float('-inf')
        for i in range(num_rects):
            r = region.get_rectangle(i)
            min_x = min(min_x, r.x)
            min_y = min(min_y, r.y)
            max_x = max(max_x, r.x + r.width)
            max_y = max(max_y, r.y + r.height)
            
        rect = Gdk.Rectangle()
        rect.x = int(min_x)
        rect.y = int(min_y)
        rect.width = int(max_x - min_x)
        rect.height = int(max_y - min_y)
        
        for button in self._annotate_buttons:
            button.set_sensitive(not self.store.read_only)

        self.popover.set_pointing_to(rect)
        self.popover.popup()

    def create_annotation_from_selection(self, type):
        if not self.drawing_area.selected_region: return
        rects = []
        region = self.drawing_area.selected_region
        scale_factor = 1.0 / self.scale
        for i in range(region.num_rectangles()):
            r = region.get_rectangle(i)
            rects.append((r.x * scale_factor, r.y * scale_factor, r.width * scale_factor, r.height * scale_factor))
            
        # Use sticky defaults
        if type == 'highlight':
            color = self.store.default_highlight_color + (0.4,) 
        elif type == 'underline':
            color = self.store.default_underline_color + (1.0,) 
        else:
            color = (1, 0, 0, 1) 

        ann = Annotation.create(type=type, page_index=self.page_number, rects=rects, color=color)
        self.store.add(ann)
        
        self.drawing_area.selected_region = None
        self.drawing_area.queue_draw()

    def annotate_selection(self, type):
        """Annotate the current text selection, if any. Returns True if done."""
        region = self.drawing_area.selected_region
        if self.store.read_only or not region or region.num_rectangles() == 0:
            return False
        self.popover.popdown()
        self.create_annotation_from_selection(type)
        return True

    def _get_pdf_view(self):
        p = self.get_parent()
        while p:
            from inlinea.ui.pdf_view import PDFView
            if isinstance(p, PDFView):
                return p
            p = p.get_parent()
        return None

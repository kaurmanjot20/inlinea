import cairo
import logging
import math
import time
import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Pango', '1.0')
gi.require_version('PangoCairo', '1.0')
from gi.repository import Gtk, Gdk, Pango, PangoCairo

from inlinea.document import image_render
from inlinea.document.engine import dispatch_render_job, RenderContext, RenderPriority
from inlinea.ui.page_tint import paint_tint, photo_rects, tint_rgb
from inlinea.document.text_render import draw_text, fit_text_box, measuring_layout, text_layout

log = logging.getLogger(__name__)


class PDFDrawingArea(Gtk.DrawingArea):
    def __init__(self, page, scale, store, uri: str, page_index: int):
        super().__init__()
        self.page = page
        self.context = RenderContext(scale=scale)
        self.store = store
        self.uri = uri
        self.page_index = page_index
        self.surface = None
        self._render_token = None
        
        self.set_focusable(True) 
        self.set_can_target(True) 
        self.set_draw_func(self.on_draw)
        
        # Selection State
        self.selection_start = None # (x, y) widget coords
        self.selection_end = None
        self.selected_region = None # Poppler.Region
        self.temp_rect = None # (x, y, w, h) for area creation
        
        self._editing_ann = None  # the note being typed into
        self._typing = None  # the undo step further keys can join
        self._selected_annotation = None
        
        # Handle Resize State
        self._resizing_handle = None # 'start', 'end', 'move', 'nw', 'ne', 'sw', 'se'
        self._resize_start_pos = None  
        self.handle_radius = 12  
        self._old_rects = None  # Store original rects for undo
        self._old_rotation = None  # an image's turn before it was dragged
        self._turn_handle_below = False  # fixed while an image is being turned

        # Where the pointer is while a pasted image is waiting to be placed
        self.ghost = None
        # An image from another page being dragged over this one: (image, centre in pixels)
        self.carried = None
        self._carry_target = None  # the page an image being dragged would land on
        self._carried_away = None  # the image being dragged off this page
        
        self.editing_mode = False
        self.cursor_position = 0
        self.text_selection_anchor = None
        self.caret_visible = True
        self._caret_timer = 0
        
        self.pdf_links = []
        self.hovered_link = None
        
        from gi.repository import GLib
        GLib.idle_add(self._extract_links)
        
        motion = Gtk.EventControllerMotion()
        motion.connect("motion", self._on_motion)
        motion.connect("leave", self._on_leave)
        self.add_controller(motion)

        # Key controller for text input
        self.key_ctrl = Gtk.EventControllerKey()
        self.key_ctrl.connect("key-pressed", self.on_key_pressed)
        self.add_controller(self.key_ctrl)
        
        # IM Context for text input (handles Unicode etc.)
        self.im_context = Gtk.IMContextSimple()
        self.im_context.set_client_widget(self)
        self.im_context.connect("commit", self.on_im_commit)
        self.key_ctrl.set_im_context(self.im_context)
        
        self.queue_draw()
        
    @property
    def selected_annotation(self):
        return self._selected_annotation

    @selected_annotation.setter
    def selected_annotation(self, ann):
        self._selected_annotation = ann
        # Selecting something else ends typing, however it was done
        if self._editing_ann is not None and ann is not self._editing_ann:
            self.set_editing_mode(False)

    def update_scale(self, scale):
        if self.context.scale != scale:
            if self._render_token:
                self._render_token[0] = True
                self._render_token = None
            
            # Temporary Upscaling During Zoom: Keep old surface but upgrade context
            self.context = RenderContext(scale=scale)
            # self.surface = None  <-- DO NOT set to None (Crucial for progressive zoom)
            self.queue_draw()

    def _extract_links(self):
        from inlinea.utils.links import extract_embedded_links, extract_text_links
        self.pdf_links.extend(extract_embedded_links(self.page))
        self.pdf_links.extend(extract_text_links(self.page))
        if self.pdf_links:
            self.queue_draw()
        return False

    def _pending_image(self):
        view = self.get_ancestor(Gtk.ScrolledWindow)  # the PDFView
        return getattr(view, 'pending_image', None)

    def _on_motion(self, controller, x, y):
        if self._pending_image() is not None:
            self.ghost = (x, y)
            self.queue_draw()
        if self.pdf_links:
            pdf_x = x / self.context.scale
            pdf_y = y / self.context.scale
            
            new_hover = None
            for link in self.pdf_links:
                for r in link['rects']:
                    if r[0] <= pdf_x <= r[0] + r[2] and r[1] <= pdf_y <= r[1] + r[3]:
                        new_hover = link
                        break
                if new_hover:
                    break
                    
            if new_hover != self.hovered_link:
                self.hovered_link = new_hover
                if self.hovered_link:
                    self.set_cursor(Gdk.Cursor.new_from_name("pointer", None))
                    self.set_tooltip_text(self.hovered_link['uri'])
                else:
                    self.set_cursor(None)
                    self.set_tooltip_text("")
                self.queue_draw()

    def _on_leave(self, controller):
        if self.ghost is not None:
            self.ghost = None
            self.queue_draw()
        if self.hovered_link:
            self.hovered_link = None
            self.set_cursor(None)
            self.set_tooltip_text("")
            self.queue_draw()

    def get_handle_positions(self):
        ann = self.selected_annotation
        if not ann or not ann.rects:
            return None, None
            
        if ann.type == 'text':
            if not ann.rects: return None, None
            r = ann.rects[0]
            x, y, w, h = r
            start_x = x * self.context.scale
            start_y = y * self.context.scale
            end_x = (x + w) * self.context.scale
            end_y = (y + h) * self.context.scale
            return (start_x, start_y), (end_x, end_y)
            
        if ann.type == 'square':
            if not ann.rects: return None, None
            r = ann.rects[0]
            x, y, w, h = r
            
            # TL
            start_x = x * self.context.scale
            start_y = y * self.context.scale
            
            # BR
            end_x = (x + w) * self.context.scale
            end_y = (y + h) * self.context.scale
            
            return (start_x, start_y), (end_x, end_y)
        
        first_rect = ann.rects[0]
        last_rect = ann.rects[-1]
        
        # Start handle: Top-left of first rect
        start_x = first_rect[0] * self.context.scale
        start_y = first_rect[1] * self.context.scale
        
        # End handle: Bottom-right of last rect
        end_x = (last_rect[0] + last_rect[2]) * self.context.scale
        end_y = (last_rect[1] + last_rect[3]) * self.context.scale
        
        return (start_x, start_y), (end_x, end_y)

    # ---- Pasted images: four corners to resize and a handle above to turn ----

    ROTATE_OFFSET = 28  # how far above the top edge the turn handle sits, in pixels
    IMAGE_HANDLE_RADIUS = 10
    MIN_IMAGE_SIZE = 12  # page units

    def _turn_handle_spot(self, ann, below):
        scale = self.context.scale
        x, y, w, h = (v * scale for v in ann.rects[0])
        cx, cy = x + w / 2, y + h / 2
        reach = h / 2 + self.ROTATE_OFFSET
        return image_render.rotate_point(cx, cy + (reach if below else -reach),
                                         cx, cy, ann.rotation)

    def _turn_handle_is_below(self, ann):
        """The turn handle sits above the picture, unless that is off the page
        (where it can't be seen or grabbed): then it goes on the other side."""
        if self._resizing_handle == 'img-rot':
            return self._turn_handle_below  # don't jump while it is being dragged
        width, height = self.get_width(), self.get_height()
        margin = self.IMAGE_HANDLE_RADIUS

        def visible(spot):
            return margin <= spot[0] <= width - margin and margin <= spot[1] <= height - margin

        if not width or not height or visible(self._turn_handle_spot(ann, False)):
            return False
        return visible(self._turn_handle_spot(ann, True))

    def image_handles(self, ann):
        """Where an image's handles are, in widget coordinates, by name."""
        scale = self.context.scale
        x, y, w, h = (v * scale for v in ann.rects[0])
        cx, cy = x + w / 2, y + h / 2
        corners = {'nw': (-w / 2, -h / 2), 'ne': (w / 2, -h / 2),
                   'se': (w / 2, h / 2), 'sw': (-w / 2, h / 2)}
        handles = {name: image_render.rotate_point(cx + dx, cy + dy, cx, cy, ann.rotation)
                   for name, (dx, dy) in corners.items()}
        handles['rot'] = self._turn_handle_spot(ann, self._turn_handle_is_below(ann))
        return handles

    def _image_handle_at(self, x, y):
        ann = self.selected_annotation
        if not ann or ann.type != 'image' or not ann.rects:
            return None
        for name, (hx, hy) in self.image_handles(ann).items():
            if ((x - hx) ** 2 + (y - hy) ** 2) ** 0.5 <= self.IMAGE_HANDLE_RADIUS * 1.5:
                return name
        return None

    def _image_drag_begin(self, ann, x, y):
        name = self._image_handle_at(x, y)
        scale = self.context.scale
        if name is None and not image_render.contains(
                ann.rects[0], ann.rotation, x / scale, y / scale):
            return False
        if name == 'rot':
            self._turn_handle_below = self._turn_handle_is_below(ann)
        self._resizing_handle = 'move' if name is None else f'img-{name}'
        self._resize_start_pos = (x, y)
        self._old_rects = list(ann.rects)
        self._old_rotation = ann.rotation
        cursor = {None: 'move', 'rot': 'grabbing'}.get(name, f'{name}-resize')
        self.set_cursor(Gdk.Cursor.new_from_name(cursor, None))
        return True

    def _page_under(self, x, y):
        """(page view, x, y on it) for the page, other than this one, that
        a point of this page's widget lies over, or None."""
        view = self.get_ancestor(Gtk.ScrolledWindow)  # the PDFView
        for container in getattr(view, '_active_containers', {}).values():
            page = container.page_view
            if page is None or page.drawing_area is self:
                continue
            point = self.translate_coordinates(page.drawing_area, x, y)
            if point and 0 <= point[0] <= page.drawing_area.get_width() \
                    and 0 <= point[1] <= page.drawing_area.get_height():
                return page, point[0], point[1]
        return None

    def _carry_over_pages(self):
        """While an image is dragged, show it on whichever other page its
        centre is over (this page can't draw outside itself)."""
        ann = self.selected_annotation
        scale = self.context.scale
        x, y, w, h = ann.rects[0]
        target = self._page_under((x + w / 2) * scale, (y + h / 2) * scale)

        previous = self._carry_target
        if previous is not None and (target is None or previous[0] is not target[0]):
            previous[0].drawing_area.carried = None
            previous[0].drawing_area.queue_draw()
        self._carry_target = target
        self._carried_away = ann if target else None
        if target:
            page, px, py = target
            page.drawing_area.carried = (ann, (px, py))
            page.drawing_area.queue_draw()

    def _finish_carry(self, ann):
        """Drop the dragged image on the other page. True if it moved there."""
        page, px, py = self._carry_target
        area = page.drawing_area
        area.carried = None
        page_w, page_h = page.page.get_size()
        w, h = ann.rects[0][2:]
        left = min(max(px / page.scale - w / 2, 0), max(page_w - w, 0))
        top = min(max(py / page.scale - h / 2, 0), max(page_h - h, 0))
        # Back where it was on this page, as the undo step restores it
        ann.rects = list(self._old_rects)
        moved = self.store.move_to_page(ann, page.page_number, [(left, top, w, h)])
        if moved is None:
            return False
        self.selected_annotation = None
        area.selected_annotation = moved
        area.queue_draw()
        area.grab_focus()
        return True

    def _image_drag_update(self, cur_x, cur_y):
        ann = self.selected_annotation
        scale = self.context.scale
        px, py = cur_x / scale, cur_y / scale
        x, y, w, h = self._old_rects[0]
        cx, cy = x + w / 2, y + h / 2
        handle = self._resizing_handle[len('img-'):]

        if handle == 'rot':
            # With the handle straight above (or below) the centre, there is no turn
            angle = math.degrees(math.atan2(py - cy, px - cx)) + (-90 if self._turn_handle_below else 90)
            angle = (angle + 180) % 360 - 180
            nearest = round(angle / 15) * 15
            ann.rotation = nearest if abs(angle - nearest) < 4 else angle
            self.queue_draw()
            return

        # Keep the opposite corner still, and follow the pointer with this one
        # in the image's own (turned) frame, so the proportions stay
        sx = 1 if 'e' in handle else -1
        sy = 1 if 's' in handle else -1
        turn = self._old_rotation
        ax, ay = image_render.rotate_point(cx - sx * w / 2, cy - sy * h / 2, cx, cy, turn)
        lx, ly = image_render.rotate_point(px, py, ax, ay, -turn)
        factor = max((lx - ax) * sx / w, (ly - ay) * sy / h,
                     self.MIN_IMAGE_SIZE / min(w, h))
        new_w, new_h = w * factor, h * factor
        ncx, ncy = image_render.rotate_point(
            ax + sx * new_w / 2, ay + sy * new_h / 2, ax, ay, turn)
        ann.rects = [(ncx - new_w / 2, ncy - new_h / 2, new_w, new_h)]
        self.queue_draw()

    def is_point_on_handle(self, x, y):
        if self._image_handle_at(x, y):
            return True
        start, end = self.get_handle_positions()
        if not start:
            return False
            
        threshold = self.handle_radius * 2
        dist_start = ((x - start[0])**2 + (y - start[1])**2)**0.5
        dist_end = ((x - end[0])**2 + (y - end[1])**2)**0.5
        
        return dist_start < threshold or dist_end < threshold

    def _is_point_on_square_handle(self, x, y):
         ann = self.selected_annotation
         if not ann or ann.type != 'square' or not ann.rects: return False
         
         r = ann.rects[0]
         rect_x = r[0] * self.context.scale
         rect_y = r[1] * self.context.scale
         rect_w = r[2] * self.context.scale
         rect_h = r[3] * self.context.scale
         
         threshold = 10 # 5 radius * 2
         
         # Check 4 corners
         corners = [
             (rect_x, rect_y),
             (rect_x + rect_w, rect_y),
             (rect_x, rect_y + rect_h),
             (rect_x + rect_w, rect_y + rect_h)
         ]
         
         for cx, cy in corners:
             if ((x - cx)**2 + (y - cy)**2)**0.5 < threshold:
                 return True
         return False



    def handle_drag_begin(self, start_x, start_y):
        if not self.selected_annotation:
            return False
        
        ann = self.selected_annotation
        if ann.type == 'image':
            return self._image_drag_begin(ann, start_x, start_y)
        start_handle, end_handle = self.get_handle_positions()
        threshold = self.handle_radius * 2

        # ---- TYPE-SPECIFIC CORNER HANDLES (must come first) ----
        # For square and text annotations, match the named corner/edge handles
        # BEFORE the generic start/end handler, since TL/BR positions overlap.

        if start_handle and ann.type == 'square':
            r = ann.rects[0]
            x = r[0] * self.context.scale
            y = r[1] * self.context.scale
            w = r[2] * self.context.scale
            h = r[3] * self.context.scale
            
            handles = [
                ('nw', x, y),
                ('ne', x + w, y),
                ('sw', x, y + h),
                ('se', x + w, y + h)
            ]
            
            for name, hx, hy in handles:
                dist = ((start_x - hx)**2 + (start_y - hy)**2)**0.5
                if dist < threshold:
                    self._resizing_handle = name
                    self._resize_start_pos = (start_x, start_y)
                    self._old_rects = list(ann.rects)
                    if name == 'nw': self._anchor_pdf = (r[0]+r[2], r[1]+r[3])
                    elif name == 'ne': self._anchor_pdf = (r[0], r[1]+r[3])
                    elif name == 'sw': self._anchor_pdf = (r[0]+r[2], r[1])
                    elif name == 'se': self._anchor_pdf = (r[0], r[1])
                    
                    cursor_name = f"{name}-resize"
                    cursor = Gdk.Cursor.new_from_name(cursor_name, None)
                    self.set_cursor(cursor)
                    return True

        if start_handle and ann.type == 'text':
            r = ann.rects[0]
            x = r[0] * self.context.scale
            y = r[1] * self.context.scale
            w = r[2] * self.context.scale
            h = r[3] * self.context.scale
            
            handles = [
                ('nw', x, y), ('ne', x + w, y),
                ('sw', x, y + h), ('se', x + w, y + h),
                ('n', x + w/2, y), ('s', x + w/2, y + h),
                ('w', x, y + h/2), ('e', x + w, y + h/2)
            ]
            
            for name, hx, hy in handles:
                dist = ((start_x - hx)**2 + (start_y - hy)**2)**0.5
                if dist < threshold:
                    self._resizing_handle = name
                    self._resize_start_pos = (start_x, start_y)
                    self._old_rects = list(ann.rects)
                    if name == 'nw': self._anchor_pdf = (r[0]+r[2], r[1]+r[3])
                    elif name == 'ne': self._anchor_pdf = (r[0], r[1]+r[3])
                    elif name == 'sw': self._anchor_pdf = (r[0]+r[2], r[1])
                    elif name == 'se': self._anchor_pdf = (r[0], r[1])
                    elif name == 'n': self._anchor_pdf = (0, r[1]+r[3])
                    elif name == 's': self._anchor_pdf = (0, r[1])
                    elif name == 'w': self._anchor_pdf = (r[0]+r[2], 0)
                    elif name == 'e': self._anchor_pdf = (r[0], 0)
                    
                    cursor_name = f"{name}-resize"
                    if name in ['n', 's']: cursor_name = 'ns-resize'
                    elif name in ['e', 'w']: cursor_name = 'ew-resize'
                    
                    cursor = Gdk.Cursor.new_from_name(cursor_name, None)
                    self.set_cursor(cursor)
                    return True

        # ---- GENERIC START/END HANDLES (highlight/underline text regions) ----
        if start_handle and ann.type in ('highlight', 'underline'):
            dist_start = ((start_x - start_handle[0])**2 + (start_y - start_handle[1])**2)**0.5
            dist_end = ((start_x - end_handle[0])**2 + (start_y - end_handle[1])**2)**0.5
            
            if dist_start < threshold:
                self._resizing_handle = 'start'
                self._resize_start_pos = (start_x, start_y)
                self._old_rects = list(self.selected_annotation.rects) if self.selected_annotation.rects else []
                if self.selected_annotation.rects:
                    last_r = self.selected_annotation.rects[-1]
                    self._anchor_pdf = (last_r[0] + last_r[2], last_r[1] + last_r[3]/2.0)
                cursor = Gdk.Cursor.new_from_name("w-resize", None)
                self.set_cursor(cursor)
                return True
    
            elif dist_end < threshold:
                self._resizing_handle = 'end'
                self._resize_start_pos = (start_x, start_y)
                self._old_rects = list(self.selected_annotation.rects) if self.selected_annotation.rects else []
                if self.selected_annotation.rects:
                    first_r = self.selected_annotation.rects[0]
                    self._anchor_pdf = (first_r[0], first_r[1] + first_r[3]/2.0)
                cursor = Gdk.Cursor.new_from_name("e-resize", None)
                self.set_cursor(cursor)
                return True

        # Check for MOVE (drag body)
        pdf_x = start_x / self.context.scale
        pdf_y = start_y / self.context.scale
        for r in ann.rects:
            if r[0] <= pdf_x <= r[0] + r[2] and r[1] <= pdf_y <= r[1] + r[3]:
                if self.editing_mode and ann.type == 'text':
                    self._resizing_handle = 'text_select'
                    self._resize_start_pos = (start_x, start_y)
                    self.set_cursor_from_click(start_x, start_y, keep_selection=False)
                    self.text_selection_anchor = self.cursor_position
                    cursor = Gdk.Cursor.new_from_name("text", None)
                    self.set_cursor(cursor)
                    return True
                
                self._resizing_handle = 'move'
                self._resize_start_pos = (start_x, start_y)
                self._old_rects = list(ann.rects) if ann.rects else []
                cursor = Gdk.Cursor.new_from_name("move", None)
                self.set_cursor(cursor)
                return True
                
        return False

            
    def handle_drag_update(self, offset_x, offset_y):
        if not self._resizing_handle or not self.selected_annotation:
            return
        
        # Current cursor position in widget coords
        start_x, start_y = self._resize_start_pos
        cur_x = start_x + offset_x
        cur_y = start_y + offset_y

        if self._resizing_handle == 'text_select':
            self.set_cursor_from_click(cur_x, cur_y, keep_selection=True)
            return

        # Convert to PDF coords
        pdf_x = cur_x / self.context.scale
        pdf_y = cur_y / self.context.scale

        # HANDLE MOVE
        if self._resizing_handle == 'move':
            drag_dist = (offset_x**2 + offset_y**2)**0.5
            if drag_dist < 5.0:
                 return

            dx = offset_x / self.context.scale
            dy = offset_y / self.context.scale

            new_rects = []
            for r in self._old_rects:
                new_rects.append((r[0] + dx, r[1] + dy, r[2], r[3]))

            self.selected_annotation.rects = new_rects
            if self.selected_annotation.type == 'image':
                self._carry_over_pages()
            self.queue_draw()
            return

        if self._resizing_handle.startswith('img-'):
            self._image_drag_update(cur_x, cur_y)
            return

        # HANDLE SQUARE OR TEXT RESIZE
        if self.selected_annotation.type in ('square', 'text'):
             r = self._old_rects[0]
             anchor_x, anchor_y = self._anchor_pdf
             
             if self._resizing_handle in ('nw', 'ne', 'sw', 'se'):
                 new_x = min(anchor_x, pdf_x)
                 new_y = min(anchor_y, pdf_y)
                 new_w = abs(anchor_x - pdf_x)
                 new_h = abs(anchor_y - pdf_y)
             elif self._resizing_handle in ('n', 's'):
                 new_x = r[0]
                 new_w = r[2]
                 new_y = min(anchor_y, pdf_y)
                 new_h = abs(anchor_y - pdf_y)
             elif self._resizing_handle in ('e', 'w'):
                 new_y = r[1]
                 new_h = r[3]
                 new_x = min(anchor_x, pdf_x)
                 new_w = abs(anchor_x - pdf_x)
             else:
                 new_x, new_y, new_w, new_h = r
                 
             # Enforce minimum size for text
             if self.selected_annotation.type == 'text':
                 if new_w < 20: new_w = 20
                 if new_h < 10: new_h = 10
                 # Recompute x/y if clamped and dragging left/top
                 if self._resizing_handle in ('nw', 'sw', 'w') and new_w == 20:
                     new_x = anchor_x - 20
                 if self._resizing_handle in ('nw', 'ne', 'n') and new_h == 10:
                     new_y = anchor_y - 10
                     
             self.selected_annotation.rects = [(new_x, new_y, new_w, new_h)]
             if self.selected_annotation.type == 'text':
                 self._refit(self.selected_annotation, "keep")
             self.queue_draw()
             return

        anchor_x, anchor_y = self._anchor_pdf

        if self._resizing_handle == 'end':
            # End handle cannot move before the Start handle (anchor)
            if pdf_y < anchor_y - 5.0: # Prevent jumping to previous lines
                pdf_y = anchor_y
                pdf_x = anchor_x
            elif abs(pdf_y - anchor_y) <= 5.0 and pdf_x < anchor_x:
                pdf_x = anchor_x
                
        elif self._resizing_handle == 'start':
            # Start handle cannot move after the End handle (anchor)
            if pdf_y > anchor_y + 5.0: # Prevent jumping to next lines
                pdf_y = anchor_y
                pdf_x = anchor_x
            elif abs(pdf_y - anchor_y) <= 5.0 and pdf_x > anchor_x:
                pdf_x = anchor_x

        # Create geometric selection rectangle from anchor to clamped cursor
        from gi.repository import Poppler
        
        rect = Poppler.Rectangle()
        rect.x1 = min(pdf_x, anchor_x)
        rect.y1 = min(pdf_y, anchor_y)
        rect.x2 = max(pdf_x, anchor_x)
        rect.y2 = max(pdf_y, anchor_y)
        
        
        # Get text selection region from Poppler
        try:
            region = self.page.get_selected_region(
                1.0, Poppler.SelectionStyle.GLYPH, rect
            )
            
            # Convert region to rects for annotation
            if region and region.num_rectangles() > 0:
                new_rects = []
                for i in range(region.num_rectangles()):
                    r = region.get_rectangle(i)
                    # cairo.RectangleInt uses x, y, width, height
                    new_rects.append((
                        r.x, r.y, r.width, r.height
                    ))
                self.selected_annotation.rects = new_rects
            else:
                pass  # No selected text in region
        except Exception:
            log.warning("Could not resize the annotation", exc_info=True)
        self.queue_draw()

    def handle_drag_end(self, offset_x, offset_y):
        carry, self._carry_target = self._carry_target, None
        self._carried_away = None
        if carry is not None:
            carry[0].drawing_area.carried = None
            carry[0].drawing_area.queue_draw()
            ann = self.selected_annotation
            self._carry_target = carry
            if (self._resizing_handle == 'move' and ann is not None and ann.type == 'image'
                    and self._old_rects and self._finish_carry(ann)):
                self._carry_target = None
                self._old_rects = None
                self._old_rotation = None
                self._resizing_handle = None
                self._resize_start_pos = None
                self.set_cursor(None)
                self.queue_draw()
                return
            self._carry_target = None

        if self._resizing_handle and self.selected_annotation and self._old_rects:
            # Only record if something actually changed
            if self.selected_annotation.rects != self._old_rects:
                if self.selected_annotation.type == 'text' and self._resizing_handle != 'move':
                    self._refit(self.selected_annotation)
                self.store.record_modify(self.selected_annotation.id, self._old_rects)
            if (self._old_rotation is not None
                    and self.selected_annotation.rotation != self._old_rotation):
                self.store.record_rotation(self.selected_annotation.id, self._old_rotation)

        self._old_rotation = None
        self._resizing_handle = None
        self._resize_start_pos = None
        self._anchor_pdf = None
        self._old_rects = None
        # Reset cursor to default
        self.set_cursor(None)

    def _on_render_finished(self, surface, context: RenderContext):
        is_exact = (context == self.context)
        is_fast = (context.scale == self.context.scale * 0.5)

        if not (is_exact or is_fast):
            return
            
        # Prevent old fast render from wiping out the finished exact render if they return out of order
        if is_fast and hasattr(self, 'surface_context') and self.surface_context == self.context:
            return

        self.surface = surface
        self.surface_context = context
        if is_exact:
            self._render_token = None
            
        if self.surface:
            self.queue_draw()

    def _paint_page_tint(self, c):
        view = self.get_ancestor(Gtk.ScrolledWindow)  # the PDFView
        colour = tint_rgb(getattr(view, 'page_tint', 'original'))
        if colour is None:
            return
        width, height = self.page.get_size()
        scale = self.context.scale
        paint_tint(c, colour, width * scale, height * scale, scale,
                   photo_rects(self.uri, self.page_index))

    def _draw_search_matches(self, c):
        view = self.get_ancestor(Gtk.ScrolledWindow)  # the PDFView
        search = getattr(view, 'search', None)
        if not search:
            return
        scale = self.context.scale
        for i, (x, y, w, h) in enumerate(search.matches.get(self.page_index, ())):
            if search.current == (self.page_index, i):
                c.set_source_rgba(1.0, 0.55, 0.0, 0.6)  # orange
            else:
                c.set_source_rgba(1.0, 0.9, 0.0, 0.35)
            c.rectangle(x * scale, y * scale, w * scale, h * scale)
            c.fill()

    def on_draw(self, area, c, width, height):
        # 1. Draw Cached Surface (with temp scaling if outdated)
        if self.surface is not None:
            c.save()
            if hasattr(self, 'surface_context') and self.surface_context.scale != self.context.scale:
                ratio = self.context.scale / self.surface_context.scale
                c.scale(ratio, ratio)
            c.set_source_surface(self.surface, 0, 0)
            c.paint()
            c.restore()
        else:
            c.set_source_rgb(1.0, 1.0, 1.0)
            c.paint()

        # Tint before annotations are drawn, so their colours are unchanged
        self._paint_page_tint(c)
            
        # 2. Check if a high-res queue needs to be requested
        if self.surface is None or not hasattr(self, 'surface_context') or self.surface_context != self.context:
            if not self._render_token:
                self._render_token = [False]
                
                # Progressive Rendering Phase 1: Fast 0.5x Scale
                if self.surface is None:
                    fast_ctx = RenderContext(scale=self.context.scale * 0.5, rotation=self.context.rotation)
                    dispatch_render_job(
                        self.uri, self.page_index, fast_ctx, 
                        RenderPriority.PRELOAD, self._on_render_finished, self._render_token
                    )
                
                # Progressive Rendering Phase 2: High priority exact render
                dispatch_render_job(
                    self.uri, self.page_index, self.context, 
                    RenderPriority.VISIBLE, self._on_render_finished, self._render_token
                )
            return
            
        if self.store:
            annotations = self.store.get_for_page(self.page_index)


            highlight_anns = [a for a in annotations if a.type in ('highlight', 'square')]
            other_anns = [a for a in annotations if a.type not in ('highlight', 'square')]

            if highlight_anns:
                c.save()
                c.scale(self.context.scale, self.context.scale)
                c.set_operator(cairo.Operator.MULTIPLY)
                for ann in highlight_anns:
                    
                    r, g, b, _ = ann.color
                    c.set_source_rgba(r, g, b, 1.0)
                    
                    for rect in ann.rects:
                        x, y, w, h = rect
                        c.rectangle(x, y, w, h)
                        c.fill()
                c.restore()

            # Pass for others (Over)
            c.save()
            c.scale(self.context.scale, self.context.scale) 
            
            for ann in other_anns:
                r, g, b, a = ann.color
                c.set_source_rgba(r, g, b, a)
                
                if ann.type == 'underline':
                    c.set_line_width(2.5)
                    for rect in ann.rects:
                        x, y, w, h = rect
                        c.move_to(x, y + h)
                        c.line_to(x + w, y + h)
                        c.stroke()
                
                elif ann.type == 'text':
                    self.draw_text_annotation(c, ann)

                elif ann.type == 'image':
                    if ann is not self._carried_away:
                        image_render.draw_image(c, ann)

                elif ann.type == 'square':
                     # Moved to highlight_anns for MULTIPLY blend mode
                     pass
    
            c.restore()

        #  Draw Selection Overlay (Text Selection)
        if self.selected_region:
            c.set_source_rgba(0.0, 0.4, 0.8, 0.4) # Blue, semi-transparent
            
            region = self.selected_region
            num_rects = region.num_rectangles()
            
            for i in range(num_rects):
                rect = region.get_rectangle(i)
                # Region rects are already in widget coordinates (if created with scale)
                c.rectangle(rect.x, rect.y, rect.width, rect.height)
                
            c.fill()

        self._draw_search_matches(c)

        # Draw Active Hovered Link
        if self.hovered_link:
            c.set_source_rgba(0.2, 0.5, 0.8, 0.15) # Faint blue highlight
            for r in self.hovered_link['rects']:
                c.rectangle(r[0] * self.context.scale, r[1] * self.context.scale, r[2] * self.context.scale, r[3] * self.context.scale)
            c.fill()
            c.set_source_rgba(0.2, 0.5, 0.8, 0.5)
            c.set_line_width(1.0)
            for r in self.hovered_link['rects']:
                c.move_to(r[0] * self.context.scale, (r[1] + r[3]) * self.context.scale)
                c.line_to((r[0] + r[2]) * self.context.scale, (r[1] + r[3]) * self.context.scale)
                c.stroke()

        #  Draw Annotation Selection (Active)
        if self.selected_annotation and self.selected_annotation is not self._carried_away:
            self.draw_annotation_selection(c, self.selected_annotation)
            
        self._draw_pending_image(c)

        #  Draw Temp Rect (Area Creation)
        if self.temp_rect:
            x, y, w, h = self.temp_rect
            c.set_source_rgba(1.0, 1.0, 0.0, 0.4) # Yellow guide
            c.rectangle(x, y, w, h)
            c.fill()

    def _draw_pending_image(self, c):
        """An image held by the pointer: a pasted one waiting to be placed (half
        see-through), or one being dragged here from another page."""
        pending = self._pending_image()
        if pending is not None and self.ghost is not None:
            held, spot, alpha = pending, self.ghost, 0.55
        elif self.carried is not None:
            (held, spot), alpha = self.carried, 0.9
        else:
            return
        scale = self.context.scale
        centre = (spot[0] / scale, spot[1] / scale)
        c.save()
        c.scale(scale, scale)
        image_render.draw_image(c, held, alpha=alpha, centre=centre)
        w, h = held.rects[0][2:]
        c.set_source_rgba(0.2, 0.6, 1.0, 0.8)
        c.set_line_width(1 / scale)
        c.set_dash([4 / scale, 4 / scale], 0)
        c.rectangle(centre[0] - w / 2, centre[1] - h / 2, w, h)
        c.stroke()
        c.restore()

    def draw_text_annotation(self, c, ann):
        if not ann.rects:
            return
            
        x, y, w, h = ann.rects[0]
        
        layout = text_layout(c, ann)

        # Position
        c.move_to(x, y)
        
        # Set text color
        if ann.color:
            r, g, b, a = ann.color
            c.set_source_rgba(r, g, b, a)
        else:
            c.set_source_rgba(0, 0, 0, 1)
        
        # Draw Selection Background
        if self.editing_mode and self.selected_annotation == ann and self.text_selection_anchor is not None and self.text_selection_anchor != self.cursor_position:
            c.save()
            c.set_source_rgba(0.2, 0.6, 1.0, 0.4) # Highlight blue
            start_char = min(self.cursor_position, self.text_selection_anchor)
            end_char = max(self.cursor_position, self.text_selection_anchor)
            start_byte = len(ann.content[:start_char].encode('utf-8'))
            end_byte = len(ann.content[:end_char].encode('utf-8'))
            
            piter = layout.get_iter()
            while True:
                line = piter.get_line()
                if not line:
                    break
                
                line_start_index = line.start_index
                line_end_index = line_start_index + line.length
                
                overlap_start = max(start_byte, line_start_index)
                overlap_end = min(end_byte, line_end_index)
                
                is_selected = False
                if overlap_start < overlap_end:
                    is_selected = True
                elif line.length == 0 and start_byte <= line_start_index and end_byte > line_end_index:
                    is_selected = True
                    
                if is_selected:
                    pos1 = layout.index_to_pos(overlap_start)
                    pos2 = layout.index_to_pos(overlap_end)
                    
                    x0 = pos1.x / Pango.SCALE
                    x1 = pos2.x / Pango.SCALE
                    if x1 < x0:
                        x0, x1 = x1, x0
                        
                    if start_byte < line_start_index:
                        x0 = 0
                        
                    if end_byte > line_end_index or (line.length == 0 and end_byte > line_end_index):
                        x1 = w
                        
                    extents = piter.get_line_extents()[1]
                    y_pos = extents.y / Pango.SCALE
                    height = extents.height / Pango.SCALE
                    
                    c.rectangle(x + x0, y + y_pos, max(1.0, x1 - x0), height)
                    c.fill()
                        
                if not piter.next_line():
                    break
            c.restore()
        
        draw_text(c, ann, layout)
        
        # Draw Caret if in editing mode and selected
        if self.editing_mode and self.selected_annotation == ann and self.caret_visible:
            self.cursor_position = max(0, min(self.cursor_position, len(ann.content)))
            byte_index = len(ann.content[:self.cursor_position].encode('utf-8'))
            strong_pos, weak_pos = layout.get_cursor_pos(byte_index)
            cx = x + strong_pos.x / Pango.SCALE
            cy = y + strong_pos.y / Pango.SCALE
            ch = strong_pos.height / Pango.SCALE
            
            c.set_source_rgba(0, 0, 0, 1)
            c.set_line_width(1.5 / self.context.scale)
            c.move_to(cx, cy)
            c.line_to(cx, cy + ch)
            c.stroke()
        
    def set_editing_mode(self, enabled):
        if self.editing_mode == enabled:
            return
            
        self.editing_mode = enabled
        self.text_selection_anchor = None
        self._typing = None
        if enabled:
            if self.selected_annotation and self.selected_annotation.type == 'text':
                self._editing_ann = self.selected_annotation
                self.cursor_position = len(self.selected_annotation.content)
            self.caret_visible = True
            from gi.repository import GLib
            if self._caret_timer:
                GLib.source_remove(self._caret_timer)
            self._caret_timer = GLib.timeout_add(500, self._toggle_caret)
            self.im_context.focus_in()
            self.grab_focus()
            self.queue_draw()
        else:
            if self._caret_timer:
                from gi.repository import GLib
                GLib.source_remove(self._caret_timer)
                self._caret_timer = 0
            self.caret_visible = False
            self.im_context.focus_out()
            ann, self._editing_ann = self._editing_ann, None
            if ann is not None and not ann.content.strip():
                self.drop_empty_note(ann)
            self.queue_draw()

    def drop_empty_note(self, ann):
        self.store.drop_empty_note(ann)
        if self.selected_annotation is ann:
            self.selected_annotation = None
        hide = getattr(self.get_parent(), 'hide_text_toolbar', None)
        if hide:
            hide()

    def text_restored(self, ann):
        """Put the cursor at the end after undo or redo changed the text."""
        if ann is self._editing_ann:
            self.cursor_position = len(ann.content)
            self.text_selection_anchor = None
            self._typing = None

    def finish_empty_note(self):
        """Drop the note being typed into if it has no text, e.g. before a save."""
        ann = self._editing_ann
        if ann is not None and not ann.content.strip():
            self.set_editing_mode(False)
            
    def _toggle_caret(self):
        self.caret_visible = not self.caret_visible
        self.queue_draw()
        return True

    def _reset_caret(self):
        self.caret_visible = True
        from gi.repository import GLib
        if self._caret_timer:
            GLib.source_remove(self._caret_timer)
        self._caret_timer = GLib.timeout_add(500, self._toggle_caret)

    def on_im_commit(self, im_context, text):
        if not self.editing_mode or not self.selected_annotation: return
        if self.selected_annotation.type != 'text': return
        self._insert(text)

    def _has_selection(self):
        return (self.text_selection_anchor is not None
                and self.text_selection_anchor != self.cursor_position)

    def _replace(self, start, end, text, kind):
        """Replace content[start:end], recording it for undo.

        Typing or erasing that carries on from the last edit joins its undo
        step, which ends at a new word, a pause or a cursor move.
        """
        ann = self.selected_annotation
        now = time.monotonic()
        run = self._typing
        new_word = (kind == 'type' and not text.isspace()
                    and ann.content[:start][-1:].isspace())
        position = end if kind == 'erase_back' else start
        joins = (run is not None and kind != 'paste' and not new_word
                 and run[0] == (ann.id, kind, position)
                 and now - run[1] < 1.0
                 and self.store.extend_change(run[2]))
        entry = run[2] if joins else self.store.record_text_change(ann.id, ann.content)

        ann.content = ann.content[:start] + text + ann.content[end:]
        self.cursor_position = start + len(text)
        self.text_selection_anchor = None
        self._typing = ((ann.id, kind, self.cursor_position), now, entry)
        self._refit(ann, "grow" if kind in ('type', 'paste') and "\n" not in text else "shrink")
        self.queue_draw()

    def _insert(self, text, kind='type'):
        """Put text at the cursor, over any selection."""
        start = end = self.cursor_position
        if self._has_selection():
            start, end = sorted((self.cursor_position, self.text_selection_anchor))
            self._typing = None
        self._replace(start, end, text, kind)

    def _refit(self, ann, width="grow"):
        """Resize a note's box after its text changed."""
        fit_text_box(ann, width)

    def set_cursor_from_click(self, click_x, click_y, keep_selection=False):
        if not self.editing_mode or not self.selected_annotation or self.selected_annotation.type != 'text':
            return
        ann = self.selected_annotation
        if not ann.rects: return
        
        layout = measuring_layout(ann)
        ax, ay = ann.rects[0][0], ann.rects[0][1]
        
        pdf_x = click_x / self.context.scale
        pdf_y = click_y / self.context.scale
        
        px = (pdf_x - ax) * Pango.SCALE
        py = (pdf_y - ay) * Pango.SCALE
        
        inside, index, trailing = layout.xy_to_index(int(px), int(py))
        
        try:
            byte_prefix = ann.content.encode('utf-8')[:index]
            char_index = len(byte_prefix.decode('utf-8', errors='replace'))
            if trailing:
                char_index += 1
            self.cursor_position = max(0, min(len(ann.content), char_index))
            self._typing = None
            if not keep_selection:
                self.text_selection_anchor = None
            self._reset_caret()
            self.queue_draw()
        except Exception:
            log.warning("Text editing failed", exc_info=True)

    def _delete_selection(self):
        if not self._has_selection():
            return False
        start, end = sorted((self.cursor_position, self.text_selection_anchor))
        self._typing = None
        self._replace(start, end, "", 'erase')
        return True

    def on_key_pressed(self, controller, keyval, keycode, state):
        if not self.editing_mode or not self.selected_annotation:
            return False
            
        ann = self.selected_annotation
        if ann.type != 'text': return False
        
        self._reset_caret()
        
        ctrl = state & Gdk.ModifierType.CONTROL_MASK
        shift = state & Gdk.ModifierType.SHIFT_MASK

        if ctrl:
            if keyval == Gdk.KEY_a or keyval == Gdk.KEY_A:
                self.text_selection_anchor = 0
                self.cursor_position = len(ann.content)
                self.queue_draw()
                return True
            if keyval == Gdk.KEY_c or keyval == Gdk.KEY_C:
                if self.text_selection_anchor is not None and self.text_selection_anchor != self.cursor_position:
                    start = min(self.cursor_position, self.text_selection_anchor)
                    end = max(self.cursor_position, self.text_selection_anchor)
                    self.get_clipboard().set(ann.content[start:end])
                return True
            if keyval == Gdk.KEY_v or keyval == Gdk.KEY_V:
                self.get_clipboard().read_text_async(None, self._on_paste_ready)
                return True

        # Keep or clear selection anchor for movement keys
        if keyval in (Gdk.KEY_Left, Gdk.KEY_Right, Gdk.KEY_Up, Gdk.KEY_Down):
            self._typing = None
            if shift:
                if self.text_selection_anchor is None:
                    self.text_selection_anchor = self.cursor_position
            else:
                self.text_selection_anchor = None

        if keyval == Gdk.KEY_Escape:
            self.set_editing_mode(False)
            return True
            
        if keyval == Gdk.KEY_BackSpace:
            if not self._delete_selection() and self.cursor_position > 0:
                self._replace(self.cursor_position - 1, self.cursor_position, "", 'erase_back')
            return True
            
        if keyval == Gdk.KEY_Delete:
            if not self._delete_selection() and self.cursor_position < len(ann.content):
                self._replace(self.cursor_position, self.cursor_position + 1, "", 'erase')
            return True
            
        if keyval in (Gdk.KEY_Up, Gdk.KEY_Down):
            if not ann.rects: return True
            layout = measuring_layout(ann)
            byte_index = len(ann.content[:self.cursor_position].encode('utf-8'))
            strong_pos, _ = layout.get_cursor_pos(byte_index)
            
            offset_y = strong_pos.height if strong_pos.height > 0 else int(getattr(ann, 'font_size', 12) * Pango.SCALE)
            
            if keyval == Gdk.KEY_Up:
                target_y = strong_pos.y - (offset_y // 2)
            else:
                target_y = strong_pos.y + offset_y + (offset_y // 2)
            
            inside, index, trailing = layout.xy_to_index(strong_pos.x, target_y)
            
            try:
                byte_prefix = ann.content.encode('utf-8')[:index]
                char_index = len(byte_prefix.decode('utf-8', errors='replace'))
                if trailing:
                    char_index += 1
                self.cursor_position = max(0, min(len(ann.content), char_index))
                self.caret_visible = True
                self.queue_draw()
            except Exception:
                log.warning("Text editing failed", exc_info=True)
            return True

        if keyval == Gdk.KEY_Left:
            if self.cursor_position > 0:
                self.cursor_position -= 1
                self.caret_visible = True
                self.queue_draw()
            return True
            
        if keyval == Gdk.KEY_Right:
            if self.cursor_position < len(ann.content):
                self.cursor_position += 1
                self.caret_visible = True
                self.queue_draw()
            return True
            
        if keyval == Gdk.KEY_Return or keyval == Gdk.KEY_KP_Enter:
            self._insert("\n")
            return True
            
        # Fallback for printable characters if IMContext didn't consume it
        char = Gdk.keyval_to_unicode(keyval)
        if char >= 32 and char != 127:
            if not ctrl:
                self._insert(chr(char))
                return True
            
        return False

    def draw_annotation_selection(self, c, ann):
        # Draw Start and End Handles for the annotation
        if not ann.rects:
            return

        if ann.type == 'image':
            self._draw_image_selection(c, ann)
            return

        if ann.type == 'text':
             if not ann.rects: return
             r = ann.rects[0]
             x = r[0] * self.context.scale
             y = r[1] * self.context.scale
             w = r[2] * self.context.scale
             h = r[3] * self.context.scale
             
             # Draw Box
             c.set_line_width(1)
             if self.editing_mode:
                 c.set_source_rgba(0.2, 0.6, 1.0, 0.8) # Solid blue when editing
             else:
                 c.set_dash([4.0, 4.0], 0) # Dashed line
                 c.set_source_rgba(0.2, 0.6, 1.0, 0.8)
             c.rectangle(x, y, w, h)
             c.stroke()
             c.set_dash([], 0) # Reset dash
             
             # Draw 8 handles
             c.set_source_rgba(1, 1, 1, 1) # White fill
             handle_r = 4
             
             handles_pos = [
                 (x, y), (x + w, y), (x, y + h), (x + w, y + h), # Corners
                 (x + w/2, y), (x + w/2, y + h), (x, y + h/2), (x + w, y + h/2) # Edges
             ]
             
             for hx, hy in handles_pos:
                 c.rectangle(hx - handle_r, hy - handle_r, handle_r*2, handle_r*2)
                 c.fill_preserve()
                 c.set_source_rgba(0.2, 0.6, 1.0, 1.0) # Blue border
                 c.stroke()
                 c.set_source_rgba(1, 1, 1, 1) # Reset fill color for next
             
             return

        if ann.type == 'square':
             if not ann.rects: return
             r = ann.rects[0]
             x = r[0] * self.context.scale
             y = r[1] * self.context.scale
             w = r[2] * self.context.scale
             h = r[3] * self.context.scale
             
             # Draw Box
             c.set_line_width(1)
             c.set_source_rgba(0.2, 0.6, 1.0, 0.8)
             c.rectangle(x, y, w, h)
             c.stroke()
             
             # Draw 4 corner handles
             c.set_source_rgba(1, 1, 1, 1) # White fill
             handle_r = 5
             
             # TL
             c.rectangle(x - handle_r, y - handle_r, handle_r*2, handle_r*2)
             c.fill_preserve()
             c.set_source_rgba(0.2, 0.6, 1.0, 1.0) # Blue border
             c.stroke()
             
             # TR
             c.set_source_rgba(1, 1, 1, 1)
             c.rectangle(x + w - handle_r, y - handle_r, handle_r*2, handle_r*2)
             c.fill_preserve()
             c.set_source_rgba(0.2, 0.6, 1.0, 1.0)
             c.stroke()
             
             # BL
             c.set_source_rgba(1, 1, 1, 1)
             c.rectangle(x - handle_r, y + h - handle_r, handle_r*2, handle_r*2)
             c.fill_preserve()
             c.set_source_rgba(0.2, 0.6, 1.0, 1.0)
             c.stroke()
             
             # BR
             c.set_source_rgba(1, 1, 1, 1)
             c.rectangle(x + w - handle_r, y + h - handle_r, handle_r*2, handle_r*2)
             c.fill_preserve()
             c.set_source_rgba(0.2, 0.6, 1.0, 1.0)
             c.stroke()
             

        start_handle, end_handle = self.get_handle_positions()

        first_rect = ann.rects[0]
        last_rect = ann.rects[-1]

        # Start Handle: Top-Left of First Rect
        x1 = first_rect[0] * self.context.scale
        y1 = first_rect[1] * self.context.scale

        # End Handle: Bottom-Right of Last Rect
        x2 = (last_rect[0] + last_rect[2]) * self.context.scale
        y2 = (last_rect[1] + last_rect[3]) * self.context.scale

        handle_r = 5

        # Start Handle (square)
        c.set_source_rgba(1, 1, 1, 1)
        c.rectangle(x1 - handle_r, y1 - handle_r, handle_r * 2, handle_r * 2)
        c.fill_preserve()
        c.set_source_rgba(0.2, 0.6, 1.0, 1.0)
        c.set_line_width(1)
        c.stroke()

        # End Handle (square)
        c.set_source_rgba(1, 1, 1, 1)
        c.rectangle(x2 - handle_r, y2 - handle_r, handle_r * 2, handle_r * 2)
        c.fill_preserve()
        c.set_source_rgba(0.2, 0.6, 1.0, 1.0)
        c.stroke()

        # Faint blue overlay on selected rects
        c.set_source_rgba(0.2, 0.6, 1.0, 0.3)
        for r in ann.rects:
             c.rectangle(r[0]*self.context.scale, r[1]*self.context.scale, r[2]*self.context.scale, r[3]*self.context.scale)
             c.fill()

    def _draw_image_selection(self, c, ann):
        scale = self.context.scale
        corners = [(px * scale, py * scale)
                   for px, py in image_render.corners(ann.rects[0], ann.rotation)]
        blue = (0.2, 0.6, 1.0)

        c.set_line_width(1)
        c.set_source_rgba(*blue, 0.9)
        c.move_to(*corners[0])
        for point in corners[1:]:
            c.line_to(*point)
        c.close_path()
        c.stroke()

        handles = self.image_handles(ann)
        edge = (2, 3) if self._turn_handle_is_below(ann) else (0, 1)
        edge_middle = ((corners[edge[0]][0] + corners[edge[1]][0]) / 2,
                       (corners[edge[0]][1] + corners[edge[1]][1]) / 2)
        c.move_to(*edge_middle)
        c.line_to(*handles['rot'])
        c.stroke()

        r = 5
        for name in ('nw', 'ne', 'se', 'sw'):
            hx, hy = handles[name]
            c.rectangle(hx - r, hy - r, r * 2, r * 2)
            c.set_source_rgba(1, 1, 1, 1)
            c.fill_preserve()
            c.set_source_rgba(*blue, 1.0)
            c.stroke()
        hx, hy = handles['rot']
        c.arc(hx, hy, 6, 0, 2 * math.pi)
        c.set_source_rgba(1, 1, 1, 1)
        c.fill_preserve()
        c.set_source_rgba(*blue, 1.0)
        c.stroke()

    def _on_paste_ready(self, clipboard, result):
        try:
            text = clipboard.read_text_finish(result)
            if text and self.editing_mode and self.selected_annotation:
                ann = self.selected_annotation
                if ann.type == 'text':
                    self._insert(text, 'paste')
                    self._reset_caret()
        except Exception:
            log.warning("Text editing failed", exc_info=True)

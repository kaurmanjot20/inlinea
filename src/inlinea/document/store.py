import uuid
from dataclasses import dataclass, field, replace
from typing import List, Optional, Tuple


@dataclass
class Annotation:
    id: str
    type: str  
    page_index: int
    rects: List[Tuple[float, float, float, float]]  
    color: Tuple[float, float, float, float] = (1.0, 1.0, 0.0, 0.4)  
    content: str = ""
    style: str = "standard"
    created_at: str = ""
    
    # Text-specific properties
    font_size: int = 14
    font_family: str = "Sans"
    bold: bool = False
    italic: bool = False
    underline: bool = False

    # Image-specific properties: a PNG, turned about its centre (degrees clockwise)
    image_data: bytes = field(default=b"", repr=False)
    rotation: float = 0.0

    # Where this annotation is in the file; empty for one not yet saved
    pdf_id: str = ""  # the PDF's /NM name
    pdf_xref: int = 0
    pdf_info: Optional[dict] = None  # author and comment from the file
    original: Optional[tuple] = None  # snapshot() as it is in the file

    def snapshot(self) -> tuple:
        """The values a save writes, for telling whether any have changed."""
        return (tuple(tuple(r) for r in self.rects), tuple(self.color), self.content,
                self.font_size, self.font_family, self.bold, self.italic, self.underline,
                round(self.rotation, 3))

    @classmethod
    def create(cls, type: str, page_index: int, rects: List[Tuple[float, float, float, float]],
               color: Tuple[float, float, float, float] = None, content: str = ""):

        # Default Colors
        if color is None:
            if type == 'highlight':
                color = (1.0, 1.0, 0.0, 1.0)  # Yellow
            elif type == 'underline':
                color = (1.0, 0.0, 0.0, 1.0)  # Red
            else:
                color = (0.0, 0.0, 0.0, 1.0)  # Black text

        return cls(
            id=str(uuid.uuid4()),
            type=type,
            page_index=page_index,
            rects=rects,
            color=color,
            content=content,
        )

    def to_dict(self):
        return {
            "id": self.id,
            "type": self.type,
            "page_index": self.page_index,
            "rects": self.rects,
            "color": self.color,
            "content": self.content,
            "style": self.style,
            "created_at": self.created_at,
            "font_size": self.font_size,
            "font_family": self.font_family,
            "bold": self.bold,
            "italic": self.italic,
            "underline": self.underline
        }


class AnnotationStore:

    def __init__(self):
        self.annotations: List[Annotation] = []
        # Annotations that are in the file, by id, including ones since removed
        self._in_file = {}
        self._dirty_before_add = {}
        self._is_dirty: bool = False
        self.read_only = False  # the PDF does not allow annotating
        self.on_dirty_changed = None  # Callback function(is_dirty: bool)

        # Shared Default Colors for new annotations
        self.default_highlight_color = (1.0, 1.0, 0.0) # Yellow
        self.default_underline_color = (1.0, 0.0, 0.0) # Red
        self.default_area_color = (1.0, 1.0, 0.0)      # Yellow

        # Undo/Redo stacks store tuples: (operation, annotation)
        self._undo_stack: List[tuple] = []
        self._redo_stack: List[tuple] = []

    @property
    def is_dirty(self):
        return self._is_dirty

    @is_dirty.setter
    def is_dirty(self, value: bool):
        self._is_dirty = value
        if self.on_dirty_changed:
            from gi.repository import GLib
            GLib.idle_add(self.on_dirty_changed, value)

    def clear_history(self):
        self._undo_stack.clear()
        self._redo_stack.clear()

    # ========== PDF I/O ==========

    def adopt_loaded(self, loaded: List[Annotation]):
        """Add the file's annotations, keeping any made while it was read."""
        self._in_file = {a.id: a for a in loaded}
        self.annotations = list(loaded) + self.annotations

    def keep_pages(self, new_index: dict):
        """Renumber after pages were moved or removed in the saved file."""
        self.annotations = [a for a in self.annotations if a.page_index in new_index]
        # Annotations on removed pages left the file with them
        self._in_file = {k: a for k, a in self._in_file.items() if a.page_index in new_index}
        for ann in {id(a): a for a in self.annotations + list(self._in_file.values())}.values():
            ann.page_index = new_index[ann.page_index]
        # Undo history refers to the old page numbers
        self.clear_history()

    def save_to_pdf(self, source_path: str, output_path: str, page_order=None,
                    mark_saved: bool = True):
        """Write the PDF. Pass mark_saved=False when writing a copy, so the open
        document still counts its changes as unsaved."""
        from inlinea.document.pdf_storage import save_annotations_to_pdf

        current = {a.id for a in self.annotations}
        removed = [a for k, a in self._in_file.items() if k not in current]
        names = save_annotations_to_pdf(source_path, output_path, self.annotations,
                                        removed=removed, page_order=page_order)
        if mark_saved:
            for ann in self.annotations:
                ann.pdf_id = names.get(ann.id, ann.pdf_id)
                ann.pdf_xref = 0  # a full save renumbers objects; pdf_id stays
                ann.original = ann.snapshot()
            self._in_file = {a.id: a for a in self.annotations}
            self.is_dirty = False

    # ========== CRUD ==========

    def add(self, annotation: Annotation):
        if self.read_only:
            return
        self._dirty_before_add[annotation.id] = self.is_dirty
        self.annotations.append(annotation)
        self.is_dirty = True
        self._undo_stack.append(('add', annotation))
        self._redo_stack.clear()

    def get_for_page(self, page_index: int) -> List[Annotation]:
        return [a for a in self.annotations if a.page_index == page_index]

    def remove(self, annotation_id: str):
        if self.read_only:
            return
        removed = None
        new_list = []
        for a in self.annotations:
            if a.id == annotation_id:
                removed = a
            else:
                new_list.append(a)

        if removed:
            self._undo_stack.append(('remove', removed))
            self._redo_stack.clear()
            self.annotations = new_list
            self.is_dirty = True

    def record_modify(self, annotation_id: str, old_rects: list):
        self._undo_stack.append(('modify', annotation_id, old_rects))
        self._redo_stack.clear()
        self.is_dirty = True

    def move_to_page(self, ann: Annotation, page_index: int, rects) -> Optional[Annotation]:
        """Put an annotation on another page. It becomes a new annotation, so a
        save removes the old one from its page and adds this one to the new page."""
        if self.read_only or ann not in self.annotations:
            return None
        moved = replace(ann, id=str(uuid.uuid4()), page_index=page_index, rects=list(rects),
                        pdf_id="", pdf_xref=0, pdf_info=None, original=None)
        self._swap(ann, moved)
        self._undo_stack.append(('transfer', ann, moved))
        self._redo_stack.clear()
        self.is_dirty = True
        return moved

    def _swap(self, old: Annotation, new: Annotation):
        self.annotations = [new if a is old else a for a in self.annotations]

    def record_rotation(self, annotation_id: str, old_rotation: float):
        self._undo_stack.append(('rotate', annotation_id, old_rotation))
        self._redo_stack.clear()
        self.is_dirty = True

    def record_color_change(self, annotation_id: str, old_color: tuple):
        self._undo_stack.append(('color', annotation_id, old_color))
        self._redo_stack.clear()
        self.is_dirty = True

    def record_text_change(self, annotation_id: str, old_content: str) -> tuple:
        entry = ('text', annotation_id, old_content)
        self._undo_stack.append(entry)
        self._redo_stack.clear()
        self.is_dirty = True
        return entry

    def extend_change(self, entry: tuple) -> bool:
        """Fold a further edit into `entry`, if it is still the latest one."""
        if not self._undo_stack or self._undo_stack[-1] is not entry:
            return False
        self._redo_stack.clear()
        self.is_dirty = True
        return True

    def drop_empty_note(self, ann: Annotation):
        """Remove a text note that was left without any text."""
        if ann not in self.annotations:
            return

        def about_it(entry):
            return (entry[1] is ann) or entry[1] == ann.id

        history = self._undo_stack + self._redo_stack
        never_typed = ann.original is None and not any(
            e[0] == 'text' and about_it(e) for e in history)
        if not never_typed:
            self.remove(ann.id)  # it had text, so keep this undoable
            return

        # As if it had never been added
        added = next((i for i, e in enumerate(self._undo_stack)
                      if e[0] == 'add' and about_it(e)), None)
        nothing_since = added is not None and all(map(about_it, self._undo_stack[added:]))
        self.annotations = [a for a in self.annotations if a is not ann]
        self._undo_stack = [e for e in self._undo_stack if not about_it(e)]
        self._redo_stack = [e for e in self._redo_stack if not about_it(e)]
        if nothing_since:
            self.is_dirty = self._dirty_before_add.get(ann.id, True)

    def record_style_change(self, annotation_id: str, old_styles: dict):
        self._undo_stack.append(('style', annotation_id, old_styles))
        self._redo_stack.clear()
        self.is_dirty = True

    # ========== UNDO / REDO ==========

    def _page_of(self, entry) -> Optional[int]:
        if isinstance(entry[1], Annotation):
            return entry[1].page_index
        known = list(self.annotations) + [
            e[1] for e in self._undo_stack + self._redo_stack
            if isinstance(e[1], Annotation)]
        return next((a.page_index for a in known if a.id == entry[1]), None)

    def _take_latest(self, stack, visible_pages) -> Optional[tuple]:
        """Pop the newest entry that affects a visible page.

        Entries for hidden pages stay on the stack, so undo never changes a
        deleted page without the user seeing it.
        """
        for i in range(len(stack) - 1, -1, -1):
            if visible_pages is None:
                return stack.pop(i)
            page = self._page_of(stack[i])
            if page is None or page in visible_pages:
                return stack.pop(i)
        return None

    def undo(self, visible_pages=None) -> Optional[tuple]:
        entry = self._take_latest(self._undo_stack, visible_pages)
        if entry is None:
            return None

        op = entry[0]

        if op == 'add':
            ann = entry[1]
            self.annotations = [a for a in self.annotations if a.id != ann.id]
            self._redo_stack.append(entry)
            self.is_dirty = True
            return (op, ann)
        elif op == 'remove':
            ann = entry[1]
            self.annotations.append(ann)
            self._redo_stack.append(entry)
            self.is_dirty = True
            return (op, ann)
        elif op == 'modify':
            annotation_id, old_rects = entry[1], entry[2]
            for ann in self.annotations:
                if ann.id == annotation_id:
                    current_rects = list(ann.rects) if ann.rects else []
                    ann.rects = old_rects
                    self._redo_stack.append(('modify', annotation_id, current_rects))
                    self.is_dirty = True
                    return (op, ann)
        elif op == 'transfer':
            old, moved = entry[1], entry[2]
            self._swap(moved, old)
            self._redo_stack.append(entry)
            self.is_dirty = True
            return (op, old)
        elif op == 'rotate':
            annotation_id, old_rotation = entry[1], entry[2]
            for ann in self.annotations:
                if ann.id == annotation_id:
                    current_rotation = ann.rotation
                    ann.rotation = old_rotation
                    self._redo_stack.append(('rotate', annotation_id, current_rotation))
                    self.is_dirty = True
                    return (op, ann)
        elif op == 'color':
            annotation_id, old_color = entry[1], entry[2]
            for ann in self.annotations:
                if ann.id == annotation_id:
                    current_color = ann.color
                    ann.color = old_color
                    self._redo_stack.append(('color', annotation_id, current_color))
                    self.is_dirty = True
                    return (op, ann)
        elif op == 'text':
            annotation_id, old_content = entry[1], entry[2]
            for ann in self.annotations:
                if ann.id == annotation_id:
                    current_content = ann.content
                    ann.content = old_content
                    self._redo_stack.append(('text', annotation_id, current_content))
                    self.is_dirty = True
                    return (op, ann)
        elif op == 'style':
            annotation_id, old_styles = entry[1], entry[2]
            for ann in self.annotations:
                if ann.id == annotation_id:
                    current_styles = {
                        'font_size': ann.font_size,
                        'font_family': ann.font_family,
                        'bold': ann.bold,
                        'italic': ann.italic,
                        'underline': ann.underline
                    }
                    ann.font_size = old_styles.get('font_size', ann.font_size)
                    ann.font_family = old_styles.get('font_family', ann.font_family)
                    ann.bold = old_styles.get('bold', ann.bold)
                    ann.italic = old_styles.get('italic', ann.italic)
                    ann.underline = old_styles.get('underline', ann.underline)
                    self._redo_stack.append(('style', annotation_id, current_styles))
                    self.is_dirty = True
                    return (op, ann)
        return None

    def redo(self, visible_pages=None) -> Optional[tuple]:
        entry = self._take_latest(self._redo_stack, visible_pages)
        if entry is None:
            return None

        op = entry[0]

        if op == 'add':
            ann = entry[1]
            self.annotations.append(ann)
            self._undo_stack.append(entry)
            self.is_dirty = True
            return (op, ann)
        elif op == 'remove':
            ann = entry[1]
            self.annotations = [a for a in self.annotations if a.id != ann.id]
            self._undo_stack.append(entry)
            self.is_dirty = True
            return (op, ann)
        elif op == 'modify':
            annotation_id, new_rects = entry[1], entry[2]
            for ann in self.annotations:
                if ann.id == annotation_id:
                    current_rects = list(ann.rects) if ann.rects else []
                    ann.rects = new_rects
                    self._undo_stack.append(('modify', annotation_id, current_rects))
                    self.is_dirty = True
                    return (op, ann)
        elif op == 'transfer':
            old, moved = entry[1], entry[2]
            self._swap(old, moved)
            self._undo_stack.append(entry)
            self.is_dirty = True
            return (op, moved)
        elif op == 'rotate':
            annotation_id, new_rotation = entry[1], entry[2]
            for ann in self.annotations:
                if ann.id == annotation_id:
                    current_rotation = ann.rotation
                    ann.rotation = new_rotation
                    self._undo_stack.append(('rotate', annotation_id, current_rotation))
                    self.is_dirty = True
                    return (op, ann)
        elif op == 'color':
            annotation_id, new_color = entry[1], entry[2]
            for ann in self.annotations:
                if ann.id == annotation_id:
                    current_color = ann.color
                    ann.color = new_color
                    self._undo_stack.append(('color', annotation_id, current_color))
                    self.is_dirty = True
                    return (op, ann)
        elif op == 'text':
            annotation_id, new_content = entry[1], entry[2]
            for ann in self.annotations:
                if ann.id == annotation_id:
                    current_content = ann.content
                    ann.content = new_content
                    self._undo_stack.append(('text', annotation_id, current_content))
                    self.is_dirty = True
                    return (op, ann)
        elif op == 'style':
            annotation_id, new_styles = entry[1], entry[2]
            for ann in self.annotations:
                if ann.id == annotation_id:
                    current_styles = {
                        'font_size': ann.font_size,
                        'font_family': ann.font_family,
                        'bold': ann.bold,
                        'italic': ann.italic,
                        'underline': ann.underline
                    }
                    ann.font_size = new_styles.get('font_size', ann.font_size)
                    ann.font_family = new_styles.get('font_family', ann.font_family)
                    ann.bold = new_styles.get('bold', ann.bold)
                    ann.italic = new_styles.get('italic', ann.italic)
                    ann.underline = new_styles.get('underline', ann.underline)
                    self._undo_stack.append(('style', annotation_id, current_styles))
                    self.is_dirty = True
                    return (op, ann)
        return None

    # ========== QUERY ==========

    def find_annotation_at(self, page_index: int, x: float, y: float, tolerance: float = 5.0) -> Optional[Annotation]:
        for ann in reversed(self.annotations):
            if ann.page_index != page_index:
                continue

            if not ann.rects:
                continue
            if ann.type == 'image':
                from inlinea.document.image_render import contains
                if contains(ann.rects[0], ann.rotation, x, y, tolerance):
                    return ann
                continue
            for r in ann.rects:
                rx, ry, rw, rh = r
                if (rx - tolerance) <= x <= (rx + rw + tolerance) and \
                   (ry - tolerance) <= y <= (ry + rh + tolerance):
                    return ann
        return None

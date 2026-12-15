
import logging
import os
import fitz  # PyMuPDF
from typing import List, Tuple
import json
from inlinea.document import image_render
from inlinea.document.coordinates import quad_from_view, rect_from_view, to_view
from inlinea.document.passwords import open_pdf
from inlinea.document.store import Annotation
from inlinea.utils.files import atomic_write

log = logging.getLogger(__name__)

APP_CREATOR = "Inlinea"

_SUPPORTED_TYPES = {
    fitz.PDF_ANNOT_HIGHLIGHT: "highlight",
    fitz.PDF_ANNOT_UNDERLINE: "underline",
    fitz.PDF_ANNOT_SQUARE: "square",
    fitz.PDF_ANNOT_FREE_TEXT: "text",
    fitz.PDF_ANNOT_STAMP: "image",
}

_TYPE_TO_FITZ = {v: k for k, v in _SUPPORTED_TYPES.items()}


# A stamp is Inlinea's only if it says so here; other apps' stamps are left alone.
_IMAGE_MARK = "inlinea-image"
_SOURCE_KEY = "InlineaSrc"  # points at the picture as it was pasted, before turning


def _image_meta(annot):
    """The placement saved with a pasted image, or None for any other stamp."""
    try:
        meta = json.loads(annot.info.get("subject", ""))
    except ValueError:
        return None
    if isinstance(meta, dict) and meta.get("kind") == _IMAGE_MARK and len(meta.get("box", ())) == 4:
        return meta
    return None


def _source_xref(doc, xref: int) -> int:
    kind, value = doc.xref_get_key(xref, _SOURCE_KEY)
    return int(value.split()[0]) if kind == "xref" else 0


def _annot_type(annot):
    """Inlinea's name for an annotation it can edit, else None.

    It draws squares as filled areas, so an outline-only square from another
    app is left alone.
    """
    kind = _SUPPORTED_TYPES.get(annot.type[0])
    if kind == "square" and not annot.colors.get("fill"):
        return None
    if kind == "image" and not _image_meta(annot):
        return None
    return kind


def _color_from_annot(annot, annot_type: str) -> Tuple[float, float, float, float]:
    colors = annot.colors

    if annot_type in ("highlight", "underline"):
        rgb = colors.get("stroke") or colors.get("fill")
        if rgb:
            return (rgb[0], rgb[1], rgb[2], 0.4 if annot_type == "highlight" else 1.0)
        if annot_type == "highlight":
            return (1.0, 1.0, 0.0, 0.4)
        return (1.0, 0.0, 0.0, 1.0)
    
    elif annot_type == "square":
        rgb = colors.get("fill") or colors.get("stroke")
        if rgb:
             return (rgb[0], rgb[1], rgb[2], 0.4)
        return (1.0, 1.0, 0.0, 0.4)

    elif annot_type == "text":
        rgb = colors.get("fill") or colors.get("stroke")
        if rgb:
            return (rgb[0], rgb[1], rgb[2], 1.0)
        return (0.0, 0.0, 0.0, 1.0)

    return (0.0, 0.0, 0.0, 1.0)


def _annot_rects(page, annot, annot_type: str) -> List[Tuple[float, float, float, float]]:
    """The areas an annotation covers on the page as shown."""
    if annot_type == "image":  # the box it was placed in, not the turned picture's
        return [to_view(page, fitz.Rect(_image_meta(annot)["box"]))]
    vertices = annot.vertices if annot_type in ("highlight", "underline") else None
    if not vertices:
        return [to_view(page, annot.rect)]
    return [to_view(page, fitz.Quad(*vertices[i:i + 4]).rect)
            for i in range(0, len(vertices) - 3, 4)]


def load_annotations_from_pdf(file_path: str) -> List[Annotation]:
    """Read the supported annotations. Raises if the file can't be read, so
    that a failed read is never mistaken for a file without annotations.
    """
    annotations = []
    doc = open_pdf(file_path)

    for page_index in range(len(doc)):
        page = doc[page_index]

        for annot in page.annots():
            annot_type = _annot_type(annot)
            if annot_type is None:
                continue

            color = _color_from_annot(annot, annot_type)
            rects = _annot_rects(page, annot, annot_type)

            content = ""
            font_size = 14
            font_family = "Sans"
            bold = False
            italic = False
            underline = False
            
            if annot_type == "text":
                content = annot.info.get("content", "") or annot.get_text() or ""
                subject = annot.info.get("subject", "")
                try:
                    if subject.startswith("{"):
                        meta = json.loads(subject)
                        font_size = meta.get("font_size", 14)
                        font_family = meta.get("font_family", "Sans")
                        bold = meta.get("bold", False)
                        italic = meta.get("italic", False)
                        underline = meta.get("underline", False)
                        if "color" in meta:
                            color = tuple(meta["color"])
                except Exception:
                    log.warning("Ignoring unreadable text styling on page %d",
                                page_index + 1, exc_info=True)

            ann = Annotation.create(
                type=annot_type,
                page_index=page_index,
                rects=rects,
                color=color,
                content=content,
            )
            if annot_type == "image":
                source = _source_xref(doc, annot.xref)
                if not source:
                    continue  # nothing to show or edit
                ann.image_data = doc.xref_stream(source)
                ann.rotation = _image_meta(annot).get("rotation", 0.0) + page.rotation
            if annot_type == "text":
                ann.font_size = font_size
                ann.font_family = font_family
                ann.bold = bold
                ann.italic = italic
                ann.underline = underline

            info = annot.info
            ann.pdf_id = info.get("id", "")
            ann.pdf_xref = annot.xref
            ann.pdf_info = {k: info.get(k, "") for k in ("title", "content", "subject")}
            ann.original = ann.snapshot()
            annotations.append(ann)

    doc.close()
    return annotations


def save_annotations_to_pdf(
    source_path: str,
    output_path: str,
    annotations: List[Annotation],
    removed: List[Annotation] = (),
    page_order: List[int] = None,
) -> dict:
    """Write source_path plus the changes made in the app to output_path.

    Only annotations that were added, changed or removed are touched. Returns
    {annotation id: name it has in the written file}.
    """
    doc = open_pdf(source_path)
    try:
        n_pages = len(doc)

        # page_order may leave pages out, but must not repeat or invent them.
        if page_order is not None and (
            not page_order
            or len(set(page_order)) != len(page_order)
            or any(not 0 <= i < n_pages for i in page_order)
        ):
            raise ValueError(f"Invalid page order for a {n_pages}-page document")

        # Changes are made at the original page positions; fitz.select()
        # carries annotations along with their pages afterwards.
        names = {}
        for page_index in sorted({a.page_index for a in [*annotations, *removed]}):
            if 0 <= page_index < n_pages:
                _write_page_changes(
                    doc, doc[page_index],
                    [a for a in annotations if a.page_index == page_index],
                    [a for a in removed if a.page_index == page_index],
                    names)

        # fitz.select() moves pages (and their content) to new positions and
        # drops any page that is not listed.
        page_reordered = page_order is not None and list(page_order) != list(range(n_pages))

        # An incremental save is only possible onto the source file, is
        # unreliable after a page reorder, and is refused for files MuPDF had
        # to repair on opening. Every other case writes a temp file in the
        # destination directory and atomically replaces the destination
        # (PyMuPDF also refuses a full save onto the file it has open).
        target = os.path.realpath(output_path)
        same_file = target == os.path.realpath(source_path)
        if same_file and not page_reordered and doc.can_save_incrementally():
            doc.save(doc.name, incremental=True, encryption=fitz.PDF_ENCRYPT_KEEP)
        else:
            if page_reordered:
                doc.select(page_order)
            _save_atomically(doc, source_path, target)
        return names
    finally:
        if not doc.is_closed:
            doc.close()


def _geometry(annot_type: str, rects) -> tuple:
    return (annot_type, tuple(tuple(round(v, 1) for v in r) for r in rects))


def _find_in_file(ann: Annotation, found: list):
    """Pick ann's entry out of [(xref, name, geometry)], or None.

    The name is reliable once Inlinea has saved it. Otherwise the type and
    position must match, preferring the object number it was read from.
    """
    if ann.original is None:
        return None
    wanted = _geometry(ann.type, ann.original[0])
    same_name = [e for e in found if ann.pdf_id and e[1] == ann.pdf_id]
    if len(same_name) == 1:
        return same_name[0]
    same_place = [e for e in found if e[2] == wanted]
    return next((e for e in same_place if e[0] == ann.pdf_xref),
                same_place[0] if same_place else None)


def _write_page_changes(doc, page, current, removed, names: dict):
    found = []
    for annot in page.annots():
        kind = _annot_type(annot)
        if kind:
            found.append((annot.xref, annot.info.get("id", ""),
                          _geometry(kind, _annot_rects(page, annot, kind))))
    all_names = [e[1] for e in found]

    for ann in removed:
        entry = _find_in_file(ann, found)
        if entry:
            found.remove(entry)
            page.delete_annot(page.load_annot(entry[0]))

    for ann in current:
        entry = _find_in_file(ann, found)
        if entry:
            found.remove(entry)
            xref, name = entry[0], entry[1]
            if ann.snapshot() != ann.original:
                if ann.type == "image":
                    xref, name = _replace_image(doc, page, xref, ann), ""
                else:
                    page = _update_annot(doc, page, xref, ann)
        else:
            xref, name = _add_annot(page, ann).xref, ""
        # Give it a unique name, so it can be found after objects are renumbered
        if not name or all_names.count(name) > 1:
            name = f"inlinea-{ann.id}"
            doc.xref_set_key(xref, "NM", fitz.get_pdf_str(name))
        names[ann.id] = name


def _update_annot(doc, page, xref: int, ann: Annotation):
    """Change only what differs, keeping everything else about the annotation.

    Returns the page, which has to be reloaded after moving a highlight.
    """
    old_rects, old_color = ann.original[0], ann.original[1]
    moved = tuple(tuple(r) for r in ann.rects) != old_rects
    recoloured = tuple(ann.color) != old_color
    rgb = tuple(ann.color[:3])

    if moved and ann.type in ("highlight", "underline"):
        _set_quads(doc, page, xref, ann.rects)
        page = doc.reload_page(page)
    annot = page.load_annot(xref)

    if ann.type == "text":
        annot.set_rect(rect_from_view(page, ann.rects[0]))
        annot.set_info(content=ann.content, subject=_text_meta(ann))
        annot.update(fontsize=ann.font_size, text_color=rgb, rotate=page.rotation)
        return page
    if moved and ann.type == "square":
        annot.set_rect(rect_from_view(page, ann.rects[0]))
    if recoloured:
        if ann.type == "square":
            annot.set_colors(fill=rgb)
        else:
            annot.set_colors(stroke=rgb)
    annot.update()
    return page


def _set_quads(doc, page, xref: int, rects):
    """Move a highlight or underline without replacing it, so that replies and
    comments stay attached. PyMuPDF has no method for this.
    """
    to_pdf = ~page.transformation_matrix
    points = []
    for rect_tuple in rects:
        quad = quad_from_view(page, rect_tuple)
        corners = [p * to_pdf for p in (quad.ul, quad.ur, quad.ll, quad.lr)]
        points.extend(corners)
    xs, ys = [p.x for p in points], [p.y for p in points]
    doc.xref_set_key(xref, "QuadPoints",
                     "[%s]" % " ".join(f"{p.x:g} {p.y:g}" for p in points))
    doc.xref_set_key(xref, "Rect",
                     f"[{min(xs):g} {min(ys):g} {max(xs):g} {max(ys):g}]")


def _add_annot(page, ann: Annotation):
    rgb = tuple(ann.color[:3])
    if not ann.rects:
        raise ValueError(f"A {ann.type} annotation has no area")
    if ann.type == "highlight":
        annot = _add_markup_annot(page, ann, fitz.PDF_ANNOT_HIGHLIGHT, rgb)
    elif ann.type == "underline":
        annot = _add_markup_annot(page, ann, fitz.PDF_ANNOT_UNDERLINE, rgb)
    elif ann.type == "text":
        annot = _add_freetext_annot(page, ann, rgb)
    elif ann.type == "square":
        annot = _add_square_annot(page, ann, rgb)
    elif ann.type == "image":
        return _add_image_annot(page, ann)
    else:
        raise ValueError(f"Unknown annotation type: {ann.type}")

    # Undoing a deletion after a save puts back the original author and comment
    if ann.pdf_info:
        info = ann.pdf_info
        if ann.type == "text":
            annot.set_info(title=info["title"])
        else:
            annot.set_info(title=info["title"], content=info["content"],
                           subject=info["subject"])
        annot.update()
    return annot


def _save_atomically(doc, source_path: str, target: str):
    with atomic_write(target, source_path) as tmp_path:
        # A full save drops encryption unless told to keep it
        doc.save(tmp_path, garbage=4, deflate=True, encryption=fitz.PDF_ENCRYPT_KEEP)
        doc.close()


def _add_markup_annot(page, ann: Annotation, fitz_type: int, rgb: tuple):
    quads = [quad_from_view(page, r) for r in ann.rects]

    if fitz_type == fitz.PDF_ANNOT_HIGHLIGHT:
        annot = page.add_highlight_annot(quads)
    else:
        annot = page.add_underline_annot(quads)

    annot.set_colors(stroke=rgb)
    annot.set_info(title=APP_CREATOR)
    annot.update()
    return annot


def _text_meta(ann: Annotation) -> str:
    """Styling that the PDF text annotation can't hold, kept in its subject."""
    return json.dumps({
        "font_size": ann.font_size,
        "font_family": ann.font_family,
        "bold": ann.bold,
        "italic": ann.italic,
        "underline": ann.underline,
        "color": list(ann.color)
    })


def _add_freetext_annot(page, ann: Annotation, rgb: tuple):
    rect = rect_from_view(page, ann.rects[0])

    text = ann.content or ""

    annot = page.add_freetext_annot(
        rect,
        text,
        fontsize=ann.font_size,
        fontname="helv", # PyMuPDF expects base 14 fonts here, better to leave helv and use JSON metadata for app rendering
        text_color=rgb,
        fill_color=None,
        rotate=page.rotation,
    )

    annot.set_info(title=APP_CREATOR, subject=_text_meta(ann))
    annot.update()
    return annot


def _add_square_annot(page, ann: Annotation, rgb: tuple):
    rect = rect_from_view(page, ann.rects[0])

    if hasattr(page, "add_square_annot"):
        annot = page.add_square_annot(rect)
    else:
        annot = page.add_rect_annot(rect)
        
    annot.set_colors(stroke=None, fill=rgb)
    annot.set_opacity(0.4)
    annot.set_info(title=APP_CREATOR)
    annot.update()
    return annot


def _add_image_annot(page, ann: Annotation, source_xref: int = 0):
    """A stamp showing the image as placed, with the original picture kept
    beside it so that it can be resized and turned again later.
    """
    doc = page.parent
    # Everything below is in the page as stored, which may be turned for display
    box = rect_from_view(page, ann.rects[0])
    # The picture keeps the size it has as shown; turning the page turns it too
    width, height = ann.rects[0][2], ann.rects[0][3]
    turn = ann.rotation - page.rotation
    baked, bw, bh = image_render.bake(ann.image_data, width, height, turn)
    centre = (box.tl + box.br) / 2
    area = fitz.Rect(centre.x - bw / 2, centre.y - bh / 2,
                     centre.x + bw / 2, centre.y + bh / 2)

    annot = page.add_stamp_annot(area, stamp=baked)
    meta = {"kind": _IMAGE_MARK, "box": [round(v, 3) for v in tuple(box)],
            "rotation": turn}
    doc.xref_set_key(annot.xref, "T", fitz.get_pdf_str(APP_CREATOR))
    doc.xref_set_key(annot.xref, "Subj", fitz.get_pdf_str(json.dumps(meta)))
    doc.xref_set_key(annot.xref, "Contents", fitz.get_pdf_str("Pasted image"))

    if not source_xref:
        source_xref = doc.get_new_xref()
        doc.update_object(source_xref, "<<>>")
        doc.update_stream(source_xref, ann.image_data)
    doc.xref_set_key(annot.xref, _SOURCE_KEY, f"{source_xref} 0 R")
    return annot


def _replace_image(doc, page, xref: int, ann: Annotation) -> int:
    """Redraw a moved, resized or turned image. Its stamp shows a picture made
    for one size and angle, so it is made again; the original stays as it is.
    """
    source = _source_xref(doc, xref)
    page.delete_annot(page.load_annot(xref))
    return _add_image_annot(page, ann, source).xref

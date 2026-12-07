import cairo
import logging
import threading
import queue
import time
import gi
gi.require_version('Poppler', '0.18')
from gi.repository import Gio, GLib, Poppler

from .job import RenderTextureJob
from .context import RenderContext
from inlinea.document.annot_filter import hide_editable_annots
from inlinea.document.passwords import password_for

log = logging.getLogger(__name__)

_render_queue = queue.PriorityQueue()
_thread_local = threading.local()

# Bumped by invalidate_document() when a file changes on disk (e.g. after a
# page-reorder save). Worker threads compare against it and reopen stale docs.
_doc_generation = {}

def invalidate_document(uri: str):
    _doc_generation[uri] = _doc_generation.get(uri, 0) + 1

def _get_thread_local_page(uri: str, page_index: int) -> Poppler.Page:
    if not hasattr(_thread_local, 'documents'):
        _thread_local.documents = {}
    gen = _doc_generation.get(uri, 0)
    cached = _thread_local.documents.get(uri)
    if cached is None or cached[0] != gen:
        password = password_for(Gio.File.new_for_uri(uri).get_path())
        cached = (gen, Poppler.Document.new_from_file(uri, password))
        _thread_local.documents[uri] = cached
    page = cached[1].get_page(page_index)
    hide_editable_annots(page)
    return page

def _render_page_to_surface(page: Poppler.Page, context: RenderContext) -> cairo.ImageSurface:
    width, height = page.get_size()
    render_scale = context.scale
    scaled_width = int(width * render_scale)
    scaled_height = int(height * render_scale)
    
    # Cap resolution to prevent OOM
    MAX_DIM = 4000
    if scaled_width > MAX_DIM:
        render_scale = MAX_DIM / width
        scaled_width = MAX_DIM
        scaled_height = int(height * render_scale)
    
    # Create target surface
    surface = cairo.ImageSurface(cairo.FORMAT_ARGB32, scaled_width, scaled_height)
    cairo_ctx = cairo.Context(surface)
    
    # Fill white background
    cairo_ctx.set_source_rgb(1, 1, 1)
    cairo_ctx.paint()
    
    # Apply context transformations
    if context.rotation != 0:
        cairo_ctx.translate(scaled_width / 2, scaled_height / 2)
        cairo_ctx.rotate(context.rotation * (3.14159 / 180.0))
        cairo_ctx.translate(-scaled_width / 2, -scaled_height / 2)
        
    cairo_ctx.scale(render_scale, render_scale)
        
    # Render via Poppler, including other apps' annotations
    page.render(cairo_ctx)
    
    return surface

def _worker_loop():
    while True:
        job: RenderTextureJob = _render_queue.get()
        try:
            # Cancellation check before heavy work
            if job.token and job.token[0]:
                continue
                
            page = _get_thread_local_page(job.uri, job.page_index)
            # Poppler GIL release point:
            surface = _render_page_to_surface(page, job.context)
            
            # Final cancellation check before UI Handoff
            if not (job.token and job.token[0]):
                GLib.idle_add(job.callback, surface, job.context)
        except Exception:
            log.exception("Could not render page %d", job.page_index + 1)
            if not (job.token and job.token[0]):
                GLib.idle_add(job.callback, None, job.context)
        finally:
             _render_queue.task_done()

# Start Fixed-Size Pool
_NUM_THREADS = 4
for _ in range(_NUM_THREADS):
    threading.Thread(target=_worker_loop, daemon=True).start()

def dispatch_render_job(uri: str, page_index: int, context: RenderContext, priority: int, callback, token: list):
    job = RenderTextureJob(priority, time.time(), uri, page_index, context, callback, token)
    _render_queue.put(job)

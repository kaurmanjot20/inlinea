import logging
import os

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Gtk, Gdk, Adw, Gio, GLib

from inlinea.ui.add_image_dialog import show_add_image_dialog
from inlinea.ui.page_indicator import PageIndicator
from inlinea.ui.pdf_view import PDFView, SaveBlocked
from inlinea.ui.empty_view import EmptyView
from inlinea.ui.thumbnail_sidebar import ThumbnailSidebar
from inlinea.ui.insert_dialog import show_insert_dialog, PasteTextDialog
from inlinea.document import page_factory
from inlinea.document.text_render import fit_text_box
from inlinea.ui.page_tint import TINTS
from inlinea.window_manager import WindowManager
from inlinea.session_manager import SessionManager

log = logging.getLogger(__name__)


class InlineaWindow(Adw.ApplicationWindow):
    def __init__(self, *args, add_initial_tab=True, **kwargs):
        super().__init__(*args, **kwargs)
        
        self.set_title("Inlinea")
        self.set_default_size(1200, 800)
        
        self.connect("close-request", self.on_close_request)

        # Register with WindowManager for multi-window tracking
        wm = WindowManager.get()
        wm.register(self)
        
        # Track focus changes to update active window
        self.connect("notify::is-active", self._on_focus_changed)

        self.toast_overlay = Adw.ToastOverlay()
        self.set_content(self.toast_overlay)
        
        self.toolbar_view = Adw.ToolbarView()
        self.toast_overlay.set_child(self.toolbar_view)

        self.header_bar = Adw.HeaderBar()
        self.toolbar_view.add_top_bar(self.header_bar)
        
        self.build_search_bar()
        self.file_box = self.build_filebox()
        self.tool_box = self.build_toolbox()
        
        self.header_left_box = Gtk.Box(
            orientation=Gtk.Orientation.HORIZONTAL, spacing=10
        )
        self.header_left_box.append(self.file_box)
        self.header_left_box.append(self.tool_box)
        self.header_bar.pack_start(self.header_left_box)

        self.view_box = self.build_viewbox()
        self.zoom_box = self.build_zoombox()
        self.header_right_box = Gtk.Box(
            orientation=Gtk.Orientation.HORIZONTAL, spacing=10
        )
        self.header_right_box.append(self.view_box)
        self.header_right_box.append(self.zoom_box)
        self.header_bar.pack_end(self.header_right_box)


        title_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        
        self.page_indicator = PageIndicator()
        self.page_indicator.connect("page-requested", self._on_page_requested)
        
        self.zoom_label = Gtk.Label(label="100%")
        self.zoom_label.set_css_classes(["numeric"])
        
        title_box.append(self.page_indicator)
        self.header_separator = Gtk.Separator(orientation=Gtk.Orientation.VERTICAL)
        title_box.append(self.header_separator)
        title_box.append(self.zoom_label)

        self.header_bar.set_title_widget(title_box)
        
        # 3. Ribbon (Top Bar)
        self.active_tool_name = None

        self.tab_bar = Adw.TabBar()
        self.tab_bar.set_autohide(False)
        self.tab_bar.set_expand_tabs(False)
        self.toolbar_view.add_top_bar(self.tab_bar)
        self.toolbar_view.add_top_bar(self.search_bar)
        
        self.split_view = Adw.OverlaySplitView()
        self.split_view.set_vexpand(True)
        self.split_view.set_sidebar_width_fraction(0.15)
        self.split_view.set_min_sidebar_width(160)
        self.split_view.set_max_sidebar_width(400)
        self.split_view.set_enable_show_gesture(True)
        self.split_view.set_enable_hide_gesture(True)
        self.split_view.set_show_sidebar(False)
        
        self.toolbar_view.set_content(self.split_view)
        
        self.sidebar_placeholder = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        lbl = Gtk.Label(label="No Pages")
        lbl.set_vexpand(True)
        lbl.set_valign(Gtk.Align.CENTER)
        self.sidebar_placeholder.append(lbl)
        self.sidebar_placeholder.set_size_request(170, -1)
        
        self.split_view.set_sidebar(self.sidebar_placeholder)
        
        self.tab_view = Adw.TabView()
        self.tab_view.connect('notify::selected-page', self.on_tab_changed)
        self.tab_view.connect("close-page", self.on_close_page)
        
        # Multi-window signals: detach, transfer, and auto-close
        self.tab_view.connect("create-window", self._on_create_window)
        self.tab_view.connect("page-attached", self._on_page_attached)
        self.tab_view.connect("page-detached", self._on_page_detached)
        
        self.tab_bar.set_view(self.tab_view)

        # Tab right-click context menu
        tab_menu = Gio.Menu()
        tab_menu.append("Move to Other Window", "win.move_tab_to_window")
        tab_menu.append("Merge All Tabs Here", "win.merge_window")
        self.tab_view.set_menu_model(tab_menu)

        self.split_view.set_content(self.tab_view)

        self.setup_actions()
        if add_initial_tab:
            self.add_empty_tab()

    # ========== SEARCH ==========

    def build_search_bar(self):
        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.search_entry = Gtk.SearchEntry()
        self.search_entry.set_size_request(280, -1)
        self.search_count = Gtk.Label()
        self.search_count.add_css_class("numeric")
        self.search_count.set_width_chars(12)

        buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        buttons.add_css_class("linked")
        for icon, tooltip, step in (("go-up-symbolic", "Previous match (Shift+Enter)", -1),
                                    ("go-down-symbolic", "Next match (Enter)", 1)):
            button = Gtk.Button(icon_name=icon, tooltip_text=tooltip)
            button.connect("clicked", lambda _b, s=step: self._search_step(s))
            buttons.append(button)

        for widget in (self.search_entry, self.search_count, buttons):
            box.append(widget)

        self.search_bar = Gtk.SearchBar(show_close_button=True)
        self.search_bar.set_child(box)
        self.search_bar.connect_entry(self.search_entry)
        self.search_bar.connect("notify::search-mode-enabled", self._on_search_mode_changed)
        self.search_entry.connect("search-changed", lambda _e: self._run_search())
        self.search_entry.connect("activate", lambda _e: self._search_step(1))
        self.search_entry.connect("next-match", lambda _e: self._search_step(1))
        self.search_entry.connect("previous-match", lambda _e: self._search_step(-1))
        self.search_entry.connect("stop-search", lambda _e: self.search_bar.set_search_mode(False))

        keys = Gtk.EventControllerKey()
        keys.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        keys.connect("key-pressed", self._on_search_key)
        self.search_entry.add_controller(keys)
        return self.search_bar

    def _on_search_key(self, _controller, keyval, _keycode, state):
        if keyval in (Gdk.KEY_Return, Gdk.KEY_KP_Enter) and state & Gdk.ModifierType.SHIFT_MASK:
            self._search_step(-1)
            return True
        return False

    def build_search_button(self):
        self.btn_search = Gtk.ToggleButton(icon_name="system-search-symbolic")
        self.btn_search.set_tooltip_text("Find (Ctrl+F)")
        self.btn_search.connect("toggled", self._on_search_button_toggled)
        self.search_bar.connect(
            "notify::search-mode-enabled",
            lambda bar, _p: self.btn_search.set_active(bar.get_search_mode()))
        return self.btn_search

    def _on_search_button_toggled(self, btn):
        if btn.get_active() == self.search_bar.get_search_mode():
            return
        if btn.get_active():
            self.on_find(None, None)
            # No document open: nothing to search, so don't stay pressed
            btn.set_active(self.search_bar.get_search_mode())
        else:
            self.search_bar.set_search_mode(False)

    def on_find(self, action, param):
        view = self.get_active_page()
        if not isinstance(view, PDFView) or not view.document:
            return
        self.search_bar.set_search_mode(True)
        self.search_entry.grab_focus()
        self.search_entry.select_region(0, -1)
        self._run_search()

    def _on_paste_key(self, _controller, keyval, _keycode, state):
        ctrl = state & Gdk.ModifierType.CONTROL_MASK
        shift = state & Gdk.ModifierType.SHIFT_MASK
        # Clipboard managers paste with Ctrl+V, Ctrl+Shift+V or Shift+Insert
        is_paste = ((ctrl and keyval in (Gdk.KEY_v, Gdk.KEY_V))
                    or (shift and keyval in (Gdk.KEY_Insert, Gdk.KEY_KP_Insert)))
        if not is_paste:
            return False
        return self._paste_image()

    def _paste_image(self):
        view = self.get_active_page()
        if not isinstance(view, PDFView):
            return False
        view.on_image_refused = self._toast
        view.paste_image()
        return True

    def _toast(self, text):
        self.toast_overlay.add_toast(Adw.Toast.new(text))

    def _on_add_image_clicked(self, _button):
        view = self.get_active_page()
        if isinstance(view, PDFView) and view.document:
            view.on_image_refused = self._toast
            show_add_image_dialog(self, view.hold_image, self._toast)

    def on_annotate_selection(self, action, param, kind):
        """Ctrl+H / Ctrl+U: highlight or underline the selected text."""
        view = self.get_active_page()
        if isinstance(view, PDFView) and view.permissions.annotate:
            view.annotate_selection(kind)

    def _run_search(self):
        view = self.get_active_page()
        if not self.search_bar.get_search_mode() or not isinstance(view, PDFView):
            return
        view.search.on_changed = lambda: self._show_search_status(view)
        if view.search.query != self.search_entry.get_text():
            view.search.start(self.search_entry.get_text())
        self._show_search_status(view)

    def _search_step(self, step):
        view = self.get_active_page()
        if not isinstance(view, PDFView):
            return
        if view.search.query != self.search_entry.get_text():
            self._run_search()  # Enter pressed before the search began
        else:
            view.search.move(step)

    def _show_search_status(self, view):
        if view is self.get_active_page():
            self.search_count.set_text(view.search.status())

    def _on_search_mode_changed(self, bar, _param):
        if bar.get_search_mode():
            return
        for i in range(self.tab_view.get_n_pages()):
            view = self.tab_view.get_nth_page(i).get_child()
            if isinstance(view, PDFView):
                view.search.clear()
        self.search_count.set_text("")
        view = self.get_active_page()
        if view:
            view.grab_focus()

    def setup_actions(self):
        # Window-wide view state: the toolbar toggles look the same on every tab.
        self._sidebar_wanted = False
        action_open = Gio.SimpleAction.new("open_document", None)
        action_open.connect("activate", self.on_open_document)
        self.add_action(action_open)

        action_new_tab = Gio.SimpleAction.new("new_tab", None)
        action_new_tab.connect("activate", self.on_new_tab)
        self.add_action(action_new_tab)
        
        action_text_mode = Gio.SimpleAction.new_stateful(
            "insert_text_mode",
            None,
            GLib.Variant.new_boolean(False)
        )

        action_undo = Gio.SimpleAction.new("undo", None)
        action_undo.connect("activate", self.on_undo)
        self.add_action(action_undo)

        action_redo = Gio.SimpleAction.new("redo", None)
        action_redo.connect("activate", self.on_redo)
        self.add_action(action_redo)
        
        app = self.get_application()
        if app:
            app.set_accels_for_action("win.open_document", ["<Ctrl>o"])
            app.set_accels_for_action("win.undo", ["<Ctrl>z"])
            app.set_accels_for_action("win.redo", ["<Ctrl>y", "<Ctrl><Shift>z"])
            app.set_accels_for_action("win.zoom_in", ["<Ctrl>plus", "<Ctrl>equal", "<Ctrl>KP_Add"])
            app.set_accels_for_action("win.zoom_out", ["<Ctrl>minus", "<Ctrl>KP_Subtract"])
            app.set_accels_for_action("win.zoom_reset", ["<Ctrl>0", "<Ctrl>KP_0"])

        action_zoom_in = Gio.SimpleAction.new("zoom_in", None)
        action_zoom_in.connect("activate", self.on_zoom_in)
        self.add_action(action_zoom_in)

        action_zoom_out = Gio.SimpleAction.new("zoom_out", None)
        action_zoom_out.connect("activate", self.on_zoom_out)
        self.add_action(action_zoom_out)

        action_zoom_reset = Gio.SimpleAction.new("zoom_reset", None)
        action_zoom_reset.connect("activate", self.on_zoom_reset)
        self.add_action(action_zoom_reset)

        action_save = Gio.SimpleAction.new("save", None)
        action_save.connect("activate", self.on_save)
        self.add_action(action_save)

        action_save_as = Gio.SimpleAction.new("save_as", None)
        action_save_as.connect("activate", self.on_save_as)
        self.add_action(action_save_as)

        action_export = Gio.SimpleAction.new("export", None)
        action_export.connect("activate", self.on_export_pdf)
        self.add_action(action_export)

        app.set_accels_for_action("win.save", ["<Ctrl>s"])
        app.set_accels_for_action("win.save_as", ["<Ctrl><Shift>s"])
        app.set_accels_for_action("win.deselect", ["Escape"])

        action_find = Gio.SimpleAction.new("find", None)
        action_find.connect("activate", self.on_find)
        self.add_action(action_find)
        app.set_accels_for_action("win.find", ["<Ctrl>f"])

        # Not an action shortcut: those run before a text field can take its own
        # paste. This sees Ctrl+V only when nothing focused has used it.
        paste_keys = Gtk.EventControllerKey()
        paste_keys.connect("key-pressed", self._on_paste_key)
        self.add_controller(paste_keys)

        for name, kind, accel in (("highlight_selection", "highlight", "<Ctrl>h"),
                                  ("underline_selection", "underline", "<Ctrl>u")):
            action = Gio.SimpleAction.new(name, None)
            action.connect("activate", self.on_annotate_selection, kind)
            self.add_action(action)
            app.set_accels_for_action(f"win.{name}", [accel])

        action_deselect = Gio.SimpleAction.new("deselect", None)
        action_deselect.connect("activate", self.on_deselect)
        self.add_action(action_deselect)

        action_toggle_sidebar = Gio.SimpleAction.new_stateful(
            "toggle_sidebar",
            None,
            GLib.Variant.new_boolean(False)
        )
        action_toggle_sidebar.connect("change-state", self.on_toggle_sidebar)
        self.add_action(action_toggle_sidebar)
        self.action_toggle_sidebar = action_toggle_sidebar
        
        if app:
            app.set_accels_for_action("win.toggle_sidebar", ["<Ctrl><Alt>m"])

        action_reading = Gio.SimpleAction.new_stateful(
            "reading_mode", None, GLib.Variant.new_boolean(False)
        )
        action_reading.connect("change-state", self.on_reading_mode_toggled)
        self.add_action(action_reading)
        self.action_reading = action_reading

        # The shade reading mode uses; kept while the mode is off
        action_tint = Gio.SimpleAction.new_stateful(
            "page_tint", GLib.VariantType.new("s"), GLib.Variant.new_string("cream")
        )
        action_tint.connect("change-state", self.on_page_tint_changed)
        self.add_action(action_tint)
        self.action_tint = action_tint

        action_reorder = Gio.SimpleAction.new_stateful(
            "reorder_pages", None, GLib.Variant.new_boolean(False)
        )
        action_reorder.connect("change-state", self.on_reorder_toggled)
        self.add_action(action_reorder)
        self.action_reorder = action_reorder

        action_move_tab = Gio.SimpleAction.new("move_tab_to_window", None)
        action_move_tab.connect("activate", self.on_move_tab_to_window)
        self.add_action(action_move_tab)

        action_merge = Gio.SimpleAction.new("merge_window", None)
        action_merge.connect("activate", self.on_merge_window)
        self.add_action(action_merge)

        if app:
            app.set_accels_for_action("win.merge_window", ["<Ctrl>m"])

        action_view_dual = Gio.SimpleAction.new_stateful(
            "view_dual", None, GLib.Variant.new_boolean(False)
        )
        action_view_dual.connect("change-state", self.on_view_dual_toggled)
        self.add_action(action_view_dual)
        
        action_view_continuous = Gio.SimpleAction.new_stateful(
            "view_continuous", None, GLib.Variant.new_boolean(True)
        )
        action_view_continuous.connect("change-state", self.on_view_continuous_toggled)
        self.add_action(action_view_continuous)

    def on_deselect(self, action, param):
        # Escape is a window shortcut, so it reaches here before the search bar
        if self.search_bar.get_search_mode():
            self.search_bar.set_search_mode(False)
            return
        page = self.get_active_page()
        if page:
            if hasattr(page, 'handle_escape'):
                page.handle_escape()
        
        # Always sync UI (Reset to Select Mode)
        self.update_ribbon_tool_state(None)

    def on_open_document(self, action, param):
        dialog = Gtk.FileChooserNative(
            title="Open PDF",
            transient_for=self,
            action=Gtk.FileChooserAction.OPEN
        )
        
        filter_pdf = Gtk.FileFilter()
        filter_pdf.set_name("PDF Documents")
        filter_pdf.add_mime_type("application/pdf")
        dialog.add_filter(filter_pdf)
        
        dialog.set_select_multiple(True)
        dialog.connect("response", self.on_open_response)
        dialog.show()

    def on_open_response(self, dialog, response):
        if response == Gtk.ResponseType.ACCEPT:
            files = dialog.get_files()
            # method get_files() returns a GListModel (Gtk.Bitset? No, Gio.ListModel of Gio.File)
            # We need to iterate it. 
            # Actually, Gtk.FileChooser.get_files() returns a Gio.ListModel.
            
            n_files = files.get_n_items()
            for i in range(n_files):
                file = files.get_item(i)
                self.open_pdf_tab(file)
        dialog.destroy()

    def build_toolbox(self):
        box_tools = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        box_tools.add_css_class("linked")
        
        btn_select = Gtk.ToggleButton(icon_name="tool-pointer-symbolic")
        btn_select.set_tooltip_text("Select / Move")
        btn_select.set_active(True)
        btn_select.connect("toggled", self.on_tool_toggled, None)
        self.btn_select = btn_select
        
        btn_highlight = Gtk.ToggleButton(icon_name="document-edit-symbolic")
        btn_highlight.set_tooltip_text("Highlight (Ctrl+H)")
        btn_highlight.set_group(btn_select)
        btn_highlight.connect("toggled", self.on_tool_toggled, "highlight")
        self.btn_highlight = btn_highlight
        
        btn_underline = Gtk.ToggleButton(icon_name="format-text-underline-symbolic")
        btn_underline.set_tooltip_text("Underline (Ctrl+U)")
        btn_underline.set_group(btn_select)
        btn_underline.connect("toggled", self.on_tool_toggled, "underline")
        self.btn_underline = btn_underline
        
        btn_text = Gtk.ToggleButton(icon_name="insert-text-symbolic") 
        btn_text.set_tooltip_text("Add Text")
        btn_text.set_group(btn_select)
        btn_text.connect("toggled", self.on_tool_toggled, "text")
        self.btn_text = btn_text
        
        btn_area = Gtk.ToggleButton(icon_name="shape-item-symbolic")
        btn_area.set_tooltip_text("Area Highlight")
        btn_area.set_group(btn_select)
        btn_area.connect("toggled", self.on_tool_toggled, "area")
        self.btn_area = btn_area

        box_tools.append(btn_select)
        box_tools.append(btn_highlight)
        box_tools.append(btn_underline)
        box_tools.append(btn_text)
        box_tools.append(btn_area)

        self.btn_add_image = Gtk.Button(icon_name="insert-image-symbolic")
        self.btn_add_image.set_tooltip_text("Add image (Ctrl+V pastes)")
        self.btn_add_image.connect("clicked", self._on_add_image_clicked)
        box_tools.append(self.btn_add_image)
        box_tools.append(self.build_search_button())

        return box_tools

    def build_filebox(self):
        box_file = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        box_file.add_css_class("linked")
        
        btn_open = Gtk.Button(icon_name="document-open-symbolic")
        btn_open.set_tooltip_text("Open PDF")
        btn_open.set_action_name("win.open_document")
        
        btn_save = Gtk.Button(icon_name="document-save-symbolic")
        btn_save.set_tooltip_text("Save (Ctrl+S)")
        btn_save.set_action_name("win.save")
        
        btn_save_as = Gtk.Button(icon_name="document-save-as-symbolic")
        btn_save_as.set_tooltip_text("Save As (Ctrl+Shift+S)")
        btn_save_as.set_action_name("win.save_as")
        
        btn_export = Gtk.Button(icon_name="export-symbolic")
        btn_export.set_tooltip_text("Export to PDF")
        btn_export.set_action_name("win.export")
        
        box_file.append(btn_open)
        box_file.append(btn_save)
        box_file.append(btn_save_as)
        box_file.append(btn_export)
        
        return box_file

    def build_viewbox(self):
        box_view = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        box_view.add_css_class("linked")
        
        btn_sidebar = Gtk.ToggleButton(icon_name="sidebar-show-symbolic")
        btn_sidebar.set_tooltip_text("Toggle Sidebar")
        btn_sidebar.set_action_name("win.toggle_sidebar")
        
        btn_reorder = Gtk.ToggleButton(icon_name="list-drag-handle-symbolic")
        btn_reorder.set_tooltip_text("Reorder and Delete Pages")
        btn_reorder.set_action_name("win.reorder_pages")
        
        btn_dual = Gtk.ToggleButton(icon_name="view-grid-symbolic")
        btn_dual.set_tooltip_text("Dual Page View")
        btn_dual.set_action_name("win.view_dual")
        
        btn_cont = Gtk.ToggleButton(icon_name="view-continuous-symbolic")
        btn_cont.set_tooltip_text("Continuous Scroll")
        btn_cont.set_action_name("win.view_continuous")
        
        box_view.append(btn_sidebar)
        box_view.append(btn_reorder)
        box_view.append(btn_dual)
        box_view.append(btn_cont)

        btn_reading = Gtk.ToggleButton()
        # The first icon the theme has is used
        btn_reading.set_child(Gtk.Image.new_from_gicon(Gio.ThemedIcon.new_from_names(
            ["view-reader-symbolic", "accessories-dictionary-symbolic"])))
        btn_reading.set_tooltip_text("Reading Mode")
        btn_reading.set_action_name("win.reading_mode")

        tint_menu = Gio.Menu()
        for tint_id, label, colour in TINTS:
            if colour:
                tint_menu.append(label, f"win.page_tint::{tint_id}")
        btn_tint = Gtk.MenuButton(icon_name="applications-graphics-symbolic")
        btn_tint.set_tooltip_text("Reading Mode Colour")
        btn_tint.set_menu_model(tint_menu)

        box_view.append(btn_reading)
        box_view.append(btn_tint)
        self.btn_reading = btn_reading
        self.btn_tint = btn_tint
        
        return box_view

    def build_zoombox(self):
        box_zoom = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        box_zoom.add_css_class("linked")
        
        btn_zoom_out = Gtk.Button(icon_name="zoom-out-symbolic")
        btn_zoom_out.set_action_name("win.zoom_out")
        
        btn_zoom_fit = Gtk.Button(icon_name="zoom-fit-best-symbolic")
        btn_zoom_fit.set_tooltip_text("Fit Width")
        btn_zoom_fit.set_action_name("win.zoom_reset")
        
        btn_zoom_in = Gtk.Button(icon_name="zoom-in-symbolic")
        btn_zoom_in.set_action_name("win.zoom_in")
        
        box_zoom.append(btn_zoom_out)
        box_zoom.append(btn_zoom_fit)
        box_zoom.append(btn_zoom_in)
        
        return box_zoom

    def on_tool_toggled(self, btn, tool_name):
        if btn.get_active():
            self.activate_tool(tool_name)
            # Only for a button click: update_ribbon_tool_state blocks this
            # handler, so switching tabs never annotates a selection.
            view = self.get_active_page()
            if tool_name in ('highlight', 'underline') and isinstance(view, PDFView):
                view.annotate_selection(tool_name)
    
    def get_active_page(self):
        """Get current PDFView."""
        page = self.tab_view.get_selected_page()
        if page:
            return page.get_child()
        return None
            
    def activate_tool(self, tool_name):
        self.active_tool_name = tool_name
        for i in range(self.tab_view.get_n_pages()):
            page_wrapper = self.tab_view.get_nth_page(i)
            view = page_wrapper.get_child()
            if hasattr(view, 'drawing_area') and view.drawing_area.selected_annotation:
                 view.drawing_area.selected_annotation = None
                 view.drawing_area.queue_draw()
            if hasattr(view, 'editor_popover') and view.editor_popover:
                 view.editor_popover.popdown()
            if hasattr(view, 'set_tool'):
                view.set_tool(tool_name)

    def grab_focus_on_click(self, gesture, n_press, x, y):
        self.grab_focus()
        
    def update_ribbon_tool_state(self, tool_name):
        self.btn_select.handler_block_by_func(self.on_tool_toggled)
        self.btn_highlight.handler_block_by_func(self.on_tool_toggled)
        self.btn_underline.handler_block_by_func(self.on_tool_toggled)
        self.btn_text.handler_block_by_func(self.on_tool_toggled)
        self.btn_area.handler_block_by_func(self.on_tool_toggled)
        
        try:
             if tool_name == 'highlight': self.btn_highlight.set_active(True)
             elif tool_name == 'underline': self.btn_underline.set_active(True)
             elif tool_name == 'text': self.btn_text.set_active(True)
             elif tool_name == 'area': self.btn_area.set_active(True)
             else: self.btn_select.set_active(True)
        finally:
             self.btn_select.handler_unblock_by_func(self.on_tool_toggled)
             self.btn_highlight.handler_unblock_by_func(self.on_tool_toggled)
             self.btn_underline.handler_unblock_by_func(self.on_tool_toggled)
             self.btn_text.handler_unblock_by_func(self.on_tool_toggled)
             self.btn_area.handler_unblock_by_func(self.on_tool_toggled)
             
        self.activate_tool(tool_name)

    def on_new_tab(self, action, param):
        self.add_empty_tab()

    @staticmethod
    def _show_history_step(view, op, ann):
        if op in ('text', 'style'):
            fit_text_box(ann)
        view.reload_page(ann.page_index)
        if op == 'transfer':
            # The picture changed pages, so the selection may be on a copy that is gone
            for container in view._active_containers.values():
                container.drawing_area.selected_annotation = None
            view.redraw_pages()
        if op == 'text':
            container = view._active_containers.get(ann.page_index)
            if container and container.page_view:
                container.page_view.drawing_area.text_restored(ann)

    def on_undo(self, action, param):
        selected = self.tab_view.get_selected_page()
        if not selected:
            return
        view = selected.get_child()
        if isinstance(view, PDFView):
            result = view.store.undo(set(view.page_order))
            if result:
                self._show_history_step(view, *result)

    def on_redo(self, action, param):
        selected = self.tab_view.get_selected_page()
        if not selected:
            return
        view = selected.get_child()
        if isinstance(view, PDFView):
            result = view.store.redo(set(view.page_order))
            if result:
                self._show_history_step(view, *result)



    def on_reading_mode_toggled(self, action, value):
        action.set_state(value)
        self._apply_page_tint()

    def on_page_tint_changed(self, action, value):
        action.set_state(value)
        # Picking a shade also turns reading mode on
        self.action_reading.change_state(GLib.Variant.new_boolean(True))

    def _current_tint(self):
        if not self.action_reading.get_state().get_boolean():
            return "original"
        return self.action_tint.get_state().get_string()

    def _apply_page_tint(self):
        for i in range(self.tab_view.get_n_pages()):
            view = self.tab_view.get_nth_page(i).get_child()
            if isinstance(view, PDFView):
                view.set_page_tint(self._current_tint())

    def on_reorder_toggled(self, action, value):
        """Window-wide reorder mode; each tab keeps its own page-move history."""
        enabled = value.get_boolean()
        action.set_state(value)
        for i in range(self.tab_view.get_n_pages()):
            view = self.tab_view.get_nth_page(i).get_child()
            sidebar = getattr(view, 'sidebar', None)
            if sidebar:
                sidebar.set_reorder_enabled(enabled)

    def _apply_global_view_state(self, view):
        """Push the window-wide dual / continuous / reorder state onto a tab."""
        if not isinstance(view, PDFView) or not view.document:
            return
        dual = self.lookup_action("view_dual").get_state().get_boolean()
        cont = self.lookup_action("view_continuous").get_state().get_boolean()
        view.set_dual_page_mode(dual)
        view.set_continuous_scroll(cont)
        view.set_page_tint(self._current_tint())
        sidebar = getattr(view, 'sidebar', None)
        if sidebar:
            sidebar.set_dual_mode(dual)
            sidebar.set_reorder_enabled(self.action_reorder.get_state().get_boolean())

    def add_empty_tab(self):
        page = self.tab_view.append(EmptyView())
        page.set_title("New Tab")
        self.tab_view.set_selected_page(page)

    def _make_dirty_callback(self, page, view):
        def on_dirty_changed(is_dirty):
            self.update_tab_status(page, is_dirty or view.has_page_changes())
        return on_dirty_changed

    def open_pdf_tab(self, file):
        new_file_path = file.get_path()
        if new_file_path:
            for i in range(self.tab_view.get_n_pages()):
                page_wrapper = self.tab_view.get_nth_page(i)
                view = page_wrapper.get_child()
                if isinstance(view, PDFView) and hasattr(view, 'file') and view.file:
                    if view.file.get_path() == new_file_path:
                        self.tab_view.set_selected_page(page_wrapper)
                        return

        pdf_view = PDFView(file)

        if self.active_tool_name:
            pdf_view.set_tool(self.active_tool_name)

        page = self.tab_view.append(pdf_view)
        page.set_title(file.get_basename())
        page.set_icon(None)

        pdf_view.store.on_dirty_changed = self._make_dirty_callback(page, pdf_view)
        # document-loaded is connected by _on_page_attached, during append()

        self.tab_view.set_selected_page(page)
        # A locked file is explained once unlocked (on_pdf_document_loaded)
        if pdf_view.document:
            self._explain_restrictions(pdf_view)
        SessionManager.get().schedule_save()

    @staticmethod
    def _show_page(view, index):
        view.scroll_to_page(index)
        view.grab_focus()

    def _attach_sidebar(self, view):
        """Create a ThumbnailSidebar for a PDFView and wire all signals."""
        sidebar = ThumbnailSidebar()
        # Connect to the view, not this window: the tab may move to another one
        sidebar.connect('page-selected',
                        lambda _s, index, v=view: InlineaWindow._show_page(v, index))
        sidebar.connect('pages-reordered',
                        lambda _s, order, v=view: v.reorder_pages(order))
        sidebar.connect('reset-order-requested', lambda _s, v=view: v.reset_page_order())
        sidebar.connect('undo-move-requested', lambda _s, v=view: v.undo_page_order())
        sidebar.connect('redo-move-requested', lambda _s, v=view: v.redo_page_order())
        sidebar.can_insert = view.can_edit_pages
        sidebar.connect('insert-page-requested',
                        lambda _s, position, v=view: v.request_insert_page(position))
        sidebar.connect('delete-page-requested',
                        lambda _s, page, v=view: v.request_delete_page(page))
        sidebar.connect('restore-page-requested',
                        lambda _s, page, v=view: v.restore_page(page))
        sidebar.set_pages_allowed(view.permissions.pages)
        sidebar.set_reorder_enabled(self.action_reorder.get_state().get_boolean())
        sidebar.set_page_tint(view.page_tint)
        view.sidebar = sidebar
        return sidebar

    def on_pdf_document_loaded(self, view):
        if not hasattr(view, 'sidebar') or not view.sidebar:
            self._attach_sidebar(view)
            GLib.timeout_add(3000, self._deferred_sidebar_load, view)
            
        self.update_header_info(view)
        
        selected_page = self.tab_view.get_selected_page()
        if selected_page and selected_page.get_child() == view:
            self.action_toggle_sidebar.set_enabled(True)
            self.split_view.set_sidebar(view.sidebar)
            self.split_view.set_show_sidebar(self._sidebar_wanted)
            self._apply_global_view_state(view)
            self._apply_permissions(view)
            self._explain_restrictions(view)

    def _apply_permissions(self, view):
        """Enable only what the current tab's PDF allows (None: everything)."""
        annotate = view.permissions.annotate if view else True
        for button, label in ((self.btn_highlight, "Highlight (Ctrl+H)"),
                              (self.btn_underline, "Underline (Ctrl+U)"),
                              (self.btn_text, "Add Text"),
                              (self.btn_area, "Area Highlight")):
            if not annotate and button.get_active():
                self.update_ribbon_tool_state(None)
            button.set_sensitive(annotate)
            button.set_tooltip_text(
                label if annotate else "This PDF doesn't allow annotating")
        self.btn_add_image.set_sensitive(annotate)
        self.btn_add_image.set_tooltip_text(
            "Add image (Ctrl+V pastes)" if annotate else "This PDF doesn't allow annotating")
        self.action_reorder.set_enabled(view.permissions.pages if view else True)

    def _explain_restrictions(self, view):
        blocked = []
        if not view.permissions.annotate:
            blocked.append("annotating")
        if not view.permissions.pages:
            blocked.append("changing its pages")
        if blocked:
            toast = Adw.Toast.new(f"This PDF doesn't allow {' or '.join(blocked)}")
            toast.set_timeout(6)
            self.toast_overlay.add_toast(toast)

    def _deferred_sidebar_load(self, view):
        if view.get_parent() and hasattr(view, 'sidebar') and view.sidebar and view.document:
            view.sidebar.load_document(view.document, view.render_uri, view.page_order)
        return False

    def update_tab_status(self, page, is_dirty):
        title = page.get_title()
        if not title: return
        
        clean_title = title
        if title.startswith("* "):
            clean_title = title[2:]
            
        if is_dirty:
            page.set_title(f"* {clean_title}")
        else:
            page.set_title(clean_title)

    def on_zoom_in(self, action, param):
        selected = self.tab_view.get_selected_page()
        if selected:
            view = selected.get_child()
            if isinstance(view, PDFView):
                view.zoom_in()

    def on_zoom_out(self, action, param):
        selected = self.tab_view.get_selected_page()
        if selected:
            view = selected.get_child()
            if isinstance(view, PDFView):
                view.zoom_out()

    def on_zoom_reset(self, action, param):
        selected = self.tab_view.get_selected_page()
        if selected:
            view = selected.get_child()
            if isinstance(view, PDFView):
                view.zoom_reset()

    # ========== INSERT / DELETE PAGES ==========

    def show_insert_dialog(self, view, position):
        def on_choice(kind):
            if kind == "blank":
                self._insert_pages(view, position, page_factory.blank_page)
            elif kind == "image":
                self._choose_image(view, position)
            elif kind == "text":
                def on_text(text, columns, font_size):
                    return self._insert_pages(
                        view, position,
                        lambda w, h: page_factory.text_pages(text, w, h, columns, font_size))
                PasteTextDialog(self, on_text).present()

        show_insert_dialog(self, on_choice)

    def _choose_image(self, view, position):
        chooser = Gtk.FileChooserNative(
            title="Choose an Image",
            transient_for=self,
            action=Gtk.FileChooserAction.OPEN
        )
        image_filter = Gtk.FileFilter()
        image_filter.set_name("Images")
        image_filter.add_pixbuf_formats()
        chooser.add_filter(image_filter)

        def on_response(d, response):
            if response == Gtk.ResponseType.ACCEPT:
                path = d.get_file().get_path()
                self._insert_pages(
                    view, position,
                    lambda w, h: page_factory.image_page(path, w, h))
            d.destroy()
            self._image_chooser = None

        chooser.connect("response", on_response)
        self._image_chooser = chooser  # keep a reference while it is open
        chooser.show()

    def _insert_pages(self, view, position, build):
        """Insert the pages returned by build(width, height).

        Returns False on failure.
        """
        try:
            pages = build(*view.page_size_for(position))
            count = len(pages)
            entry = view.insert_pages(pages, position)
        except Exception:
            log.exception("Insert page failed")
            self.toast_overlay.add_toast(Adw.Toast.new("Could not add the page"))
            return False
        message = "Page added" if count == 1 else f"{count} pages added"
        self._show_undo_toast(view, message, entry)
        return True

    def delete_page(self, view, page_number):
        if len(view.page_order) <= 1:
            self.toast_overlay.add_toast(
                Adw.Toast.new("The only remaining page can't be deleted"))
            return
        entry = view.delete_page(page_number)
        if entry is not None:
            self._show_undo_toast(view, "Page deleted", entry)

    def _show_undo_toast(self, view, message, entry):
        toast = Adw.Toast.new(message)
        toast.set_button_label("Undo")
        toast.connect("button-clicked", lambda _t: view.undo_if_latest(entry))
        self.toast_overlay.add_toast(toast)

    @staticmethod
    def _removal_warning(count):
        pages = "page" if count == 1 else "pages"
        return f"{count} deleted {pages} will be removed from this file."

    def _confirm_page_removal(self, view, proceed):
        """Run proceed(), confirming first if the save will drop pages."""
        count = len(view.deleted_pages)
        if not count:
            proceed()
            return
        alert = Adw.MessageDialog(
            transient_for=self,
            heading="Remove Deleted Pages?",
            body=self._removal_warning(count))
        alert.add_response("cancel", "Cancel")
        alert.add_response("save", "Save")
        alert.set_response_appearance("save", Adw.ResponseAppearance.DESTRUCTIVE)
        alert.set_close_response("cancel")
        alert.connect("response",
                      lambda _d, resp: proceed() if resp == "save" else None)
        alert.present()

    def on_save(self, action, param):
        selected_page = self.tab_view.get_selected_page()
        if not selected_page: return
        view = selected_page.get_child()
        if not hasattr(view, 'store') or not hasattr(view, 'file'): return

        self._confirm_page_removal(view, lambda: self._try_save(view))

    def _try_save(self, view, path=None):
        """Save and report the result. Returns False if the save failed."""
        name = os.path.basename(path) if path else view.file.get_basename()
        try:
            view.save(path)
        except SaveBlocked as e:
            self.toast_overlay.add_toast(Adw.Toast.new(str(e)))
            return False
        except Exception:
            log.exception("Save failed for %s", name)
            self.toast_overlay.add_toast(Adw.Toast.new("Save Failed"))
            return False
        verb = "Saved" if not path or view.is_own_file(path) else "Saved to"
        self.toast_overlay.add_toast(Adw.Toast.new(f"{verb} {name}"))
        return True

    def on_save_as(self, action, param):
        selected_page = self.tab_view.get_selected_page()
        if not selected_page: return
        view = selected_page.get_child()
        if not hasattr(view, 'store'): return
        
        dialog = Gtk.FileChooserNative(
            title="Save Annotated PDF As",
            transient_for=self,
            action=Gtk.FileChooserAction.SAVE
        )
        
        filter_pdf = Gtk.FileFilter()
        filter_pdf.set_name("PDF Documents")
        filter_pdf.add_mime_type("application/pdf")
        dialog.add_filter(filter_pdf)
        
        orig_name = view.file.get_basename()
        dialog.set_current_name(orig_name.replace(".pdf", "") + "_annotated.pdf")
        
        def on_response(d, response):
            if response == Gtk.ResponseType.ACCEPT:
                path = d.get_file().get_path()
                if view.is_own_file(path):
                    self._confirm_page_removal(view, lambda: self._try_save(view, path))
                else:
                    self._try_save(view, path)
            d.destroy()

        dialog.connect("response", on_response)
        dialog.show()

    def on_export_pdf(self, action, param):
        selected_page = self.tab_view.get_selected_page()
        if not selected_page: return
        page = selected_page
        view = page.get_child()
        if not hasattr(view, 'store'): return
        if view.save_blocker():
            self.toast_overlay.add_toast(Adw.Toast.new(view.save_blocker()))
            return
        
        dialog = Gtk.FileChooserNative(
            title="Export Flattened PDF",
            transient_for=self,
            action=Gtk.FileChooserAction.SAVE
        )
        
        filter_pdf = Gtk.FileFilter()
        filter_pdf.set_name("PDF Documents")
        filter_pdf.add_mime_type("application/pdf")
        dialog.add_filter(filter_pdf)
        
        orig_name = view.file.get_basename()
        dialog.set_current_name(orig_name.replace(".pdf", "") + "_flattened.pdf")
        
        page_order = getattr(view, 'page_order', None) or None

        def on_response(d, response):
            if response == Gtk.ResponseType.ACCEPT:
                file = d.get_file()
                path = file.get_path()

                # After inserting pages, render_path is a working copy
                if view.is_own_file(path):
                    self.toast_overlay.add_toast(Adw.Toast.new(
                        "Export can't overwrite the open file. Choose another name"))
                    d.destroy()
                    return

                from inlinea.document.export import export_flattened_pdf
                success = export_flattened_pdf(view.render_path, view.store, path, page_order=page_order)
                
                
                if success:
                    toast = Adw.Toast.new(f"Exported to {file.get_basename()}")
                    self.toast_overlay.add_toast(toast)
                else:
                    toast = Adw.Toast.new("Export Failed")
                    self.toast_overlay.add_toast(toast)
            d.destroy()
            
        dialog.connect("response", on_response)
        dialog.show()
        
    def on_toggle_sidebar(self, action, param):
        show = not self._sidebar_wanted
        self._sidebar_wanted = show
        self.split_view.set_show_sidebar(show)
        action.set_state(GLib.Variant.new_boolean(show))

    def on_tab_changed(self, tab_view, param):
        self.search_bar.set_search_mode(False)  # it belonged to the last tab
        SessionManager.get().schedule_save()
        page = self.tab_view.get_selected_page()
        selected = page.get_child() if page else None
        self._apply_permissions(selected if isinstance(selected, PDFView) else None)
        
        if hasattr(self, 'current_view_signals') and self.current_view_signals:
            old_view, handler_ids = self.current_view_signals
            
            for hid in handler_ids:
                if old_view.handler_is_connected(hid):
                    old_view.disconnect(hid)
            self.current_view_signals = None

        if not page:
            self.split_view.set_sidebar(self.sidebar_placeholder)
            self.split_view.set_show_sidebar(False)
            
            self.action_toggle_sidebar.set_enabled(False)
                 
            self.page_indicator.clear()
            self.zoom_label.set_text("")
            self.header_separator.set_visible(False)
            return
            
        view = page.get_child()
        if isinstance(view, PDFView):
            if not getattr(view, 'sidebar', None) and view.document:
                self._attach_sidebar(view)
                GLib.timeout_add(3000, self._deferred_sidebar_load, view)
                
            if getattr(view, 'sidebar', None):
                self.action_toggle_sidebar.set_enabled(True)
                self.split_view.set_sidebar(view.sidebar)
                self.split_view.set_show_sidebar(self._sidebar_wanted)
            else:
                self.action_toggle_sidebar.set_enabled(False)
                self.split_view.set_sidebar(self.sidebar_placeholder)
                self.split_view.set_show_sidebar(False)
            
            current_tool = getattr(view, 'tool_mode', 'select')
            self.update_ribbon_tool_state(current_tool)
            
            self._apply_global_view_state(view)
            
            h1 = view.connect('page-changed', self.on_view_page_changed)
            h2 = view.connect('zoom-changed', self.on_view_zoom_changed)
            self.current_view_signals = (view, [h1, h2])
            
            if view.document:
                self.update_header_info(view)
                
            self.header_separator.set_visible(True)
        else:
            self.split_view.set_sidebar(self.sidebar_placeholder)
            self.split_view.set_show_sidebar(False)
            self.action_toggle_sidebar.set_enabled(False)
            
            self.page_indicator.clear()
            self.zoom_label.set_text("")
            self.header_separator.set_visible(False)

    def on_view_page_changed(self, view, page_index):
        active_page = self.tab_view.get_selected_page()
        if active_page and active_page.get_child() == view:
            if view.sidebar:
                 view.sidebar.select_page(page_index)
            self.update_header_info(view)

    def on_view_zoom_changed(self, view, scale):
        active_page = self.tab_view.get_selected_page()
        if active_page and active_page.get_child() == view:
            self.update_header_info(view)
            
    def _on_page_requested(self, _indicator, page_number):
        view = self.get_active_page()
        if not isinstance(view, PDFView) or not view.document:
            return
        view.scroll_to_page(page_number - 1)
        self.on_view_page_changed(view, view.current_page_index)
        view.grab_focus()

    def update_header_info(self, view):
        n_pages = len(view.page_slots) if hasattr(view, 'page_slots') else 0
        if n_pages > 0:
            self.page_indicator.set_pages(view.current_page_index + 1, n_pages)
            self.zoom_label.set_text(f"{int(view.scale * 100)}%")
        else:
            self.page_indicator.set_message("Loading...")
            self.zoom_label.set_text("")

    def on_view_dual_toggled(self, action, value):
        action.set_state(value)
        enabled = value.get_boolean()
        page = self.tab_view.get_selected_page()
        if page:
            view = page.get_child()
            if isinstance(view, PDFView):
                view.set_dual_page_mode(enabled)
                if view.sidebar:
                    view.sidebar.set_dual_mode(enabled)
                self.update_header_info(view)

    def on_view_continuous_toggled(self, action, value):
        action.set_state(value)
        enabled = value.get_boolean()
        page = self.tab_view.get_selected_page()
        if page:
            view = page.get_child()
            if isinstance(view, PDFView):
                view.set_continuous_scroll(enabled)
                self.update_header_info(view)
                
    def on_close_page(self, tab_view, page):
        view = page.get_child()
        if isinstance(view, PDFView) and view.has_unsaved_changes():
            self.prompt_save_changes([page], close_app=False)
            return True
        if isinstance(view, PDFView):
            view.discard_working_copy()
        return False
                
    def on_close_request(self, win):
        dirty_pages = []
        n = self.tab_view.get_n_pages()
        for i in range(n):
            page_wrapper = self.tab_view.get_nth_page(i)
            view = page_wrapper.get_child()
            if isinstance(view, PDFView) and view.has_unsaved_changes():
                dirty_pages.append(page_wrapper)
        
        if not dirty_pages:
            wm = WindowManager.get()
            # Save session BEFORE unregistering so this window's state is captured
            if len(wm.windows) <= 1:
                SessionManager.get().save_now(clean_exit=True)
            wm.unregister(self)
            return False 
        
        self.prompt_save_changes(dirty_pages, close_app=True)
        return True 

    # ========== MULTI-WINDOW SUPPORT ==========

    def _on_focus_changed(self, window, pspec):
        """Update WindowManager when this window gains focus."""
        if self.is_active():
            WindowManager.get().set_active(self)

    def on_move_tab_to_window(self, action, param):
        """Move the right-clicked tab to another window.
        
        If there is exactly one other window, transfers directly.
        If there are multiple other windows, shows a chooser dialog.
        """
        # get_menu_page() may return None on some libadwaita versions;
        # fall back to the currently selected page.
        page = None
        try:
            page = self.tab_view.get_menu_page()
        except AttributeError:
            pass
        if not page:
            page = self.tab_view.get_selected_page()
        if not page:
            return

        wm = WindowManager.get()
        others = [w for w in wm.windows if w is not self]

        if not others:
            toast = Adw.Toast.new("No other window to move tab to")
            self.toast_overlay.add_toast(toast)
            return

        if len(others) == 1:
            # Single target — transfer directly
            target = others[0]
            n = target.tab_view.get_n_pages()
            self.tab_view.transfer_page(page, target.tab_view, n)
            target.present()
            return

        # Multiple targets — show chooser dialog
        dialog = Adw.MessageDialog(
            transient_for=self,
            heading="Move Tab To…",
            body="Choose the target window:",
        )
        dialog.add_response("cancel", "Cancel")

        for idx, win in enumerate(others):
            resp_id = f"win_{idx}"
            label = self._get_window_label(win)
            dialog.add_response(resp_id, label)
            dialog.set_response_appearance(resp_id, Adw.ResponseAppearance.SUGGESTED)

        def on_response(dlg, resp):
            if resp.startswith("win_"):
                win_idx = int(resp.split("_")[1])
                if win_idx < len(others):
                    target = others[win_idx]
                    n = target.tab_view.get_n_pages()
                    self.tab_view.transfer_page(page, target.tab_view, n)
                    target.present()
            dlg.close()

        dialog.connect("response", on_response)
        dialog.present()

    @staticmethod
    def _get_window_label(win):
        """Build a descriptive label for a window from its tab titles."""
        titles = []
        for i in range(win.tab_view.get_n_pages()):
            p = win.tab_view.get_nth_page(i)
            t = p.get_title() or "Untitled"
            if t.startswith("* "):
                t = t[2:]
            titles.append(t)
        if not titles:
            return "Empty Window"
        if len(titles) <= 3:
            return ", ".join(titles)
        return f"{titles[0]}, {titles[1]} + {len(titles) - 2} more"

    def on_merge_window(self, action, param):
        """Merge all tabs from other windows into this window.
        
        Pulls every tab from every other open window into this one.
        Empty source windows auto-close via _on_page_detached.
        Also works via Ctrl+M.
        """
        wm = WindowManager.get()
        other_windows = [w for w in wm.windows if w is not self]

        if not other_windows:
            toast = Adw.Toast.new("No other windows to merge")
            self.toast_overlay.add_toast(toast)
            return

        merged_count = 0
        for other_win in other_windows:
            # Collect pages first (list mutates during transfer)
            pages = []
            for i in range(other_win.tab_view.get_n_pages()):
                page = other_win.tab_view.get_nth_page(i)
                view = page.get_child()
                if isinstance(view, PDFView):
                    pages.append(page)

            for page in pages:
                n = self.tab_view.get_n_pages()
                other_win.tab_view.transfer_page(page, self.tab_view, n)
                merged_count += 1

        if merged_count:
            toast = Adw.Toast.new(f"Merged {merged_count} tab{'s' if merged_count != 1 else ''}")
            self.toast_overlay.add_toast(toast)

    def _on_create_window(self, tab_view):
        """Handle tab detach: create a new window and return its TabView.
        
        Called by Adw.TabView when a tab is dragged out of the window.
        The returned TabView receives the transferred tab.
        """
        app = self.get_application()
        wm = WindowManager.get()
        new_window = wm.create_window(app, add_initial_tab=False)
        new_window.present()
        return new_window.tab_view

    def _on_page_attached(self, tab_view, page, position):
        """Rebind callbacks when a tab is transferred into this window.
        
        When a tab is dragged from another window, its PDFView's callbacks
        (on_dirty_changed, document-loaded) still point to the old window.
        We rebind them here.
        """
        view = page.get_child()
        if isinstance(view, PDFView):
            # Rebind dirty-change callback to update THIS window's tab title
            view.store.on_dirty_changed = self._make_dirty_callback(page, view)
            
            # Reconnect document-loaded signal to this window
            # First disconnect any existing handler from the old window
            try:
                view.disconnect_by_func(self.on_pdf_document_loaded)
            except TypeError:
                pass  # Not connected to this window yet — that's expected
            
            # Connect to this window
            view.connect('document-loaded', self.on_pdf_document_loaded)
            
            SessionManager.get().schedule_save()
            
            # Remove empty tabs since we now have a real document tab
            self._remove_empty_tabs()

    def _on_page_detached(self, tab_view, page, position):
        """Handle tab removal: auto-close window if empty.
        
        When the last tab is detached/closed from a secondary window,
        close the window. If this is the last window, show EmptyView instead.
        Auto-close is deferred so in-flight DnD transfers complete first.
        """
        SessionManager.get().schedule_save()
        if tab_view.get_n_pages() == 0:
            wm = WindowManager.get()
            if len(wm.windows) > 1:
                # Secondary window — defer close so DnD transfer can finish
                GLib.idle_add(self._auto_close_if_empty)
            else:
                # Last window — show empty tab instead of closing
                self.add_empty_tab()

    def _auto_close_if_empty(self):
        """Close this window if it's still empty and not the last one."""
        if self.tab_view.get_n_pages() == 0:
            wm = WindowManager.get()
            if len(wm.windows) > 1:
                wm.unregister(self)
                self.close()
        return False

    def _remove_empty_tabs(self):
        """Remove any EmptyView tabs (used after a real tab is attached).
        
        Deferred via GLib.idle_add to avoid re-entrant issues when called
        from within page-attached signal handlers.
        """
        def _do_remove():
            to_remove = []
            for i in range(self.tab_view.get_n_pages()):
                page = self.tab_view.get_nth_page(i)
                if isinstance(page.get_child(), EmptyView):
                    to_remove.append(page)
            for page in to_remove:
                self.tab_view.close_page(page)
            return False
        GLib.idle_add(_do_remove)

    # ========== SESSION STATE ==========

    def get_session_state(self):
        """Return serializable session state for this window."""
        tabs = []
        active_idx = 0
        selected = self.tab_view.get_selected_page()

        for i in range(self.tab_view.get_n_pages()):
            page = self.tab_view.get_nth_page(i)
            view = page.get_child()

            if page == selected:
                active_idx = len(tabs)  # index into the *tabs* list we're building

            if isinstance(view, PDFView) and hasattr(view, 'file') and view.file:
                tabs.append({
                    "file_path": view.file.get_path(),
                    "page_index": view.current_page_index,
                    "scroll_offset": view.vadjustment.get_value(),
                    "zoom": view.scale,
                    "is_dual_mode": view.is_dual_mode,
                    "is_continuous": view.is_continuous,
                })

        return {
            "tabs": tabs,
            "active_tab_index": active_idx,
            "sidebar_visible": self.split_view.get_show_sidebar(),
        }

    def restore_session_tabs(self, window_data, toast_overlay=None):
        """Open PDFs from session data and restore viewport state.

        Args:
            window_data: Dict with 'tabs', 'active_tab_index'. The sidebar
                always starts closed, so any saved 'sidebar_visible' is ignored.
            toast_overlay: Optional Adw.ToastOverlay to show missing-file toasts.
        """
        # View modes are window-wide; take them from the tab that was active.
        tabs = window_data.get("tabs", [])
        idx = window_data.get("active_tab_index", 0)
        active_data = tabs[idx] if 0 <= idx < len(tabs) else (tabs[0] if tabs else {})
        self.lookup_action("view_dual").set_state(
            GLib.Variant.new_boolean(active_data.get("is_dual_mode", False)))
        self.lookup_action("view_continuous").set_state(
            GLib.Variant.new_boolean(active_data.get("is_continuous", True)))

        missing_files = []
        restored_pages = []  # (TabPage, tab_data) pairs for deferred restore

        for tab_data in window_data.get("tabs", []):
            file_path = tab_data.get("file_path")
            if not file_path or not os.path.exists(file_path):
                if file_path:
                    missing_files.append(os.path.basename(file_path))
                continue

            gfile = Gio.File.new_for_path(file_path)
            self.open_pdf_tab(gfile)

            # The tab we just opened is the last one
            page = self.tab_view.get_nth_page(self.tab_view.get_n_pages() - 1)
            restored_pages.append((page, tab_data))

        # Restore active tab
        active_idx = window_data.get("active_tab_index", 0)
        if restored_pages and 0 <= active_idx < len(restored_pages):
            self.tab_view.set_selected_page(restored_pages[active_idx][0])

        # Defer zoom/scroll restoration until each document finishes loading
        for page, tab_data in restored_pages:
            view = page.get_child()
            if isinstance(view, PDFView):
                self._defer_viewport_restore(view, tab_data)

        # Toast for missing files
        overlay = toast_overlay or self.toast_overlay
        if missing_files and overlay:
            names = ", ".join(missing_files)
            toast = Adw.Toast.new(f"Could not find: {names}")
            toast.set_timeout(5)
            overlay.add_toast(toast)

    def _defer_viewport_restore(self, view, tab_data):
        """Wait for document-loaded, then restore zoom/scroll/mode."""
        def on_loaded(v):
            # Restore dual/continuous mode
            is_dual = tab_data.get("is_dual_mode", False)
            is_cont = tab_data.get("is_continuous", True)
            if is_dual != v.is_dual_mode:
                v.set_dual_page_mode(is_dual)
            if is_cont != v.is_continuous:
                v.set_continuous_scroll(is_cont)

            # Restore zoom
            saved_zoom = tab_data.get("zoom", 1.0)
            if abs(saved_zoom - v.scale) > 0.01:
                v._set_scale_and_scroll(v._clamp_scale(saved_zoom))

            # Restore scroll position after a brief layout settle
            saved_scroll = tab_data.get("scroll_offset", 0.0)
            saved_page = tab_data.get("page_index", 0)
            GLib.timeout_add(150, self._apply_scroll_restore, v, saved_scroll, saved_page)

            # Disconnect this one-shot handler
            try:
                v.disconnect_by_func(on_loaded)
            except TypeError:
                pass

        view.connect('document-loaded', on_loaded)

    @staticmethod
    def _apply_scroll_restore(view, scroll_offset, page_index):
        """Apply saved scroll position, falling back to page navigation."""
        if scroll_offset > 0:
            view.vadjustment.set_value(scroll_offset)
        elif page_index > 0:
            view.scroll_to_page(page_index)
        return False  # Don't repeat


    def prompt_save_changes(self, dirty_pages, close_app=True):
        count = len(dirty_pages)
        
        if count == 1:
            page = dirty_pages[0]
            title = page.get_title()
            if title.startswith("* "): title = title[2:]
            
            msg = f"Save changes to '{title}' before closing?"
            heading = "Save Changes?"
        else:
            heading = "Unsaved Changes"
            msg = "The following documents have unsaved changes:"

        removed = sum(len(getattr(p.get_child(), 'deleted_pages', []))
                      for p in dirty_pages)
        if removed:
            pages = "page" if removed == 1 else "pages"
            msg += f"\n\nSaving will permanently remove {removed} deleted {pages}."

        alert = Adw.MessageDialog(
            transient_for=self,
            heading=heading,
            body=msg
        )
        
        if count > 1:
            filenames = []
            for page in dirty_pages:
                t = page.get_title()
                if t.startswith("* "): t = t[2:]
                filenames.append(t)
            
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
            box.set_margin_top(10)
            box.set_margin_bottom(10)
            
            list_text = "\n".join([f"• {name}" for name in filenames])
            lbl = Gtk.Label(label=list_text)
            lbl.set_xalign(0) # Left align
            lbl.add_css_class("body")
            
            box.append(lbl)
            alert.set_extra_child(box)
        
        alert.add_response("cancel", "Cancel")
        
        if count > 1:
            alert.add_response("discard", "Discard & Quit")
            alert.add_response("save", "Save All & Quit")
        else:
            alert.add_response("discard", "Discard")
            alert.add_response("save", "Save")
            
        alert.set_response_appearance("discard", Adw.ResponseAppearance.DESTRUCTIVE)
        alert.set_response_appearance("save", Adw.ResponseAppearance.SUGGESTED)
        
        def on_response(dlg, resp):
            if resp == "discard":
                if close_app:
                    try: self.disconnect_by_func(self.on_close_request)
                    except TypeError: pass  # already disconnected
                    wm = WindowManager.get()
                    # Save session BEFORE unregistering
                    if len(wm.windows) <= 1:
                        SessionManager.get().save_now(clean_exit=True)
                    wm.unregister(self)
                    self.close()
                else:
                    page = dirty_pages[0] 
                    page.get_child().discard_working_copy()
                    self.tab_view.close_page_finish(page, True)
                    
            elif resp == "save":
                failed_pages = []
                for page in dirty_pages:
                    view = page.get_child()
                    if isinstance(view, PDFView):
                        try:
                            view.save()
                        except Exception:
                            log.exception("Save failed for %s", view.file.get_basename())
                            failed_pages.append(page)

                if failed_pages:
                    count = len(failed_pages)
                    if count == 1:
                        name = failed_pages[0].get_title() or "document"
                        if name.startswith("* "): name = name[2:]
                        toast = Adw.Toast.new(f"Save failed for '{name}'")
                    else:
                        toast = Adw.Toast.new(f"Save failed for {count} documents")
                    self.toast_overlay.add_toast(toast)

                if close_app:
                    if failed_pages:
                        # Abort quit — keep failed tabs open so user can retry
                        pass
                    else:
                        try: self.disconnect_by_func(self.on_close_request)
                        except TypeError: pass  # already disconnected
                        wm = WindowManager.get()
                        if len(wm.windows) <= 1:
                            SessionManager.get().save_now(clean_exit=True)
                        wm.unregister(self)
                        self.close()
                else:
                    page = dirty_pages[0]
                    if page in failed_pages:
                        # Reject the close — keep tab alive
                        self.tab_view.close_page_finish(page, False)
                    else:
                        page.get_child().discard_working_copy()
                        self.tab_view.close_page_finish(page, True)
            
            else: # Cancel
                 if not close_app:
                    # Explicitly reject the close request so AdwTabView resets state
                    page = dirty_pages[0]
                    self.tab_view.close_page_finish(page, False)
                    # Force update status to ensure * remains visible if needed
                    view = page.get_child()
                    if hasattr(view, 'store'):
                        self.update_tab_status(page, view.has_unsaved_changes())
            
            dlg.close()
                
        alert.connect("response", on_response)
        alert.present()


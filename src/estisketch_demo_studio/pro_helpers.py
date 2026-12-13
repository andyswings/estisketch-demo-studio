"""Non-blocking GTK4 dialog automation and EstiSketch Pro availability helpers."""

from __future__ import annotations

from dataclasses import dataclass
import importlib
from pathlib import Path
from typing import TYPE_CHECKING, Any, Iterator, Sequence

if TYPE_CHECKING:
    from .replay import DemoStep


@dataclass(frozen=True)
class ProAvailability:
    """Status of EstiSketch Pro add-on presence and license activation."""

    installed: bool
    licensed: bool
    available: bool
    reason: str


def detect_pro_availability(
    *,
    app: Any = None,
    license_path: Path | None = None,
    public_key_pem: bytes | None = None,
) -> ProAvailability:
    """Detect whether ``estisketch_pro`` is importable and licensed without failing."""
    _ = app  # Reserved for future plugin-manager inspection.
    try:
        importlib.import_module("estisketch_pro")
    except ImportError:
        return ProAvailability(
            installed=False,
            licensed=False,
            available=False,
            reason="EstiSketch Pro add-on is not installed.",
        )
    except Exception as exc:
        return ProAvailability(
            installed=False,
            licensed=False,
            available=False,
            reason=f"EstiSketch Pro unavailable: {exc}",
        )

    try:
        licensing_mod = importlib.import_module("estisketch_pro.Licensing")
        check_fn = getattr(licensing_mod, "is_license_active", None)
        if not callable(check_fn):
            return ProAvailability(
                installed=True,
                licensed=False,
                available=False,
                reason="EstiSketch Pro licensing module unavailable.",
            )
        active = bool(
            check_fn(
                license_path=license_path,
                public_key_pem=public_key_pem,
            )
        )
    except Exception as exc:
        return ProAvailability(
            installed=True,
            licensed=False,
            available=False,
            reason=f"Unable to verify EstiSketch Pro license: {exc}",
        )

    if active:
        return ProAvailability(
            installed=True,
            licensed=True,
            available=True,
            reason="EstiSketch Pro ready",
        )
    return ProAvailability(
        installed=True,
        licensed=False,
        available=False,
        reason="Activate an EstiSketch Pro license to run Pro Walkthroughs.",
    )


def is_pro_available(app: Any = None) -> bool:
    """Return ``True`` when ``estisketch_pro`` is installed and licensed."""
    return detect_pro_availability(app=app).available


def _get_gtk() -> Any | None:
    """Lazily import GTK4 without hard-failing in minimal headless environments."""
    try:
        import gi

        gi.require_version("Gtk", "4.0")
        from gi.repository import Gtk

        return Gtk
    except Exception:
        return None


def iter_widget_tree(root: Any) -> Iterator[Any]:
    """Yield ``root`` and all descendant GTK4 widgets without revisiting cycles."""
    if root is None:
        return
    gtk = _get_gtk()
    combo_cls = getattr(gtk, "ComboBox", None) if gtk is not None else None
    visited: dict[int, Any] = {}
    stack: list[Any] = [root]

    while stack:
        widget = stack.pop(0)
        if widget is None:
            continue
        wid = id(widget)
        if wid in visited:
            continue
        visited[wid] = widget
        yield widget

        children: list[Any] = []
        if hasattr(widget, "get_first_child"):
            try:
                child = widget.get_first_child()
                while child is not None:
                    children.append(child)
                    child = child.get_next_sibling()
            except Exception:
                pass

        for getter_name in ("get_child", "get_content_area", "get_start_child", "get_end_child"):
            if (
                getter_name == "get_child"
                and combo_cls is not None
                and isinstance(widget, combo_cls)
            ):
                continue
            getter = getattr(widget, getter_name, None)
            if callable(getter):
                try:
                    sub = getter()
                    if sub is not None:
                        children.append(sub)
                except Exception:
                    pass

        if gtk is not None and isinstance(widget, gtk.Notebook):
            try:
                n_pages = int(widget.get_n_pages())
                for idx in range(n_pages):
                    page = widget.get_nth_page(idx)
                    if page is not None:
                        children.append(page)
                    tab_lbl = widget.get_tab_label(page) if page is not None else None
                    if tab_lbl is not None:
                        children.append(tab_lbl)
            except Exception:
                pass

        if gtk is not None and isinstance(widget, gtk.Stack):
            try:
                pages = widget.get_pages()
                n_items = int(pages.get_n_items())
                for idx in range(n_items):
                    page_obj = pages.get_item(idx)
                    child = page_obj.get_child() if hasattr(page_obj, "get_child") else None
                    if child is not None:
                        children.append(child)
            except Exception:
                pass

        for sub in children:
            if sub is not None and id(sub) not in visited:
                stack.append(sub)


def _widget_text(widget: Any) -> str:
    """Extract readable text or label from a GTK widget or row."""
    if widget is None:
        return ""
    gtk = _get_gtk()
    parts: list[str] = []

    if gtk is not None and isinstance(widget, gtk.Label):
        txt = widget.get_text() or ""
        if txt.strip():
            return txt.strip()

    for attr in ("get_label", "get_text"):
        fn = getattr(widget, attr, None)
        if callable(fn):
            try:
                val = fn()
                if isinstance(val, str) and val.strip():
                    parts.append(val.strip())
            except Exception:
                pass

    if parts:
        return " ".join(parts)

    child_getter = getattr(widget, "get_child", None)
    if callable(child_getter):
        try:
            inner = child_getter()
            if inner is not None and inner is not widget:
                sub_txt = _widget_text(inner)
                if sub_txt:
                    return sub_txt
        except Exception:
            pass

    if gtk is not None and isinstance(widget, (gtk.Box, gtk.ListBoxRow)):
        sub_parts: list[str] = []
        for desc in iter_widget_tree(widget):
            if desc is widget:
                continue
            if isinstance(desc, gtk.Label):
                t = (desc.get_text() or "").strip()
                if t:
                    sub_parts.append(t)
        return " ".join(sub_parts)
    return ""


def _associated_label_text(widget: Any) -> str:
    """Collect text identifying ``widget`` from its own attributes and nearby labels."""
    if widget is None:
        return ""
    gtk = _get_gtk()
    tokens: list[str] = []

    own = _widget_text(widget)
    if own:
        tokens.append(own)

    for attr in ("get_placeholder_text", "get_tooltip_text", "get_name"):
        fn = getattr(widget, attr, None)
        if callable(fn):
            try:
                val = fn()
                if isinstance(val, str) and val.strip():
                    tokens.append(val.strip())
            except Exception:
                pass

    parent = widget.get_parent() if hasattr(widget, "get_parent") else None
    if parent is not None and gtk is not None:
        if isinstance(parent, gtk.Box):
            try:
                sib = parent.get_first_child()
                while sib is not None:
                    if sib is not widget and isinstance(sib, gtk.Label):
                        t = (sib.get_text() or "").strip()
                        if t:
                            tokens.append(t)
                    sib = sib.get_next_sibling()
            except Exception:
                pass
        elif isinstance(parent, gtk.Grid):
            try:
                pos = parent.query_child(widget)
                if pos and len(pos) >= 2:
                    row_idx = int(pos[1])
                    col0 = parent.get_child_at(0, row_idx)
                    if col0 is not None and col0 is not widget:
                        t = _widget_text(col0)
                        if t:
                            tokens.append(t)
            except Exception:
                pass

    return " ".join(tokens)


def find_active_window(
    title_substring: str,
    *,
    app: Any = None,
    tracked_windows: Sequence[Any] = (),
) -> Any | None:
    """Find the most recent open window matching ``title_substring``."""
    needle = (title_substring or "").strip().lower()
    candidates: list[Any] = list(reversed(list(tracked_windows)))

    gtk = _get_gtk()
    if gtk is not None and hasattr(gtk.Window, "list_toplevels"):
        try:
            toplevels = gtk.Window.list_toplevels()
            for idx in range(len(toplevels) - 1, -1, -1):
                candidates.append(toplevels[idx])
        except Exception:
            pass

    if app is not None and hasattr(app, "get_windows"):
        try:
            for win in reversed(list(app.get_windows())):
                candidates.append(win)
        except Exception:
            pass

    seen: set[int] = set()
    for win in candidates:
        if win is None or id(win) in seen:
            continue
        seen.add(id(win))
        title_fn = getattr(win, "get_title", None)
        title = str(title_fn() or "") if callable(title_fn) else ""
        if not needle or needle in title.lower():
            return win
    return None


def switch_notebook_tab(root: Any, tab: int | str) -> bool:
    """Switch a ``Gtk.Notebook`` page by zero-based index or label substring."""
    gtk = _get_gtk()
    if gtk is None or root is None:
        return False

    notebooks = [w for w in iter_widget_tree(root) if isinstance(w, gtk.Notebook)]
    if not notebooks:
        return False

    if isinstance(tab, int):
        for nb in notebooks:
            if 0 <= tab < nb.get_n_pages():
                nb.set_current_page(tab)
                return True
        return False

    needle = str(tab).strip().lower()
    if not needle:
        return False

    # Pass 1: exact match; Pass 2: substring match
    for exact in (True, False):
        for nb in notebooks:
            n_pages = nb.get_n_pages()
            for idx in range(n_pages):
                page = nb.get_nth_page(idx)
                lbl_w = nb.get_tab_label(page) if page is not None else None
                lbl_txt = _widget_text(lbl_w).strip().lower()
                if not lbl_txt:
                    continue
                if (exact and lbl_txt == needle) or (not exact and needle in lbl_txt):
                    nb.set_current_page(idx)
                    return True
    return False


def switch_stack_page(root: Any, page: str) -> bool:
    """Switch a ``Gtk.Stack`` visible child by child name or page title."""
    gtk = _get_gtk()
    if gtk is None or root is None:
        return False

    needle = str(page).strip().lower()
    if not needle:
        return False

    for stack in iter_widget_tree(root):
        if not isinstance(stack, gtk.Stack):
            continue
        direct = stack.get_child_by_name(str(page))
        if direct is not None:
            stack.set_visible_child(direct)
            return True
        try:
            pages = stack.get_pages()
            for idx in range(pages.get_n_items()):
                pg = pages.get_item(idx)
                child = pg.get_child() if hasattr(pg, "get_child") else None
                if child is None:
                    continue
                name = str(pg.get_name() or "") if hasattr(pg, "get_name") else ""
                title = str(pg.get_title() or "") if hasattr(pg, "get_title") else ""
                if needle in name.lower() or needle in title.lower():
                    stack.set_visible_child(child)
                    return True
        except Exception:
            continue
    return False


def switch_tab(root: Any, tab: int | str) -> bool:
    """Switch a ``Gtk.Notebook`` tab or ``Gtk.Stack`` page cleanly."""
    if switch_notebook_tab(root, tab):
        return True
    if isinstance(tab, str):
        return switch_stack_page(root, tab)
    return False


def set_expander_expanded(
    root: Any, label_substring: str, expanded: bool = True
) -> bool:
    """Expand or collapse a ``Gtk.Expander`` matching ``label_substring``."""
    gtk = _get_gtk()
    if gtk is None or root is None:
        return False
    needle = (label_substring or "").strip().lower()
    for w in iter_widget_tree(root):
        if isinstance(w, gtk.Expander):
            lbl = (w.get_label() or "").strip().lower()
            if not needle or needle in lbl:
                w.set_expanded(bool(expanded))
                return True
    return False


def set_spin_button(root: Any, label_substring: str, value: float) -> bool:
    """Update a ``Gtk.SpinButton`` whose associated label matches ``label_substring``."""
    gtk = _get_gtk()
    if gtk is None or root is None:
        return False
    needle = (label_substring or "").strip().lower()
    for w in iter_widget_tree(root):
        if isinstance(w, gtk.SpinButton):
            ctx = _associated_label_text(w).lower()
            if not needle or needle in ctx:
                w.set_value(float(value))
                return True
    return False


def set_entry_text(
    root: Any,
    label_or_placeholder: str,
    text: str,
    *,
    activate: bool = True,
) -> bool:
    """Update a ``Gtk.Entry`` or ``Gtk.SearchEntry`` and optionally trigger commit."""
    gtk = _get_gtk()
    if gtk is None or root is None:
        return False
    needle = (label_or_placeholder or "").strip().lower()
    entry_types: tuple[Any, ...] = (gtk.Entry, gtk.SearchEntry)
    for w in iter_widget_tree(root):
        if isinstance(w, entry_types):
            ctx = _associated_label_text(w).lower()
            if not needle or needle in ctx:
                w.set_text(str(text))
                if activate:
                    if isinstance(w, gtk.SearchEntry):
                        w.emit("search-changed")
                    else:
                        w.emit("activate")
                return True
    return False


def _dropdown_item_strings(dropdown: Any) -> list[str]:
    model = dropdown.get_model() if hasattr(dropdown, "get_model") else None
    if model is None:
        return []
    n_items = int(model.get_n_items()) if hasattr(model, "get_n_items") else 0
    items: list[str] = []
    for idx in range(n_items):
        if hasattr(model, "get_string"):
            items.append(str(model.get_string(idx) or ""))
        elif hasattr(model, "get_item"):
            obj = model.get_item(idx)
            if hasattr(obj, "get_string"):
                items.append(str(obj.get_string() or ""))
            else:
                items.append(str(obj or ""))
    return items


def _select_dropdown(dropdown: Any, selection: int | str) -> bool:
    items = _dropdown_item_strings(dropdown)
    if isinstance(selection, int):
        if 0 <= selection < len(items):
            dropdown.set_selected(selection)
            return True
        return False
    needle = str(selection).strip().lower()
    for exact in (True, False):
        for idx, text in enumerate(items):
            low = text.strip().lower()
            if (exact and low == needle) or (not exact and needle in low):
                dropdown.set_selected(idx)
                return True
    return False


def _select_combobox_text(combo: Any, selection: int | str) -> bool:
    if isinstance(selection, int):
        combo.set_active(selection)
        return combo.get_active() == selection

    raw = str(selection).strip()
    if combo.set_active_id(raw):
        return True

    model = combo.get_model()
    if model is None:
        return False
    needle = raw.lower()
    for exact in (True, False):
        it = model.get_iter_first()
        idx = 0
        while it is not None:
            text_val = str(model.get_value(it, 0) or "")
            id_val = ""
            try:
                if model.get_n_columns() > 1:
                    id_val = str(model.get_value(it, 1) or "")
            except Exception:
                pass
            for cand in (text_val, id_val):
                low = cand.strip().lower()
                if low and ((exact and low == needle) or (not exact and needle in low)):
                    combo.set_active(idx)
                    return True
            it = model.iter_next(it)
            idx += 1
    return False


def set_dropdown_selection(
    root: Any,
    label_or_item: str,
    selection: int | str,
) -> bool:
    """Select an item in a ``Gtk.DropDown`` or ``Gtk.ComboBoxText``."""
    gtk = _get_gtk()
    if gtk is None or root is None:
        return False
    needle = (label_or_item or "").strip().lower()
    combo_cls = getattr(gtk, "ComboBoxText", None)
    widgets = list(iter_widget_tree(root))

    def _apply(w: Any) -> bool:
        if isinstance(w, gtk.DropDown):
            return _select_dropdown(w, selection)
        if combo_cls is not None and isinstance(w, combo_cls):
            return _select_combobox_text(w, selection)
        return False

    # First pass: match associated label
    if needle:
        for w in widgets:
            is_dd = isinstance(w, gtk.DropDown)
            is_cb = combo_cls is not None and isinstance(w, combo_cls)
            if not (is_dd or is_cb):
                continue
            ctx = _associated_label_text(w).lower()
            if needle in ctx and _apply(w):
                return True

    # Fallback pass: match first dropdown/combo whose options contain selection
    for w in widgets:
        is_dd = isinstance(w, gtk.DropDown)
        is_cb = combo_cls is not None and isinstance(w, combo_cls)
        if (is_dd or is_cb) and _apply(w):
            return True
    return False


def set_check_button(root: Any, label_substring: str, active: bool) -> bool:
    """Toggle a ``Gtk.CheckButton`` or ``Gtk.Switch`` matching ``label_substring``."""
    gtk = _get_gtk()
    if gtk is None or root is None:
        return False
    needle = (label_substring or "").strip().lower()
    for w in iter_widget_tree(root):
        if isinstance(w, (gtk.CheckButton, gtk.Switch)):
            ctx = _associated_label_text(w).lower()
            if not needle or needle in ctx:
                w.set_active(bool(active))
                return True
    return False


def select_listbox_row(root: Any, text_substring: str) -> bool:
    """Select the first ``Gtk.ListBoxRow`` whose text matches ``text_substring``."""
    gtk = _get_gtk()
    if gtk is None or root is None:
        return False
    needle = (text_substring or "").strip().lower()
    for lb in iter_widget_tree(root):
        if not isinstance(lb, gtk.ListBox):
            continue
        idx = 0
        while True:
            row = lb.get_row_at_index(idx)
            if row is None:
                break
            row_txt = _widget_text(row).lower()
            if not needle or needle in row_txt:
                lb.select_row(row)
                return True
            idx += 1
    return False


def click_button(root: Any, label_substring: str) -> bool:
    """Emit ``clicked`` on a ``Gtk.Button`` or ``Gtk.ToggleButton``."""
    gtk = _get_gtk()
    if gtk is None or root is None:
        return False
    needle = (label_substring or "").strip().lower()
    buttons = [
        w for w in iter_widget_tree(root) if isinstance(w, (gtk.Button, gtk.ToggleButton))
    ]
    for exact in (True, False):
        for btn in buttons:
            lbl = (_widget_text(btn) or "").strip().lower()
            if not lbl:
                continue
            if (exact and lbl == needle) or (not exact and needle in lbl):
                btn.emit("clicked")
                return True
    return False


def set_dialog_response(dialog: Any, response_id: int) -> bool:
    """Emit a response signal on a ``Gtk.Dialog`` without blocking."""
    gtk = _get_gtk()
    if gtk is None or dialog is None:
        return False
    if isinstance(dialog, gtk.Dialog) or hasattr(dialog, "response"):
        try:
            dialog.response(int(response_id))
            return True
        except Exception:
            return False
    return False


def scroll_widget_to_fraction(root: Any, fraction: float) -> bool:
    """Scroll the largest/first visible ``Gtk.ScrolledWindow`` vertically."""
    gtk = _get_gtk()
    if gtk is None or root is None:
        return False
    frac = max(0.0, min(1.0, float(fraction)))
    scrollers = [w for w in iter_widget_tree(root) if isinstance(w, gtk.ScrolledWindow)]
    for sw in scrollers:
        if hasattr(sw, "get_mapped") and not sw.get_mapped():
            continue
        vadj = sw.get_vadjustment()
        if vadj is None:
            continue
        span = max(
            0.0,
            float(vadj.get_upper()) - float(vadj.get_lower()) - float(vadj.get_page_size()),
        )
        vadj.set_value(float(vadj.get_lower()) + frac * span)
        return True
    for sw in scrollers:
        vadj = sw.get_vadjustment()
        if vadj is not None:
            span = max(
                0.0,
                float(vadj.get_upper()) - float(vadj.get_lower()) - float(vadj.get_page_size()),
            )
            vadj.set_value(float(vadj.get_lower()) + frac * span)
            return True
    return False


def close_dialog_cleanly(win: Any) -> bool:
    """Close and destroy a dialog/window cleanly without raising."""
    if win is None:
        return False
    closed = False
    for method in ("close", "destroy"):
        fn = getattr(win, method, None)
        if callable(fn):
            try:
                fn()
                closed = True
            except Exception:
                pass
    return closed


def wait_for_voiceover_beat(
    seconds: float,
    cue_label: str,
    *,
    act: int = 1,
    phase: str | None = None,
) -> "DemoStep":
    """Return a non-blocking timed voiceover beat step with a live Studio cue label."""
    from .replay import DemoStep

    clean_cue = str(cue_label or "").strip() or "Narration beat"
    return DemoStep(
        act=max(1, int(act)),
        phase=phase or clean_cue,
        kind="voiceover_beat",
        duration=max(0.1, float(seconds)),
        payload={"cue_label": clean_cue},
    )


def sync_canvas_plan_tags(
    canvas: Any,
    *,
    enabled: bool = True,
    include_room_tags: bool = True,
) -> int:
    """Sync or clear managed ``estisketch_pro`` plan tags (D1/W1/R1) on ``canvas``."""
    if canvas is None:
        return 0
    try:
        sched_pkg = importlib.import_module("estisketch_pro.Schedules")
    except ImportError:
        return 0
    except Exception:
        return 0

    try:
        if enabled:
            build_fn = getattr(sched_pkg, "build_schedules", None)
            sync_fn = getattr(sched_pkg, "sync_plan_tags_to_canvas", None)
            if not callable(build_fn) or not callable(sync_fn):
                return 0
            report = build_fn(canvas)
            return int(
                sync_fn(
                    canvas,
                    report=report,
                    include_room_tags=bool(include_room_tags),
                    update_room_numbers=False,
                )
            )
        clear_fn = getattr(sched_pkg, "clear_plan_tags_from_canvas", None)
        if not callable(clear_fn):
            return 0
        return int(clear_fn(canvas, redraw=True))
    except Exception:
        return 0


def open_xlsx_preview_dialog(
    parent: Any,
    xlsx_paths: Sequence[str | Path],
) -> Any | None:
    """Open a non-modal GTK4 multi-tab preview window for exported ``.xlsx`` workbooks."""
    gtk = _get_gtk()
    if gtk is None:
        return None
    try:
        openpyxl = importlib.import_module("openpyxl")
    except ImportError:
        return None

    paths = [Path(p) for p in xlsx_paths if p and Path(p).is_file()]
    if not paths:
        return None

    win = gtk.Window(title="Excel Workbook Preview (.xlsx)", transient_for=parent)
    if hasattr(win, "set_modal"):
        win.set_modal(False)
    win.set_default_size(980, 620)

    root = gtk.Box(orientation=gtk.Orientation.VERTICAL, spacing=8)
    root.set_margin_start(10)
    root.set_margin_end(10)
    root.set_margin_top(10)
    root.set_margin_bottom(10)
    win.set_child(root)

    nb = gtk.Notebook()
    nb.set_scrollable(True)
    nb.set_hexpand(True)
    nb.set_vexpand(True)
    root.append(nb)

    tab_count = 0
    for wb_path in paths:
        try:
            wb = openpyxl.load_workbook(str(wb_path), data_only=False)
        except Exception:
            continue
        try:
            for sheet_name in list(getattr(wb, "sheetnames", ()) or ()):
                ws = wb[sheet_name]
                lines = [f"Workbook: {wb_path.name}   |   Sheet: {sheet_name}", "=" * 88]
                for row_idx, row_vals in enumerate(
                    ws.iter_rows(min_row=1, max_row=120, values_only=True)
                ):
                    if not any(v is not None and str(v).strip() for v in row_vals):
                        continue
                    cols = [
                        ("" if v is None else str(v)).replace("\n", " ")[:32]
                        for v in row_vals[:12]
                    ]
                    while cols and not cols[-1]:
                        cols.pop()
                    if cols:
                        lines.append(" | ".join(f"{c:<18}" for c in cols))
                    if row_idx == 119:
                        lines.append("... (preview truncated after 120 rows)")

                tv = gtk.TextView()
                tv.set_editable(False)
                tv.set_cursor_visible(False)
                tv.set_monospace(True)
                tv.get_buffer().set_text("\n".join(lines))

                sw = gtk.ScrolledWindow()
                sw.set_hexpand(True)
                sw.set_vexpand(True)
                sw.set_child(tv)

                nb.append_page(sw, gtk.Label(label=str(sheet_name)))
                tab_count += 1
        finally:
            try:
                wb.close()
            except Exception:
                pass

    if tab_count == 0:
        close_dialog_cleanly(win)
        return None

    bottom = gtk.Box(orientation=gtk.Orientation.HORIZONTAL, spacing=8)
    names = ", ".join(p.name for p in paths)
    summary = gtk.Label(
        label=f"{names} ({tab_count} worksheet tab{'s' if tab_count != 1 else ''})",
        xalign=0.0,
    )
    summary.set_hexpand(True)
    bottom.append(summary)

    close_btn = gtk.Button(label="Close")
    close_btn.connect("clicked", lambda _b: win.close())
    bottom.append(close_btn)
    root.append(bottom)

    win.present()
    return win


def open_pro_dialog(
    dialog_key: str,
    *,
    parent: Any,
    canvas: Any,
    config: Any,
    dxf_path: str | None = None,
    temp_price_book_path: Path | None = None,
    xlsx_paths: Sequence[str | Path] | None = None,
) -> Any | None:
    """Lazily instantiate and present an ``estisketch_pro`` dialog non-modally."""
    key = str(dialog_key or "").strip().lower()
    gtk = _get_gtk()
    win: Any = None
    try:
        if key == "assemblies":
            mod = importlib.import_module("estisketch_pro.Dialogs.assemblies_templates_dialog")
            win = mod.create_assemblies_templates_dialog(parent, canvas, config)
        elif key == "takeoff":
            mod = importlib.import_module("estisketch_pro.Dialogs.takeoff_dialog")
            win = mod.create_takeoff_dialog(parent, canvas)
        elif key == "manage_materials":
            mod = importlib.import_module("estisketch_pro.Dialogs.manage_materials")
            win = mod.create_manage_materials_dialog(parent, config, canvas)
        elif key == "estimate_cost":
            mod = importlib.import_module("estisketch_pro.Dialogs.estimate_cost")
            win = mod.create_estimate_cost_dialog(
                parent,
                canvas,
                config,
                user_price_book_path=temp_price_book_path,
            )
            ctrl = getattr(win, "_controller", None)
            if ctrl is not None and hasattr(ctrl, "auto_persist_user_prices"):
                ctrl.auto_persist_user_prices = False
        elif key == "schedules":
            mod = importlib.import_module("estisketch_pro.Dialogs.schedules_dialog")
            win = mod.create_schedules_dialog(parent, canvas, config)
        elif key == "print":
            mod = importlib.import_module("estisketch_pro.Printing.print_dialog")
            stem = str(getattr(canvas, "project_name", "") or "construction_set")
            win = mod.PrintDialog(parent, canvas, default_name=stem)
            if hasattr(win, "set_modal"):
                win.set_modal(False)
        elif key == "schedules_pdf":
            pdf_mod = importlib.import_module("estisketch_pro.Dialogs.pdf_export_dialog")
            sched_mod = importlib.import_module("estisketch_pro.Dialogs.schedules_dialog")
            s_ctrl = sched_mod.SchedulesController(canvas, config)
            win = pdf_mod.create_pdf_export_dialog(
                parent,
                title="Schedules PDF Style & Print Preview",
                default_filename="schedules.pdf",
                canvas=canvas,
                doc_kind="schedules",
                render_bytes_fn=lambda st: s_ctrl.render_pdf_bytes(style=st),
                export_file_fn=lambda path, st: s_ctrl.export_pdf(path, style=st),
                default_orientation="landscape",
            )
        elif key == "cost_pdf":
            pdf_mod = importlib.import_module("estisketch_pro.Dialogs.pdf_export_dialog")
            cost_mod = importlib.import_module("estisketch_pro.Dialogs.estimate_cost")
            pricing_mod = importlib.import_module("estisketch_pro.Pricing")
            c_ctrl = cost_mod.CostEstimateController(
                canvas=canvas,
                config=config,
                user_price_book_path=temp_price_book_path,
                auto_persist_user_prices=False,
            )
            win = pdf_mod.create_pdf_export_dialog(
                parent,
                title="Cost / Bid Proposal PDF Style & Preview",
                default_filename="client_proposal.pdf",
                canvas=canvas,
                doc_kind="cost",
                render_bytes_fn=lambda st: pricing_mod.render_cost_pdf_bytes(
                    c_ctrl.estimate, view="client", style=st
                ),
                export_file_fn=lambda path, st: pricing_mod.export_cost_pdf(
                    c_ctrl.estimate, path=path, view="client", style=st
                ),
                default_orientation="portrait",
            )
        elif key == "dxf_viewer":
            dxf_mod = importlib.import_module("estisketch_pro.Dialogs.dxf_viewer_dialog")
            sched_pkg = importlib.import_module("estisketch_pro.Schedules")
            rep = sched_pkg.build_schedules(canvas) if canvas is not None else None
            win = dxf_mod.create_dxf_viewer_dialog(
                parent,
                canvas=canvas,
                report=rep,
                dxf_path=dxf_path,
            )
        elif key == "xlsx_preview":
            return open_xlsx_preview_dialog(parent, xlsx_paths or ())
    except ImportError:
        return None

    if win is not None and hasattr(win, "present"):
        if gtk is not None and isinstance(win, gtk.Window):
            win.present()
        else:
            win.present()
    return win


def run_pro_export(
    fmt: str,
    *,
    canvas: Any,
    config: Any,
    output_dir: Path,
    stem: str,
    temp_price_book_path: Path | None = None,
) -> list[Path]:
    """Run an ``estisketch_pro`` DXF, Excel, or Takeoff TXT/CSV export to ``output_dir``."""
    kind = str(fmt or "").strip().lower()
    output_dir.mkdir(parents=True, exist_ok=True)
    safe_stem = "".join(ch if ch.isalnum() or ch in ("-", "_") else "_" for ch in stem).strip("_")
    safe_stem = safe_stem or "estisketch_pro_export"

    if kind in ("takeoff_txt_csv", "txt", "csv"):
        takeoff_mod = importlib.import_module("estisketch_pro.Dialogs.takeoff_dialog")
        engine_pkg = importlib.import_module("estisketch_pro.TakeoffEngine")
        t_ctrl = takeoff_mod.TakeoffController(canvas)
        written: list[Path] = []
        if kind in ("takeoff_txt_csv", "txt"):
            txt_path = output_dir / f"{safe_stem}_takeoff.txt"
            engine_pkg.export_takeoff_txt(
                t_ctrl.result,
                t_ctrl.checks,
                project_name=safe_stem,
                path=str(txt_path),
            )
            written.append(txt_path)
        if kind in ("takeoff_txt_csv", "csv"):
            csv_path = output_dir / f"{safe_stem}_takeoff.csv"
            engine_pkg.export_takeoff_csv(
                t_ctrl.result,
                path=str(csv_path),
                include_cut_list=True,
            )
            written.append(csv_path)
        return written

    if kind == "cost_quote_csv_pdf":
        cost_mod = importlib.import_module("estisketch_pro.Dialogs.estimate_cost")
        pricing_pkg = importlib.import_module("estisketch_pro.Pricing")
        c_ctrl = cost_mod.CostEstimateController(
            canvas=canvas,
            config=config,
            user_price_book_path=temp_price_book_path,
            auto_persist_user_prices=False,
        )
        csv_path = output_dir / f"{safe_stem}_client_quote.csv"
        pdf_path = output_dir / f"{safe_stem}_client_quote.pdf"
        pricing_pkg.export_cost_csv(c_ctrl.estimate, str(csv_path), view="client")
        pricing_pkg.export_cost_pdf(c_ctrl.estimate, path=str(pdf_path), view="client")
        return [csv_path, pdf_path]

    sched_pkg = importlib.import_module("estisketch_pro.Schedules")
    report = sched_pkg.build_schedules(canvas)

    if kind == "schedules_csv_pdf":
        csv_path = output_dir / f"{safe_stem}_schedules.csv"
        pdf_path = output_dir / f"{safe_stem}_schedules.pdf"
        sched_pkg.export_schedules_csv(report, str(csv_path))
        sched_pkg.export_schedules_pdf(report, str(pdf_path))
        return [csv_path, pdf_path]

    if kind == "dxf":
        out_path = output_dir / f"{safe_stem}.dxf"
        sched_pkg.export_schedules_dxf(canvas, report, str(out_path))
        return [out_path]

    if kind == "xlsx":
        takeoff_mod = importlib.import_module("estisketch_pro.Dialogs.takeoff_dialog")
        cost_mod = importlib.import_module("estisketch_pro.Dialogs.estimate_cost")
        pricing_pkg = importlib.import_module("estisketch_pro.Pricing")

        t_ctrl = takeoff_mod.TakeoffController(canvas)
        c_ctrl = cost_mod.CostEstimateController(
            canvas=canvas,
            config=config,
            user_price_book_path=temp_price_book_path,
            auto_persist_user_prices=False,
        )
        bid_path = output_dir / f"{safe_stem}_bid_estimate.xlsx"
        sched_path = output_dir / f"{safe_stem}_schedules.xlsx"
        pricing_pkg.export_cost_xlsx(
            c_ctrl.estimate,
            takeoff_result=t_ctrl.result,
            checks=t_ctrl.checks,
            path=str(bid_path),
            view="contractor",
        )
        sched_pkg.export_schedules_xlsx(report, path=str(sched_path))
        return [bid_path, sched_path]

    raise ValueError(f"Unsupported Pro export format: '{fmt}'")

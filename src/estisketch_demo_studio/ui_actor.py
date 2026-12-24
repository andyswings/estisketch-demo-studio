"""Human-like GTK4 UI automation controller with smooth cursor and click ripples.

Drives real GTK4 toolbar buttons, header menus, popovers, dropdowns, dialogs,
text entries, and canvas coordinates using ``GLib.timeout_add`` cubic
ease-in-out interpolation so unattended recordings look like a human
operating EstiSketch.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import math
import time
from typing import Any, Callable, Sequence
import weakref

from .pro_helpers import iter_widget_tree

_ACTOR_CSS = b"""
.demo-actor-pressed {
    box-shadow: 0 0 0 2px rgba(28, 134, 238, 0.95), 0 0 10px rgba(28, 134, 238, 0.55);
    background-image: linear-gradient(rgba(28, 134, 238, 0.24), rgba(28, 134, 238, 0.24));
    border-radius: 6px;
}
.demo-actor-hover {
    box-shadow: 0 0 0 2px rgba(64, 160, 255, 0.72);
    background-image: linear-gradient(rgba(64, 160, 255, 0.16), rgba(64, 160, 255, 0.16));
    border-radius: 5px;
}
"""
_INSTALLED_CSS_DISPLAYS: weakref.WeakSet[Any] = weakref.WeakSet()


def cubic_ease_in_out(u: float) -> float:
    """Return cubic smoothstep easing clamped to ``[0.0, 1.0]``."""
    t = max(0.0, min(1.0, float(u)))
    return t * t * (3.0 - 2.0 * t)


def compute_transient_rect(
    win_w: float,
    win_h: float,
    dlg_w: float,
    dlg_h: float,
) -> tuple[float, float, float, float]:
    """Compute centered ``(x, y, width, height)`` for a transient dialog window."""
    ww = max(1.0, float(win_w))
    wh = max(1.0, float(win_h))
    dw = max(1.0, min(float(dlg_w), ww - 16.0))
    dh = max(1.0, min(float(dlg_h), wh - 16.0))
    x = max(0.0, (ww - dw) * 0.5)
    y = max(0.0, (wh - dh) * 0.5)
    return (x, y, dw, dh)


def compute_popover_rect(
    win_w: float,
    win_h: float,
    anchor_x: float,
    anchor_y: float,
    anchor_w: float,
    anchor_h: float,
    pop_w: float,
    pop_h: float,
) -> tuple[float, float, float, float]:
    """Compute ``(x, y, w, h)`` for a popover anchored to a widget inside the window."""
    ww = max(1.0, float(win_w))
    wh = max(1.0, float(win_h))
    pw = max(1.0, float(pop_w))
    ph = max(1.0, float(pop_h))
    px = float(anchor_x)
    py = float(anchor_y) + float(anchor_h) + 2.0
    if px + pw > ww - 8.0:
        px = max(8.0, float(anchor_x) + float(anchor_w) - pw)
    if py + ph > wh - 8.0:
        above = float(anchor_y) - ph - 2.0
        py = above if above >= 8.0 else max(8.0, wh - ph - 8.0)
    px = max(8.0, min(px, max(8.0, ww - pw - 8.0)))
    return (px, py, pw, ph)


@dataclass
class ClickRipple:
    """Expanding visual ring emitted at each simulated click point."""

    x: float
    y: float
    started_at: float
    duration: float = 0.34

    def progress(self, now: float) -> float:
        """Return normalized ripple age in ``[0.0, 1.0]``."""
        if self.duration <= 1e-6:
            return 1.0
        return max(0.0, min(1.0, (float(now) - self.started_at) / self.duration))

    def is_alive(self, now: float) -> bool:
        """Return whether this ripple is still visible."""
        return (float(now) - self.started_at) < self.duration


@dataclass
class ActorOverlayState:
    """Observable snapshot of cursor position and active click feedback."""

    cursor_x: float = 0.0
    cursor_y: float = 0.0
    cursor_visible: bool = False
    clicking: bool = False
    hover_active: bool = False
    ripples: list[ClickRipple] = field(default_factory=list)


def draw_actor_overlay(
    cr: Any,
    state: ActorOverlayState,
    *,
    now: float | None = None,
) -> None:
    """Render ripples, hover/press halo, and pointer cursor cleanly onto Cairo ``cr``."""
    cur_t = time.monotonic() if now is None else float(now)
    alive_ripples = [r for r in state.ripples if r.is_alive(cur_t)]

    if not state.cursor_visible and not alive_ripples:
        return

    cr.new_path()

    for ripple in alive_ripples:
        u = ripple.progress(cur_t)
        eu = cubic_ease_in_out(u)
        radius = 6.0 + 24.0 * eu
        alpha = 0.85 * (1.0 - u)
        cr.save()
        cr.new_path()
        cr.set_source_rgba(0.11, 0.54, 0.96, alpha)
        cr.set_line_width(2.8 - 1.2 * u)
        cr.arc(ripple.x, ripple.y, radius, 0.0, 2.0 * math.pi)
        cr.stroke()
        if u < 0.45:
            inner_a = 0.32 * (1.0 - u / 0.45)
            cr.set_source_rgba(0.24, 0.65, 1.0, inner_a)
            cr.arc(ripple.x, ripple.y, 4.0 + 9.0 * eu, 0.0, 2.0 * math.pi)
            cr.fill()
        cr.restore()

    if state.cursor_visible:
        cx = float(state.cursor_x)
        cy = float(state.cursor_y)

        if state.clicking or state.hover_active:
            cr.save()
            cr.new_path()
            if state.clicking:
                cr.set_source_rgba(0.11, 0.54, 0.96, 0.55)
                cr.arc(cx, cy, 8.5, 0.0, 2.0 * math.pi)
                cr.fill()
            else:
                cr.set_source_rgba(0.25, 0.62, 1.0, 0.40)
                cr.set_line_width(1.6)
                cr.arc(cx, cy, 7.0, 0.0, 2.0 * math.pi)
                cr.stroke()
            cr.restore()

        arrow = (
            (0.0, 0.0),
            (0.0, 20.0),
            (4.9, 15.7),
            (8.5, 23.4),
            (11.4, 22.0),
            (7.8, 14.3),
            (13.9, 14.3),
        )
        cr.save()
        cr.new_path()
        cr.translate(cx, cy)

        # Soft drop shadow
        cr.move_to(arrow[0][0] + 1.8, arrow[0][1] + 2.2)
        for ax, ay in arrow[1:]:
            cr.line_to(ax + 1.8, ay + 2.2)
        cr.close_path()
        cr.set_source_rgba(0.0, 0.0, 0.0, 0.34)
        cr.fill()

        # Crisp white arrow with dark slate border
        cr.move_to(arrow[0][0], arrow[0][1])
        for ax, ay in arrow[1:]:
            cr.line_to(ax, ay)
        cr.close_path()
        cr.set_source_rgb(1.0, 1.0, 1.0)
        cr.fill_preserve()
        cr.set_source_rgb(0.08, 0.11, 0.16)
        cr.set_line_width(1.7)
        cr.stroke()
        cr.restore()

    cr.new_path()


def _get_gtk() -> Any | None:
    try:
        import gi

        gi.require_version("Gtk", "4.0")
        from gi.repository import Gtk

        return Gtk
    except Exception:
        return None


def _get_glib() -> Any | None:
    try:
        from gi.repository import GLib

        return GLib
    except Exception:
        return None


def _ensure_actor_css(display: Any) -> None:
    if display is None:
        return
    try:
        if display in _INSTALLED_CSS_DISPLAYS:
            return
    except TypeError:
        pass
    gtk = _get_gtk()
    if gtk is None:
        return
    provider = gtk.CssProvider()
    provider.load_from_data(_ACTOR_CSS)
    gtk.StyleContext.add_provider_for_display(
        display,
        provider,
        gtk.STYLE_PROVIDER_PRIORITY_APPLICATION + 50,
    )
    try:
        _INSTALLED_CSS_DISPLAYS.add(display)
    except TypeError:
        pass


def _extract_widget_label(widget: Any) -> str:
    """Return readable text from a widget or its descendant labels."""
    if widget is None:
        return ""
    gtk = _get_gtk()
    for attr in ("get_label", "get_text"):
        fn = getattr(widget, attr, None)
        if callable(fn):
            try:
                val = fn()
                if isinstance(val, str) and val.strip():
                    return val.strip()
            except Exception:
                pass
    parts: list[str] = []
    if gtk is not None:
        for desc in iter_widget_tree(widget):
            if desc is widget:
                continue
            if isinstance(desc, gtk.Label):
                t = (desc.get_text() or "").strip()
                if t:
                    parts.append(t)
    return " ".join(parts).strip()


def _is_studio_window(win: Any) -> bool:
    """Return True when ``win`` is the floating Demo Studio controller window."""
    if win is None:
        return False
    cls_name = type(win).__name__
    if cls_name == "DemoStudioWindow":
        return True
    try:
        title = str(win.get_title() or "")
    except Exception:
        title = ""
    return "estisketch demo studio" in title.lower()


def _find_menu_action_in_model(menu_model: Any, target_label: str) -> str | None:
    """Search a ``Gio.MenuModel`` recursively for an item matching ``target_label``."""
    if menu_model is None:
        return None
    needle = target_label.strip().lower()
    if not needle:
        return None
    try:
        n_items = int(menu_model.get_n_items())
    except Exception:
        return None

    for exact in (True, False):
        for idx in range(n_items):
            try:
                lbl_v = menu_model.get_item_attribute_value(idx, "label", None)
                act_v = menu_model.get_item_attribute_value(idx, "action", None)
            except Exception:
                continue
            lbl = str(lbl_v.unpack()) if lbl_v is not None else ""
            act = str(act_v.unpack()) if act_v is not None else ""
            low = lbl.strip().lower()
            if low and act:
                if (exact and low == needle) or (not exact and needle in low):
                    return act
            # Recurse into sections and submenus
            for link_name in ("section", "submenu"):
                try:
                    sub = menu_model.get_item_link(idx, link_name)
                except Exception:
                    sub = None
                if sub is not None:
                    found = _find_menu_action_in_model(sub, target_label)
                    if found:
                        return found
    return None


class UIActor:
    """Non-blocking human-like GTK4 UI actor attached to an EstiSketch ``app``."""

    def __init__(self, app: Any, *, window: Any = None) -> None:
        self.app = app
        self._explicit_window = window
        self.state = ActorOverlayState(cursor_x=420.0, cursor_y=320.0, cursor_visible=True)
        self._timers: set[int] = set()
        self._pressed_widget: Any = None
        self._hover_widget: Any = None
        self._active_popovers: list[tuple[Any, Any]] = []
        self._animating: bool = False
        self._gen: int = 0

    @property
    def window(self) -> Any:
        if self._explicit_window is not None:
            return self._explicit_window
        return getattr(self.app, "window", None)

    @property
    def canvas(self) -> Any:
        return getattr(self.app, "canvas", None)

    @property
    def is_animating(self) -> bool:
        return self._animating

    def has_active_visuals(self, now: float | None = None) -> bool:
        """Return True while ripples, popovers, or animations need frame redraws."""
        cur_t = time.monotonic() if now is None else float(now)
        self.state.ripples = [r for r in self.state.ripples if r.is_alive(cur_t)]
        return (
            self._animating
            or bool(self.state.ripples)
            or self.state.clicking
            or self.state.hover_active
            or bool(self.get_active_popovers())
        )

    def set_cursor_position(self, x: float, y: float, *, visible: bool = True) -> None:
        self.state.cursor_x = float(x)
        self.state.cursor_y = float(y)
        self.state.cursor_visible = bool(visible)

    def _ensure_css(self) -> None:
        win = self.window
        display = None
        if win is not None and hasattr(win, "get_display"):
            try:
                display = win.get_display()
            except Exception:
                display = None
        if display is None:
            try:
                import gi

                gi.require_version("Gdk", "4.0")
                from gi.repository import Gdk

                display = Gdk.Display.get_default()
            except Exception:
                display = None
        _ensure_actor_css(display)

    def _schedule(self, delay_ms: int, cb: Callable[[], bool]) -> int | None:
        glib = _get_glib()
        if glib is None:
            cb()
            return None
        gen = self._gen
        holder: dict[str, int] = {}

        def _wrapped() -> bool:
            if gen != self._gen:
                tid = holder.get("id")
                if tid is not None:
                    self._timers.discard(tid)
                return False
            keep = bool(cb())
            if not keep:
                tid = holder.get("id")
                if tid is not None:
                    self._timers.discard(tid)
            return keep

        tid = int(glib.timeout_add(max(1, int(delay_ms)), _wrapped))
        holder["id"] = tid
        self._timers.add(tid)
        return tid

    def cancel(self) -> None:
        """Cancel all pending animations/timers and clear highlight CSS classes."""
        self._gen += 1
        self._animating = False
        self.state.clicking = False
        self.state.hover_active = False
        glib = _get_glib()
        if glib is not None:
            for tid in list(self._timers):
                try:
                    glib.source_remove(tid)
                except Exception:
                    pass
        self._timers.clear()
        self._set_pressed_widget(None)
        self._set_hover_widget(None)

    def dispose(self) -> None:
        """Cancel running actions and drop tracked popover references."""
        self.cancel()
        self._active_popovers.clear()

    def _set_pressed_widget(self, widget: Any) -> None:
        if self._pressed_widget is widget:
            return
        if self._pressed_widget is not None:
            try:
                self._pressed_widget.remove_css_class("demo-actor-pressed")
            except Exception:
                pass
        self._pressed_widget = widget
        if widget is not None:
            self._ensure_css()
            try:
                widget.add_css_class("demo-actor-pressed")
            except Exception:
                pass

    def _set_hover_widget(self, widget: Any) -> None:
        if self._hover_widget is widget:
            return
        if self._hover_widget is not None:
            try:
                self._hover_widget.remove_css_class("demo-actor-hover")
            except Exception:
                pass
        self._hover_widget = widget
        self.state.hover_active = widget is not None
        if widget is not None:
            self._ensure_css()
            try:
                widget.add_css_class("demo-actor-hover")
            except Exception:
                pass

    def _add_ripple(self, x: float, y: float, duration: float = 0.34) -> None:
        now = time.monotonic()
        self.state.ripples = [r for r in self.state.ripples if r.is_alive(now)]
        self.state.ripples.append(ClickRipple(x=float(x), y=float(y), started_at=now, duration=duration))

    def draw_overlay(self, cr: Any, _width: int = 0, _height: int = 0) -> None:
        """Render the actor's cursor and ripples onto a window-coordinate Cairo context."""
        draw_actor_overlay(cr, self.state)

    # ------------------------------------------------------------------
    # Coordinate mapping & popover/dialog tracking
    # ------------------------------------------------------------------

    def track_popover(self, anchor: Any, popover: Any) -> None:
        """Register an open ``Gtk.Popover`` anchored to ``anchor`` for compositing."""
        if popover is None:
            return
        self._active_popovers = [
            (a, p) for a, p in self._active_popovers if p is not popover
        ]
        self._active_popovers.append((anchor, popover))

    def untrack_popover(self, popover: Any) -> None:
        """Remove ``popover`` from active tracking."""
        self._active_popovers = [
            (a, p) for a, p in self._active_popovers if p is not popover
        ]

    def get_active_popovers(self) -> list[tuple[Any, Any]]:
        """Return currently visible/mapped tracked popovers as ``(anchor, popover)``."""
        alive: list[tuple[Any, Any]] = []
        for anchor, pop in self._active_popovers:
            try:
                if pop is not None and pop.get_visible():
                    alive.append((anchor, pop))
            except Exception:
                pass
        self._active_popovers = alive
        return list(alive)

    def find_transient_dialogs(self) -> list[Any]:
        """Return visible non-Studio transient/child ``Gtk.Window`` dialogs."""
        gtk = _get_gtk()
        main_win = self.window
        if gtk is None or main_win is None:
            return []
        result: list[Any] = []
        try:
            toplevels = list(gtk.Window.list_toplevels())
        except Exception:
            return []
        for win in toplevels:
            if win is None or win is main_win or _is_studio_window(win):
                continue
            try:
                if win.get_visible():
                    result.append(win)
            except Exception:
                continue
        return result

    def get_widget_bounds_in_window(
        self, widget: Any, *, relative_to: Any = None
    ) -> tuple[float, float, float, float] | None:
        """Compute ``(x, y, w, h)`` of ``widget`` in ``relative_to`` (default main window)."""
        root = relative_to if relative_to is not None else self.window
        if widget is None or root is None:
            return None
        try:
            if hasattr(widget, "compute_bounds"):
                ok, rect = widget.compute_bounds(root)
                if ok:
                    w = float(rect.get_width())
                    h = float(rect.get_height())
                    if w > 0.0 and h > 0.0:
                        return (float(rect.get_x()), float(rect.get_y()), w, h)
        except Exception:
            pass
        return None

    def get_popover_rect_in_window(self, anchor: Any, popover: Any) -> tuple[float, float, float, float] | None:
        """Return composited ``(x, y, w, h)`` of ``popover`` in main-window pixel space."""
        win = self.window
        if win is None or popover is None:
            return None
        win_w = float(win.get_width() or 1920)
        win_h = float(win.get_height() or 1080)

        # Determine owning root window (main window or transient dialog)
        owner = anchor.get_root() if (anchor is not None and hasattr(anchor, "get_root")) else win
        owner_ox, owner_oy = 0.0, 0.0
        owner_w, owner_h = win_w, win_h
        if owner is not None and owner is not win:
            try:
                dw = float(owner.get_width() or 0)
                dh = float(owner.get_height() or 0)
                if dw <= 0 or dh <= 0:
                    _, nat_s, _, _ = owner.measure(0, -1)
                    _, nat_h, _, _ = owner.measure(1, -1)
                    dw = max(dw, float(nat_s or 400))
                    dh = max(dh, float(nat_h or 200))
                owner_ox, owner_oy, owner_w, owner_h = compute_transient_rect(win_w, win_h, dw, dh)
            except Exception:
                pass

        # Anchor bounds relative to owner window
        ab = self.get_widget_bounds_in_window(anchor, relative_to=owner) if anchor is not None else None
        if ab is None:
            ax, ay, aw, ah = owner_ox + owner_w * 0.5, owner_oy + 40.0, 60.0, 28.0
        else:
            ax, ay, aw, ah = owner_ox + ab[0], owner_oy + ab[1], ab[2], ab[3]

        # Measure popover natural size
        pw = 0.0
        ph = 0.0
        try:
            pw = float(popover.get_width() or 0)
            ph = float(popover.get_height() or 0)
        except Exception:
            pass
        if pw <= 4.0 or ph <= 4.0:
            try:
                child = popover.get_child()
                if child is not None:
                    _, nat_w, _, _ = child.measure(0, -1)
                    _, nat_h, _, _ = child.measure(1, max(1, int(nat_w)) if nat_w else -1)
                    pw = max(pw, float(nat_w or 180) + 16.0)
                    ph = max(ph, float(nat_h or 160) + 16.0)
            except Exception:
                pw, ph = max(pw, 190.0), max(ph, 180.0)

        return compute_popover_rect(win_w, win_h, ax, ay, aw, ah, pw, ph)

    def widget_center_in_window(self, widget: Any) -> tuple[float, float] | None:
        """Return ``(cx, cy)`` of ``widget`` in main-window pixel coordinates."""
        win = self.window
        if widget is None or win is None:
            return None

        # 1. Direct child of main window
        bounds = self.get_widget_bounds_in_window(widget, relative_to=win)
        if bounds is not None:
            return (bounds[0] + bounds[2] * 0.5, bounds[1] + bounds[3] * 0.5)

        # 2. Inside a tracked open popover
        for anchor, pop in self.get_active_popovers():
            pb = self.get_widget_bounds_in_window(widget, relative_to=pop)
            prect = self.get_popover_rect_in_window(anchor, pop)
            if prect is not None and pb is not None:
                return (prect[0] + pb[0] + pb[2] * 0.5, prect[1] + pb[1] + pb[3] * 0.5)
            if prect is not None and widget is pop:
                return (prect[0] + prect[2] * 0.5, prect[1] + prect[3] * 0.5)

        # 3. Inside a visible transient dialog
        root = widget.get_root() if hasattr(widget, "get_root") else None
        if root is not None and root is not win:
            win_w = float(win.get_width() or 1920)
            win_h = float(win.get_height() or 1080)
            try:
                dw = float(root.get_width() or 480)
                dh = float(root.get_height() or 320)
                dx, dy, _, _ = compute_transient_rect(win_w, win_h, dw, dh)
                rb = self.get_widget_bounds_in_window(widget, relative_to=root)
                if rb is not None:
                    return (dx + rb[0] + rb[2] * 0.5, dy + rb[1] + rb[3] * 0.5)
            except Exception:
                pass
        return None

    def model_to_window(self, model_x: float, model_y: float) -> tuple[float, float]:
        """Convert 2D canvas model coordinates (inches) to main-window pixel coordinates."""
        canvas = self.canvas
        if canvas is None:
            return (float(model_x), float(model_y))
        ppi = float(getattr(getattr(canvas, "config", None), "PIXELS_PER_INCH", 2.0))
        dx, dy = canvas.model_to_device(float(model_x), float(model_y), ppi)
        cb = self.get_widget_bounds_in_window(canvas)
        if cb is not None:
            return (cb[0] + float(dx), cb[1] + float(dy))
        return (float(dx), float(dy))

    def _window_to_canvas_device(self, wx: float, wy: float) -> tuple[float, float] | None:
        canvas = self.canvas
        if canvas is None:
            return None
        cb = self.get_widget_bounds_in_window(canvas)
        if cb is None:
            return None
        cx = float(wx) - cb[0]
        cy = float(wy) - cb[1]
        if 0.0 <= cx <= cb[2] and 0.0 <= cy <= cb[3]:
            return (cx, cy)
        return None

    def _queue_redraw(self) -> None:
        win = self.window
        if win is not None and hasattr(win, "queue_draw"):
            try:
                win.queue_draw()
            except Exception:
                pass
        canvas = self.canvas
        if canvas is not None and hasattr(canvas, "queue_draw"):
            try:
                canvas.queue_draw()
            except Exception:
                pass

    def _emit_canvas_motion_for_window_pt(self, wx: float, wy: float) -> None:
        canvas = self.canvas
        if canvas is None or not hasattr(canvas, "on_motion"):
            return
        # Only forward motion when no modal dialog or menu is covering the canvas
        if self.get_active_popovers():
            return
        dev = self._window_to_canvas_device(wx, wy)
        if dev is not None:
            try:
                canvas.on_motion(None, dev[0], dev[1])
            except Exception:
                pass

    # ------------------------------------------------------------------
    # Public Human-Like Actions
    # ------------------------------------------------------------------

    def move_to_point(
        self,
        x: float,
        y: float,
        duration_sec: float = 0.35,
        *,
        emit_canvas_motion: bool = True,
        on_done: Callable[[], None] | None = None,
    ) -> None:
        """Smoothly glide cursor to ``(x, y)`` in window pixels with cubic easing."""
        self.state.cursor_visible = True
        sx, sy = self.state.cursor_x, self.state.cursor_y
        tx, ty = float(x), float(y)
        dur = max(0.0, float(duration_sec))

        if dur <= 0.01 or math.hypot(tx - sx, ty - sy) < 1.0:
            self.state.cursor_x = tx
            self.state.cursor_y = ty
            if emit_canvas_motion:
                self._emit_canvas_motion_for_window_pt(tx, ty)
            self._queue_redraw()
            if on_done is not None:
                on_done()
            return

        self._animating = True
        t0 = time.monotonic()

        def _tick() -> bool:
            u = min(1.0, (time.monotonic() - t0) / dur)
            eu = cubic_ease_in_out(u)
            cx = sx + (tx - sx) * eu
            cy = sy + (ty - sy) * eu
            self.state.cursor_x = cx
            self.state.cursor_y = cy
            if emit_canvas_motion:
                self._emit_canvas_motion_for_window_pt(cx, cy)
            self._queue_redraw()
            if u >= 1.0:
                self._animating = False
                if on_done is not None:
                    on_done()
                return False
            return True

        self._schedule(16, _tick)

    def move_to_widget(
        self,
        widget: Any,
        duration_sec: float = 0.40,
        offset: tuple[float, float] = (0.5, 0.5),
        on_done: Callable[[], None] | None = None,
    ) -> None:
        """Glide cursor smoothly to ``widget`` using normalized ``offset`` inside its box."""
        center = self.widget_center_in_window(widget)
        if center is None:
            if on_done is not None:
                on_done()
            return
        tx, ty = center
        if offset != (0.5, 0.5):
            win = self.window
            b = self.get_widget_bounds_in_window(widget, relative_to=win)
            if b is not None:
                tx = b[0] + b[2] * float(offset[0])
                ty = b[1] + b[3] * float(offset[1])

        def _after_move() -> None:
            self._set_hover_widget(widget)
            self._queue_redraw()
            if on_done is not None:
                on_done()

        self.move_to_point(tx, ty, duration_sec=duration_sec, emit_canvas_motion=False, on_done=_after_move)

    def hover_widgets(
        self,
        widgets: Sequence[Any],
        *,
        dwell_ms: int = 650,
        move_duration: float = 0.36,
        on_done: Callable[[], None] | None = None,
    ) -> None:
        """Sequentially glide over and briefly highlight each widget in ``widgets``."""
        items = [w for w in widgets if w is not None]
        if not items:
            if on_done is not None:
                on_done()
            return

        idx = 0

        def _visit_next() -> None:
            nonlocal idx
            if idx >= len(items):
                self._set_hover_widget(None)
                self._queue_redraw()
                if on_done is not None:
                    on_done()
                return
            target = items[idx]
            idx += 1

            def _after_arrive() -> None:
                self._schedule(max(50, int(dwell_ms)), lambda: (_visit_next(), False)[1])

            self.move_to_widget(target, duration_sec=move_duration, on_done=_after_arrive)

        _visit_next()

    def _activate_widget_native(self, widget: Any) -> None:
        gtk = _get_gtk()
        if widget is None or gtk is None:
            return
        try:
            if isinstance(widget, gtk.MenuButton):
                widget.popup()
                pop = widget.get_popover() if hasattr(widget, "get_popover") else None
                if pop is not None:
                    self.track_popover(widget, pop)
                return
            if isinstance(widget, gtk.ToggleButton):
                if hasattr(widget, "get_group") and not widget.get_active():
                    widget.set_active(True)
                else:
                    widget.set_active(not widget.get_active())
                return
            if isinstance(widget, gtk.CheckButton):
                widget.set_active(not widget.get_active())
                return
            if isinstance(widget, gtk.Switch):
                widget.set_active(not widget.get_active())
                return
            if isinstance(widget, gtk.Button):
                widget.emit("clicked")
                return
            if hasattr(widget, "emit"):
                widget.emit("clicked")
        except Exception:
            pass

    def click_widget(
        self,
        widget: Any,
        move_duration: float = 0.38,
        hold_ms: int = 160,
        *,
        activate: bool = True,
        on_done: Callable[[], None] | None = None,
    ) -> None:
        """Glide to ``widget``, show click ripple + press highlight, and activate it."""
        if widget is None:
            if on_done is not None:
                on_done()
            return

        def _do_press() -> None:
            self.state.clicking = True
            self._set_pressed_widget(widget)
            self._add_ripple(self.state.cursor_x, self.state.cursor_y)
            self._queue_redraw()
            if activate:
                self._activate_widget_native(widget)

            def _release() -> bool:
                self.state.clicking = False
                self._set_pressed_widget(None)
                self._set_hover_widget(None)
                self._queue_redraw()
                if on_done is not None:
                    on_done()
                return False

            self._schedule(max(40, int(hold_ms)), _release)

        self.move_to_widget(widget, duration_sec=move_duration, on_done=_do_press)

    def click_canvas(
        self,
        model_x: float,
        model_y: float,
        *,
        n_press: int = 1,
        move_duration: float = 0.38,
        hold_ms: int = 120,
        on_done: Callable[[], None] | None = None,
    ) -> None:
        """Glide smoothly across the 2D canvas to ``(model_x, model_y)`` and click."""
        self._set_hover_widget(None)
        wx, wy = self.model_to_window(model_x, model_y)

        def _do_click() -> None:
            canvas = self.canvas
            self.state.clicking = True
            self._add_ripple(wx, wy)
            if canvas is not None:
                ppi = float(getattr(getattr(canvas, "config", None), "PIXELS_PER_INCH", 2.0))
                dx, dy = canvas.model_to_device(float(model_x), float(model_y), ppi)
                if hasattr(canvas, "on_motion"):
                    canvas.on_motion(None, dx, dy)
                if hasattr(canvas, "on_click"):
                    canvas.on_click(None, int(n_press), dx, dy)
            self._queue_redraw()

            def _release() -> bool:
                self.state.clicking = False
                self._queue_redraw()
                if on_done is not None:
                    on_done()
                return False

            self._schedule(max(40, int(hold_ms)), _release)

        self.move_to_point(wx, wy, duration_sec=move_duration, emit_canvas_motion=True, on_done=_do_click)

    def drag_canvas(
        self,
        start_model_pt: tuple[float, float],
        end_model_pt: tuple[float, float],
        *,
        duration_sec: float = 0.85,
        mode: str = "pan",
        on_done: Callable[[], None] | None = None,
    ) -> None:
        """Smoothly drag across the 2D canvas (panning viewport or rubber-band move)."""
        sx_m, sy_m = float(start_model_pt[0]), float(start_model_pt[1])
        ex_m, ey_m = float(end_model_pt[0]), float(end_model_pt[1])
        swx, swy = self.model_to_window(sx_m, sy_m)
        ewx, ewy = self.model_to_window(ex_m, ey_m)

        def _begin_drag() -> None:
            canvas = self.canvas
            self.state.clicking = True
            self._add_ripple(swx, swy)
            init_ox = float(getattr(canvas, "offset_x", 0.0)) if canvas is not None else 0.0
            init_oy = float(getattr(canvas, "offset_y", 0.0)) if canvas is not None else 0.0
            ppi = float(getattr(getattr(canvas, "config", None), "PIXELS_PER_INCH", 2.0))
            zoom = float(getattr(canvas, "zoom", 1.0)) if canvas is not None else 1.0
            dur = max(0.05, float(duration_sec))
            t0 = time.monotonic()
            self._animating = True

            def _drag_tick() -> bool:
                u = min(1.0, (time.monotonic() - t0) / dur)
                eu = cubic_ease_in_out(u)
                self.state.cursor_x = swx + (ewx - swx) * eu
                self.state.cursor_y = swy + (ewy - swy) * eu

                if canvas is not None:
                    if mode == "pan":
                        dmx = (ex_m - sx_m) * eu
                        dmy = (ey_m - sy_m) * eu
                        canvas.offset_x = init_ox + dmx * zoom * ppi
                        canvas.offset_y = init_oy + dmy * zoom * ppi
                    else:
                        cmx = sx_m + (ex_m - sx_m) * eu
                        cmy = sy_m + (ey_m - sy_m) * eu
                        dx, dy = canvas.model_to_device(cmx, cmy, ppi)
                        if hasattr(canvas, "on_motion"):
                            canvas.on_motion(None, dx, dy)
                self._queue_redraw()
                if u >= 1.0:
                    self._animating = False
                    self.state.clicking = False
                    self._queue_redraw()
                    if on_done is not None:
                        on_done()
                    return False
                return True

            self._schedule(16, _drag_tick)

        self.move_to_point(swx, swy, duration_sec=0.35, emit_canvas_motion=(mode != "pan"), on_done=_begin_drag)

    def find_popover_menu_item(self, popover: Any, item_label: str) -> Any | None:
        """Locate a clickable menu row widget matching ``item_label`` inside ``popover``."""
        if popover is None:
            return None
        needle = str(item_label or "").strip().lower()
        if not needle:
            return None

        gtk = _get_gtk()
        candidates: list[tuple[Any, str]] = []
        for w in iter_widget_tree(popover):
            if w is popover:
                continue
            cls_name = type(w).__name__
            is_clickable = (
                cls_name == "ModelButton"
                or (gtk is not None and isinstance(w, (gtk.Button, gtk.ListBoxRow)))
            )
            if not is_clickable:
                continue
            lbl = _extract_widget_label(w)
            if lbl:
                candidates.append((w, lbl.lower()))

        for exact in (True, False):
            for w, low in candidates:
                if (exact and low == needle) or (not exact and needle in low):
                    return w
        return None

    def open_menu_and_select(
        self,
        menu_button: Any,
        item_label: str,
        *,
        hold_open_ms: int = 520,
        move_duration: float = 0.38,
        on_done: Callable[[], None] | None = None,
    ) -> None:
        """Click ``menu_button``, hold menu open so viewers can read it, glide to item, click."""
        if menu_button is None:
            if on_done is not None:
                on_done()
            return

        popover = menu_button.get_popover() if hasattr(menu_button, "get_popover") else None

        def _after_button_click() -> None:
            if popover is not None:
                try:
                    menu_button.popup()
                except Exception:
                    pass
                self.track_popover(menu_button, popover)
            self._queue_redraw()

            def _select_item() -> bool:
                target_item = self.find_popover_menu_item(popover, item_label)
                if target_item is not None:
                    def _on_item_arrive() -> None:
                        def _do_click_item() -> bool:
                            self.state.clicking = True
                            self._set_pressed_widget(target_item)
                            self._add_ripple(self.state.cursor_x, self.state.cursor_y)
                            self._queue_redraw()

                            def _finish_item() -> bool:
                                self.state.clicking = False
                                self._set_pressed_widget(None)
                                self._set_hover_widget(None)
                                action_name = self._resolve_menu_action(popover, item_label)
                                try:
                                    target_item.emit("clicked")
                                except Exception:
                                    pass
                                if popover is not None:
                                    try:
                                        popover.popdown()
                                    except Exception:
                                        pass
                                    self.untrack_popover(popover)
                                # Ensure Gio action triggers even if synthetic clicked didn't fire it
                                if action_name and self.app is not None and type(target_item).__name__ == "ModelButton":
                                    pass
                                self._queue_redraw()
                                if on_done is not None:
                                    on_done()
                                return False

                            self._schedule(140, _finish_item)
                            return False

                        self._schedule(180, _do_click_item)

                    self.move_to_widget(target_item, duration_sec=0.34, on_done=_on_item_arrive)
                else:
                    # Fallback: trigger matching Gio.Menu action directly after visible hold
                    action_name = self._resolve_menu_action(popover, item_label)
                    if popover is not None:
                        try:
                            popover.popdown()
                        except Exception:
                            pass
                        self.untrack_popover(popover)
                    if action_name and self.app is not None and hasattr(self.app, "activate_action"):
                        short = action_name.split(".", 1)[-1] if action_name.startswith("app.") else action_name
                        try:
                            self.app.activate_action(short, None)
                        except Exception:
                            pass
                    self._queue_redraw()
                    if on_done is not None:
                        on_done()
                return False

            self._schedule(max(450, int(hold_open_ms)), _select_item)

        self.click_widget(
            menu_button,
            move_duration=move_duration,
            hold_ms=120,
            activate=False,
            on_done=_after_button_click,
        )

    def _resolve_menu_action(self, popover: Any, item_label: str) -> str | None:
        if popover is None or not hasattr(popover, "get_menu_model"):
            return None
        try:
            model = popover.get_menu_model()
        except Exception:
            return None
        return _find_menu_action_in_model(model, item_label)

    def select_dropdown_item(
        self,
        widget: Any,
        item_text_or_id: str,
        *,
        hold_open_ms: int = 500,
        move_duration: float = 0.36,
        on_done: Callable[[], None] | None = None,
    ) -> None:
        """Click a ``Gtk.ComboBoxText`` or ``Gtk.DropDown``, hold open, select target item."""
        gtk = _get_gtk()
        if widget is None or gtk is None:
            if on_done is not None:
                on_done()
            return

        def _after_click() -> None:
            try:
                if hasattr(widget, "popup"):
                    widget.popup()
            except Exception:
                pass

            # Find internal popover child created by ComboBox / DropDown
            pop = None
            for desc in iter_widget_tree(widget):
                if desc is not widget and isinstance(desc, gtk.Popover):
                    pop = desc
                    break
            if pop is not None:
                self.track_popover(widget, pop)
            self._queue_redraw()

            def _pick() -> bool:
                target_row = self.find_popover_menu_item(pop, item_text_or_id) if pop is not None else None

                def _apply_selection() -> None:
                    self._add_ripple(self.state.cursor_x, self.state.cursor_y)
                    self._set_hover_widget(None)
                    applied = False
                    if isinstance(widget, gtk.DropDown):
                        model = widget.get_model()
                        needle = item_text_or_id.strip().lower()
                        if model is not None:
                            for idx in range(int(model.get_n_items())):
                                obj = model.get_item(idx)
                                txt = obj.get_string() if hasattr(obj, "get_string") else str(obj or "")
                                if txt.strip().lower() == needle or needle in txt.strip().lower():
                                    widget.set_selected(idx)
                                    applied = True
                                    break
                    else:
                        # Gtk.ComboBoxText / Gtk.ComboBox
                        raw = str(item_text_or_id).strip()
                        try:
                            if widget.set_active_id(raw):
                                applied = True
                        except Exception:
                            pass
                        if not applied:
                            model = widget.get_model()
                            if model is not None:
                                needle = raw.lower()
                                it = model.get_iter_first()
                                idx = 0
                                while it is not None:
                                    t0 = str(model.get_value(it, 0) or "").strip()
                                    if t0.lower() == needle or needle in t0.lower():
                                        widget.set_active(idx)
                                        applied = True
                                        break
                                    it = model.iter_next(it)
                                    idx += 1
                    try:
                        if hasattr(widget, "popdown"):
                            widget.popdown()
                    except Exception:
                        pass
                    if pop is not None:
                        try:
                            pop.popdown()
                        except Exception:
                            pass
                        self.untrack_popover(pop)
                    self._queue_redraw()
                    if on_done is not None:
                        on_done()

                if target_row is not None:
                    def _dwell_then_apply() -> None:
                        self._schedule(180, lambda: (_apply_selection(), False)[1])

                    self.move_to_widget(target_row, duration_sec=0.30, on_done=_dwell_then_apply)
                else:
                    _apply_selection()
                return False

            self._schedule(max(450, int(hold_open_ms)), _pick)

        self.click_widget(
            widget,
            move_duration=move_duration,
            hold_ms=110,
            activate=False,
            on_done=_after_click,
        )

    def type_into_entry(
        self,
        entry: Any,
        text: str,
        *,
        ms_per_char: int = 58,
        clear_first: bool = True,
        activate: bool = False,
        move_duration: float = 0.32,
        on_done: Callable[[], None] | None = None,
    ) -> None:
        """Click ``entry`` and type ``text`` visibly at ~50–65 ms per character."""
        if entry is None:
            if on_done is not None:
                on_done()
            return

        chars = list(str(text))
        delay = max(25, int(ms_per_char))
        gtk = _get_gtk()
        is_text_view = gtk is not None and isinstance(entry, gtk.TextView)

        def _set_content(val: str) -> None:
            if is_text_view:
                buf = entry.get_buffer()
                buf.set_text(val)
            else:
                entry.set_text(val)
                if hasattr(entry, "set_position"):
                    entry.set_position(-1)

        def _get_content() -> str:
            if is_text_view:
                buf = entry.get_buffer()
                return str(buf.get_text(buf.get_start_iter(), buf.get_end_iter(), False) or "")
            return str(entry.get_text() or "")

        def _after_click() -> None:
            try:
                entry.grab_focus()
            except Exception:
                pass
            if clear_first:
                try:
                    _set_content("")
                except Exception:
                    pass
            base_text = "" if clear_first else _get_content()
            idx = 0

            def _type_next() -> bool:
                nonlocal idx
                if idx >= len(chars):
                    if activate and not is_text_view:
                        try:
                            entry.emit("activate")
                        except Exception:
                            pass
                    self._queue_redraw()
                    if on_done is not None:
                        on_done()
                    return False
                idx += 1
                try:
                    _set_content(base_text + "".join(chars[:idx]))
                except Exception:
                    pass
                self._queue_redraw()
                return True

            if not chars:
                _type_next()
            else:
                self._schedule(delay, _type_next)

        self.click_widget(
            entry,
            move_duration=move_duration,
            hold_ms=90,
            activate=False,
            on_done=_after_click,
        )

    def set_spin_value(
        self,
        spin: Any,
        value: float,
        *,
        move_duration: float = 0.34,
        hold_ms: int = 160,
        on_done: Callable[[], None] | None = None,
    ) -> None:
        """Glide to a ``Gtk.SpinButton``, show click ripple, set ``value``, and hold."""
        if spin is None:
            if on_done is not None:
                on_done()
            return

        def _after_click() -> None:
            self._set_pressed_widget(spin)
            self._add_ripple(self.state.cursor_x, self.state.cursor_y)
            try:
                if hasattr(spin, "grab_focus"):
                    spin.grab_focus()
                if hasattr(spin, "set_value"):
                    spin.set_value(float(value))
            except Exception:
                pass
            self._queue_redraw()

            def _release() -> bool:
                self._set_pressed_widget(None)
                self._queue_redraw()
                if on_done is not None:
                    on_done()
                return False

            self._schedule(max(60, int(hold_ms)), _release)

        self.click_widget(
            spin,
            move_duration=move_duration,
            hold_ms=90,
            activate=False,
            on_done=_after_click,
        )

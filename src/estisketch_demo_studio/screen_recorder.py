"""Built-in GTK4 full-window FFmpeg screen recorder for EstiSketch Demo Studio."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
import threading
import time
from typing import Any, Callable, Protocol

from .video_encoder import (
    CODEC_EXTENSIONS,
    FFmpegEncodeError,
    FFmpegVideoEncoder,
    VideoEncodeConfig,
    find_ffmpeg,
)

RESOLUTION_PRESETS: tuple[tuple[str, tuple[int, int] | None], ...] = (
    ("Match Window", None),
    ("1280\u00d7720 (720p)", (1280, 720)),
    ("1920\u00d71080 (1080p)", (1920, 1080)),
    ("2560\u00d71440 (1440p)", (2560, 1440)),
    ("3840\u00d72160 (4K)", (3840, 2160)),
)
FPS_PRESETS: tuple[int, ...] = (24, 30, 60)
FORMAT_PRESETS: tuple[tuple[str, str, str], ...] = (
    ("MP4 (H.264)", "h264", ".mp4"),
    ("WebM (VP9)", "vp9", ".webm"),
)
QUALITY_PRESETS: tuple[tuple[str, str], ...] = (
    ("High", "high"),
    ("Balanced", "balanced"),
    ("Small", "small"),
)

_KNOWN_VIDEO_SUFFIXES = {".mp4", ".webm", ".mkv", ".mov", ".avi"}
_MAX_CATCHUP_FRAMES_PER_TICK = 4
MIN_CAPTURE_GAP_MS = 12
MAX_UNCHANGED_REUSE_SEC = 0.25


def make_even_dimension(value: int) -> int:
    """Round ``value`` down to an even integer ``>= 2`` required by YUV420p codecs."""
    return max(2, int(value) & ~1)


def compute_fit_rect(
    src_w: float,
    src_h: float,
    dst_w: float,
    dst_h: float,
) -> tuple[float, float, float, float]:
    """Compute centered aspect-fit ``(x, y, width, height)`` inside destination bounds."""
    if src_w <= 0.0 or src_h <= 0.0 or dst_w <= 0.0 or dst_h <= 0.0:
        return (0.0, 0.0, 0.0, 0.0)
    scale = min(float(dst_w) / float(src_w), float(dst_h) / float(src_h))
    fit_w = float(src_w) * scale
    fit_h = float(src_h) * scale
    offset_x = (float(dst_w) - fit_w) * 0.5
    offset_y = (float(dst_h) - fit_h) * 0.5
    return (offset_x, offset_y, fit_w, fit_h)


def pack_rgba_rows(
    raw: bytes | bytearray | memoryview,
    width: int,
    height: int,
    stride: int,
) -> bytes:
    """Pack a possibly padded RGBA8 buffer into tightly packed ``width * height * 4`` bytes."""
    w = int(width)
    h = int(height)
    s = int(stride)
    if w <= 0 or h <= 0:
        raise ValueError(f"Width and height must be positive, got {w}x{h}.")
    row_bytes = w * 4
    if s < row_bytes:
        raise ValueError(f"Row stride {s} is smaller than row byte width {row_bytes}.")
    needed = s * h
    if len(raw) < needed:
        raise ValueError(f"Expected at least {needed} bytes for {w}x{h}, got {len(raw)}.")
    if s == row_bytes and len(raw) == needed:
        return raw if isinstance(raw, bytes) else bytes(raw)
    mv = memoryview(raw)
    out = bytearray(row_bytes * h)
    for y in range(h):
        src_start = y * s
        src_end = src_start + row_bytes
        dst_start = y * row_bytes
        dst_end = dst_start + row_bytes
        out[dst_start:dst_end] = mv[src_start:src_end]
    return bytes(out)


def default_recording_path(
    directory: Path | None = None,
    *,
    prefix: str = "estisketch_demo",
    extension: str = ".mp4",
    now: datetime | None = None,
) -> Path:
    """Return a timestamped default output video path in ``~/Videos`` (or ``~``)."""
    if directory is not None:
        base_dir = Path(directory)
    else:
        videos_dir = Path.home() / "Videos"
        base_dir = videos_dir if videos_dir.is_dir() else Path.home()
    ext = extension if extension.startswith(".") else f".{extension}"
    stamp = (now or datetime.now()).strftime("%Y%m%d_%H%M%S")
    return base_dir / f"{prefix}_{stamp}{ext}"


def normalize_output_extension(path: Path, codec: str) -> Path:
    """Ensure ``path`` carries the expected container suffix for ``codec``."""
    target_ext = CODEC_EXTENSIONS.get(codec)
    if target_ext is None:
        raise ValueError(f"Unknown codec {codec!r}.")
    suffix = path.suffix.lower()
    if not suffix or suffix in _KNOWN_VIDEO_SUFFIXES:
        return path.with_suffix(target_ext)
    return Path(f"{path}{target_ext}")


@dataclass(frozen=True)
class RecordingConfig:
    """User-selected screen recording parameters."""

    output_path: Path
    resolution: tuple[int, int] | None = None
    fps: int = 30
    codec: str = "h264"
    quality: str = "high"
    ffmpeg_path: str | Path | None = None


@dataclass(frozen=True)
class RecorderState:
    """Observable status snapshot emitted by ``ScreenRecorderController``."""

    recording: bool = False
    paused: bool = False
    elapsed_sec: float = 0.0
    frames_captured: int = 0
    frames_written: int = 0
    frames_dropped: int = 0
    width: int = 0
    height: int = 0
    fps: int = 30
    output_path: Path | None = None
    status_message: str = "Ready"
    error: str | None = None


class FrameCaptureSource(Protocol):
    """Protocol for capturing scaled RGBA8 frames from a target window or surface."""

    def current_size(self) -> tuple[int, int]:
        """Return current source pixel dimensions as even ``(width, height)``."""

    def capture_rgba(self, width: int, height: int) -> bytes | None:
        """Capture one tightly packed RGBA8 frame at ``width x height``, or ``None``."""

    def close(self) -> None:
        """Release any renderer or display resources held by the capture source."""


class _LazyPackedFrame:
    """Defer ``GLib.Bytes`` copy and row-stride packing to the writer thread."""

    def __init__(self, gbytes: Any, width: int, height: int, stride: int) -> None:
        self._gbytes: Any = gbytes
        self._width = int(width)
        self._height = int(height)
        self._stride = int(stride)
        self._packed: bytes | None = None
        self._lock = threading.Lock()

    def __call__(self) -> bytes:
        with self._lock:
            if self._packed is None:
                raw = self._gbytes.get_data() if self._gbytes is not None else None
                if raw is None:
                    raise RuntimeError("Downloaded texture buffer is empty.")
                self._packed = pack_rgba_rows(raw, self._width, self._height, self._stride)
                self._gbytes = None
            return self._packed


class GtkWindowFrameCapture:
    """Captures the full EstiSketch ``Gtk.ApplicationWindow`` contents via GTK4."""

    def __init__(self, app_or_window: Any, *, pixel_format: str = "bgra") -> None:
        self._source = app_or_window
        self.pixel_format: str = "bgra" if pixel_format == "bgra" else "rgba"
        self._target_widget: Any = None
        self._paintable: Any = None
        self._paintable_sig_ids: list[int] = []
        self._dirty: bool = True
        self._fallback_renderer: Any = None
        self._gi_mods: tuple[Any, Any, Any, Any] | None = None
        self._bg_color: Any = None
        self._composite_gl_fallback: bool = False
        self._cached_gl_texture: Any = None
        self._cached_gl_key: tuple[int, int, float] | None = None
        self._gl_last_render_t: float = 0.0
        self._gl_min_interval_sec: float = 1.0 / 30.0
        self._gl_scene_loaded_id: int | None = None
        self._dialog_paintables: dict[int, Any] = {}

    def _get_actor(self) -> Any | None:
        return getattr(self._source, "_demo_ui_actor", None)

    def _visible_transient_dialogs(self, main_win: Any) -> list[Any]:
        actor = self._get_actor()
        if actor is not None and hasattr(actor, "find_transient_dialogs"):
            try:
                return list(actor.find_transient_dialogs())
            except Exception:
                pass
        return []

    @property
    def is_dirty(self) -> bool:
        """Whether the target window has invalidated contents since the last capture."""
        if self._dirty:
            return True
        actor = self._get_actor()
        if actor is not None and hasattr(actor, "has_active_visuals"):
            try:
                if actor.has_active_visuals():
                    return True
            except Exception:
                pass
        win, _target = self._resolve_window_and_target()
        if win is not None and self._visible_transient_dialogs(win):
            return True
        view_mode = str(getattr(self._source, "view_mode", "2d") or "2d").lower()
        if view_mode != "2d":
            return True
        return False

    def _on_invalidate(self, *_args: object) -> None:
        self._dirty = True

    def _disconnect_paintable_signals(self) -> None:
        if self._paintable is not None and self._paintable_sig_ids:
            for sig_id in self._paintable_sig_ids:
                try:
                    self._paintable.disconnect(sig_id)
                except Exception:
                    pass
        self._paintable_sig_ids.clear()

    def _resolve_window_and_target(self) -> tuple[Any, Any]:
        win = getattr(self._source, "window", self._source)
        if win is None:
            return None, None
        get_child = getattr(win, "get_child", None)
        if callable(get_child):
            child = get_child()
            if child is not None:
                return win, child
        return win, win

    def _ensure_paintable(self, target: Any, gtk_mod: Any) -> Any:
        if target is None:
            return None
        if self._paintable is None or self._target_widget is not target:
            self._disconnect_paintable_signals()
            paintable = gtk_mod.WidgetPaintable.new(target)
            if hasattr(paintable, "connect"):
                self._paintable_sig_ids.append(
                    int(paintable.connect("invalidate-contents", self._on_invalidate))
                )
                self._paintable_sig_ids.append(
                    int(paintable.connect("invalidate-size", self._on_invalidate))
                )
            self._paintable = paintable
            self._target_widget = target
            self._dirty = True
        return self._paintable

    def _get_gi_mods(self) -> tuple[Any, Any, Any, Any]:
        if self._gi_mods is None:
            import gi

            gi.require_version("Gtk", "4.0")
            gi.require_version("Gdk", "4.0")
            gi.require_version("Gsk", "4.0")
            gi.require_version("Graphene", "1.0")
            from gi.repository import Gdk, Graphene, Gsk, Gtk  # noqa: E402

            bg = Gdk.RGBA()
            bg.red = 0.0
            bg.green = 0.0
            bg.blue = 0.0
            bg.alpha = 1.0
            self._bg_color = bg
            self._gi_mods = (Gdk, Graphene, Gsk, Gtk)
        return self._gi_mods

    def current_size(self) -> tuple[int, int]:
        """Return scaled even pixel dimensions of the main EstiSketch window."""
        win, target = self._resolve_window_and_target()
        if win is None or target is None:
            return (0, 0)
        get_w = getattr(target, "get_width", None)
        get_h = getattr(target, "get_height", None)
        raw_w = int(get_w()) if callable(get_w) else 0
        raw_h = int(get_h()) if callable(get_h) else 0
        if raw_w <= 0 or raw_h <= 0:
            return (0, 0)
        get_scale = getattr(win, "get_scale_factor", None)
        scale = max(1, int(get_scale())) if callable(get_scale) else 1
        return (make_even_dimension(raw_w * scale), make_even_dimension(raw_h * scale))

    def _download_texture_bytes(self, width: int, height: int) -> tuple[Any, int] | None:
        win, target = self._resolve_window_and_target()
        if win is None or target is None:
            return None

        src_w = int(target.get_width()) if hasattr(target, "get_width") else 0
        src_h = int(target.get_height()) if hasattr(target, "get_height") else 0
        if src_w <= 0 or src_h <= 0:
            return None

        win_w = int(win.get_width()) if hasattr(win, "get_width") else src_w
        win_h = int(win.get_height()) if hasattr(win, "get_height") else src_h
        if win_w <= 0 or win_h <= 0:
            win_w, win_h = src_w, src_h

        Gdk, Graphene, Gsk, Gtk = self._get_gi_mods()
        # Snapshot the Gtk.Window itself so the theme background is painted,
        # then crop to ``target`` (the content child) to avoid transparent-child blackouts.
        paintable = self._ensure_paintable(win, Gtk)
        if paintable is None:
            return None

        renderer = win.get_renderer() if hasattr(win, "get_renderer") else None
        is_realized = (
            renderer is not None
            and (not hasattr(renderer, "is_realized") or renderer.is_realized())
        )
        if not is_realized:
            if self._fallback_renderer is None:
                display = (
                    win.get_display()
                    if hasattr(win, "get_display") and win.get_display() is not None
                    else Gdk.Display.get_default()
                )
                if display is None:
                    return None
                fallback = Gsk.CairoRenderer.new()
                fallback.realize_for_display(display)
                self._fallback_renderer = fallback
            renderer = self._fallback_renderer

        cx, cy, cw, ch = 0.0, 0.0, float(win_w), float(win_h)
        if target is not win and hasattr(target, "compute_bounds"):
            ok, bounds = target.compute_bounds(win)
            if ok and float(bounds.get_width()) > 0.0 and float(bounds.get_height()) > 0.0:
                cx = float(bounds.get_x())
                cy = float(bounds.get_y())
                cw = float(bounds.get_width())
                ch = float(bounds.get_height())

        full_rect = Graphene.Rect().init(0.0, 0.0, float(width), float(height))
        snap = Gtk.Snapshot.new()
        snap.append_color(self._bg_color, full_rect)

        fx, fy, fw, fh = compute_fit_rect(cw, ch, width, height)
        if fw > 0.0 and fh > 0.0:
            clip_rect = Graphene.Rect().init(fx, fy, fw, fh)
            snap.push_clip(clip_rect)
            snap.save()
            snap.translate(Graphene.Point().init(fx, fy))
            snap.scale(fw / cw, fh / ch)
            if cx != 0.0 or cy != 0.0:
                snap.translate(Graphene.Point().init(-cx, -cy))
            paintable.snapshot(snap, float(win_w), float(win_h))
            self._composite_gl_viewport(snap, win, Gdk, Graphene, Gsk)
            self._composite_overlays(snap, win, win_w, win_h, Gdk, Graphene, Gtk)
            snap.restore()
            snap.pop()

        node = snap.to_node()
        if node is None:
            return None

        texture = renderer.render_texture(node, full_rect)
        if texture is None:
            return None
        if int(texture.get_width()) != int(width) or int(texture.get_height()) != int(height):
            return None

        downloader = Gdk.TextureDownloader.new(texture)
        mem_fmt = (
            Gdk.MemoryFormat.B8G8R8A8_PREMULTIPLIED
            if self.pixel_format == "bgra"
            else Gdk.MemoryFormat.R8G8B8A8_PREMULTIPLIED
        )
        downloader.set_format(mem_fmt)
        gbytes, stride = downloader.download_bytes()
        self._dirty = False
        return gbytes, int(stride)

    def capture_lazy(self, width: int, height: int) -> Callable[[], bytes] | None:
        """Render the window and return a deferred frame-packing callable."""
        res = self._download_texture_bytes(width, height)
        if res is None:
            return None
        gbytes, stride = res
        return _LazyPackedFrame(gbytes, int(width), int(height), stride)

    def capture_rgba(self, width: int, height: int) -> bytes | None:
        """Render the full EstiSketch window content into a ``width x height`` pixel buffer."""
        lazy = self.capture_lazy(width, height)
        return lazy() if lazy is not None else None

    def close(self) -> None:
        """Unrealize any fallback GSK renderer and drop cached references."""
        self._disconnect_paintable_signals()
        if self._fallback_renderer is not None:
            try:
                self._fallback_renderer.unrealize()
            except Exception:
                pass
            self._fallback_renderer = None
        self._paintable = None
        self._target_widget = None
        self._gi_mods = None
        self._bg_color = None
        self._cached_gl_texture = None
        self._cached_gl_key = None
        self._gl_scene_loaded_id = None
        self._dialog_paintables.clear()

    def _composite_gl_viewport(
        self,
        snap: Any,
        win: Any,
        Gdk: Any,
        Graphene: Any,
        _Gsk: Any,
    ) -> None:
        """Composite an offscreen EGL 3D snapshot over ``Gtk.GLArea`` when active."""
        if not self._composite_gl_fallback:
            return
        view_mode = str(getattr(self._source, "view_mode", "2d") or "2d").lower()
        if view_mode not in ("3d", "split"):
            self._cached_gl_texture = None
            return
        vp = getattr(self._source, "viewport_3d", None)
        if vp is None or not callable(getattr(vp, "render_snapshot_rgba", None)):
            return
        gl_widget = getattr(vp, "_gl_area", vp)
        try:
            if hasattr(gl_widget, "get_mapped") and not gl_widget.get_mapped():
                return
            ok, rect = gl_widget.compute_bounds(win)
            if not ok:
                return
            gx = float(rect.get_x())
            gy = float(rect.get_y())
            gw = float(rect.get_width())
            gh = float(rect.get_height())
            if gw < 16.0 or gh < 16.0:
                return
        except Exception:
            return

        now = time.monotonic()
        render_w = make_even_dimension(max(64, int(round(gw))))
        render_h = make_even_dimension(max(64, int(round(gh))))
        need_render = (
            self._cached_gl_texture is None
            or self._cached_gl_key is None
            or self._cached_gl_key[0] != render_w
            or self._cached_gl_key[1] != render_h
            or (now - self._gl_last_render_t) >= self._gl_min_interval_sec
        )
        if need_render:
            try:
                from gi.repository import GLib  # noqa: E402

                # Prefer direct offscreen render on the live session so orbit/sun
                # camera state is preserved and we skip full JSON scene reloads.
                rgba: bytes | None = None
                session = getattr(vp, "_session", None)
                scene_id = id(getattr(vp, "_last_ir", None))
                is_dirty_3d = bool(getattr(vp, "_dirty", False))
                if (
                    session is not None
                    and not is_dirty_3d
                    and self._gl_scene_loaded_id == scene_id
                    and callable(getattr(session, "render_offscreen_rgba", None))
                ):
                    rgba = session.render_offscreen_rgba(render_w, render_h)
                else:
                    # Sync scene once if needed, then render without resetting camera
                    ensure_fn = getattr(vp, "_ensure_session", None)
                    if callable(ensure_fn):
                        if is_dirty_3d or session is None:
                            sync_fn = getattr(vp, "sync_from_canvas", None)
                            if callable(sync_fn) and getattr(vp, "_session", None) is not None:
                                sync_fn()
                                vp._dirty = False
                        session = getattr(vp, "_session", None)
                    if session is not None and callable(getattr(session, "render_offscreen_rgba", None)):
                        if is_dirty_3d and callable(getattr(vp, "render_snapshot_rgba", None)):
                            rgba = vp.render_snapshot_rgba(render_w, render_h)
                        else:
                            rgba = session.render_offscreen_rgba(render_w, render_h)
                        self._gl_scene_loaded_id = id(getattr(vp, "_last_ir", None))
                    else:
                        rgba = vp.render_snapshot_rgba(render_w, render_h)
                        self._gl_scene_loaded_id = id(getattr(vp, "_last_ir", None))

                if rgba and len(rgba) == render_w * render_h * 4:
                    gbytes = GLib.Bytes.new(rgba)
                    tex = Gdk.MemoryTexture.new(
                        render_w,
                        render_h,
                        Gdk.MemoryFormat.R8G8B8A8,
                        gbytes,
                        render_w * 4,
                    )
                    self._cached_gl_texture = tex
                    self._cached_gl_key = (render_w, render_h, now)
                    self._gl_last_render_t = now
            except Exception:
                return

        if self._cached_gl_texture is not None:
            dst = Graphene.Rect().init(gx, gy, gw, gh)
            snap.append_texture(self._cached_gl_texture, dst)

    def _get_or_create_paintable(self, widget: Any, Gtk: Any) -> Any:
        wid = id(widget)
        paintable = self._dialog_paintables.get(wid)
        if paintable is None:
            paintable = Gtk.WidgetPaintable.new(widget)
            self._dialog_paintables[wid] = paintable
        return paintable

    def _composite_overlays(
        self,
        snap: Any,
        win: Any,
        win_w: int,
        win_h: int,
        Gdk: Any,
        Graphene: Any,
        Gtk: Any,
    ) -> None:
        """Composite open transient dialogs, popovers, and the UIActor cursor."""
        from .ui_actor import compute_transient_rect

        actor = self._get_actor()
        dialogs = self._visible_transient_dialogs(win)
        active_ids: set[int] = set()

        dim_color = Gdk.RGBA()
        dim_color.red = 0.0
        dim_color.green = 0.0
        dim_color.blue = 0.0
        dim_color.alpha = 0.28

        shadow_color = Gdk.RGBA()
        shadow_color.red = 0.0
        shadow_color.green = 0.0
        shadow_color.blue = 0.0
        shadow_color.alpha = 0.36

        # 1. Transient / child dialog windows
        for dlg in dialogs:
            try:
                dw = int(dlg.get_width() or 0)
                dh = int(dlg.get_height() or 0)
                if dw <= 4 or dh <= 4:
                    continue
                is_modal = bool(dlg.get_modal()) if hasattr(dlg, "get_modal") else False
                if is_modal:
                    snap.append_color(dim_color, Graphene.Rect().init(0.0, 0.0, float(win_w), float(win_h)))
                dx, dy, rw, rh = compute_transient_rect(win_w, win_h, dw, dh)
                snap.append_color(shadow_color, Graphene.Rect().init(dx + 6.0, dy + 8.0, rw, rh))
                active_ids.add(id(dlg))
                dlg_paint = self._get_or_create_paintable(dlg, Gtk)
                snap.save()
                snap.translate(Graphene.Point().init(dx, dy))
                dlg_paint.snapshot(snap, float(dw), float(dh))
                snap.restore()
            except Exception:
                continue

        # 2. Open popovers (menus, flyouts, dropdowns)
        popovers: list[tuple[Any, Any]] = []
        if actor is not None and hasattr(actor, "get_active_popovers"):
            try:
                popovers = actor.get_active_popovers()
            except Exception:
                popovers = []
        for anchor, pop in popovers:
            try:
                if pop is None or not pop.get_visible():
                    continue
                prect = actor.get_popover_rect_in_window(anchor, pop) if actor is not None else None
                if prect is None:
                    continue
                px, py, pw, ph = prect
                snap.append_color(shadow_color, Graphene.Rect().init(px + 3.0, py + 4.0, pw, ph))
                active_ids.add(id(pop))
                pop_paint = self._get_or_create_paintable(pop, Gtk)
                pop_w = max(1.0, float(pop.get_width() or pw))
                pop_h = max(1.0, float(pop.get_height() or ph))
                snap.save()
                snap.translate(Graphene.Point().init(px, py))
                pop_paint.snapshot(snap, pop_w, pop_h)
                snap.restore()
            except Exception:
                continue

        # Prune stale paintable cache entries
        if len(self._dialog_paintables) > 16:
            self._dialog_paintables = {
                k: v for k, v in self._dialog_paintables.items() if k in active_ids
            }

        # 3. UIActor cursor & click ripples on top of everything
        if actor is not None and hasattr(actor, "draw_overlay"):
            try:
                full = Graphene.Rect().init(0.0, 0.0, float(win_w), float(win_h))
                cr = snap.append_cairo(full)
                actor.draw_overlay(cr, win_w, win_h)
            except Exception:
                pass


def _default_schedule(interval_ms: int, callback: Callable[[], bool]) -> int:
    from gi.repository import GLib

    return int(GLib.timeout_add(interval_ms, callback, priority=GLib.PRIORITY_DEFAULT_IDLE))


def _default_cancel(source_id: int) -> None:
    from gi.repository import GLib

    try:
        GLib.source_remove(source_id)
    except Exception:
        pass


class ScreenRecorderController:
    """Paced frame-capture and FFmpeg encoding controller."""

    def __init__(
        self,
        frame_capture: FrameCaptureSource,
        *,
        on_state_changed: Callable[[RecorderState], None] | None = None,
        encoder_factory: Callable[[VideoEncodeConfig], FFmpegVideoEncoder] = FFmpegVideoEncoder,
        schedule_fn: Callable[[int, Callable[[], bool]], int] | None = None,
        cancel_fn: Callable[[int], object] | None = None,
        clock: Callable[[], float] = time.monotonic,
        max_catchup_frames: int = _MAX_CATCHUP_FRAMES_PER_TICK,
    ) -> None:
        self._capture = frame_capture
        self._on_state_changed = on_state_changed
        self._encoder_factory = encoder_factory
        self._schedule_fn = schedule_fn or _default_schedule
        self._cancel_fn = cancel_fn or _default_cancel
        self._clock = clock
        self._max_catchup_frames = max(1, int(max_catchup_frames))

        self._encoder: FFmpegVideoEncoder | None = None
        self._config: RecordingConfig | None = None
        self._timer_id: int | None = None
        self._recording = False
        self._paused = False
        self._width = 0
        self._height = 0
        self._fps = 30
        self._start_t = 0.0
        self._paused_accum = 0.0
        self._pause_started: float | None = None
        self._emitted_slots = 0
        self._frames_captured = 0
        self._last_capture_t = 0.0
        self._last_frame: bytes | Callable[[], bytes] | None = None
        self._last_ui_emit = 0.0
        self._state = RecorderState()

    supports_pause: bool = True

    @property
    def is_recording(self) -> bool:
        """Whether a recording session is currently active."""
        return self._recording

    @property
    def is_starting(self) -> bool:
        """Whether a recording session is currently negotiating startup."""
        return False

    def get_state(self) -> RecorderState:
        """Return the most recent observable ``RecorderState``."""
        if not self._recording:
            return self._state
        return self._build_active_state(self._state.status_message)

    def start(
        self,
        config: RecordingConfig,
        *,
        on_ready: Callable[[bool, str | None], None] | None = None,
    ) -> RecorderState:
        """Resolve target size, spawn FFmpeg encoder, and begin paced capture."""
        if self._recording:
            raise RuntimeError("Recording is already in progress.")

        if config.resolution is None:
            raw_w, raw_h = self._capture.current_size()
            if raw_w <= 0 or raw_h <= 0:
                raise RuntimeError("EstiSketch window is not visible or sized yet.")
            width = make_even_dimension(raw_w)
            height = make_even_dimension(raw_h)
        else:
            width = make_even_dimension(config.resolution[0])
            height = make_even_dimension(config.resolution[1])

        if find_ffmpeg(config.ffmpeg_path) is None:
            raise FFmpegEncodeError("FFmpeg is not installed or not on PATH.")

        out_path = normalize_output_extension(Path(config.output_path), config.codec)
        pixel_format = getattr(self._capture, "pixel_format", "rgba")
        tune = "zerolatency" if config.codec == "h264" else None
        enc_cfg = VideoEncodeConfig(
            output_path=out_path,
            width=width,
            height=height,
            fps=int(config.fps),
            codec=config.codec,
            quality=config.quality,
            pixel_format=pixel_format,
            tune=tune,
            ffmpeg_path=config.ffmpeg_path,
        )
        encoder = self._encoder_factory(enc_cfg)
        encoder.start()

        now = self._clock()
        self._encoder = encoder
        self._config = RecordingConfig(
            output_path=out_path,
            resolution=config.resolution,
            fps=int(config.fps),
            codec=config.codec,
            quality=config.quality,
            ffmpeg_path=config.ffmpeg_path,
        )
        self._recording = True
        self._paused = False
        self._width = width
        self._height = height
        self._fps = int(config.fps)
        self._start_t = now
        self._paused_accum = 0.0
        self._pause_started = None
        self._emitted_slots = 0
        self._frames_captured = 0
        self._last_capture_t = now
        self._last_frame = None
        self._last_ui_emit = now

        interval_ms = max(MIN_CAPTURE_GAP_MS, int(round(1000.0 / float(self._fps))))
        self._schedule_next(interval_ms)

        self._state = self._build_active_state(
            f"Recording {width}\u00d7{height} @ {self._fps} fps"
        )
        self._emit_state(self._state)
        if on_ready is not None:
            on_ready(True, None)
        return self._state

    def _cancel_timer(self) -> None:
        if self._timer_id is not None:
            tid = self._timer_id
            self._timer_id = None
            self._cancel_fn(tid)

    def _schedule_next(self, delay_ms: int) -> None:
        self._cancel_timer()
        self._timer_id = int(self._schedule_fn(max(1, int(delay_ms)), self._on_timer_tick))

    def _on_timer_tick(self) -> bool:
        self._timer_id = None
        self.tick()
        return False

    def pause(self) -> RecorderState:
        """Pause frame capture while keeping the active video stream open."""
        if not self._recording or self._paused:
            return self.get_state()
        self._cancel_timer()
        self._paused = True
        self._pause_started = self._clock()
        self._state = self._build_active_state("Recording paused")
        self._emit_state(self._state)
        return self._state

    def resume(self) -> RecorderState:
        """Resume frame capture after a pause."""
        if not self._recording or not self._paused:
            return self.get_state()
        if self._pause_started is not None:
            self._paused_accum += max(0.0, self._clock() - self._pause_started)
            self._pause_started = None
        self._paused = False
        self._last_ui_emit = self._clock()
        interval_ms = max(MIN_CAPTURE_GAP_MS, int(round(1000.0 / float(self._fps))))
        self._schedule_next(interval_ms)
        self._state = self._build_active_state(
            f"Recording {self._width}\u00d7{self._height} @ {self._fps} fps"
        )
        self._emit_state(self._state)
        return self._state

    def toggle_pause(self) -> RecorderState:
        """Toggle between paused and active recording states."""
        if self._paused:
            return self.resume()
        return self.pause()

    def tick(self) -> bool:
        """Timer callback: capture and submit frames according to elapsed wall clock."""
        self._cancel_timer()
        if not self._recording or self._encoder is None:
            return False

        enc_err = self._encoder.last_error
        if enc_err is not None or not self._encoder.is_running:
            self.stop()
            return False

        if self._paused:
            return True

        now = self._clock()
        elapsed = max(0.0, now - self._start_t - self._paused_accum)
        target_slot = int(elapsed * self._fps) + 1
        if target_slot <= self._emitted_slots:
            next_slot_elapsed = float(self._emitted_slots) / float(self._fps)
            remaining_ms = int(round((next_slot_elapsed - elapsed) * 1000.0))
            self._schedule_next(max(MIN_CAPTURE_GAP_MS, remaining_ms))
            return True

        queue_full = bool(getattr(self._encoder, "is_queue_full", False))
        is_dirty = bool(getattr(self._capture, "is_dirty", True))
        stale = (now - self._last_capture_t) >= MAX_UNCHANGED_REUSE_SEC

        if self._last_frame is not None and (queue_full or (not is_dirty and not stale)):
            frame_item: bytes | Callable[[], bytes] = self._last_frame
        else:
            capture_lazy = getattr(self._capture, "capture_lazy", None)
            captured = (
                capture_lazy(self._width, self._height)
                if callable(capture_lazy)
                else self._capture.capture_rgba(self._width, self._height)
            )
            if captured is None:
                if self._last_frame is None:
                    interval_ms = max(MIN_CAPTURE_GAP_MS, int(round(1000.0 / float(self._fps))))
                    self._schedule_next(interval_ms)
                    return True
                frame_item = self._last_frame
            else:
                self._last_frame = captured
                self._frames_captured += 1
                self._last_capture_t = now
                frame_item = captured

        slots_needed = target_slot - self._emitted_slots
        repeat_count = min(slots_needed, self._max_catchup_frames)
        if callable(frame_item) and hasattr(self._encoder, "write_frame_lazy"):
            for _ in range(repeat_count):
                self._encoder.write_frame_lazy(frame_item, block=(self._max_catchup_frames > _MAX_CATCHUP_FRAMES_PER_TICK))
        else:
            raw_bytes = frame_item() if callable(frame_item) else frame_item
            for _ in range(repeat_count):
                self._encoder.write_frame(raw_bytes, block=(self._max_catchup_frames > _MAX_CATCHUP_FRAMES_PER_TICK))
        self._emitted_slots = target_slot

        if self._frames_captured == 1 or (now - self._last_ui_emit) >= 0.2:
            self._last_ui_emit = now
            self._state = self._build_active_state(
                f"Recording {self._width}\u00d7{self._height} @ {self._fps} fps"
            )
            self._emit_state(self._state)

        after = self._clock()
        cur_elapsed = max(0.0, after - self._start_t - self._paused_accum)
        next_slot_elapsed = float(self._emitted_slots) / float(self._fps)
        remaining_ms = int(round((next_slot_elapsed - cur_elapsed) * 1000.0))
        self._schedule_next(max(MIN_CAPTURE_GAP_MS, remaining_ms))
        return True

    def stop(self) -> RecorderState:
        """Stop capturing, flush and finalize the FFmpeg output file, and emit state."""
        self._cancel_timer()

        if not self._recording and self._encoder is None:
            return self._state

        elapsed = self._current_elapsed()
        encoder = self._encoder
        cfg = self._config
        self._encoder = None
        self._recording = False
        self._paused = False
        self._pause_started = None
        self._last_frame = None

        out_path = cfg.output_path if cfg is not None else None
        written = 0
        dropped = 0
        error: str | None = None
        status = "Ready"

        if encoder is not None:
            try:
                stats = encoder.stop()
                written = stats.frames_written
                dropped = stats.frames_dropped
                out_path = stats.output_path
                name = out_path.name if out_path is not None else "video"
                status = f"Saved {name} ({written} frames)"
            except FFmpegEncodeError as exc:
                written = encoder.frames_written
                dropped = encoder.frames_dropped
                error = str(exc)
                status = f"Recording failed: {error}"

        self._state = RecorderState(
            recording=False,
            paused=False,
            elapsed_sec=elapsed,
            frames_captured=self._frames_captured,
            frames_written=written,
            frames_dropped=dropped,
            width=self._width,
            height=self._height,
            fps=self._fps,
            output_path=out_path,
            status_message=status,
            error=error,
        )
        self._emit_state(self._state)
        return self._state

    def dispose(self) -> None:
        """Stop any active recording and release the underlying capture source."""
        if self._recording or self._encoder is not None:
            self.stop()
        self._capture.close()

    def _current_elapsed(self) -> float:
        ref = self._pause_started if (self._paused and self._pause_started is not None) else None
        now = self._clock() if ref is None else ref
        return max(0.0, now - self._start_t - self._paused_accum)

    def _build_active_state(self, status_message: str) -> RecorderState:
        encoder = self._encoder
        return RecorderState(
            recording=self._recording,
            paused=self._paused,
            elapsed_sec=self._current_elapsed(),
            frames_captured=self._frames_captured,
            frames_written=encoder.frames_written if encoder is not None else 0,
            frames_dropped=encoder.frames_dropped if encoder is not None else 0,
            width=self._width,
            height=self._height,
            fps=self._fps,
            output_path=self._config.output_path if self._config is not None else None,
            status_message=status_message,
            error=encoder.last_error if encoder is not None else None,
        )

    def _emit_state(self, state: RecorderState) -> None:
        if self._on_state_changed is not None:
            self._on_state_changed(state)

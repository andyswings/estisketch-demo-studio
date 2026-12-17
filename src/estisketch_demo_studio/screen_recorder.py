"""Built-in GTK4 full-window FFmpeg screen recorder for EstiSketch Demo Studio."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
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
        return bytes(raw)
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


class GtkWindowFrameCapture:
    """Captures the full EstiSketch ``Gtk.ApplicationWindow`` contents via GTK4."""

    def __init__(self, app_or_window: Any) -> None:
        self._source = app_or_window
        self._target_widget: Any = None
        self._paintable: Any = None
        self._fallback_renderer: Any = None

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
            self._paintable = gtk_mod.WidgetPaintable.new(target)
            self._target_widget = target
        return self._paintable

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

    def capture_rgba(self, width: int, height: int) -> bytes | None:
        """Render the full EstiSketch window content into a ``width x height`` RGBA8 frame."""
        win, target = self._resolve_window_and_target()
        if win is None or target is None:
            return None

        src_w = int(target.get_width()) if hasattr(target, "get_width") else 0
        src_h = int(target.get_height()) if hasattr(target, "get_height") else 0
        if src_w <= 0 or src_h <= 0:
            return None

        import gi

        gi.require_version("Gtk", "4.0")
        gi.require_version("Gdk", "4.0")
        gi.require_version("Gsk", "4.0")
        gi.require_version("Graphene", "1.0")
        from gi.repository import Gdk, Graphene, Gsk, Gtk  # noqa: E402

        paintable = self._ensure_paintable(target, Gtk)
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

        full_rect = Graphene.Rect().init(0.0, 0.0, float(width), float(height))
        bg_color = Gdk.RGBA()
        bg_color.red = 0.0
        bg_color.green = 0.0
        bg_color.blue = 0.0
        bg_color.alpha = 1.0

        snap = Gtk.Snapshot.new()
        snap.append_color(bg_color, full_rect)

        fx, fy, fw, fh = compute_fit_rect(src_w, src_h, width, height)
        if fw > 0.0 and fh > 0.0:
            snap.save()
            snap.translate(Graphene.Point().init(fx, fy))
            snap.scale(fw / float(src_w), fh / float(src_h))
            paintable.snapshot(snap, float(src_w), float(src_h))
            snap.restore()

        node = snap.to_node()
        if node is None:
            return None

        texture = renderer.render_texture(node, full_rect)
        if texture is None:
            return None
        if int(texture.get_width()) != int(width) or int(texture.get_height()) != int(height):
            return None

        downloader = Gdk.TextureDownloader.new(texture)
        downloader.set_format(Gdk.MemoryFormat.R8G8B8A8)
        gbytes, stride = downloader.download_bytes()
        raw = gbytes.get_data()
        if raw is None:
            return None
        return pack_rgba_rows(raw, int(width), int(height), int(stride))

    def close(self) -> None:
        """Unrealize any fallback GSK renderer and drop cached references."""
        if self._fallback_renderer is not None:
            try:
                self._fallback_renderer.unrealize()
            except Exception:
                pass
            self._fallback_renderer = None
        self._paintable = None
        self._target_widget = None


def _default_schedule(interval_ms: int, callback: Callable[[], bool]) -> int:
    from gi.repository import GLib

    return int(GLib.timeout_add(interval_ms, callback))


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
    ) -> None:
        self._capture = frame_capture
        self._on_state_changed = on_state_changed
        self._encoder_factory = encoder_factory
        self._schedule_fn = schedule_fn or _default_schedule
        self._cancel_fn = cancel_fn or _default_cancel
        self._clock = clock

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
        self._last_frame: bytes | None = None
        self._last_ui_emit = 0.0
        self._state = RecorderState()

    @property
    def is_recording(self) -> bool:
        """Whether a recording session is currently active."""
        return self._recording

    def get_state(self) -> RecorderState:
        """Return the most recent observable ``RecorderState``."""
        if not self._recording:
            return self._state
        return self._build_active_state(self._state.status_message)

    def start(self, config: RecordingConfig) -> RecorderState:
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
        enc_cfg = VideoEncodeConfig(
            output_path=out_path,
            width=width,
            height=height,
            fps=int(config.fps),
            codec=config.codec,
            quality=config.quality,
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
        self._last_frame = None
        self._last_ui_emit = now

        interval_ms = max(4, int(round(1000.0 / float(self._fps))))
        self._timer_id = int(self._schedule_fn(interval_ms, self.tick))

        self._state = self._build_active_state(
            f"Recording {width}\u00d7{height} @ {self._fps} fps"
        )
        self._emit_state(self._state)
        return self._state

    def pause(self) -> RecorderState:
        """Pause frame capture while keeping the active video stream open."""
        if not self._recording or self._paused:
            return self.get_state()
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
        if not self._recording or self._encoder is None:
            self._timer_id = None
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
            return True

        frame = self._capture.capture_rgba(self._width, self._height)
        if frame is None:
            frame = self._last_frame
            if frame is None:
                return True
        else:
            self._last_frame = frame
            self._frames_captured += 1

        slots_needed = target_slot - self._emitted_slots
        repeat_count = min(slots_needed, _MAX_CATCHUP_FRAMES_PER_TICK)
        for _ in range(repeat_count):
            self._encoder.write_frame(frame, block=False)
        self._emitted_slots = target_slot

        if self._frames_captured == 1 or (now - self._last_ui_emit) >= 0.2:
            self._last_ui_emit = now
            self._state = self._build_active_state(
                f"Recording {self._width}\u00d7{self._height} @ {self._fps} fps"
            )
            self._emit_state(self._state)

        return True

    def stop(self) -> RecorderState:
        """Stop capturing, flush and finalize the FFmpeg output file, and emit state."""
        if self._timer_id is not None:
            tid = self._timer_id
            self._timer_id = None
            self._cancel_fn(tid)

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

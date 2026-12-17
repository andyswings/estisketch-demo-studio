"""Live keyframe capture, timeline preview playback, and offline FFmpeg rendering."""

from __future__ import annotations

from dataclasses import dataclass
import math
from pathlib import Path
import time
from typing import Any, Callable

from .keyframes import (
    Camera2DPose,
    Camera3DPose,
    Keyframe,
    KeyframeTimeline,
    ModelDiffPlan,
    ModelSnapshotRecord,
    TimelineSample,
    ViewState3D,
    apply_camera_3d_pose,
    apply_progressive_diff,
    capture_model_snapshot,
    compute_model_diff,
    interpolate_camera_2d,
    interpolate_camera_3d,
    lerp,
    parse_snapshot_to_staging,
    read_camera_3d_pose,
    restore_model_snapshot,
)
from .screen_recorder import (
    FrameCaptureSource,
    RecordingConfig,
    make_even_dimension,
    normalize_output_extension,
)
from .video_encoder import (
    FFmpegEncodeError,
    FFmpegVideoEncoder,
    VideoEncodeConfig,
    find_ffmpeg,
)


def capture_keyframe_from_app(
    app: Any,
    timeline: KeyframeTimeline,
    *,
    label: str | None = None,
    include_model: bool = True,
    duration_sec: float = 2.0,
    hold_sec: float = 0.5,
    easing: str = "ease_in_out",
    model_transition: str = "animate",
) -> Keyframe:
    """Capture current EstiSketch 2D/3D camera, view state, and optional model snapshot."""
    view_mode = str(getattr(app, "view_mode", "2d") or "2d").lower()
    if view_mode not in ("2d", "3d", "split"):
        view_mode = "2d"

    canvas = getattr(app, "canvas", None)
    active_level_id = (
        str(getattr(canvas, "active_level_id", "") or "") if canvas is not None else ""
    )
    cam_2d = Camera2DPose(
        zoom=float(getattr(canvas, "zoom", 1.0) or 1.0) if canvas is not None else 1.0,
        offset_x=float(getattr(canvas, "offset_x", 0.0) or 0.0) if canvas is not None else 0.0,
        offset_y=float(getattr(canvas, "offset_y", 0.0) or 0.0) if canvas is not None else 0.0,
    )

    view_3d = ViewState3D()
    vp3d = getattr(app, "viewport_3d", None)
    if vp3d is not None:
        if hasattr(vp3d, "get_view_state"):
            try:
                raw_state = vp3d.get_view_state()
                if isinstance(raw_state, dict):
                    view_3d.render_style = str(raw_state.get("render_style", "textured"))
                    view_3d.dollhouse_level = str(raw_state.get("dollhouse_level", ""))
                    view_3d.auto_hide_roofs = bool(raw_state.get("auto_hide_roofs", True))
                    view_3d.ssao_enabled = bool(raw_state.get("ssao_enabled", True))
                    view_3d.time_of_day = float(raw_state.get("time_of_day", 13.5))
            except Exception:
                pass
        session = getattr(vp3d, "_session", None)
        if session is not None:
            walk_btn = getattr(vp3d, "_walk_btn", None)
            is_walk = bool(walk_btn.get_active()) if walk_btn is not None else False
            cam_mode = "walkthrough" if is_walk else "orbit"
            try:
                view_3d.camera = read_camera_3d_pose(session, mode=cam_mode)
            except Exception:
                view_3d.camera = None

    snapshot_id: str | None = None
    if include_model and canvas is not None:
        try:
            rec = capture_model_snapshot(canvas)
            snapshot_id = timeline.store_snapshot(rec)
        except Exception:
            snapshot_id = None

    kf_label = (
        label.strip()
        if label and label.strip()
        else f"Keyframe {len(timeline.keyframes) + 1}"
    )
    return Keyframe(
        label=kf_label,
        view_mode=view_mode,
        active_level_id=active_level_id,
        camera_2d=cam_2d,
        view_3d=view_3d,
        snapshot_id=snapshot_id,
        duration_sec=max(0.0, float(duration_sec)),
        hold_sec=max(0.0, float(hold_sec)),
        easing=easing,
        model_transition=model_transition,
    )


class _SnapshotCache:
    """Cache parsed staging canvases, model diffs, and last applied state keys."""

    def __init__(self) -> None:
        self._staging: dict[str, Any] = {}
        self._diffs: dict[tuple[str, str], ModelDiffPlan] = {}
        self.last_model_key: str | None = None
        self.last_view_mode: str | None = None
        self.last_level_id: str | None = None
        self.last_render_style: str | None = None
        self.last_dollhouse_level: str | None = None
        self.last_auto_hide_roofs: bool | None = None
        self.last_ssao_enabled: bool | None = None

    def clear(self) -> None:
        self._staging.clear()
        self._diffs.clear()
        self.last_model_key = None
        self.last_view_mode = None
        self.last_level_id = None
        self.last_render_style = None
        self.last_dollhouse_level = None
        self.last_auto_hide_roofs = None
        self.last_ssao_enabled = None

    def get_staging(self, snapshot_id: str, record: ModelSnapshotRecord) -> Any:
        cached = self._staging.get(snapshot_id)
        if cached is None:
            cached = parse_snapshot_to_staging(record)
            self._staging[snapshot_id] = cached
        return cached

    def get_diff(
        self,
        sid_a: str,
        sid_b: str,
        snap_a: Any,
        snap_b: Any,
    ) -> ModelDiffPlan:
        key = (sid_a, sid_b)
        cached = self._diffs.get(key)
        if cached is None:
            cached = compute_model_diff(snap_a, snap_b)
            self._diffs[key] = cached
        return cached


def _set_app_view_mode(app: Any, mode: str) -> None:
    buttons = getattr(app, "_view_mode_buttons", None)
    if isinstance(buttons, dict):
        btn = buttons.get(mode)
        if btn is not None and hasattr(btn, "set_active"):
            if not (hasattr(btn, "get_active") and btn.get_active()):
                btn.set_active(True)
            return
    if hasattr(app, "set_view_mode"):
        app.set_view_mode(mode)


def _apply_level_if_present(canvas: Any, level_id: str) -> None:
    if canvas is None or not level_id:
        return
    levels = list(getattr(canvas, "levels", []) or [])
    if not any(str(getattr(lv, "id", "")) == level_id for lv in levels):
        return
    if hasattr(canvas, "set_active_level"):
        canvas.set_active_level(level_id)
    else:
        canvas.active_level_id = level_id


def apply_sample_to_app(
    app: Any,
    timeline: KeyframeTimeline,
    sample: TimelineSample,
    cache: _SnapshotCache,
    *,
    reset_camera_preset: bool = False,
) -> None:
    """Apply an evaluated ``TimelineSample`` onto the live EstiSketch ``app``."""
    prev_kf = sample.prev_kf
    next_kf = sample.next_kf
    active_kf = next_kf if (sample.in_hold or sample.raw_u >= 0.5) else prev_kf

    target_mode = active_kf.view_mode if active_kf.view_mode in ("2d", "3d", "split") else "2d"
    mode_changed = cache.last_view_mode != target_mode
    if mode_changed:
        _set_app_view_mode(app, target_mode)
        cache.last_view_mode = target_mode

    canvas = getattr(app, "canvas", None)
    vp3d = getattr(app, "viewport_3d", None)

    model_changed = False
    if canvas is not None:
        sid_a = prev_kf.snapshot_id
        sid_b = next_kf.snapshot_id
        snaps = timeline.snapshots

        if sid_a and sid_b and sid_a in snaps and sid_b in snaps:
            if sid_a == sid_b:
                mkey = f"snap:{sid_a}"
                if cache.last_model_key != mkey:
                    restore_model_snapshot(canvas, snaps[sid_a])
                    cache.last_model_key = mkey
                    model_changed = True
            elif sample.in_hold or next_kf.model_transition == "cut":
                chosen_sid = sid_b if (sample.in_hold or sample.raw_u >= 1.0) else sid_a
                mkey = f"snap:{chosen_sid}"
                if cache.last_model_key != mkey:
                    restore_model_snapshot(canvas, snaps[chosen_sid])
                    cache.last_model_key = mkey
                    model_changed = True
            else:
                snap_a = cache.get_staging(sid_a, snaps[sid_a])
                snap_b = cache.get_staging(sid_b, snaps[sid_b])
                diff = cache.get_diff(sid_a, sid_b, snap_a, snap_b)
                if not diff.has_changes:
                    mkey = f"snap:{sid_b}"
                    if cache.last_model_key != mkey:
                        restore_model_snapshot(canvas, snaps[sid_b])
                        cache.last_model_key = mkey
                        model_changed = True
                else:
                    # Compute step key on a temporary target? No, apply directly when u moves
                    # enough, or compare against previous quantized key.
                    diff_key = apply_progressive_diff(
                        canvas, snap_a, snap_b, diff, sample.eased_u
                    )
                    mkey = f"diff:{sid_a}:{sid_b}:{diff_key}"
                    if cache.last_model_key != mkey:
                        cache.last_model_key = mkey
                        model_changed = True
        else:
            chosen_sid = active_kf.snapshot_id or next_kf.snapshot_id or prev_kf.snapshot_id
            if chosen_sid and chosen_sid in snaps:
                mkey = f"snap:{chosen_sid}"
                if cache.last_model_key != mkey:
                    restore_model_snapshot(canvas, snaps[chosen_sid])
                    cache.last_model_key = mkey
                    model_changed = True

    if model_changed and canvas is not None:
        if hasattr(canvas, "emit"):
            try:
                canvas.emit("content-changed")
            except Exception:
                pass
        if hasattr(app, "_refresh_sidebar_layers"):
            try:
                app._refresh_sidebar_layers()
            except Exception:
                pass
        if (
            vp3d is not None
            and target_mode in ("3d", "split")
            and hasattr(vp3d, "sync_from_canvas")
        ):
            vp3d.sync_from_canvas()

    if canvas is not None:
        target_level = active_kf.active_level_id
        if target_level and (cache.last_level_id != target_level or model_changed):
            _apply_level_if_present(canvas, target_level)
            cache.last_level_id = target_level

        cam_2d = interpolate_camera_2d(prev_kf.camera_2d, next_kf.camera_2d, sample.eased_u)
        canvas.zoom = cam_2d.zoom
        canvas.offset_x = cam_2d.offset_x
        canvas.offset_y = cam_2d.offset_y
        if hasattr(canvas, "queue_draw"):
            canvas.queue_draw()

    if vp3d is not None and target_mode in ("3d", "split"):
        v3_a = prev_kf.view_3d
        v3_b = next_kf.view_3d
        v3_disc = active_kf.view_3d

        if hasattr(vp3d, "demo_set_time_of_day"):
            vp3d.demo_set_time_of_day(lerp(v3_a.time_of_day, v3_b.time_of_day, sample.eased_u))
        if (
            hasattr(vp3d, "demo_set_render_style")
            and cache.last_render_style != v3_disc.render_style
        ):
            vp3d.demo_set_render_style(v3_disc.render_style)
            cache.last_render_style = v3_disc.render_style
        if (
            hasattr(vp3d, "demo_set_dollhouse_level")
            and cache.last_dollhouse_level != v3_disc.dollhouse_level
        ):
            vp3d.demo_set_dollhouse_level(v3_disc.dollhouse_level or None)
            cache.last_dollhouse_level = v3_disc.dollhouse_level
        if (
            hasattr(vp3d, "demo_set_auto_hide_roofs")
            and cache.last_auto_hide_roofs != v3_disc.auto_hide_roofs
        ):
            vp3d.demo_set_auto_hide_roofs(v3_disc.auto_hide_roofs)
            cache.last_auto_hide_roofs = v3_disc.auto_hide_roofs
        if cache.last_ssao_enabled != v3_disc.ssao_enabled:
            ssao_btn = getattr(vp3d, "_ssao_btn", None)
            if ssao_btn is not None and hasattr(ssao_btn, "set_active"):
                ssao_btn.set_active(bool(v3_disc.ssao_enabled))
            session = getattr(vp3d, "_session", None)
            if session is not None and hasattr(session, "set_ssao_enabled"):
                session.set_ssao_enabled(bool(v3_disc.ssao_enabled))
            cache.last_ssao_enabled = v3_disc.ssao_enabled

        cam_pose: Camera3DPose | None = None
        if v3_a.camera is not None and v3_b.camera is not None:
            cam_pose = interpolate_camera_3d(v3_a.camera, v3_b.camera, sample.eased_u)
        elif v3_b.camera is not None:
            cam_pose = v3_b.camera
        elif v3_a.camera is not None:
            cam_pose = v3_a.camera

        session = getattr(vp3d, "_session", None)
        if cam_pose is not None and session is not None:
            apply_camera_3d_pose(
                session,
                cam_pose,
                reset_preset=bool(reset_camera_preset or mode_changed),
            )
            gl_area = getattr(vp3d, "_gl_area", None)
            if gl_area is not None and getattr(vp3d, "_gl_error", None) is None:
                gl_area.queue_render()


@dataclass(frozen=True)
class KeyframePlaybackState:
    """Observable status snapshot emitted by ``KeyframePlayer``."""

    playing: bool = False
    rendering: bool = False
    paused: bool = False
    current_time: float = 0.0
    total_time: float = 0.0
    current_frame: int = 0
    total_frames: int = 0
    status_message: str = "Ready"
    error: str | None = None
    output_path: Path | None = None


def _default_schedule(interval_ms: int, callback: Callable[[], bool]) -> int:
    from gi.repository import GLib

    return int(GLib.timeout_add(interval_ms, callback))


def _default_idle(callback: Callable[[], bool]) -> int:
    from gi.repository import GLib

    return int(GLib.idle_add(callback))


def _default_cancel(source_id: int) -> None:
    from gi.repository import GLib

    try:
        GLib.source_remove(source_id)
    except Exception:
        pass


class KeyframePlayer:
    """Interactive timeline previewer and deterministic offline video renderer."""

    def __init__(
        self,
        app: Any,
        timeline: KeyframeTimeline,
        *,
        frame_capture: FrameCaptureSource | None = None,
        on_state_changed: Callable[[KeyframePlaybackState], None] | None = None,
        encoder_factory: Callable[[VideoEncodeConfig], FFmpegVideoEncoder] = FFmpegVideoEncoder,
        schedule_fn: Callable[[int, Callable[[], bool]], int] | None = None,
        idle_fn: Callable[[Callable[[], bool]], int] | None = None,
        cancel_fn: Callable[[int], object] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._app = app
        self._timeline = timeline
        self._capture = frame_capture
        self._on_state_changed = on_state_changed
        self._encoder_factory = encoder_factory
        self._schedule_fn = schedule_fn or _default_schedule
        self._idle_fn = idle_fn or _default_idle
        self._cancel_fn = cancel_fn or _default_cancel
        self._clock = clock

        self._cache = _SnapshotCache()
        self._timer_id: int | None = None
        self._playing = False
        self._rendering = False
        self._paused = False

        self._preview_start_t = 0.0
        self._preview_paused_accum = 0.0
        self._preview_pause_started: float | None = None
        self._preview_fps = 30
        self._last_ui_emit = 0.0

        self._encoder: FFmpegVideoEncoder | None = None
        self._render_cfg: RecordingConfig | None = None
        self._render_w = 0
        self._render_h = 0
        self._render_fps = 30
        self._render_frame_idx = 0
        self._render_total_frames = 0
        self._render_phase = "apply"
        self._render_last_frame: bytes | None = None
        self._pre_render_snapshot: ModelSnapshotRecord | None = None

        self._state = KeyframePlaybackState(total_time=timeline.total_duration())

    @property
    def timeline(self) -> KeyframeTimeline:
        """Return active keyframe timeline."""
        return self._timeline

    @property
    def is_playing(self) -> bool:
        """Whether real-time preview playback is running."""
        return self._playing

    @property
    def is_rendering(self) -> bool:
        """Whether offline video rendering is running."""
        return self._rendering

    @property
    def is_active(self) -> bool:
        """Whether preview playback or offline rendering is active."""
        return self._playing or self._rendering

    def get_state(self) -> KeyframePlaybackState:
        """Return current playback/render state."""
        return self._state

    def set_timeline(self, timeline: KeyframeTimeline) -> None:
        """Stop active playback/render and bind a new ``KeyframeTimeline``."""
        if self.is_active:
            self.stop()
        self._timeline = timeline
        self._cache.clear()
        self._state = KeyframePlaybackState(
            total_time=timeline.total_duration(),
            status_message=f"{len(timeline.keyframes)} keyframe(s)",
        )
        self._emit_state(self._state)

    def invalidate_cache(self) -> None:
        """Clear cached staging snapshots and diffs after timeline edits."""
        self._cache.clear()

    def seek(self, time_sec: float, *, reset_camera_preset: bool = False) -> None:
        """Evaluate ``time_sec`` and apply it immediately to the live EstiSketch app."""
        sample = self._timeline.evaluate_at(time_sec)
        if sample is None:
            return
        apply_sample_to_app(
            self._app,
            self._timeline,
            sample,
            self._cache,
            reset_camera_preset=reset_camera_preset,
        )
        self._state = KeyframePlaybackState(
            playing=self._playing,
            rendering=self._rendering,
            paused=self._paused,
            current_time=sample.time_sec,
            total_time=self._timeline.total_duration(),
            status_message=f"{sample.next_kf.label}",
        )
        self._emit_state(self._state)

    def jump_to_keyframe(self, index: int) -> None:
        """Jump immediately to keyframe ``index``."""
        if not self._timeline.keyframes:
            return
        idx = max(0, min(len(self._timeline.keyframes) - 1, int(index)))
        t = self._timeline.arrival_time(idx)
        self.seek(t, reset_camera_preset=True)

    def play_preview(self, fps: int = 30) -> KeyframePlaybackState:
        """Start real-time non-blocking timeline preview playback."""
        if self._rendering:
            raise RuntimeError("Cannot preview while offline rendering is in progress.")
        if not self._timeline.keyframes:
            raise ValueError("Add at least one keyframe before previewing.")
        if self._playing:
            self.stop()

        self._cache.clear()
        self._preview_fps = max(1, min(120, int(fps)))
        now = self._clock()
        self._preview_start_t = now
        self._preview_paused_accum = 0.0
        self._preview_pause_started = None
        self._last_ui_emit = now
        self._playing = True
        self._paused = False

        self.seek(0.0, reset_camera_preset=True)
        interval_ms = max(4, int(round(1000.0 / float(self._preview_fps))))
        self._timer_id = int(self._schedule_fn(interval_ms, self._preview_tick))
        self._state = KeyframePlaybackState(
            playing=True,
            current_time=0.0,
            total_time=self._timeline.total_duration(),
            status_message="Playing preview...",
        )
        self._emit_state(self._state)
        return self._state

    def toggle_pause(self) -> KeyframePlaybackState:
        """Pause or resume preview playback."""
        if not self._playing:
            return self._state
        now = self._clock()
        if not self._paused:
            self._paused = True
            self._preview_pause_started = now
            self._state = KeyframePlaybackState(
                playing=True,
                paused=True,
                current_time=self._state.current_time,
                total_time=self._timeline.total_duration(),
                status_message="Preview paused",
            )
        else:
            if self._preview_pause_started is not None:
                self._preview_paused_accum += max(0.0, now - self._preview_pause_started)
                self._preview_pause_started = None
            self._paused = False
            self._state = KeyframePlaybackState(
                playing=True,
                paused=False,
                current_time=self._state.current_time,
                total_time=self._timeline.total_duration(),
                status_message="Playing preview...",
            )
        self._emit_state(self._state)
        return self._state

    def _preview_tick(self) -> bool:
        if not self._playing:
            self._timer_id = None
            return False
        if self._paused:
            return True

        now = self._clock()
        elapsed = max(0.0, now - self._preview_start_t - self._preview_paused_accum)
        total = self._timeline.total_duration()
        sample = self._timeline.evaluate_at(elapsed)
        if sample is not None:
            apply_sample_to_app(self._app, self._timeline, sample, self._cache)

        if elapsed >= total:
            self._cancel_active_timer()
            self._playing = False
            self._paused = False
            self._state = KeyframePlaybackState(
                playing=False,
                current_time=total,
                total_time=total,
                status_message="Preview complete",
            )
            self._emit_state(self._state)
            return False

        if (now - self._last_ui_emit) >= 0.08:
            self._last_ui_emit = now
            self._state = KeyframePlaybackState(
                playing=True,
                current_time=elapsed,
                total_time=total,
                status_message=f"Preview: {sample.next_kf.label}" if sample else "Playing...",
            )
            self._emit_state(self._state)
        return True

    def start_render(
        self,
        config: RecordingConfig,
        *,
        preset: str = "medium",
    ) -> KeyframePlaybackState:
        """Start deterministic offline frame-by-frame video render via FFmpeg."""
        if self.is_active:
            raise RuntimeError("Playback or render is already active.")
        if not self._timeline.keyframes:
            raise ValueError("Add at least one keyframe before rendering.")
        if self._capture is None:
            raise RuntimeError("Frame capture source is unavailable.")
        if find_ffmpeg(config.ffmpeg_path) is None:
            raise FFmpegEncodeError("FFmpeg is not installed or not on PATH.")

        if config.resolution is None:
            raw_w, raw_h = self._capture.current_size()
            if raw_w <= 0 or raw_h <= 0:
                raise RuntimeError("EstiSketch window is not visible or sized yet.")
            width = make_even_dimension(raw_w)
            height = make_even_dimension(raw_h)
        else:
            width = make_even_dimension(config.resolution[0])
            height = make_even_dimension(config.resolution[1])

        fps = max(1, min(120, int(config.fps)))
        out_path = normalize_output_extension(Path(config.output_path), config.codec)
        pixel_format = getattr(self._capture, "pixel_format", "rgba")
        enc_cfg = VideoEncodeConfig(
            output_path=out_path,
            width=width,
            height=height,
            fps=fps,
            codec=config.codec,
            quality=config.quality,
            pixel_format=pixel_format,
            preset=preset,
            ffmpeg_path=config.ffmpeg_path,
        )
        encoder = self._encoder_factory(enc_cfg)
        encoder.start()

        self._pre_render_snapshot = None
        canvas = getattr(self._app, "canvas", None)
        if self._timeline.snapshots and canvas is not None:
            try:
                self._pre_render_snapshot = capture_model_snapshot(canvas)
            except Exception:
                self._pre_render_snapshot = None

        self._cache.clear()
        self._encoder = encoder
        self._render_cfg = RecordingConfig(
            output_path=out_path,
            resolution=config.resolution,
            fps=fps,
            codec=config.codec,
            quality=config.quality,
            ffmpeg_path=config.ffmpeg_path,
        )
        self._render_w = width
        self._render_h = height
        self._render_fps = fps
        total_dur = self._timeline.total_duration()
        self._render_total_frames = max(1, int(math.ceil(total_dur * float(fps))))
        self._render_frame_idx = 0
        self._render_phase = "apply"
        self._render_last_frame = None
        self._rendering = True
        self._playing = False
        self._paused = False
        self._last_ui_emit = 0.0

        self._timer_id = int(self._idle_fn(self._render_step))
        self._state = KeyframePlaybackState(
            rendering=True,
            current_time=0.0,
            total_time=total_dur,
            current_frame=0,
            total_frames=self._render_total_frames,
            output_path=out_path,
            status_message=f"Rendering 0/{self._render_total_frames} frames...",
        )
        self._emit_state(self._state)
        return self._state

    def _render_step(self) -> bool:
        if not self._rendering or self._encoder is None:
            self._timer_id = None
            return False

        if self._encoder.last_error is not None or not self._encoder.is_running:
            self._finish_render(completed=False, error_msg=self._encoder.last_error)
            return False

        total_dur = self._timeline.total_duration()
        if self._render_phase == "apply":
            if self._render_total_frames <= 1 or total_dur <= 0.0:
                t = 0.0
            else:
                t = min(total_dur, float(self._render_frame_idx) / float(self._render_fps))
            sample = self._timeline.evaluate_at(t)
            if sample is not None:
                apply_sample_to_app(
                    self._app,
                    self._timeline,
                    sample,
                    self._cache,
                    reset_camera_preset=(self._render_frame_idx == 0),
                )
            self._render_phase = "capture"
            return True

        # Phase "capture": runs on next idle pass after GTK4 paints the updated frame
        raw = self._capture.capture_rgba(self._render_w, self._render_h) if self._capture else None
        if raw is None:
            if self._render_last_frame is not None:
                raw = self._render_last_frame
            else:
                raw = b"\x00\x00\x00\xff" * (self._render_w * self._render_h)
        else:
            self._render_last_frame = raw

        ok = self._encoder.write_frame(raw, block=True)
        if not ok:
            self._finish_render(
                completed=False,
                error_msg=self._encoder.last_error or "Encoder stopped unexpectedly.",
            )
            return False

        self._render_frame_idx += 1
        cur_t = min(total_dur, float(self._render_frame_idx) / float(self._render_fps))

        if self._render_frame_idx >= self._render_total_frames:
            self._finish_render(completed=True)
            return False

        self._render_phase = "apply"
        now = self._clock()
        if self._render_frame_idx == 1 or (now - self._last_ui_emit) >= 0.12:
            self._last_ui_emit = now
            self._state = KeyframePlaybackState(
                rendering=True,
                current_time=cur_t,
                total_time=total_dur,
                current_frame=self._render_frame_idx,
                total_frames=self._render_total_frames,
                output_path=self._render_cfg.output_path if self._render_cfg else None,
                status_message=(
                    f"Rendering {self._render_frame_idx}/{self._render_total_frames} frames..."
                ),
            )
            self._emit_state(self._state)
        return True

    def _restore_pre_render_snapshot(self) -> None:
        snap = self._pre_render_snapshot
        self._pre_render_snapshot = None
        canvas = getattr(self._app, "canvas", None)
        if snap is None or canvas is None:
            return
        try:
            restore_model_snapshot(canvas, snap)
            if hasattr(canvas, "emit"):
                canvas.emit("content-changed")
            if hasattr(canvas, "queue_draw"):
                canvas.queue_draw()
            vp3d = getattr(self._app, "viewport_3d", None)
            if vp3d is not None and hasattr(vp3d, "sync_from_canvas"):
                vp3d.sync_from_canvas()
        except Exception:
            pass

    def _finish_render(
        self, *, completed: bool, error_msg: str | None = None
    ) -> KeyframePlaybackState:
        self._cancel_active_timer()
        encoder = self._encoder
        cfg = self._render_cfg
        self._encoder = None
        self._rendering = False
        self._render_last_frame = None
        out_path = cfg.output_path if cfg is not None else None
        total_dur = self._timeline.total_duration()
        err = error_msg

        if encoder is not None:
            if completed:
                try:
                    stats = encoder.stop()
                    out_path = stats.output_path
                except FFmpegEncodeError as exc:
                    err = str(exc)
            else:
                encoder.abort()

        self._restore_pre_render_snapshot()

        if err is not None:
            status = f"Render failed: {err}"
        elif not completed:
            status = "Render cancelled"
        else:
            name = out_path.name if out_path is not None else "video"
            status = f"Rendered {name} ({self._render_frame_idx} frames)"

        self._state = KeyframePlaybackState(
            rendering=False,
            current_time=total_dur if completed and err is None else self._state.current_time,
            total_time=total_dur,
            current_frame=self._render_frame_idx,
            total_frames=self._render_total_frames,
            output_path=out_path,
            status_message=status,
            error=err,
        )
        self._emit_state(self._state)
        return self._state

    def stop(self) -> KeyframePlaybackState:
        """Stop active preview playback or abort active offline render cleanly."""
        if self._rendering:
            return self._finish_render(completed=False)
        self._cancel_active_timer()
        if not self._playing:
            return self._state
        self._playing = False
        self._paused = False
        self._preview_pause_started = None
        self._state = KeyframePlaybackState(
            playing=False,
            current_time=self._state.current_time,
            total_time=self._timeline.total_duration(),
            status_message="Preview stopped",
        )
        self._emit_state(self._state)
        return self._state

    def _cancel_active_timer(self) -> None:
        if self._timer_id is not None:
            tid = self._timer_id
            self._timer_id = None
            self._cancel_fn(tid)

    def _emit_state(self, state: KeyframePlaybackState) -> None:
        if self._on_state_changed is not None:
            self._on_state_changed(state)

"""Unit and integration tests for EstiSketch Demo Studio keyframe system."""

from __future__ import annotations

import copy
import math
from pathlib import Path
from types import SimpleNamespace

import pytest

from EstiSketch import _native_3d, project_io

from estisketch_demo_studio.keyframe_player import (
    KeyframePlaybackState,
    KeyframePlayer,
    capture_keyframe_from_app,
)
from estisketch_demo_studio.keyframes import (
    Camera2DPose,
    Camera3DPose,
    Keyframe,
    KeyframeTimeline,
    ModelSnapshotRecord,
    apply_camera_3d_pose,
    apply_easing,
    apply_progressive_diff,
    capture_model_snapshot,
    compute_model_diff,
    interpolate_camera_2d,
    interpolate_camera_3d,
    parse_snapshot_to_staging,
    read_camera_3d_pose,
    restore_model_snapshot,
    wrap_angle_delta,
)
from estisketch_demo_studio.replay import _StagingCanvas
from estisketch_demo_studio.screen_recorder import RecordingConfig
from estisketch_demo_studio.video_encoder import EncodeStats, VideoEncodeConfig

ESTISKETCH_ROOT = Path(__file__).resolve().parents[2] / "EstiSketch"
FARMHOUSE_ESK = ESTISKETCH_ROOT / "qa_test_plans" / "15_t_shaped_farmhouse_porch.esk"


def test_easing_and_camera_interpolation() -> None:
    assert apply_easing(-0.5, "linear") == 0.0
    assert apply_easing(1.5, "linear") == 1.0
    assert apply_easing(0.5, "linear") == pytest.approx(0.5)
    assert apply_easing(0.5, "ease_in") == pytest.approx(0.25)
    assert apply_easing(0.5, "ease_out") == pytest.approx(0.75)
    assert apply_easing(0.5, "ease_in_out") == pytest.approx(0.5)
    assert apply_easing(0.0, "ease_in_out") == 0.0
    assert apply_easing(1.0, "ease_in_out") == 1.0

    assert wrap_angle_delta(math.pi * 1.9) == pytest.approx(-0.1 * math.pi, abs=1e-6)
    assert wrap_angle_delta(-math.pi * 1.9) == pytest.approx(0.1 * math.pi, abs=1e-6)

    c2_a = Camera2DPose(zoom=1.0, offset_x=0.0, offset_y=10.0)
    c2_b = Camera2DPose(zoom=4.0, offset_x=100.0, offset_y=-10.0)
    c2_mid = interpolate_camera_2d(c2_a, c2_b, 0.5)
    assert c2_mid.zoom == pytest.approx(2.0, rel=1e-6)
    assert c2_mid.offset_x == pytest.approx(50.0)
    assert c2_mid.offset_y == pytest.approx(0.0)

    # Shortest yaw arc across +/-pi wrap
    c3_a = Camera3DPose(mode="orbit", eye=(0.0, 0.0, 5.0), yaw_rad=3.0, pitch_rad=0.2)
    c3_b = Camera3DPose(mode="orbit", eye=(10.0, 0.0, 5.0), yaw_rad=-3.0, pitch_rad=0.6)
    c3_mid = interpolate_camera_3d(c3_a, c3_b, 0.5)
    assert c3_mid.eye == pytest.approx((5.0, 0.0, 5.0))
    assert abs(c3_mid.yaw_rad) == pytest.approx(math.pi, abs=1e-4)
    assert c3_mid.pitch_rad == pytest.approx(0.4)

    # Orbit -> Walkthrough converts yaw/pitch convention smoothly without 180 flip
    orb = Camera3DPose(mode="orbit", eye=(1.0, 2.0, 3.0), yaw_rad=0.0, pitch_rad=0.25)
    walk = Camera3DPose(mode="walkthrough", eye=(5.0, 2.0, 1.7), yaw_rad=math.pi, pitch_rad=-0.25)
    conv_mid = interpolate_camera_3d(orb, walk, 0.5)
    assert conv_mid.mode == "walkthrough"
    assert wrap_angle_delta(conv_mid.yaw_rad - math.pi) == pytest.approx(0.0, abs=1e-6)
    assert conv_mid.pitch_rad == pytest.approx(-0.25, abs=1e-6)


def test_native_3d_camera_pose_roundtrip() -> None:
    session = _native_3d.NativeSceneSession()

    orbit_pose = Camera3DPose(
        mode="orbit",
        eye=(-3.5, 7.2, 12.1),
        yaw_rad=1.25,
        pitch_rad=1.1,
    )
    apply_camera_3d_pose(session, orbit_pose, reset_preset=True)
    got_orbit = read_camera_3d_pose(session, mode="orbit")
    assert got_orbit is not None
    assert got_orbit.eye == pytest.approx(orbit_pose.eye, abs=1e-3)
    assert wrap_angle_delta(got_orbit.yaw_rad - orbit_pose.yaw_rad) == pytest.approx(0.0, abs=1e-3)
    assert got_orbit.pitch_rad == pytest.approx(orbit_pose.pitch_rad, abs=1e-3)

    walk_pose = Camera3DPose(
        mode="walkthrough",
        eye=(2.0, 3.5, 1.8),
        yaw_rad=-0.7,
        pitch_rad=0.25,
    )
    apply_camera_3d_pose(session, walk_pose)
    got_walk = read_camera_3d_pose(session, mode="walkthrough")
    assert got_walk is not None
    assert got_walk.eye == pytest.approx(walk_pose.eye, abs=1e-3)
    assert wrap_angle_delta(got_walk.yaw_rad - walk_pose.yaw_rad) == pytest.approx(0.0, abs=1e-3)
    assert got_walk.pitch_rad == pytest.approx(walk_pose.pitch_rad, abs=1e-3)


def test_timeline_dedup_reorder_evaluate_and_roundtrip(tmp_path: Path) -> None:
    tl = KeyframeTimeline(title="Test Tour")
    s1 = ModelSnapshotRecord(xml="<Project/>", overrides_3d={"a": 1})
    s1_dup = ModelSnapshotRecord(xml="<Project/>", overrides_3d={"a": 1})
    s2 = ModelSnapshotRecord(xml="<Project><Walls/></Project>")

    h1 = tl.store_snapshot(s1)
    h1_dup = tl.store_snapshot(s1_dup)
    h2 = tl.store_snapshot(s2)
    assert h1 == h1_dup
    assert len(tl.snapshots) == 2

    kf0 = Keyframe(label="Start", duration_sec=5.0, hold_sec=1.0, snapshot_id=h1)
    kf1 = Keyframe(label="Mid", duration_sec=2.0, hold_sec=0.5, snapshot_id=h2)
    kf2 = Keyframe(label="End", duration_sec=3.0, hold_sec=1.5, snapshot_id=h1)
    tl.add_keyframe(kf0)
    tl.add_keyframe(kf1)
    tl.add_keyframe(kf2)

    # Total = 1.0 (kf0 hold) + (2.0 + 0.5) + (3.0 + 1.5) = 8.0
    assert tl.total_duration() == pytest.approx(8.0)
    assert tl.arrival_time(0) == pytest.approx(0.0)
    assert tl.arrival_time(1) == pytest.approx(3.0)
    assert tl.arrival_time(2) == pytest.approx(6.5)

    assert tl.evaluate_at(0.5).in_hold is True  # type: ignore[union-attr]
    s_trans = tl.evaluate_at(2.0)
    assert s_trans is not None
    assert s_trans.in_hold is False
    assert (s_trans.prev_index, s_trans.next_index) == (0, 1)
    assert s_trans.raw_u == pytest.approx(0.5)

    s_hold1 = tl.evaluate_at(3.2)
    assert s_hold1 is not None and s_hold1.in_hold is True and s_hold1.next_index == 1

    # Move & remove prunes unreferenced snapshot h2
    assert tl.move_keyframe(1, 2) == 2
    assert tl.keyframes[2].label == "Mid"
    tl.remove_keyframe(2)
    assert h2 not in tl.snapshots
    assert h1 in tl.snapshots

    out_file = tmp_path / "tour.eskdemo.json"
    tl.save(out_file)
    reloaded = KeyframeTimeline.load(out_file)
    assert reloaded.title == "Test Tour"
    assert len(reloaded.keyframes) == 2
    assert h1 in reloaded.snapshots
    assert reloaded.keyframes[1].label == "End"


def test_model_snapshot_roundtrip_and_progressive_diff() -> None:
    if not FARMHOUSE_ESK.is_file():
        pytest.skip("Farmhouse plan not present")

    full_canvas = _StagingCanvas()
    project_io.open_project(full_canvas, str(FARMHOUSE_ESK))
    rec_full = capture_model_snapshot(full_canvas)

    # Subset snapshot: keep levels, layers, and first 3 walls only
    sub_canvas = _StagingCanvas()
    restore_model_snapshot(sub_canvas, rec_full)
    first_walls = list(sub_canvas.wall_sets[0][:3])
    sub_canvas.wall_sets = [first_walls]
    sub_canvas.doors = []
    sub_canvas.windows = []
    sub_canvas.rooms = []
    sub_canvas.fixtures = []
    sub_canvas.stairs = []
    sub_canvas.roofs = []
    rec_sub = capture_model_snapshot(sub_canvas)

    snap_a = parse_snapshot_to_staging(rec_sub)
    snap_b = parse_snapshot_to_staging(rec_full)
    diff = compute_model_diff(snap_a, snap_b)
    assert diff.has_changes is True
    assert len(diff.added_walls) == 9
    assert len(diff.added_doors) == len(full_canvas.doors)
    assert len(diff.added_rooms) == len(full_canvas.rooms)

    dst = _StagingCanvas()
    key0 = apply_progressive_diff(dst, snap_a, snap_b, diff, 0.0)
    assert key0 == "base"
    assert sum(len(ws) for ws in dst.wall_sets) == 3

    key_early = apply_progressive_diff(dst, snap_a, snap_b, diff, 0.2)
    key_mid = apply_progressive_diff(dst, snap_a, snap_b, diff, 0.65)
    assert key_early != key_mid
    mid_walls = sum(len(ws) for ws in dst.wall_sets)
    assert 3 <= mid_walls <= 12

    key1 = apply_progressive_diff(dst, snap_a, snap_b, diff, 1.0)
    assert key1 == "final"
    assert sum(len(ws) for ws in dst.wall_sets) == 12
    assert len(dst.doors) == len(full_canvas.doors)

    # Verify door tuples reference copied Wall objects inside dst, not snap_b
    dst_wall_objs = {id(w) for ws in dst.wall_sets for w in ws}
    for wall_ref, _door, _pos in dst.doors:
        assert id(wall_ref) in dst_wall_objs


class _FakeCapture:
    def __init__(self, size: tuple[int, int] = (320, 240), *, pixel_format: str = "bgra") -> None:
        self.size = size
        self.pixel_format = pixel_format
        self.captures = 0

    def current_size(self) -> tuple[int, int]:
        return self.size

    def capture_rgba(self, width: int, height: int) -> bytes | None:
        self.captures += 1
        return bytes([32] * (width * height * 4))

    def close(self) -> None:
        pass


class _FakeEncoder:
    def __init__(self, config: VideoEncodeConfig) -> None:
        self.config = config
        self.is_running = False
        self.frames: list[bytes] = []
        self.last_error: str | None = None
        self.aborted = False

    def start(self) -> None:
        self.is_running = True

    def write_frame(self, frame: bytes | bytearray | memoryview, *, block: bool = False) -> bool:
        self.frames.append(bytes(frame))
        return True

    def stop(self, timeout: float = 15.0) -> EncodeStats:
        self.is_running = False
        return EncodeStats(
            output_path=self.config.output_path,
            frames_written=len(self.frames),
            frames_dropped=0,
            width=self.config.width,
            height=self.config.height,
            fps=self.config.fps,
        )

    def abort(self) -> None:
        self.is_running = False
        self.aborted = True


def test_keyframe_player_preview_and_offline_render(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "estisketch_demo_studio.keyframe_player.find_ffmpeg",
        lambda _p=None: Path("/usr/bin/ffmpeg"),
    )

    canvas = _StagingCanvas()
    canvas.zoom = 1.0
    canvas.offset_x = 0.0
    canvas.offset_y = 0.0
    canvas.queue_draw = lambda: None  # type: ignore[attr-defined]
    app = SimpleNamespace(view_mode="2d", canvas=canvas, viewport_3d=None)

    tl = KeyframeTimeline()
    kf0 = capture_keyframe_from_app(app, tl, label="A", include_model=False, hold_sec=0.2)
    canvas.zoom = 2.0
    canvas.offset_x = 40.0
    kf1 = capture_keyframe_from_app(
        app, tl, label="B", include_model=False, duration_sec=0.8, hold_sec=0.0
    )
    tl.add_keyframe(kf0)
    tl.add_keyframe(kf1)

    now = [0.0]
    timers: list[tuple[int, object]] = []
    idles: list[object] = []
    encoders: list[_FakeEncoder] = []
    states: list[KeyframePlaybackState] = []

    def _make_enc(cfg: VideoEncodeConfig) -> _FakeEncoder:
        enc = _FakeEncoder(cfg)
        encoders.append(enc)
        return enc

    player = KeyframePlayer(
        app,
        tl,
        frame_capture=_FakeCapture((160, 120)),
        on_state_changed=states.append,
        encoder_factory=_make_enc,  # type: ignore[arg-type]
        schedule_fn=lambda ms, cb: (timers.append((ms, cb)), len(timers))[1],
        idle_fn=lambda cb: (idles.append(cb), len(idles))[1],
        cancel_fn=lambda _tid: None,
        clock=lambda: now[0],
    )

    player.jump_to_keyframe(0)
    assert canvas.zoom == pytest.approx(1.0)
    player.jump_to_keyframe(1)
    assert canvas.zoom == pytest.approx(2.0)
    assert canvas.offset_x == pytest.approx(40.0)

    # Preview playback
    player.play_preview(fps=10)
    assert player.is_playing is True
    now[0] = 0.6  # halfway through transition (0.2..1.0) -> raw_u = 0.5
    assert player._preview_tick() is True
    assert 1.0 < canvas.zoom < 2.0
    now[0] = 1.05
    assert player._preview_tick() is False
    assert player.is_playing is False
    assert canvas.zoom == pytest.approx(2.0)

    # Offline render: 1.0s at 10 fps = 10 frames (each 2 idle steps: apply + capture)
    out_mp4 = tmp_path / "render"
    player.start_render(RecordingConfig(output_path=out_mp4, fps=10), preset="medium")
    assert player.is_rendering is True
    assert encoders[0].config.preset == "medium"
    assert encoders[0].config.pixel_format == "bgra"

    steps = 0
    while player._render_step():
        steps += 1
        assert steps < 100
    assert player.is_rendering is False
    assert len(encoders[0].frames) == 10
    assert player.get_state().output_path == tmp_path / "render.mp4"

    # Abort mid-render calls encoder.abort()
    player.start_render(RecordingConfig(output_path=tmp_path / "abort.mp4", fps=10))
    assert player._render_step() is True  # apply frame 0
    assert player._render_step() is True  # capture frame 0
    aborted_state = player.stop()
    assert aborted_state.rendering is False
    assert encoders[1].aborted is True


def test_studio_window_keyframes_ui_flow(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gi = pytest.importorskip("gi")
    gi.require_version("Gtk", "4.0")
    from gi.repository import Gdk, Gtk

    if not Gtk.init_check():
        pytest.skip("GTK display unavailable")

    from estisketch_demo_studio.studio_window import DemoStudioWindow

    monkeypatch.setattr(
        "estisketch_demo_studio.studio_window.find_ffmpeg",
        lambda _p=None: Path("/usr/bin/ffmpeg"),
    )

    canvas = _StagingCanvas()
    canvas.zoom = 1.5
    canvas.offset_x = 12.0
    canvas.offset_y = -8.0
    canvas.queue_draw = lambda: None  # type: ignore[attr-defined]
    app = SimpleNamespace(view_mode="2d", canvas=canvas)

    win = DemoStudioWindow(app)
    try:
        kf1 = win.add_keyframe_from_current_view()
        canvas.zoom = 3.0
        kf2 = win.add_keyframe_from_current_view()
        assert len(win._timeline.keyframes) == 2
        assert win._selected_kf_index == 1
        assert kf1.camera_2d.zoom == pytest.approx(1.5)
        assert kf2.camera_2d.zoom == pytest.approx(3.0)

        # Edit label & duration through UI controls
        win._kf_label_entry.set_text("Zoom Close")
        win._kf_duration_spin.set_value(3.5)
        assert win._timeline.keyframes[1].label == "Zoom Close"
        assert win._timeline.keyframes[1].duration_sec == pytest.approx(3.5)

        # Typing Space while Gtk.Entry has focus should not hijack playback
        monkeypatch.setattr(win, "get_focus", lambda: win._kf_label_entry)
        assert win._on_window_key_pressed(None, Gdk.KEY_space, 0, 0) is False

        # Move Up / Delete
        win._on_kf_move(-1)
        assert win._timeline.keyframes[0].label == "Zoom Close"
        win._on_kf_delete_clicked(win._kf_delete_btn)
        assert len(win._timeline.keyframes) == 1

        # Save & Load via KeyframeTimeline
        saved = tmp_path / "seq.eskdemo.json"
        win._timeline.save(saved)
        loaded = KeyframeTimeline.load(saved)
        assert len(loaded.keyframes) == 1
    finally:
        win.emit("close-request")
        win.close()


def test_copy_model_with_deepcopy_smoke() -> None:
    src = _StagingCanvas()
    rec = ModelSnapshotRecord(xml=copy.deepcopy("<Project/>"))
    assert rec.content_hash()
    assert src.wall_sets == []

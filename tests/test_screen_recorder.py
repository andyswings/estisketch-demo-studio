"""Unit and integration tests for FFmpeg video encoding and built-in screen recording."""

from __future__ import annotations

from datetime import datetime
import os
from pathlib import Path
import shutil
import sys
from types import SimpleNamespace

import pytest

from estisketch_demo_studio.portal_recorder import (
    PortalScreenCastRecorder,
    build_gst_pipeline_description,
    clear_restore_token,
    load_restore_token,
    save_restore_token,
)
from estisketch_demo_studio.screen_recorder import (
    GtkWindowFrameCapture,
    MAX_UNCHANGED_REUSE_SEC,
    MIN_CAPTURE_GAP_MS,
    RecorderState,
    RecordingConfig,
    ScreenRecorderController,
    compute_fit_rect,
    default_recording_path,
    make_even_dimension,
    normalize_output_extension,
    pack_rgba_rows,
)
from estisketch_demo_studio.video_encoder import (
    EncodeStats,
    FFmpegEncodeError,
    FFmpegVideoEncoder,
    VideoEncodeConfig,
    build_ffmpeg_command,
)


def _fake_ffmpeg_exe(tmp_path: Path, script_body: str, name: str = "fake_ffmpeg.py") -> Path:
    exe = tmp_path / name
    exe.write_text(f"#!{sys.executable}\n{script_body}\n", encoding="utf-8")
    exe.chmod(0o755)
    return exe


def test_build_ffmpeg_command_h264_and_vp9(tmp_path: Path) -> None:
    fake_bin = _fake_ffmpeg_exe(tmp_path, "import sys; sys.exit(0)")

    h264_cfg = VideoEncodeConfig(
        output_path=tmp_path / "out.mp4",
        width=1280,
        height=720,
        fps=30,
        codec="h264",
        quality="high",
        preset="medium",
        ffmpeg_path=fake_bin,
    )
    h264_cmd = build_ffmpeg_command(h264_cfg)
    assert h264_cmd[0] == str(fake_bin)
    assert "-video_size" in h264_cmd
    assert "1280x720" in h264_cmd
    assert "libx264" in h264_cmd
    assert "-crf" in h264_cmd
    assert "18" in h264_cmd
    assert "medium" in h264_cmd
    assert "+faststart" in h264_cmd

    vp9_cfg = VideoEncodeConfig(
        output_path=tmp_path / "out.webm",
        width=1920,
        height=1080,
        fps=60,
        codec="vp9",
        quality="small",
        ffmpeg_path=fake_bin,
    )
    vp9_cmd = build_ffmpeg_command(vp9_cfg)
    assert "libvpx-vp9" in vp9_cmd
    assert "36" in vp9_cmd
    assert "60" in vp9_cmd


def test_build_ffmpeg_command_validation_and_missing_binary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_bin = _fake_ffmpeg_exe(tmp_path, "import sys; sys.exit(0)")

    for bad_kwargs in (
        {"width": 127, "height": 720},
        {"width": 128, "height": 721},
        {"width": 0, "height": 720},
        {"fps": 0},
        {"fps": 121},
        {"codec": "prores"},
        {"quality": "lossless"},
        {"pixel_format": "yuv420p"},
    ):
        kwargs = {
            "output_path": tmp_path / "bad.mp4",
            "width": 128,
            "height": 72,
            "fps": 30,
            "codec": "h264",
            "quality": "high",
            "ffmpeg_path": fake_bin,
        }
        kwargs.update(bad_kwargs)
        with pytest.raises(ValueError):
            build_ffmpeg_command(VideoEncodeConfig(**kwargs))  # type: ignore[arg-type]

    monkeypatch.setattr("estisketch_demo_studio.video_encoder.shutil.which", lambda _n: None)
    with pytest.raises(FFmpegEncodeError):
        build_ffmpeg_command(
            VideoEncodeConfig(output_path=tmp_path / "no_ffmpeg.mp4", width=128, height=72)
        )


def test_pure_helpers(tmp_path: Path) -> None:
    assert make_even_dimension(1) == 2
    assert make_even_dimension(2) == 2
    assert make_even_dimension(1281) == 1280

    assert compute_fit_rect(0, 100, 1280, 720) == (0.0, 0.0, 0.0, 0.0)
    assert compute_fit_rect(1280, 720, 1280, 720) == pytest.approx((0.0, 0.0, 1280.0, 720.0))
    # Letterbox: wider source in taller box
    lx, ly, lw, lh = compute_fit_rect(200, 100, 200, 200)
    assert (lx, ly, lw, lh) == pytest.approx((0.0, 50.0, 200.0, 100.0))
    # Pillarbox: taller source in wider box
    px, py, pw, ph = compute_fit_rect(100, 200, 200, 200)
    assert (px, py, pw, ph) == pytest.approx((50.0, 0.0, 100.0, 200.0))

    tight = bytes(range(16))
    assert pack_rgba_rows(tight, 2, 2, 8) == tight

    padded = b"AAAABBBB____CCCCDDDD____"
    assert pack_rgba_rows(padded, 2, 2, 12) == b"AAAABBBBCCCCDDDD"
    with pytest.raises(ValueError):
        pack_rgba_rows(b"1234", 2, 2, 4)

    assert normalize_output_extension(tmp_path / "demo", "h264") == tmp_path / "demo.mp4"
    assert normalize_output_extension(tmp_path / "demo.mp4", "vp9") == tmp_path / "demo.webm"
    assert normalize_output_extension(tmp_path / "demo.v1", "vp9") == tmp_path / "demo.v1.webm"

    stamp = datetime(2026, 12, 17, 15, 30, 5)
    path = default_recording_path(directory=tmp_path, extension=".webm", now=stamp)
    assert path == tmp_path / "estisketch_demo_20261217_153005.webm"


def test_encoder_frame_size_mismatch_and_nonzero_exit(tmp_path: Path) -> None:
    failing_bin = _fake_ffmpeg_exe(
        tmp_path,
        (
            "import sys\n"
            "sys.stdin.buffer.read()\n"
            "sys.stderr.write('simulated encoder failure\\n')\n"
            "sys.exit(2)"
        ),
    )
    cfg = VideoEncodeConfig(
        output_path=tmp_path / "fail.mp4",
        width=4,
        height=4,
        fps=30,
        ffmpeg_path=failing_bin,
    )
    enc = FFmpegVideoEncoder(cfg)
    with pytest.raises(ValueError):
        enc.write_frame(b"\x00" * 10)

    enc.start()
    enc.write_frame(b"\x11" * (4 * 4 * 4), block=True)
    with pytest.raises(FFmpegEncodeError, match="simulated encoder failure"):
        enc.stop(timeout=5.0)


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg binary not installed")
def test_encoder_real_ffmpeg_mp4_and_webm(tmp_path: Path) -> None:
    width, height = 64, 48
    frame = bytes([255, 64, 32, 255] * (width * height))

    mp4_path = tmp_path / "real.mp4"
    with FFmpegVideoEncoder(
        VideoEncodeConfig(output_path=mp4_path, width=width, height=height, fps=24, codec="h264")
    ) as enc:
        for _ in range(6):
            assert enc.write_frame(frame, block=True)
    assert mp4_path.is_file()
    assert mp4_path.stat().st_size > 100

    webm_path = tmp_path / "real.webm"
    with FFmpegVideoEncoder(
        VideoEncodeConfig(output_path=webm_path, width=width, height=height, fps=24, codec="vp9")
    ) as enc_vp9:
        for _ in range(4):
            assert enc_vp9.write_frame(frame, block=True)
    assert webm_path.is_file()
    assert webm_path.stat().st_size > 100


class _FakeCapture:
    def __init__(self, size: tuple[int, int] = (641, 481)) -> None:
        self.size = size
        self.captured_sizes: list[tuple[int, int]] = []
        self.next_frames: list[bytes | None] = []
        self.closed = False

    def current_size(self) -> tuple[int, int]:
        return (make_even_dimension(self.size[0]), make_even_dimension(self.size[1]))

    def capture_rgba(self, width: int, height: int) -> bytes | None:
        self.captured_sizes.append((width, height))
        if self.next_frames:
            return self.next_frames.pop(0)
        return bytes([10] * (width * height * 4))

    def close(self) -> None:
        self.closed = True


class _FakeEncoder:
    def __init__(self, config: VideoEncodeConfig) -> None:
        self.config = config
        self.is_running = False
        self.frames: list[bytes] = []
        self.frames_dropped = 0
        self.last_error: str | None = None
        self.fail_on_stop: str | None = None

    @property
    def frames_written(self) -> int:
        return len(self.frames)

    def start(self) -> None:
        self.is_running = True

    def write_frame(self, frame: bytes | bytearray | memoryview, *, block: bool = False) -> bool:
        if not self.is_running or self.last_error is not None:
            return False
        self.frames.append(bytes(frame))
        return True

    def stop(self, timeout: float = 15.0) -> EncodeStats:
        self.is_running = False
        if self.fail_on_stop is not None:
            raise FFmpegEncodeError(self.fail_on_stop)
        return EncodeStats(
            output_path=self.config.output_path,
            frames_written=len(self.frames),
            frames_dropped=self.frames_dropped,
            width=self.config.width,
            height=self.config.height,
            fps=self.config.fps,
        )


def test_screen_recorder_controller_pacing_pause_and_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "estisketch_demo_studio.screen_recorder.find_ffmpeg",
        lambda _p=None: Path("/usr/bin/ffmpeg"),
    )
    now = [100.0]
    scheduled: list[tuple[int, object]] = []
    cancelled: list[int] = []
    states: list[RecorderState] = []
    encoders: list[_FakeEncoder] = []

    def _make_enc(cfg: VideoEncodeConfig) -> _FakeEncoder:
        enc = _FakeEncoder(cfg)
        encoders.append(enc)
        return enc

    capture = _FakeCapture((641, 481))
    ctrl = ScreenRecorderController(
        capture,
        on_state_changed=states.append,
        encoder_factory=_make_enc,  # type: ignore[arg-type]
        schedule_fn=lambda ms, cb: (scheduled.append((ms, cb)), len(scheduled))[1],
        cancel_fn=cancelled.append,
        clock=lambda: now[0],
    )

    state = ctrl.start(RecordingConfig(output_path=tmp_path / "rec", fps=10))
    assert state.recording is True
    assert (state.width, state.height) == (640, 480)
    assert state.output_path == tmp_path / "rec.mp4"
    assert scheduled[0][0] == 100

    # Resize window mid-recording: capture target dimensions stay locked
    capture.size = (800, 600)
    # First capture returns None -> gracefully skipped without advancing slot
    capture.next_frames = [None]
    assert ctrl.tick() is True
    assert encoders[0].frames_written == 0

    # Second tick captures slot 1
    assert ctrl.tick() is True
    assert capture.captured_sizes[-1] == (640, 480)
    assert encoders[0].frames_written == 1

    # Before slot 2 (100ms per frame at 10 fps) -> no duplicate capture
    now[0] = 100.05
    assert ctrl.tick() is True
    assert encoders[0].frames_written == 1

    # Jump ahead 0.6s (6 slots ahead) -> capped at 4 catch-up writes
    now[0] = 100.65
    assert ctrl.tick() is True
    assert encoders[0].frames_written == 5

    # Pause & resume keeps elapsed time frozen during pause
    ctrl.pause()
    assert ctrl.get_state().paused is True
    now[0] = 105.65
    assert ctrl.tick() is True
    assert encoders[0].frames_written == 5
    ctrl.resume()
    assert ctrl.get_state().elapsed_sec == pytest.approx(0.65, abs=1e-6)

    final = ctrl.stop()
    assert final.recording is False
    assert final.frames_written == 5
    assert final.error is None
    assert len(cancelled) == len(scheduled)
    assert cancelled[-1] == len(scheduled)

    # Async encoder failure stops cleanly on next tick
    ctrl.start(RecordingConfig(output_path=tmp_path / "err", resolution=(1280, 720), fps=30))
    encoders[1].last_error = "broken pipe"
    encoders[1].fail_on_stop = "broken pipe"
    assert ctrl.tick() is False
    err_state = ctrl.get_state()
    assert err_state.recording is False
    assert err_state.error == "broken pipe"

    ctrl.dispose()
    assert capture.closed is True


def test_encoder_bgra_zerolatency_and_lazy_frame(tmp_path: Path) -> None:
    fake_bin = _fake_ffmpeg_exe(tmp_path, "import sys; sys.exit(0)")
    cfg = VideoEncodeConfig(
        output_path=tmp_path / "bgra.mp4",
        width=64,
        height=48,
        fps=30,
        codec="h264",
        quality="high",
        pixel_format="bgra",
        tune="zerolatency",
        ffmpeg_path=fake_bin,
    )
    cmd = build_ffmpeg_command(cfg)
    assert "-pixel_format" in cmd
    assert cmd[cmd.index("-pixel_format") + 1] == "bgra"
    assert "-tune" in cmd
    assert cmd[cmd.index("-tune") + 1] == "zerolatency"

    if shutil.which("ffmpeg") is None:
        return

    real_cfg = VideoEncodeConfig(
        output_path=tmp_path / "real_bgra.mp4",
        width=64,
        height=48,
        fps=24,
        codec="h264",
        quality="high",
        pixel_format="bgra",
        tune="zerolatency",
    )
    calls = {"count": 0}
    bgra_frame = bytes([255, 0, 0, 255] * (64 * 48))

    def _loader() -> bytes:
        calls["count"] += 1
        return bgra_frame

    with FFmpegVideoEncoder(real_cfg) as enc:
        for _ in range(4):
            assert enc.write_frame_lazy(_loader, block=True)
    assert calls["count"] == 4
    assert real_cfg.output_path.is_file()
    assert real_cfg.output_path.stat().st_size > 100


def test_recorder_skips_capture_when_queue_full_or_clean(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "estisketch_demo_studio.screen_recorder.find_ffmpeg",
        lambda _p=None: Path("/usr/bin/ffmpeg"),
    )
    now = [10.0]
    scheduled: list[tuple[int, object]] = []

    class _DirtyCapture(_FakeCapture):
        def __init__(self) -> None:
            super().__init__((320, 240))
            self.pixel_format = "bgra"
            self.is_dirty = True

        def capture_lazy(self, width: int, height: int):
            self.is_dirty = False
            data = self.capture_rgba(width, height)
            return (lambda: data) if data is not None else None

    class _QueueAwareEncoder(_FakeEncoder):
        def __init__(self, config: VideoEncodeConfig) -> None:
            super().__init__(config)
            self.is_queue_full = False

        def write_frame_lazy(self, loader, *, block: bool = False) -> bool:
            return self.write_frame(loader(), block=block)

    encoders: list[_QueueAwareEncoder] = []
    capture = _DirtyCapture()
    ctrl = ScreenRecorderController(
        capture,
        encoder_factory=lambda cfg: (encoders.append(_QueueAwareEncoder(cfg)), encoders[-1])[1],
        schedule_fn=lambda ms, cb: (scheduled.append((ms, cb)), len(scheduled))[1],
        cancel_fn=lambda _tid: None,
        clock=lambda: now[0],
    )
    ctrl.start(RecordingConfig(output_path=tmp_path / "opt.mp4", fps=30))
    assert encoders[0].config.pixel_format == "bgra"
    assert encoders[0].config.tune == "zerolatency"

    # Slot 1: dirty=True -> captures once, clears dirty
    ctrl.tick()
    assert len(capture.captured_sizes) == 1

    # Slot 2 within MAX_UNCHANGED_REUSE_SEC and dirty=False -> reuses frame, no GPU capture
    now[0] += 0.04
    ctrl.tick()
    assert len(capture.captured_sizes) == 1
    assert encoders[0].frames_written == 2

    # Slot 3 past MAX_UNCHANGED_REUSE_SEC -> refreshes capture even if dirty=False
    now[0] += MAX_UNCHANGED_REUSE_SEC + 0.05
    ctrl.tick()
    assert len(capture.captured_sizes) == 2

    # Mark dirty=True, but queue is full -> skips GPU capture and reuses last frame
    capture.is_dirty = True
    encoders[0].is_queue_full = True
    now[0] += 0.05
    ctrl.tick()
    assert len(capture.captured_sizes) == 2

    # Adaptive delay is always >= MIN_CAPTURE_GAP_MS even when capture runs slow
    assert all(ms >= MIN_CAPTURE_GAP_MS for ms, _ in scheduled)
    ctrl.stop()


def test_portal_gst_pipeline_description_and_restore_token(tmp_path: Path) -> None:
    out_mp4 = tmp_path / "dir with spaces" / "out'file.mp4"
    desc_h264 = build_gst_pipeline_description(
        RecordingConfig(
            output_path=out_mp4,
            resolution=(1920, 1080),
            fps=30,
            codec="h264",
            quality="high",
        )
    )
    assert "pipewiresrc name=src" in desc_h264
    assert "filesink name=sink" in desc_h264
    assert "videoscale add-borders=true" in desc_h264
    assert "width=1920,height=1080" in desc_h264
    assert "x264enc" in desc_h264
    assert "quantizer=18" in desc_h264
    assert str(out_mp4) not in desc_h264

    desc_odd = build_gst_pipeline_description(
        RecordingConfig(output_path=tmp_path / "v.webm", fps=60, codec="vp9", quality="balanced"),
        stream_size=(1281, 721),
    )
    assert "width=1280,height=720" in desc_odd
    assert "vp9enc" in desc_odd
    assert "cq-level=30" in desc_odd

    tok_file = tmp_path / "sub" / "token"
    assert load_restore_token(tok_file) is None
    save_restore_token("abc-123", tok_file)
    assert load_restore_token(tok_file) == "abc-123"
    clear_restore_token(tok_file)
    assert load_restore_token(tok_file) is None


def test_portal_open_pipewire_uses_unix_fd_list_get(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gi = pytest.importorskip("gi")
    gi.require_version("Gst", "1.0")
    from gi.repository import Gio, GLib, Gst

    Gst.init(None)

    r_fd, w_fd = os.pipe()
    fd_list = Gio.UnixFDList.new()
    idx = fd_list.append(r_fd)
    os.close(r_fd)
    os.close(w_fd)

    class _FakeBus:
        def call_with_unix_fd_list_sync(self, *_args: object):
            return GLib.Variant("(h)", (idx,)), fd_list

        def call(self, *_args: object) -> None:
            pass

    class _FakeElement:
        def __init__(self) -> None:
            self.props_set: dict[str, object] = {}

        def set_property(self, name: str, val: object) -> None:
            self.props_set[name] = val

    class _FakeGstBus:
        def __init__(self) -> None:
            self.callbacks: dict[str, object] = {}

        def add_signal_watch(self) -> None:
            pass

        def remove_signal_watch(self) -> None:
            pass

        def connect(self, sig: str, cb: object) -> int:
            self.callbacks[sig] = cb
            return len(self.callbacks)

        def disconnect(self, _sid: int) -> None:
            pass

        def timed_pop_filtered(self, *_args: object) -> None:
            return None

    class _FakePipeline:
        def __init__(self) -> None:
            self.src = _FakeElement()
            self.sink = _FakeElement()
            self.bus = _FakeGstBus()
            self.states: list[object] = []
            self.events: list[object] = []

        def get_by_name(self, name: str) -> _FakeElement | None:
            return {"src": self.src, "sink": self.sink}.get(name)

        def get_bus(self) -> _FakeGstBus:
            return self.bus

        def set_state(self, state: object) -> object:
            self.states.append(state)
            return Gst.StateChangeReturn.SUCCESS

        def send_event(self, ev: object) -> bool:
            self.events.append(ev)
            return True

    fake_pipe = _FakePipeline()
    monkeypatch.setattr(Gst, "parse_launch", lambda _desc: fake_pipe)

    ready_calls: list[tuple[bool, str | None]] = []
    rec = PortalScreenCastRecorder()
    rec._bus = _FakeBus()
    rec._session_handle = "/org/freedesktop/portal/desktop/session/test/1"
    rec._config = RecordingConfig(output_path=tmp_path / "pipe.mp4", fps=30)
    rec._out_path = tmp_path / "pipe.mp4"
    rec._fps = 30
    rec._starting = True
    rec._pending_on_ready = lambda ok, err: ready_calls.append((ok, err))

    rec._start_gstreamer(42, (1280, 720))

    assert ready_calls == [(True, None)]
    assert rec.is_recording is True
    assert isinstance(fake_pipe.src.props_set["fd"], int)
    assert fake_pipe.src.props_set["fd"] >= 0
    assert fake_pipe.src.props_set["path"] == "42"
    assert fake_pipe.sink.props_set["location"] == str(tmp_path / "pipe.mp4")

    opened_fd = int(fake_pipe.src.props_set["fd"])
    # Simulate unexpected EOS on stream: stops cleanly without deadlock or double-close
    rec._on_gst_eos(fake_pipe.bus, None)
    assert rec.is_recording is False
    assert fake_pipe.events == []
    with pytest.raises(OSError):
        os.fstat(opened_fd)


def test_gtk_window_capture_preserves_window_background() -> None:
    gi = pytest.importorskip("gi")
    gi.require_version("Gtk", "4.0")
    from gi.repository import GLib, Gtk

    if not Gtk.init_check():
        pytest.skip("GTK display unavailable")

    win = Gtk.Window()
    win.set_default_size(320, 200)
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
    box.append(Gtk.Label(label="Theme Background Check"))
    win.set_child(box)
    win.present()

    ctx = GLib.MainContext.default()
    try:
        for _ in range(80):
            while ctx.pending():
                ctx.iteration(False)
            if box.get_width() > 0 and win.get_renderer() is not None:
                break
            GLib.usleep(10_000)

        if box.get_width() <= 0:
            pytest.skip("Window not allocated in headless display")

        cap = GtkWindowFrameCapture(win, pixel_format="rgba")
        try:
            raw = cap.capture_rgba(320, 200)
            assert raw is not None
            assert len(raw) == 320 * 200 * 4
            # Center pixel should reflect Gtk.Window's theme background (not pure black)
            idx = (100 * 320 + 160) * 4
            r, g, b, a = raw[idx], raw[idx + 1], raw[idx + 2], raw[idx + 3]
            assert a == 255
            assert (r + g + b) > 0
        finally:
            cap.close()
    finally:
        win.close()


def test_studio_window_recorder_ui_and_close(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gi = pytest.importorskip("gi")
    gi.require_version("Gtk", "4.0")
    from gi.repository import Gtk

    if not Gtk.init_check():
        pytest.skip("GTK display unavailable")

    from estisketch_demo_studio.studio_window import DemoStudioWindow

    # 1. In-App backend without ffmpeg disables Record and auto-record
    monkeypatch.setattr(
        "estisketch_demo_studio.studio_window.is_portal_screencast_available",
        lambda: False,
    )
    monkeypatch.setattr("estisketch_demo_studio.studio_window.find_ffmpeg", lambda _p=None: None)
    win_no_ff = DemoStudioWindow(SimpleNamespace())
    try:
        assert win_no_ff._rec_toggle_btn.get_sensitive() is False
        assert win_no_ff._rec_auto_with_playback_check.get_sensitive() is False
        assert "not found" in win_no_ff._rec_status_label.get_text().lower()
    finally:
        win_no_ff.close()

    # 2. Available ffmpeg enables controls, folder/path display & format switch work
    monkeypatch.setattr(
        "estisketch_demo_studio.studio_window.find_ffmpeg",
        lambda _p=None: Path("/usr/bin/ffmpeg"),
    )
    win = DemoStudioWindow(SimpleNamespace())
    try:
        assert win._rec_toggle_btn.get_sensitive() is True
        assert win._rec_pause_btn.get_sensitive() is False
        assert win._selected_rec_resolution() is None
        assert win._selected_rec_fps() == 30
        assert win._selected_rec_codec_and_ext() == ("h264", ".mp4")

        custom_dir = tmp_path / "captures"
        custom_dir.mkdir()
        win._rec_output_dir = custom_dir
        win._rec_output_path = None
        win._refresh_recorder_path_label()
        assert str(custom_dir) in win._rec_path_label.get_text()
        assert win._current_recording_config().output_path.parent == custom_dir

        win._rec_output_path = custom_dir / "walkthrough.mp4"
        win._rec_format_dropdown.set_selected(1)
        assert win._rec_output_path == custom_dir / "walkthrough.webm"
        win._refresh_recorder_path_label()
        assert "walkthrough.webm" in win._rec_path_label.get_text()

        disposed = {"called": False}

        def _fake_dispose() -> None:
            disposed["called"] = True

        win._inapp_recorder.dispose = _fake_dispose  # type: ignore[method-assign]
        win.emit("close-request")
        assert disposed["called"] is True
    finally:
        if win.get_visible():
            win.close()

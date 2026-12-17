"""Unit and integration tests for FFmpeg video encoding and built-in screen recording."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
import shutil
import sys
from types import SimpleNamespace

import pytest

from estisketch_demo_studio.screen_recorder import (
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
    assert cancelled == [1]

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


def test_studio_window_recorder_ui_and_close(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gi = pytest.importorskip("gi")
    gi.require_version("Gtk", "4.0")
    from gi.repository import Gtk

    if not Gtk.init_check():
        pytest.skip("GTK display unavailable")

    from estisketch_demo_studio.studio_window import DemoStudioWindow

    # 1. Missing ffmpeg disables Record and auto-record
    monkeypatch.setattr("estisketch_demo_studio.studio_window.find_ffmpeg", lambda _p=None: None)
    win_no_ff = DemoStudioWindow(SimpleNamespace())
    try:
        assert win_no_ff._rec_toggle_btn.get_sensitive() is False
        assert win_no_ff._rec_auto_with_playback_check.get_sensitive() is False
        assert "not found" in win_no_ff._rec_status_label.get_text().lower()
    finally:
        win_no_ff.close()

    # 2. Available ffmpeg enables controls, format switch updates extension, close stops recording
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

        win._rec_output_path = tmp_path / "walkthrough.mp4"
        win._rec_format_dropdown.set_selected(1)
        assert win._rec_output_path == tmp_path / "walkthrough.webm"

        disposed = {"called": False}

        def _fake_dispose() -> None:
            disposed["called"] = True

        win._recorder.dispose = _fake_dispose  # type: ignore[method-assign]
        win.emit("close-request")
        assert disposed["called"] is True
    finally:
        if win.get_visible():
            win.close()

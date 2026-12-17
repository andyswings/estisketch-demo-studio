"""GTK-free FFmpeg rawvideo stdin pipe encoder for screen recording and rendering."""

from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import queue
import shutil
import subprocess
import threading
from typing import Callable

SUPPORTED_CODECS: tuple[str, ...] = ("h264", "vp9")
QUALITY_CRF_MAP: dict[str, dict[str, int]] = {
    "h264": {"high": 18, "balanced": 23, "small": 28},
    "vp9": {"high": 24, "balanced": 30, "small": 36},
}
CODEC_EXTENSIONS: dict[str, str] = {
    "h264": ".mp4",
    "vp9": ".webm",
}
_PIXEL_FORMAT_BPP: dict[str, int] = {
    "rgba": 4,
    "bgra": 4,
    "rgb24": 3,
    "bgr24": 3,
}
_MAX_STDERR_BYTES = 8192


class FFmpegEncodeError(RuntimeError):
    """Raised when FFmpeg is unavailable or fails while encoding video."""


@dataclass(frozen=True)
class VideoEncodeConfig:
    """Configuration for piping raw video frames into FFmpeg."""

    output_path: Path
    width: int
    height: int
    fps: int = 30
    codec: str = "h264"
    quality: str = "high"
    pixel_format: str = "rgba"
    preset: str = "veryfast"
    tune: str | None = None
    ffmpeg_path: str | Path | None = None


@dataclass(frozen=True)
class EncodeStats:
    """Summary statistics returned when an encoding session finishes."""

    output_path: Path
    frames_written: int
    frames_dropped: int
    width: int
    height: int
    fps: int


def find_ffmpeg(override_path: str | Path | None = None) -> Path | None:
    """Return path to an executable ``ffmpeg`` binary, or ``None`` if unavailable."""
    if override_path is not None:
        candidate = Path(override_path)
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return candidate
        return None
    found = shutil.which("ffmpeg")
    return Path(found) if found else None


def _validate_encode_config(config: VideoEncodeConfig) -> int:
    """Validate ``config`` and return the expected byte size per input frame."""
    if config.width < 2 or config.width % 2 != 0:
        raise ValueError(f"Video width must be an even integer >= 2, got {config.width}.")
    if config.height < 2 or config.height % 2 != 0:
        raise ValueError(f"Video height must be an even integer >= 2, got {config.height}.")
    if not (1 <= config.fps <= 120):
        raise ValueError(f"FPS must be between 1 and 120, got {config.fps}.")
    if config.codec not in SUPPORTED_CODECS:
        raise ValueError(
            f"Unsupported codec {config.codec!r}; expected one of {SUPPORTED_CODECS}."
        )
    if config.quality not in QUALITY_CRF_MAP[config.codec]:
        valid = tuple(QUALITY_CRF_MAP[config.codec].keys())
        raise ValueError(f"Unsupported quality {config.quality!r}; expected one of {valid}.")
    if config.pixel_format not in _PIXEL_FORMAT_BPP:
        valid_pf = tuple(_PIXEL_FORMAT_BPP.keys())
        raise ValueError(
            f"Unsupported pixel format {config.pixel_format!r}; expected one of {valid_pf}."
        )
    bpp = _PIXEL_FORMAT_BPP[config.pixel_format]
    return int(config.width) * int(config.height) * bpp


def build_ffmpeg_command(config: VideoEncodeConfig) -> list[str]:
    """Validate ``config`` and construct the ``ffmpeg`` rawvideo CLI invocation."""
    _validate_encode_config(config)
    exe = find_ffmpeg(config.ffmpeg_path)
    if exe is None:
        raise FFmpegEncodeError(
            "FFmpeg executable not found. Install ffmpeg or provide an explicit path."
        )

    crf = QUALITY_CRF_MAP[config.codec][config.quality]
    cmd = [
        str(exe),
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-f",
        "rawvideo",
        "-pixel_format",
        config.pixel_format,
        "-video_size",
        f"{config.width}x{config.height}",
        "-framerate",
        str(config.fps),
        "-i",
        "pipe:0",
    ]

    if config.codec == "h264":
        h264_args = [
            "-c:v",
            "libx264",
            "-preset",
            config.preset,
        ]
        if config.tune:
            h264_args.extend(["-tune", str(config.tune)])
        h264_args.extend(
            [
                "-crf",
                str(crf),
                "-pix_fmt",
                "yuv420p",
                "-movflags",
                "+faststart",
                str(config.output_path),
            ]
        )
        cmd.extend(h264_args)
    elif config.codec == "vp9":
        cmd.extend(
            [
                "-c:v",
                "libvpx-vp9",
                "-crf",
                str(crf),
                "-b:v",
                "0",
                "-deadline",
                "realtime",
                "-cpu-used",
                "4",
                "-row-mt",
                "1",
                "-pix_fmt",
                "yuv420p",
                str(config.output_path),
            ]
        )
    return cmd


class FFmpegVideoEncoder:
    """Thread-backed FFmpeg subprocess accepting raw video frames over ``stdin``."""

    def __init__(
        self,
        config: VideoEncodeConfig,
        *,
        max_queue_frames: int | None = None,
    ) -> None:
        self._config = config
        self._expected_frame_bytes = _validate_encode_config(config)
        qsize = max(1, int(max_queue_frames)) if max_queue_frames is not None else 4
        self._queue: queue.Queue[
            bytes | bytearray | memoryview | Callable[[], bytes | bytearray | memoryview] | None
        ] = queue.Queue(maxsize=qsize)
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[bytes] | None = None
        self._writer_thread: threading.Thread | None = None
        self._stderr_thread: threading.Thread | None = None
        self._stderr_buf = bytearray()
        self._running = False
        self._frames_written = 0
        self._frames_dropped = 0
        self._last_error: str | None = None

    @property
    def config(self) -> VideoEncodeConfig:
        """Return the encoder configuration."""
        return self._config

    @property
    def is_running(self) -> bool:
        """Whether the encoder subprocess is currently active."""
        with self._lock:
            return self._running

    @property
    def is_queue_full(self) -> bool:
        """Whether the pending frame queue has reached capacity."""
        return self._queue.full()

    @property
    def frames_written(self) -> int:
        """Number of frames successfully flushed into FFmpeg stdin."""
        with self._lock:
            return self._frames_written

    @property
    def frames_dropped(self) -> int:
        """Number of non-blocking frames dropped because the queue was full."""
        with self._lock:
            return self._frames_dropped

    @property
    def last_error(self) -> str | None:
        """Asynchronous write/process error message, if any occurred."""
        with self._lock:
            return self._last_error

    def __enter__(self) -> FFmpegVideoEncoder:
        self.start()
        return self

    def __exit__(self, exc_type: object, _exc: object, _tb: object) -> None:
        if exc_type is not None:
            self.abort()
        else:
            self.stop()

    def start(self) -> None:
        """Spawn the FFmpeg subprocess and background writer/stderr threads."""
        with self._lock:
            if self._running:
                raise RuntimeError("FFmpegVideoEncoder is already running.")
            self._frames_written = 0
            self._frames_dropped = 0
            self._last_error = None
            self._stderr_buf.clear()

        cmd = build_ffmpeg_command(self._config)
        self._config.output_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            proc = subprocess.Popen(
                cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
            )
        except OSError as exc:
            raise FFmpegEncodeError(f"Failed to start FFmpeg: {exc}") from exc

        with self._lock:
            self._proc = proc
            self._running = True

        self._writer_thread = threading.Thread(
            target=self._writer_loop, name="ffmpeg-frame-writer", daemon=True
        )
        self._stderr_thread = threading.Thread(
            target=self._stderr_loop, name="ffmpeg-stderr-reader", daemon=True
        )
        self._writer_thread.start()
        self._stderr_thread.start()

    def write_frame(
        self,
        frame: bytes | bytearray | memoryview,
        *,
        block: bool = False,
    ) -> bool:
        """Submit one raw frame to the encoder queue.

        Returns ``True`` if queued, or ``False`` if dropped or stopped.
        Raises ``ValueError`` when ``len(frame)`` does not match configured dimensions.
        """
        if len(frame) != self._expected_frame_bytes:
            raise ValueError(
                f"Expected {self._expected_frame_bytes} frame bytes, got {len(frame)}."
            )
        return self._submit_item(frame, block=block)

    def write_frame_lazy(
        self,
        loader: Callable[[], bytes | bytearray | memoryview],
        *,
        block: bool = False,
    ) -> bool:
        """Submit a frame-producing callable evaluated on the background writer thread."""
        return self._submit_item(loader, block=block)

    def _submit_item(
        self,
        item: bytes | bytearray | memoryview | Callable[[], bytes | bytearray | memoryview],
        *,
        block: bool,
    ) -> bool:
        with self._lock:
            if not self._running or self._last_error is not None:
                return False

        if block:
            self._queue.put(item)
            return True

        try:
            self._queue.put_nowait(item)
            return True
        except queue.Full:
            with self._lock:
                self._frames_dropped += 1
            return False

    def stop(self, timeout: float = 15.0) -> EncodeStats:
        """Flush queued frames, close stdin, wait for FFmpeg, and return stats."""
        with self._lock:
            proc = self._proc
            if proc is None:
                return EncodeStats(
                    output_path=self._config.output_path,
                    frames_written=self._frames_written,
                    frames_dropped=self._frames_dropped,
                    width=self._config.width,
                    height=self._config.height,
                    fps=self._config.fps,
                )
            self._running = False

        self._enqueue_sentinel()

        deadline = float(timeout)
        if self._writer_thread is not None:
            self._writer_thread.join(timeout=deadline)

        if proc.stdin is not None:
            try:
                proc.stdin.close()
            except OSError:
                pass

        try:
            proc.wait(timeout=max(1.0, deadline))
        except subprocess.TimeoutExpired:
            proc.terminate()
            try:
                proc.wait(timeout=3.0)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=2.0)

        if self._stderr_thread is not None:
            self._stderr_thread.join(timeout=2.0)

        with self._lock:
            self._proc = None
            written = self._frames_written
            dropped = self._frames_dropped
            err = self._last_error
            stderr_text = self._stderr_buf.decode("utf-8", errors="replace").strip()

        if proc.returncode not in (0, None) or err is not None:
            detail = stderr_text or err or f"FFmpeg exited with code {proc.returncode}"
            raise FFmpegEncodeError(detail)

        return EncodeStats(
            output_path=self._config.output_path,
            frames_written=written,
            frames_dropped=dropped,
            width=self._config.width,
            height=self._config.height,
            fps=self._config.fps,
        )

    def abort(self) -> None:
        """Immediately terminate FFmpeg and discard any queued frames."""
        with self._lock:
            self._running = False
            proc = self._proc
            self._proc = None

        self._drain_queue()
        self._enqueue_sentinel()

        if proc is not None:
            if proc.stdin is not None:
                try:
                    proc.stdin.close()
                except OSError:
                    pass
            try:
                proc.terminate()
                proc.wait(timeout=2.0)
            except subprocess.TimeoutExpired:
                proc.kill()
                try:
                    proc.wait(timeout=1.0)
                except subprocess.TimeoutExpired:
                    pass
            except OSError:
                pass

        if self._writer_thread is not None:
            self._writer_thread.join(timeout=1.0)
        if self._stderr_thread is not None:
            self._stderr_thread.join(timeout=1.0)

    def _drain_queue(self) -> None:
        while True:
            try:
                self._queue.get_nowait()
            except queue.Empty:
                break

    def _enqueue_sentinel(self) -> None:
        while True:
            try:
                self._queue.put(None, timeout=0.05)
                return
            except queue.Full:
                try:
                    self._queue.get_nowait()
                except queue.Empty:
                    pass

    def _writer_loop(self) -> None:
        proc = self._proc
        if proc is None or proc.stdin is None:
            return
        stdin = proc.stdin
        while True:
            item = self._queue.get()
            if item is None:
                break
            try:
                data = item() if callable(item) else item
                if len(data) != self._expected_frame_bytes:
                    raise ValueError(
                        f"Expected {self._expected_frame_bytes} frame bytes, got {len(data)}."
                    )
                stdin.write(data)
            except (BrokenPipeError, OSError, ValueError, RuntimeError) as exc:
                with self._lock:
                    if self._last_error is None:
                        self._last_error = str(exc)
                    self._running = False
                break
            with self._lock:
                self._frames_written += 1

        try:
            stdin.flush()
        except OSError:
            pass

    def _stderr_loop(self) -> None:
        proc = self._proc
        if proc is None or proc.stderr is None:
            return
        stderr = proc.stderr
        while True:
            try:
                chunk = stderr.read(1024)
            except OSError:
                break
            if not chunk:
                break
            with self._lock:
                remaining = _MAX_STDERR_BYTES - len(self._stderr_buf)
                if remaining > 0:
                    self._stderr_buf.extend(chunk[:remaining])

"""Native Linux XDG Desktop Portal ScreenCast + PipeWire + GStreamer recorder."""

from __future__ import annotations

import os
from pathlib import Path
import sys
import time
from typing import Any, Callable
import uuid

from .screen_recorder import (
    RecorderState,
    RecordingConfig,
    make_even_dimension,
    normalize_output_extension,
)
from .video_encoder import QUALITY_CRF_MAP, SUPPORTED_CODECS

DEFAULT_TOKEN_PATH = Path.home() / ".config" / "estisketch" / "demo_studio_screencast_token"

PORTAL_BUS_NAME = "org.freedesktop.portal.Desktop"
PORTAL_OBJECT_PATH = "/org/freedesktop/portal/desktop"
SCREENCAST_IFACE = "org.freedesktop.portal.ScreenCast"
REQUEST_IFACE = "org.freedesktop.portal.Request"
SESSION_IFACE = "org.freedesktop.portal.Session"

_REQUIRED_GST_PLUGINS: tuple[str, ...] = (
    "pipewiresrc",
    "videoconvert",
    "videorate",
    "videoscale",
    "x264enc",
    "h264parse",
    "mp4mux",
    "filesink",
)


def is_portal_screencast_available() -> bool:
    """Return ``True`` on Linux when XDG ScreenCast portal and GStreamer plugins are ready."""
    if sys.platform != "linux":
        return False
    try:
        import gi

        gi.require_version("Gst", "1.0")
        from gi.repository import Gio, GLib, Gst  # noqa: E402

        Gst.init(None)
        for plugin in _REQUIRED_GST_PLUGINS:
            if Gst.ElementFactory.find(plugin) is None:
                return False

        bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        proxy = Gio.DBusProxy.new_sync(
            bus,
            Gio.DBusProxyFlags.NONE,
            None,
            PORTAL_BUS_NAME,
            PORTAL_OBJECT_PATH,
            "org.freedesktop.DBus.Properties",
            None,
        )
        ver = proxy.call_sync(
            "Get",
            GLib.Variant("(ss)", (SCREENCAST_IFACE, "version")),
            Gio.DBusCallFlags.NONE,
            1000,
            None,
        )
        return int(ver.unpack()[0]) >= 1
    except Exception:
        return False


def load_restore_token(path: Path = DEFAULT_TOKEN_PATH) -> str | None:
    """Read persisted XDG ScreenCast restore token if present and non-empty."""
    try:
        if not path.is_file():
            return None
        token = path.read_text(encoding="utf-8").strip()
        return token or None
    except OSError:
        return None


def save_restore_token(token: str, path: Path = DEFAULT_TOKEN_PATH) -> None:
    """Persist XDG ScreenCast ``token`` so future captures skip the picker dialog."""
    clean = str(token or "").strip()
    if not clean:
        return
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(clean, encoding="utf-8")
    except OSError:
        pass


def clear_restore_token(path: Path = DEFAULT_TOKEN_PATH) -> None:
    """Delete any saved XDG ScreenCast restore token."""
    try:
        if path.exists():
            path.unlink()
    except OSError:
        pass


def build_gst_pipeline_description(
    config: RecordingConfig,
    *,
    stream_size: tuple[int, int] | None = None,
) -> str:
    """Build a GStreamer ``parse_launch`` pipeline string without interpolating paths."""
    fps = int(config.fps)
    if not (1 <= fps <= 120):
        raise ValueError(f"FPS must be between 1 and 120, got {fps}.")
    if config.codec not in SUPPORTED_CODECS:
        raise ValueError(
            f"Unsupported codec {config.codec!r}; expected one of {SUPPORTED_CODECS}."
        )
    if config.quality not in QUALITY_CRF_MAP[config.codec]:
        valid = tuple(QUALITY_CRF_MAP[config.codec].keys())
        raise ValueError(f"Unsupported quality {config.quality!r}; expected one of {valid}.")

    parts: list[str] = [
        "pipewiresrc name=src do-timestamp=true keepalive-time=1000",
        "queue max-size-buffers=4 leaky=downstream",
        "videoconvert",
        "videorate",
        f"video/x-raw,framerate={fps}/1",
    ]

    if config.resolution is not None:
        w = make_even_dimension(config.resolution[0])
        h = make_even_dimension(config.resolution[1])
        parts.append("videoscale add-borders=true")
        parts.append(f"video/x-raw,width={w},height={h},pixel-aspect-ratio=1/1")
    elif stream_size is not None and (stream_size[0] % 2 != 0 or stream_size[1] % 2 != 0):
        w = make_even_dimension(stream_size[0])
        h = make_even_dimension(stream_size[1])
        parts.append("videoscale")
        parts.append(f"video/x-raw,width={w},height={h}")

    parts.append("videoconvert")
    parts.append("video/x-raw,format=I420")

    crf = QUALITY_CRF_MAP[config.codec][config.quality]
    if config.codec == "h264":
        parts.append(
            f"x264enc tune=zerolatency speed-preset=veryfast pass=qual quantizer={crf}"
        )
        parts.append("h264parse")
        parts.append("mp4mux faststart=true")
    elif config.codec == "vp9":
        parts.append(
            f"vp9enc deadline=1 cpu-used=4 end-usage=cq cq-level={crf} threads=4"
        )
        parts.append("webmmux")

    parts.append("filesink name=sink")
    return " ! ".join(parts)


class PortalScreenCastRecorder:
    """Zero-lag compositor screen recorder via XDG ScreenCast + PipeWire + GStreamer."""

    supports_pause: bool = False

    def __init__(
        self,
        *,
        on_state_changed: Callable[[RecorderState], None] | None = None,
        token_path: Path = DEFAULT_TOKEN_PATH,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._on_state_changed = on_state_changed
        self._token_path = token_path
        self._clock = clock

        self._bus: Any = None
        self._pipeline: Any = None
        self._gst_bus: Any = None
        self._gst_sig_ids: list[int] = []
        self._sub_ids: list[int] = []
        self._session_handle: str | None = None
        self._pw_fd: int | None = None
        self._clock_timer_id: int | None = None

        self._recording = False
        self._starting = False
        self._aborted_during_start = False
        self._config: RecordingConfig | None = None
        self._out_path: Path | None = None
        self._width = 0
        self._height = 0
        self._fps = 30
        self._start_t = 0.0
        self._used_restore_token = False
        self._pending_on_ready: Callable[[bool, str | None], None] | None = None
        self._state = RecorderState()

    @property
    def is_recording(self) -> bool:
        """Whether a PipeWire recording is currently active."""
        return self._recording

    @property
    def is_starting(self) -> bool:
        """Whether the XDG Portal handshake/picker is currently open."""
        return self._starting

    def get_state(self) -> RecorderState:
        """Return the latest ``RecorderState``."""
        if not self._recording:
            return self._state
        elapsed = max(0.0, self._clock() - self._start_t)
        return RecorderState(
            recording=True,
            paused=False,
            elapsed_sec=elapsed,
            width=self._width,
            height=self._height,
            fps=self._fps,
            output_path=self._out_path,
            status_message=self._state.status_message,
        )

    def start(
        self,
        config: RecordingConfig,
        *,
        on_ready: Callable[[bool, str | None], None] | None = None,
    ) -> RecorderState:
        """Begin async XDG Desktop Portal ScreenCast negotiation and GStreamer capture."""
        if self._recording or self._starting:
            raise RuntimeError("Recording is already in progress.")

        if not is_portal_screencast_available():
            raise RuntimeError("XDG ScreenCast portal or GStreamer plugins unavailable.")

        from gi.repository import Gio, GLib, Gst  # noqa: E402

        Gst.init(None)
        out_path = normalize_output_extension(Path(config.output_path), config.codec)
        self._config = RecordingConfig(
            output_path=out_path,
            resolution=config.resolution,
            fps=int(config.fps),
            codec=config.codec,
            quality=config.quality,
            ffmpeg_path=config.ffmpeg_path,
        )
        self._out_path = out_path
        self._fps = int(config.fps)
        self._width = make_even_dimension(config.resolution[0]) if config.resolution else 0
        self._height = make_even_dimension(config.resolution[1]) if config.resolution else 0
        self._starting = True
        self._aborted_during_start = False
        self._pending_on_ready = on_ready
        self._used_restore_token = False

        self._bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        self._state = RecorderState(
            recording=False,
            fps=self._fps,
            output_path=out_path,
            status_message="Select EstiSketch window to record...",
        )
        self._emit_state(self._state)

        self._portal_create_session(GLib, Gio)
        return self._state

    def _sender_prefix(self) -> str:
        unique = self._bus.get_unique_name() or ""
        return unique.lstrip(":").replace(".", "_")

    def _clear_dbus_subs(self) -> None:
        if self._bus is not None and self._sub_ids:
            for sid in self._sub_ids:
                try:
                    self._bus.signal_unsubscribe(sid)
                except Exception:
                    pass
        self._sub_ids.clear()

    def _portal_request(
        self,
        method: str,
        build_params: Callable[[str], Any],
        on_response: Callable[[int, dict[str, Any]], None],
    ) -> None:
        from gi.repository import Gio, GLib  # noqa: E402

        token = f"estisketch_{uuid.uuid4().hex[:12]}"
        req_path = f"/org/freedesktop/portal/desktop/request/{self._sender_prefix()}/{token}"

        def _on_signal(
            _conn: Any,
            _sender: str,
            _obj_path: str,
            _iface: str,
            _sig_name: str,
            params: Any,
        ) -> None:
            self._clear_dbus_subs()
            if self._aborted_during_start:
                return
            code, results = params.unpack()
            on_response(int(code), dict(results or {}))

        sub_id = self._bus.signal_subscribe(
            PORTAL_BUS_NAME,
            REQUEST_IFACE,
            "Response",
            req_path,
            None,
            Gio.DBusSignalFlags.NONE,
            _on_signal,
        )
        self._sub_ids.append(int(sub_id))

        def _on_call_done(bus_obj: Any, res: Any, _data: object) -> None:
            try:
                bus_obj.call_finish(res)
            except Exception as exc:
                self._clear_dbus_subs()
                if not self._aborted_during_start:
                    self._fail_startup(f"Portal {method} failed: {exc}")

        self._bus.call(
            PORTAL_BUS_NAME,
            PORTAL_OBJECT_PATH,
            SCREENCAST_IFACE,
            method,
            build_params(token),
            GLib.VariantType("(o)"),
            Gio.DBusCallFlags.NONE,
            -1,
            None,
            _on_call_done,
            None,
        )

    def _portal_create_session(self, glib_mod: Any, _gio_mod: Any) -> None:
        sess_token = f"estisketch_sess_{uuid.uuid4().hex[:10]}"

        def _params(req_token: str) -> Any:
            return glib_mod.Variant(
                "(a{sv})",
                (
                    {
                        "handle_token": glib_mod.Variant("s", req_token),
                        "session_handle_token": glib_mod.Variant("s", sess_token),
                    },
                ),
            )

        def _on_created(code: int, results: dict[str, Any]) -> None:
            if code != 0:
                self._fail_startup(f"Portal CreateSession failed (code {code}).")
                return
            handle = str(results.get("session_handle") or "")
            if not handle:
                handle = (
                    f"/org/freedesktop/portal/desktop/session/"
                    f"{self._sender_prefix()}/{sess_token}"
                )
            self._session_handle = handle
            self._portal_select_sources(glib_mod)

        self._portal_request("CreateSession", _params, _on_created)

    def _portal_select_sources(self, glib_mod: Any) -> None:
        assert self._session_handle is not None
        restore_token = load_restore_token(self._token_path)
        self._used_restore_token = restore_token is not None

        def _params(req_token: str) -> Any:
            opts: dict[str, Any] = {
                "handle_token": glib_mod.Variant("s", req_token),
                "types": glib_mod.Variant("u", 3),
                "multiple": glib_mod.Variant("b", False),
                "cursor_mode": glib_mod.Variant("u", 2),
                "persist_mode": glib_mod.Variant("u", 2),
            }
            if restore_token:
                opts["restore_token"] = glib_mod.Variant("s", restore_token)
            return glib_mod.Variant("(oa{sv})", (self._session_handle, opts))

        def _on_selected(code: int, _results: dict[str, Any]) -> None:
            if code != 0:
                if self._used_restore_token:
                    clear_restore_token(self._token_path)
                self._fail_startup(f"Portal SelectSources failed (code {code}).")
                return
            self._portal_start(glib_mod)

        self._portal_request("SelectSources", _params, _on_selected)

    def _portal_start(self, glib_mod: Any) -> None:
        assert self._session_handle is not None

        def _params(req_token: str) -> Any:
            return glib_mod.Variant(
                "(osa{sv})",
                (
                    self._session_handle,
                    "",
                    {"handle_token": glib_mod.Variant("s", req_token)},
                ),
            )

        def _on_started(code: int, results: dict[str, Any]) -> None:
            if code == 1:
                self._cancel_startup("Recording cancelled")
                return
            if code != 0:
                if self._used_restore_token:
                    clear_restore_token(self._token_path)
                self._fail_startup(f"Portal Start failed (code {code}).")
                return

            streams = results.get("streams") or []
            if not streams:
                self._fail_startup("No PipeWire stream selected.")
                return

            new_token = results.get("restore_token")
            if new_token:
                save_restore_token(str(new_token), self._token_path)

            node_id = int(streams[0][0])
            props = streams[0][1] if len(streams[0]) > 1 and isinstance(streams[0][1], dict) else {}
            stream_size: tuple[int, int] | None = None
            raw_size = props.get("size")
            if isinstance(raw_size, (tuple, list)) and len(raw_size) >= 2:
                stream_size = (int(raw_size[0]), int(raw_size[1]))

            self._start_gstreamer(node_id, stream_size)

        self._portal_request("Start", _params, _on_started)

    def _start_gstreamer(self, node_id: int, stream_size: tuple[int, int] | None) -> None:
        from gi.repository import Gio, GLib, Gst  # noqa: E402

        assert self._bus is not None and self._session_handle is not None
        assert self._config is not None and self._out_path is not None

        try:
            res, out_fd_list = self._bus.call_with_unix_fd_list_sync(
                PORTAL_BUS_NAME,
                PORTAL_OBJECT_PATH,
                SCREENCAST_IFACE,
                "OpenPipeWireRemote",
                GLib.Variant("(oa{sv})", (self._session_handle, {})),
                GLib.VariantType("(h)"),
                Gio.DBusCallFlags.NONE,
                -1,
                None,
                None,
            )
            fd_index = int(res.unpack()[0])
            fd = int(out_fd_list.get(fd_index))
        except Exception as exc:
            self._fail_startup(f"Failed to open PipeWire stream: {exc}")
            return

        self._pw_fd = fd
        self._out_path.parent.mkdir(parents=True, exist_ok=True)

        try:
            desc = build_gst_pipeline_description(self._config, stream_size=stream_size)
            pipeline = Gst.parse_launch(desc)
            src = pipeline.get_by_name("src")
            sink = pipeline.get_by_name("sink")
            if src is None or sink is None:
                raise RuntimeError("GStreamer pipeline missing src or sink element.")
            src.set_property("fd", fd)
            src.set_property("path", str(node_id))
            sink.set_property("location", str(self._out_path))
        except Exception as exc:
            self._fail_startup(f"Failed to configure GStreamer pipeline: {exc}")
            return

        gst_bus = pipeline.get_bus()
        gst_bus.add_signal_watch()
        sig_err = gst_bus.connect("message::error", self._on_gst_error)
        sig_eos = gst_bus.connect("message::eos", self._on_gst_eos)
        self._gst_bus = gst_bus
        self._gst_sig_ids = [int(sig_err), int(sig_eos)]

        ret = pipeline.set_state(Gst.State.PLAYING)
        if ret == Gst.StateChangeReturn.FAILURE:
            pipeline.set_state(Gst.State.NULL)
            self._cleanup_gst_bus()
            self._fail_startup("Failed to start GStreamer recording pipeline.")
            return

        self._pipeline = pipeline
        self._starting = False
        self._recording = True
        self._start_t = self._clock()
        if self._width <= 0 and stream_size is not None:
            self._width = make_even_dimension(stream_size[0])
            self._height = make_even_dimension(stream_size[1])

        self._clock_timer_id = int(GLib.timeout_add(250, self._on_clock_tick))
        dim_txt = f"{self._width}\u00d7{self._height} " if self._width > 0 else ""
        self._state = RecorderState(
            recording=True,
            elapsed_sec=0.0,
            width=self._width,
            height=self._height,
            fps=self._fps,
            output_path=self._out_path,
            status_message=f"Recording {dim_txt}@ {self._fps} fps (PipeWire)",
        )
        self._emit_state(self._state)

        cb = self._pending_on_ready
        self._pending_on_ready = None
        if cb is not None:
            cb(True, None)

    def _on_clock_tick(self) -> bool:
        if not self._recording:
            self._clock_timer_id = None
            return False
        self._state = self.get_state()
        self._emit_state(self._state)
        return True

    def _on_gst_error(self, _bus: Any, msg: Any) -> None:
        err, _dbg = msg.parse_error()
        err_msg = str(err)
        self.stop(error_override=err_msg)

    def _on_gst_eos(self, _bus: Any, _msg: Any) -> None:
        if self._recording:
            self.stop(wait_eos=False)

    def _cleanup_gst_bus(self) -> None:
        if self._gst_bus is not None:
            for sid in self._gst_sig_ids:
                try:
                    self._gst_bus.disconnect(sid)
                except Exception:
                    pass
            try:
                self._gst_bus.remove_signal_watch()
            except Exception:
                pass
        self._gst_sig_ids.clear()
        self._gst_bus = None

    def _close_portal_resources(self) -> None:
        self._clear_dbus_subs()
        if self._pw_fd is not None:
            try:
                os.close(self._pw_fd)
            except OSError:
                pass
            self._pw_fd = None
        if self._bus is not None and self._session_handle is not None:
            try:
                self._bus.call(
                    PORTAL_BUS_NAME,
                    self._session_handle,
                    SESSION_IFACE,
                    "Close",
                    None,
                    None,
                    0,
                    -1,
                    None,
                    None,
                    None,
                )
            except Exception:
                pass
        self._session_handle = None

    def _cancel_startup(self, status_message: str) -> None:
        self._starting = False
        self._close_portal_resources()
        cb = self._pending_on_ready
        self._pending_on_ready = None
        self._state = RecorderState(
            recording=False,
            output_path=self._out_path,
            status_message=status_message,
        )
        self._emit_state(self._state)
        if cb is not None:
            cb(False, None)

    def _fail_startup(self, error_msg: str) -> None:
        self._starting = False
        self._close_portal_resources()
        cb = self._pending_on_ready
        self._pending_on_ready = None
        self._state = RecorderState(
            recording=False,
            output_path=self._out_path,
            status_message=f"Recording failed: {error_msg}",
            error=error_msg,
        )
        self._emit_state(self._state)
        if cb is not None:
            cb(False, error_msg)

    def toggle_pause(self) -> RecorderState:
        """Pause is unsupported on live PipeWire streams; returns current state."""
        return self.get_state()

    def stop(
        self,
        *,
        error_override: str | None = None,
        wait_eos: bool = True,
    ) -> RecorderState:
        """Finalize GStreamer pipeline (EOS) and close PipeWire/Portal session."""
        if self._clock_timer_id is not None:
            from gi.repository import GLib  # noqa: E402

            try:
                GLib.source_remove(self._clock_timer_id)
            except Exception:
                pass
            self._clock_timer_id = None

        if self._starting:
            self._aborted_during_start = True
            self._cancel_startup("Recording cancelled")
            return self._state

        if not self._recording and self._pipeline is None:
            return self._state

        elapsed = max(0.0, self._clock() - self._start_t)
        self._recording = False
        pipeline = self._pipeline
        self._pipeline = None
        out_path = self._out_path
        err = error_override

        if pipeline is not None:
            from gi.repository import Gst  # noqa: E402

            self._cleanup_gst_bus()
            if err is None and wait_eos:
                try:
                    pipeline.send_event(Gst.Event.new_eos())
                    bus = pipeline.get_bus()
                    if bus is not None:
                        msg = bus.timed_pop_filtered(
                            int(3.0 * Gst.SECOND),
                            Gst.MessageType.EOS | Gst.MessageType.ERROR,
                        )
                        if msg is not None and msg.type == Gst.MessageType.ERROR:
                            gerr, _dbg = msg.parse_error()
                            err = str(gerr)
                except Exception as exc:
                    err = str(exc)
            pipeline.set_state(Gst.State.NULL)

        self._close_portal_resources()

        if err is not None:
            status = f"Recording failed: {err}"
        else:
            name = out_path.name if out_path is not None else "video"
            status = f"Saved {name}"

        self._state = RecorderState(
            recording=False,
            paused=False,
            elapsed_sec=elapsed,
            width=self._width,
            height=self._height,
            fps=self._fps,
            output_path=out_path,
            status_message=status,
            error=err,
        )
        self._emit_state(self._state)
        return self._state

    def dispose(self) -> None:
        """Stop any active recording or pending portal handshake."""
        if self._recording or self._starting or self._pipeline is not None:
            self.stop()
        else:
            self._close_portal_resources()

    def _emit_state(self, state: RecorderState) -> None:
        if self._on_state_changed is not None:
            self._on_state_changed(state)

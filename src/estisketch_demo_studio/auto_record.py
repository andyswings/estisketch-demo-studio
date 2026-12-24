"""Fully unattended CLI recorder for EstiSketch Demo Studio scenarios.

Launches EstiSketch, sizes the main window cleanly to 1920x1080 (or requested
resolution), starts non-interactive in-app GTK4/FFmpeg capture (never blocking
on an OS screen-cast portal dialog), executes the requested scenario via
``UIActor`` / ``DemoReplayController``, encodes the MP4, validates it with
``ffprobe``, and exits cleanly.

Usage::

    python3 -m estisketch_demo_studio.auto_record \\
        --scenario scenario_ep1_getting_started_2d \\
        --output tutorials/ep01_getting_started/raw/ep01_raw.mp4
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from typing import Any, Sequence


def build_arg_parser() -> argparse.ArgumentParser:
    """Create the CLI argument parser for ``auto_record``."""
    parser = argparse.ArgumentParser(
        prog="estisketch_demo_studio.auto_record",
        description="Unattended automated screen recorder for EstiSketch Demo Studio scenarios.",
    )
    parser.add_argument(
        "--scenario",
        default="scenario_ep1_getting_started_2d",
        help="Scenario ID to execute and record (default: scenario_ep1_getting_started_2d).",
    )
    parser.add_argument(
        "--output",
        default="ep01_raw.mp4",
        help="Output MP4 file path.",
    )
    parser.add_argument("--width", type=int, default=1920, help="Output video width (default: 1920).")
    parser.add_argument("--height", type=int, default=1080, help="Output video height (default: 1080).")
    parser.add_argument("--fps", type=int, default=60, help="Output frame rate (default: 60).")
    parser.add_argument(
        "--quality",
        choices=("high", "balanced", "small"),
        default="high",
        help="Encoding quality preset (default: high).",
    )
    parser.add_argument("--speed", type=float, default=1.0, help="Playback speed multiplier (default: 1.0).")
    parser.add_argument(
        "--timings-out",
        default=None,
        help="Optional JSON timing export path (default: <output_stem>_timings.json).",
    )
    parser.add_argument(
        "--core-only",
        action="store_true",
        default=None,
        help="Suppress loading EstiSketch Pro plugin (default: auto for non-Pro scenarios).",
    )
    parser.add_argument(
        "--include-pro",
        action="store_true",
        default=False,
        help="Allow loading EstiSketch Pro plugin even for core scenarios.",
    )
    parser.add_argument(
        "--list-scenarios",
        action="store_true",
        default=False,
        help="List registered scenario IDs and exit.",
    )
    parser.add_argument(
        "--max-seconds",
        type=float,
        default=0.0,
        help="Optional wall-clock cap in seconds for quick smoke tests (0 = full scenario).",
    )
    return parser


def verify_recorded_video(
    video_path: Path,
    *,
    expected_width: int | None = None,
    expected_height: int | None = None,
    min_bytes: int = 50_000,
) -> dict[str, Any]:
    """Validate that ``video_path`` exists, is non-empty, and is playable via ``ffprobe``."""
    if not video_path.is_file():
        raise RuntimeError(f"Recorded video missing: {video_path}")
    size_bytes = video_path.stat().st_size
    if size_bytes < min_bytes:
        raise RuntimeError(
            f"Recorded video is suspiciously small ({size_bytes} bytes < {min_bytes}): {video_path}"
        )

    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        return {"path": str(video_path), "size_bytes": size_bytes, "ffprobe": None}

    proc = subprocess.run(
        [
            ffprobe,
            "-v",
            "error",
            "-print_format",
            "json",
            "-show_format",
            "-show_streams",
            str(video_path),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"ffprobe failed on {video_path}: {proc.stderr.strip()}")

    info = json.loads(proc.stdout or "{}")
    vstreams = [s for s in info.get("streams", []) if s.get("codec_type") == "video"]
    if not vstreams:
        raise RuntimeError(f"No video stream found in {video_path}")

    vs = vstreams[0]
    w = int(vs.get("width") or 0)
    h = int(vs.get("height") or 0)
    dur = float((info.get("format") or {}).get("duration") or 0.0)
    if dur <= 0.05:
        raise RuntimeError(f"Recorded video has near-zero duration ({dur}s): {video_path}")
    if expected_width and w != expected_width:
        raise RuntimeError(f"Expected width {expected_width}, got {w}")
    if expected_height and h != expected_height:
        raise RuntimeError(f"Expected height {expected_height}, got {h}")

    return {
        "path": str(video_path),
        "size_bytes": size_bytes,
        "width": w,
        "height": h,
        "codec": vs.get("codec_name"),
        "avg_frame_rate": vs.get("avg_frame_rate"),
        "duration_sec": dur,
    }


def _ensure_repo_paths() -> None:
    """Ensure local ``estisketch-demo-studio/src`` and sibling ``EstiSketch/src`` are importable."""
    src_dir = Path(__file__).resolve().parent.parent
    repo_root = src_dir.parent
    es_src = repo_root.parent / "EstiSketch" / "src"
    for p in (src_dir, es_src):
        sp = str(p)
        if p.is_dir() and sp not in sys.path:
            sys.path.insert(0, sp)


def _install_core_only_plugin_filter() -> Any:
    """Filter plugin discovery so EstiSketch Pro is never loaded during core recordings."""
    from EstiSketch.plugins.manager import PluginManager

    orig_discover_user = PluginManager.discover_user_plugins
    orig_discover_ep = PluginManager.discover_entry_points

    def _filtered_user(self: Any, plugins_dir: Any) -> list[tuple[Any, Any]]:
        found = orig_discover_user(self, plugins_dir)
        return [
            item
            for item in found
            if "estisketch_pro" not in str(getattr(getattr(item[1], "metadata", None), "plugin_id", "")).lower()
            and "estisketch-pro" not in str(item[0]).lower()
            and "demo_studio" not in str(getattr(getattr(item[1], "metadata", None), "plugin_id", "")).lower()
        ]

    def _filtered_ep(self: Any) -> list[tuple[Any, Any]]:
        found = orig_discover_ep(self)
        return [
            item
            for item in found
            if "estisketch_pro" not in str(getattr(getattr(item[1], "metadata", None), "plugin_id", "")).lower()
            and "demo_studio" not in str(getattr(getattr(item[1], "metadata", None), "plugin_id", "")).lower()
        ]

    PluginManager.discover_user_plugins = _filtered_user  # type: ignore[method-assign]
    PluginManager.discover_entry_points = _filtered_ep  # type: ignore[method-assign]

    def _restore() -> None:
        PluginManager.discover_user_plugins = orig_discover_user  # type: ignore[method-assign]
        PluginManager.discover_entry_points = orig_discover_ep  # type: ignore[method-assign]

    return _restore


def run_auto_record(args: argparse.Namespace) -> int:
    """Run EstiSketch unattended, record the scenario to MP4, verify, and exit."""
    _ensure_repo_paths()

    from .scenarios import get_scenario, list_scenarios

    if args.list_scenarios:
        for sc in list_scenarios(include_subclips=True, pro_available=True):
            kind = "PRO" if sc.requires_pro else "CORE"
            print(f"{sc.scenario_id:<36} [{kind}] {sc.title}")
        return 0

    scenario = get_scenario(args.scenario)
    core_only = (not scenario.requires_pro) if args.core_only is None else bool(args.core_only)
    if args.include_pro:
        core_only = False

    output_path = Path(args.output).expanduser().resolve()
    output_path.parent.mkdir(parents=True, exist_ok=True)
    timings_path = (
        Path(args.timings_out).expanduser().resolve()
        if args.timings_out
        else output_path.with_name(f"{output_path.stem}_timings.json")
    )
    timings_path.parent.mkdir(parents=True, exist_ok=True)

    # Protect user's settings.json during unattended unit-toggling recordings
    settings_file = Path.home() / ".config" / "estisketch" / "settings.json"
    settings_backup = settings_file.read_bytes() if settings_file.is_file() else None

    import EstiSketch.config as es_config
    from EstiSketch.main import EstimatorApp
    from gi.repository import GLib, Gtk

    orig_save_config = es_config.save_config
    orig_load_config = es_config.load_config

    def _noop_save_config(_cfg_dict: dict[str, Any]) -> None:
        return None

    def _clean_load_config() -> dict[str, Any]:
        data = dict(orig_load_config())
        data["SHOW_SPLASH_SCREEN"] = False
        data["SHOW_WELCOME_PANEL"] = False
        data["CHECK_FOR_UPDATES"] = False
        data["SHOW_PROPERTIES_PANEL"] = True
        data["UNITS"] = "feet_inches"
        return data

    es_config.save_config = _noop_save_config
    es_config.load_config = _clean_load_config
    restore_plugins = _install_core_only_plugin_filter() if core_only else (lambda: None)

    from .plugin import DemoStudioPlugin
    from .replay import DemoReplayConfig, DemoReplayController
    from .screen_recorder import (
        GtkWindowFrameCapture,
        RecordingConfig,
        ScreenRecorderController,
    )
    from .video_encoder import FFmpegVideoEncoder

    outcome: dict[str, Any] = {"ok": False, "error": None}
    state: dict[str, Any] = {
        "started": False,
        "finishing": False,
        "recorder": None,
        "capture": None,
        "controller": None,
    }

    from types import SimpleNamespace

    class _AutoRecordApp(EstimatorApp):
        def on_close_request(self, _win: Any) -> bool:
            return False

    settings_ns = SimpleNamespace(**_clean_load_config())
    app = _AutoRecordApp(settings_ns)
    app.set_application_id("com.estisketch.autorecord")

    def _finalize(app_obj: Any, *, err: str | None = None) -> None:
        if state["finishing"]:
            return
        state["finishing"] = True

        ctrl = state["controller"]
        if ctrl is not None:
            try:
                if err is not None:
                    ctrl.abort()
            except Exception:
                pass
            try:
                ctrl.export_timings(timings_path)
            except Exception as exc:
                print(f"Warning: timing export failed: {exc}", file=sys.stderr)

        rec = state["recorder"]
        if rec is not None:
            try:
                st = rec.stop()
                if st.error:
                    outcome["error"] = st.error
                else:
                    outcome["ok"] = err is None
            except Exception as exc:
                outcome["error"] = str(exc)

        cap = state["capture"]
        if cap is not None:
            try:
                cap.close()
            except Exception:
                pass

        if err is not None:
            outcome["error"] = err

        GLib.timeout_add(150, lambda: (app_obj.quit(), False)[1])

    def _on_activate(_gtk_app: Gtk.Application) -> None:
        if state["started"]:
            return
        state["started"] = True

        # Wait briefly for FloorPlanApp.do_activate to finish constructing window & canvas
        def _begin_recording_when_ready() -> bool:
            win = getattr(app, "window", None)
            canvas = getattr(app, "canvas", None)
            if win is None or canvas is None:
                return True

            # Register DemoStudioPlugin directly so no user-plugin symlink version drift occurs
            if getattr(app, "_demo_studio_plugin_instance", None) is None and getattr(app, "plugin_context", None) is not None:
                plg = DemoStudioPlugin()
                plg.register(app.plugin_context)
                app._demo_studio_plugin_instance = plg

            # Cleanly size window to exact target resolution (no portal prompt)
            try:
                if hasattr(win, "unmaximize"):
                    win.unmaximize()
                if hasattr(win, "set_decorated"):
                    win.set_decorated(False)
                win.set_default_size(int(args.width), int(args.height))
                win.set_size_request(int(args.width), int(args.height))
                child = win.get_child() if hasattr(win, "get_child") else None
                if child is not None and hasattr(child, "set_size_request"):
                    child.set_size_request(int(args.width), int(args.height))
                win.present()
            except Exception as exc:
                print(f"Warning: window sizing warning: {exc}", file=sys.stderr)

            def _start_capture_and_scenario() -> bool:
                try:
                    # Capture exact window contents via GTK4 + compositor overlays
                    cap = GtkWindowFrameCapture(app)
                    rec = ScreenRecorderController(
                        cap,
                        max_catchup_frames=60,
                        encoder_factory=lambda cfg: FFmpegVideoEncoder(cfg, max_queue_frames=64),
                    )
                    state["capture"] = cap
                    state["recorder"] = rec

                    rec_cfg = RecordingConfig(
                        output_path=output_path,
                        resolution=(int(args.width), int(args.height)),
                        fps=int(args.fps),
                        codec="h264",
                        quality=str(args.quality),
                    )
                    rec.start(rec_cfg)
                    print(
                        f"[auto_record] Recording started: {output_path} "
                        f"({args.width}x{args.height} @ {args.fps}fps, core_only={core_only})"
                    )

                    demo_cfg = DemoReplayConfig(
                        start_delay_sec=0.0,
                        show_virtual_cursor=True,
                        show_snap_badges=True,
                        show_canvas_status_pill=False,
                        timing_export_path=timings_path,
                    )

                    def _on_done(_records: Any) -> None:
                        print("[auto_record] Scenario completed — holding tail frame...")
                        GLib.timeout_add(600, lambda: (_finalize(app), False)[1])

                    ctrl = DemoReplayController(
                        app,
                        scenario_id=scenario.scenario_id,
                        speed=float(args.speed),
                        exit_on_finish=False,
                        config=demo_cfg,
                        on_finished=_on_done,
                    )
                    state["controller"] = ctrl
                    ctrl.start()

                    # Optional smoke-test cap
                    if args.max_seconds and float(args.max_seconds) > 0.0:
                        cap_ms = int(float(args.max_seconds) * 1000.0)
                        GLib.timeout_add(cap_ms, lambda: (_finalize(app), False)[1])

                    # Safety watchdog so unattended run never hangs indefinitely
                    max_watch = max(120.0, float(scenario.default_target_sec) * 3.0 + 180.0)
                    GLib.timeout_add(
                        int(max_watch * 1000.0),
                        lambda: (_finalize(app, err="Watchdog timeout exceeded"), False)[1],
                    )
                except Exception as exc:
                    import traceback

                    traceback.print_exc()
                    _finalize(app, err=str(exc))
                return False

            GLib.timeout_add(700, _start_capture_and_scenario)
            return False

        GLib.timeout_add(200, _begin_recording_when_ready)

    app.connect("activate", _on_activate)

    try:
        app.run([])
    finally:
        es_config.save_config = orig_save_config
        es_config.load_config = orig_load_config
        restore_plugins()
        if settings_backup is not None:
            try:
                settings_file.write_bytes(settings_backup)
            except OSError:
                pass

    if not outcome["ok"]:
        print(f"[auto_record] FAILED: {outcome['error']}", file=sys.stderr)
        return 1

    try:
        meta = verify_recorded_video(
            output_path,
            expected_width=int(args.width),
            expected_height=int(args.height),
        )
        print(f"[auto_record] Verified OK: {json.dumps(meta)}")
        print(f"[auto_record] Timings exported: {timings_path}")
        return 0
    except Exception as exc:
        print(f"[auto_record] Verification FAILED: {exc}", file=sys.stderr)
        return 1


def main(argv: Sequence[str] | None = None) -> None:
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    raise SystemExit(run_auto_record(args))


if __name__ == "__main__":
    main()

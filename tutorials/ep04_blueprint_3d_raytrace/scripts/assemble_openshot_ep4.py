#!/usr/bin/env python3
"""Plan timeline edits, build ep04.osp, and export ep04_final.mp4 via OpenShot CLI.

Usage::

    python3 assemble_openshot_ep4.py --mode plan
    python3 assemble_openshot_ep4.py --mode assemble
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import subprocess
import sys
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
EP_DIR = SCRIPT_DIR.parent
RAW_DIR = EP_DIR / "raw"
ASSETS_DIR = EP_DIR / "assets"

RAW_VIDEO = RAW_DIR / "ep04_raw.mp4"
RAW_TIMINGS = RAW_DIR / "ep04_raw_timings.json"
EDIT_PLAN_PATH = RAW_DIR / "ep04_edit_plan.json"

TITLE_CARD = ASSETS_DIR / "ep04_title_card.png"
END_CARD = ASSETS_DIR / "ep04_end_card.png"
RT_INTERIOR = ASSETS_DIR / "raytrace_final_interior.png"
RT_EXTERIOR = ASSETS_DIR / "raytrace_final_exterior.png"
COMPARE_CARD = ASSETS_DIR / "opengl_vs_raytrace_card.png"
VOICEOVER_WAV = ASSETS_DIR / "ep04_voiceover.wav"
PIANO_WAV = ASSETS_DIR / "bg_piano_loop.wav"

OSP_OUT = EP_DIR / "ep04.osp"
FINAL_MP4 = EP_DIR / "ep04_final.mp4"

OPENSHOT = "/snap/bin/openshot-qt"
PROFILE_ID = "builtin:01920x1080p0060_16-09"
EXPORT_PRESET = "builtin:youtube_HD"


def _probe_duration(path: Path) -> float:
    proc = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "default=noprint_wrappers=1:nokey=1",
            str(path),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    return float((proc.stdout or "0").strip())


def _os_cli(session_id: str | None, *args: str, timeout: int = 120) -> dict[str, Any]:
    cmd = [OPENSHOT, "--cli"]
    if session_id:
        cmd += ["--session", session_id]
    cmd += list(args)
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)
    stdout = (proc.stdout or "").strip()
    if proc.returncode != 0:
        raise RuntimeError(
            f"openshot-cli failed ({proc.returncode}): {' '.join(args)}\n"
            f"STDOUT: {stdout}\nSTDERR: {proc.stderr.strip()}"
        )
    for line in reversed(stdout.splitlines()):
        s = line.strip()
        if s.startswith("{"):
            data = json.loads(s)
            if not data.get("ok", True):
                raise RuntimeError(f"openshot-cli returned error: {data}")
            return data
    if stdout.startswith("{"):
        data = json.loads(stdout)
        if not data.get("ok", True):
            raise RuntimeError(f"openshot-cli returned error: {data}")
        return data
    return {"ok": True, "raw": stdout}


def _data(res: dict[str, Any]) -> dict[str, Any]:
    r = res.get("result") or {}
    if isinstance(r, dict) and isinstance(r.get("data"), dict):
        return r["data"]
    return r if isinstance(r, dict) else {}


def build_edit_plan(raw_timings_path: Path, raw_video_path: Path) -> dict[str, Any]:
    """Build exact trimmed/speed-adjusted segment, still overlay, lower-third & narration plan."""
    timings = json.loads(raw_timings_path.read_text(encoding="utf-8"))
    raw_dur = _probe_duration(raw_video_path)
    phases = timings.get("phases", [])

    def _phase_span(substr: str) -> tuple[float, float]:
        for p in phases:
            if substr.lower() in str(p.get("label", "")).lower():
                return (float(p["start_sec"]), min(raw_dur, float(p["end_sec"])))
        raise RuntimeError(f"Phase matching '{substr}' not found in {raw_timings_path}")

    p1_s, p1_e = _phase_span("Hook:")
    p2_s, p2_e = _phase_span("Blueprint Import")
    p3_s, p3_e = _phase_span("Split 2D/3D")
    p4_s, p4_e = _phase_span("Project Summary")
    p5_s, p5_e = _phase_span("Native Rust Raytracer")

    p2_len = p2_e - p2_s
    # Speed up repetitive blueprint wall tracing slightly (1.5x).
    # Keep straightening, calibration, walkthroughs, summary, and PhotoRenderDialog at 1.0x!
    p2_trace_s = p2_s + p2_len * 0.72
    p2_trace_e = p2_s + p2_len * 0.90

    # Dynamic split of Phase 5 (Native Rust Raytracer):
    # - first ~12.7s (capped safely): sun sweep + PhotoRenderDialog config + click Render (1.0x)
    # - progressive raytrace tile refinement: speed up only when the capture is long (3.2x for >28s, else 1.0x)
    # - final ~0.5s: Save Image confirmation (1.0x)
    p5_len = p5_e - p5_s
    p5_render_start = min(p5_e - 1.0, p5_s + min(12.7, p5_len * 0.50))
    p5_save_start = min(p5_e - 0.5, p5_s + 45.7) if p5_len > 30.0 else (p5_e - 0.5)
    p5_render_speed = 3.2 if (p5_save_start - p5_render_start) > 18.0 else 1.0

    raw_segments = [
        {"label": "Opener Hook (2D -> Live 3D Cutaway)", "start": p1_s, "end": p1_e, "speed": 1.0},
        {"label": "Blueprint Import, Straighten & Calibrate (1x)", "start": p2_s, "end": p2_trace_s, "speed": 1.0},
        {"label": "Blueprint Wall Tracing (1.5x)", "start": p2_trace_s, "end": p2_trace_e, "speed": 1.5},
        {"label": "Blueprint Finish (1x)", "start": p2_trace_e, "end": p2_e, "speed": 1.0},
        {"label": "Split 2D/3D, Dollhouse Orbit, Walkthrough & Sync (1x)", "start": p3_s, "end": p3_e, "speed": 1.0},
        {"label": "Project Summary Panel (1x)", "start": p4_s, "end": p4_e, "speed": 1.0},
        {"label": "Sun Angle & PhotoRender Config (1x)", "start": p5_s, "end": p5_render_start, "speed": 1.0},
        {"label": f"Live Progressive Raytrace Pass ({p5_render_speed:.1f}x)", "start": p5_render_start, "end": p5_save_start, "speed": p5_render_speed},
        {"label": "Save Rendered Image (1x)", "start": p5_save_start, "end": min(raw_dur, p5_e), "speed": 1.0},
    ]

    segments: list[dict[str, Any]] = []
    cursor = 0.0
    for seg in raw_segments:
        s = max(0.0, min(raw_dur, float(seg["start"])))
        e = max(s + 0.2, min(raw_dur, float(seg["end"])))
        spd = float(seg["speed"])
        tl_dur = (e - s) / spd
        segments.append(
            {
                "label": seg["label"],
                "src_start": round(s, 3),
                "src_end": round(e, 3),
                "speed": spd,
                "tl_start": round(cursor, 3),
                "tl_end": round(cursor + tl_dur, 3),
                "tl_dur": round(tl_dur, 3),
            }
        )
        cursor += tl_dur

    def _tl_start(idx: int) -> float:
        return segments[idx]["tl_start"]

    def _tl_end(idx: int) -> float:
        return segments[idx]["tl_end"]

    # Non-overlapping sequence on overlay layer:
    # Title Card (0.0..6.0s) -> Hook Raytrace Reveal (6.5..12.2s)
    hook_rt_start = round(max(6.4, _tl_end(0) - 5.6), 3)
    hook_rt_dur = round(max(4.0, _tl_end(0) - hook_rt_start - 0.1), 3)

    # After live Save Image confirmation:
    # raytrace_final_interior (5.2s) -> raytrace_final_exterior (4.4s) -> opengl_vs_raytrace_card (4.2s) -> end_card (11.0s)
    rt_int_start = round(_tl_end(8) - 0.2, 3)
    rt_int_dur = 5.2
    rt_ext_start = round(rt_int_start + rt_int_dur + 0.05, 3)
    rt_ext_dur = 4.4
    compare_start = round(rt_ext_start + rt_ext_dur + 0.05, 3)
    compare_dur = 4.2

    end_card_start = round(compare_start + compare_dur + 0.05, 3)
    end_card_dur = 11.0
    total_timeline_sec = round(end_card_start + end_card_dur, 3)

    lower_thirds = [
        {"file": "lt_01_blueprint_straighten.png", "title": "Blueprint Tracing", "start_sec": round(_tl_start(1) + 0.6, 2), "duration_sec": 4.8},
        {"file": "lt_02_split_walkthrough.png", "title": "Split 2D/3D & Walkthroughs", "start_sec": round(_tl_start(4) + 0.6, 2), "duration_sec": 4.8},
        {"file": "lt_03_summary_panel.png", "title": "Summary Panel", "start_sec": round(_tl_start(5) + 0.5, 2), "duration_sec": 4.2},
        {"file": "lt_04_native_raytracer.png", "title": "Native Rust Raytracer", "start_sec": round(_tl_start(6) + 0.6, 2), "duration_sec": 4.8},
    ]

    stills = [
        {"file": "raytrace_final_interior.png", "title": "Hook Raytrace Reveal", "start_sec": hook_rt_start, "duration_sec": hook_rt_dur, "fade_in": 0.9, "fade_out": 0.5},
        {"file": "raytrace_final_interior.png", "title": "Final Raytrace — Interior Cutaway", "start_sec": rt_int_start, "duration_sec": rt_int_dur, "fade_in": 0.7, "fade_out": 0.4},
        {"file": "raytrace_final_exterior.png", "title": "Final Raytrace — Exterior Golden Hour", "start_sec": rt_ext_start, "duration_sec": rt_ext_dur, "fade_in": 0.5, "fade_out": 0.4},
        {"file": "opengl_vs_raytrace_card.png", "title": "OpenGL vs Native Rust Raytracer", "start_sec": compare_start, "duration_sec": compare_dur, "fade_in": 0.4, "fade_out": 0.4},
    ]

    voiceover_cues = [
        {
            "start_sec": round(max(0.7, _tl_start(0) + 0.7), 2),
            "text": (
                "Welcome back to EstiSketch! In Episode 4, we'll straighten a tilted blueprint, "
                "walk through live 3D, and render photorealistic images with our native Rust raytracer."
            ),
        },
        {
            "start_sec": round(_tl_start(1) + 0.6, 2),
            "text": (
                "Import your tilted blueprint right from the Layers panel. Click Straighten, "
                "drag the four corner handles onto the sheet crosshairs, and hit Apply to level it flat."
            ),
        },
        {
            "start_sec": round(_tl_start(1) + 15.8, 2),
            "text": (
                "Now click Calibrate, mark the twenty-four foot exterior wall, enter twenty-four feet, "
                "and trace crisp walls straight over the scan."
            ),
        },
        {
            "start_sec": round(_tl_start(4) + 0.6, 2),
            "text": (
                "Switch to Split 2D and 3D view. In Dollhouse orbit mode, you can inspect the curved "
                "sunroom and every interior room at once."
            ),
        },
        {
            "start_sec": round(_tl_start(4) + 10.6, 2),
            "text": (
                "Click Walk to enter first-person mode with full roofs and ceilings, gliding straight "
                "through the great room into the curved bay sunroom."
            ),
        },
        {
            "start_sec": round(_tl_start(4) + 25.0, 2),
            "text": (
                "Since 2D and 3D stay live-synced, swapping the great room floor to herringbone "
                "updates instantly on the right."
            ),
        },
        {
            "start_sec": round(_tl_start(5) + 0.5, 2),
            "text": (
                "Open Project Summary anytime for live room square footage, wall lengths, and counts."
            ),
        },
        {
            "start_sec": round(_tl_start(6) + 0.6, 2),
            "text": (
                "Finally, dial in daylight, open Render from the 3D toolbar, choose 720p HD, "
                "128 samples, and ACES Filmic tone mapping, then click Render to watch the native "
                "Rust path tracer progressively refine every tile."
            ),
        },
        {
            "start_sec": round(rt_int_start + 0.4, 2),
            "text": (
                "Here are the finished 128-sample renders—interior cutaway and golden-hour exterior—"
                "compared directly against the real-time OpenGL viewport."
            ),
        },
        {
            "start_sec": round(end_card_start + 0.6, 2),
            "text": (
                "Thanks for watching! Next in Episode 5: exporting, Blender GLB workflows, "
                "MCP automation, and custom add-ons. Subscribe so you don't miss it."
            ),
        },
    ]

    duck_keyframes = [
        {"t": 0.0, "v": 0.25},
        {"t": 0.9, "v": 0.11},
        {"t": round(max(1.5, rt_int_start - 0.6), 2), "v": 0.11},
        {"t": round(rt_int_start, 2), "v": 0.16},
        {"t": round(end_card_start, 2), "v": 0.24},
        {"t": round(max(end_card_start + 1.0, total_timeline_sec - 3.6), 2), "v": 0.26},
        {"t": round(total_timeline_sec, 2), "v": 0.0},
    ]

    return {
        "raw_video": str(raw_video_path),
        "raw_duration_sec": round(raw_dur, 3),
        "total_timeline_sec": total_timeline_sec,
        "end_card_start_sec": end_card_start,
        "end_card_duration_sec": end_card_dur,
        "title_card_duration_sec": 6.0,
        "segments": segments,
        "stills": stills,
        "lower_thirds": lower_thirds,
        "voiceover_cues": voiceover_cues,
        "music_duck_keyframes": duck_keyframes,
    }


def assemble_and_export(plan: dict[str, Any]) -> None:
    for p in (RAW_VIDEO, TITLE_CARD, END_CARD, RT_INTERIOR, RT_EXTERIOR, COMPARE_CARD, VOICEOVER_WAV, PIANO_WAV):
        if not p.is_file():
            raise FileNotFoundError(f"Required input asset missing: {p}")
    for lt in plan.get("lower_thirds", []):
        lt_path = ASSETS_DIR / lt["file"]
        if not lt_path.is_file():
            raise FileNotFoundError(f"Lower-third asset missing: {lt_path}")

    if FINAL_MP4.exists():
        FINAL_MP4.unlink()

    start_res = _os_cli(None, "session", "start")
    sdata = _data(start_res)
    session_id = str(
        sdata.get("id")
        or sdata.get("session_id")
        or (start_res.get("result") or {}).get("id")
        or (start_res.get("result") or {}).get("session_id")
        or ""
    )
    if not session_id:
        raise RuntimeError(f"Failed to read OpenShot session ID: {start_res}")
    print(f"[openshot] Started headless session: {session_id}")
    saved = False

    try:
        _os_cli(session_id, "project", "profile", "set", PROFILE_ID)
        proj = _data(_os_cli(session_id, "project", "get"))
        layers = sorted(proj.get("layers", []), key=lambda l: int(l.get("number", 0)))
        if len(layers) < 4:
            raise RuntimeError(f"Expected >=4 default layers in OpenShot, got {len(layers)}")

        layer_music = str(layers[0]["number"])
        layer_vo = str(layers[1]["number"])
        layer_video = str(layers[2]["number"])
        layer_overlay = str(layers[3]["number"])

        def _imp(path: Path) -> str:
            res = _os_cli(session_id, "file", "import", str(path))
            r = _data(res)
            fid = r.get("id") or (r.get("file") or {}).get("id")
            if not fid:
                raise RuntimeError(f"Failed to import {path}: {res}")
            return str(fid)

        def _clip_id(res: dict[str, Any]) -> str:
            d = _data(res)
            cid = d.get("id") or (d.get("clip") or {}).get("id")
            if not cid:
                raise RuntimeError(f"Failed to extract clip ID: {res}")
            return str(cid)

        f_raw = _imp(RAW_VIDEO)
        f_title = _imp(TITLE_CARD)
        f_end = _imp(END_CARD)
        f_vo = _imp(VOICEOVER_WAV)
        f_piano = _imp(PIANO_WAV)

        raw_src_dur = float(plan.get("raw_duration_sec") or _probe_duration(RAW_VIDEO))
        for seg in plan["segments"]:
            safe_end = min(float(seg["src_end"]), max(float(seg["src_start"]) + 0.1, raw_src_dur - 0.06))
            cid = _clip_id(
                _os_cli(
                    session_id,
                    "clip",
                    "add",
                    f_raw,
                    "--layer",
                    layer_video,
                    "--position",
                    f"{seg['tl_start']:.3f}",
                    "--start",
                    f"{seg['src_start']:.3f}",
                    "--end",
                    f"{safe_end:.3f}",
                    "--volume",
                    "0",
                )
            )
            if abs(float(seg["speed"]) - 1.0) > 1e-3:
                _os_cli(session_id, "clip", "speed", cid, "--mode", "forward", "--factor", f"{seg['speed']:.3f}")
            _os_cli(session_id, "clip", "set", cid, "--json", json.dumps({"title": seg["label"]}))
            print(
                f"[openshot] Video clip '{seg['label']}': "
                f"src [{seg['src_start']:.2f}-{seg['src_end']:.2f}] @ {seg['speed']}x -> tl {seg['tl_start']:.2f}s"
            )

        # Raytrace stills & OpenGL-vs-Raytrace comparison card on overlay layer (layer 3)
        still_ids: dict[str, str] = {}
        for st in plan.get("stills", []):
            fn = st["file"]
            if fn not in still_ids:
                still_ids[fn] = _imp(ASSETS_DIR / fn)
            cid_st = _clip_id(
                _os_cli(
                    session_id,
                    "clip",
                    "add",
                    still_ids[fn],
                    "--layer",
                    layer_overlay,
                    "--position",
                    f"{float(st['start_sec']):.3f}",
                    "--start",
                    "0",
                    "--end",
                    f"{float(st['duration_sec']):.3f}",
                )
            )
            _os_cli(
                session_id,
                "clip",
                "fade",
                cid_st,
                "--property",
                "alpha",
                "--in",
                f"{float(st.get('fade_in', 0.6)):.2f}",
                "--out",
                f"{float(st.get('fade_out', 0.6)):.2f}",
                "--value",
                "1.0",
            )
            _os_cli(session_id, "clip", "set", cid_st, "--json", json.dumps({"title": st["title"]}))

        # Title card overlay on top of opener
        title_dur = float(plan["title_card_duration_sec"])
        c_title = _clip_id(
            _os_cli(
                session_id,
                "clip",
                "add",
                f_title,
                "--layer",
                layer_overlay,
                "--position",
                "0",
                "--start",
                "0",
                "--end",
                f"{title_dur:.3f}",
            )
        )
        _os_cli(
            session_id,
            "clip",
            "fade",
            c_title,
            "--property",
            "alpha",
            "--in",
            "0.7",
            "--out",
            "1.0",
            "--value",
            "0.93",
        )
        _os_cli(session_id, "clip", "set", c_title, "--json", json.dumps({"title": "Title Card Overlay"}))

        # Chapter lower-thirds
        for lt in plan.get("lower_thirds", []):
            f_lt = _imp(ASSETS_DIR / lt["file"])
            c_lt = _clip_id(
                _os_cli(
                    session_id,
                    "clip",
                    "add",
                    f_lt,
                    "--layer",
                    layer_overlay,
                    "--position",
                    f"{float(lt['start_sec']):.3f}",
                    "--start",
                    "0",
                    "--end",
                    f"{float(lt['duration_sec']):.3f}",
                )
            )
            _os_cli(
                session_id,
                "clip",
                "fade",
                c_lt,
                "--property",
                "alpha",
                "--in",
                "0.45",
                "--out",
                "0.55",
                "--value",
                "1.0",
            )
            _os_cli(session_id, "clip", "set", c_lt, "--json", json.dumps({"title": f"Lower-Third: {lt['title']}"}))

        # End card outro
        end_start = float(plan["end_card_start_sec"])
        end_dur = float(plan["end_card_duration_sec"])
        c_end = _clip_id(
            _os_cli(
                session_id,
                "clip",
                "add",
                f_end,
                "--layer",
                layer_overlay,
                "--position",
                f"{end_start:.3f}",
                "--start",
                "0",
                "--end",
                f"{end_dur:.3f}",
            )
        )
        _os_cli(
            session_id,
            "clip",
            "fade",
            c_end,
            "--property",
            "alpha",
            "--in",
            "0.8",
            "--out",
            "0.0",
            "--value",
            "1.0",
        )
        _os_cli(session_id, "clip", "set", c_end, "--json", json.dumps({"title": "End Card (Ep 5 Teaser)"}))

        # Voiceover track
        total_sec = float(plan["total_timeline_sec"])
        c_vo = _clip_id(
            _os_cli(
                session_id,
                "clip",
                "add",
                f_vo,
                "--layer",
                layer_vo,
                "--position",
                "0",
                "--audio-only",
                "--volume",
                "1.0",
            )
        )
        _os_cli(session_id, "clip", "set", c_vo, "--json", json.dumps({"title": "Episode 4 Voiceover"}))

        # Tiled piano loop with ducking keyframes
        piano_dur = _probe_duration(PIANO_WAV)
        tile_pos = 0.0
        tile_idx = 0
        kfs = list(plan["music_duck_keyframes"])

        def _vol_at(t_sec: float) -> float:
            if t_sec <= kfs[0]["t"]:
                return float(kfs[0]["v"])
            if t_sec >= kfs[-1]["t"]:
                return float(kfs[-1]["v"])
            for i in range(len(kfs) - 1):
                t0, v0 = float(kfs[i]["t"]), float(kfs[i]["v"])
                t1, v1 = float(kfs[i + 1]["t"]), float(kfs[i + 1]["v"])
                if t0 <= t_sec <= t1:
                    u = 0.0 if t1 <= t0 else (t_sec - t0) / (t1 - t0)
                    return v0 + (v1 - v0) * u
            return 0.11

        while tile_pos < total_sec - 0.05:
            tile_len = min(piano_dur - 0.05, total_sec - tile_pos)
            tile_end = tile_pos + tile_len
            c_music = _clip_id(
                _os_cli(
                    session_id,
                    "clip",
                    "add",
                    f_piano,
                    "--layer",
                    layer_music,
                    "--position",
                    f"{tile_pos:.3f}",
                    "--start",
                    "0",
                    "--end",
                    f"{tile_len:.3f}",
                    "--audio-only",
                    "--volume",
                    f"{_vol_at(tile_pos):.3f}",
                )
            )
            _os_cli(
                session_id,
                "clip",
                "set",
                c_music,
                "--json",
                json.dumps({"title": f"Background Piano ({tile_idx + 1})"}),
            )
            pts: list[tuple[float, float]] = [(tile_pos, _vol_at(tile_pos))]
            for kf in kfs:
                kt = float(kf["t"])
                if tile_pos + 0.05 < kt < tile_end - 0.05:
                    pts.append((kt, float(kf["v"])))
            pts.append((tile_end, _vol_at(tile_end)))
            for kt, kv in pts:
                _os_cli(
                    session_id,
                    "clip",
                    "keyframe",
                    "set",
                    c_music,
                    "--property",
                    "volume",
                    "--space",
                    "timeline",
                    "--unit",
                    "seconds",
                    "--at",
                    f"{kt:.3f}",
                    "--value",
                    f"{kv:.3f}",
                    "--interpolation",
                    "linear",
                )
            tile_pos += tile_len
            tile_idx += 1

        OSP_OUT.parent.mkdir(parents=True, exist_ok=True)
        _os_cli(session_id, "project", "save", str(OSP_OUT), "--overwrite")
        saved = True
        print(f"[openshot] Saved project: {OSP_OUT}")

        exp_res = _os_cli(
            session_id,
            "export",
            "start",
            str(FINAL_MP4),
            "--preset",
            EXPORT_PRESET,
            "--profile",
            PROFILE_ID,
            "--quality",
            "high",
            "--encoder",
            "software",
            "--wait",
            "--wait-timeout",
            "780",
            timeout=840,
        )
        print(f"[openshot] Export finished: {json.dumps(exp_res.get('result', {}))[:400]}")
    finally:
        try:
            stop_args = ("session", "stop") if saved else ("session", "stop", "--discard")
            _os_cli(session_id, *stop_args)
            print(f"[openshot] Stopped headless session: {session_id}")
        except Exception as exc:
            print(f"[openshot] Warning stopping session: {exc}", file=sys.stderr)


def main() -> None:
    parser = argparse.ArgumentParser(description="Plan and assemble Episode 4 in OpenShot.")
    parser.add_argument("--mode", choices=("plan", "assemble", "all"), default="all")
    args = parser.parse_args()

    if args.mode in ("plan", "all"):
        plan = build_edit_plan(RAW_TIMINGS, RAW_VIDEO)
        EDIT_PLAN_PATH.write_text(json.dumps(plan, indent=2), encoding="utf-8")
        print(f"[plan] Wrote edit plan ({plan['total_timeline_sec']:.1f}s total): {EDIT_PLAN_PATH}")
        for seg in plan["segments"]:
            print(f"  {seg['tl_start']:6.2f}s -> {seg['tl_end']:6.2f}s ({seg['speed']:4.2f}x)  {seg['label']}")

    if args.mode in ("assemble", "all"):
        plan = json.loads(EDIT_PLAN_PATH.read_text(encoding="utf-8"))
        assemble_and_export(plan)


if __name__ == "__main__":
    main()

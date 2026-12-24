#!/usr/bin/env python3
"""Plan timeline edits, build ep01.osp, and export ep01_final.mp4 via OpenShot CLI.

Usage::

    python3 assemble_openshot.py --mode plan
    python3 assemble_openshot.py --mode assemble
"""

from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
import subprocess
import sys
import time
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
EP_DIR = SCRIPT_DIR.parent
RAW_DIR = EP_DIR / "raw"
ASSETS_DIR = EP_DIR / "assets"

RAW_VIDEO = RAW_DIR / "ep01_raw.mp4"
RAW_TIMINGS = RAW_DIR / "ep01_raw_timings.json"
EDIT_PLAN_PATH = RAW_DIR / "ep01_edit_plan.json"

TITLE_CARD = ASSETS_DIR / "ep01_title_card.png"
END_CARD = ASSETS_DIR / "ep01_end_card.png"
VOICEOVER_WAV = ASSETS_DIR / "ep01_voiceover.wav"
PIANO_WAV = ASSETS_DIR / "bg_piano_loop.wav"

OSP_OUT = EP_DIR / "ep01.osp"
FINAL_MP4 = EP_DIR / "ep01_final.mp4"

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
    # Parse last JSON object from stdout (handles any stray snap warnings)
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


def build_edit_plan(raw_timings_path: Path, raw_video_path: Path) -> dict[str, Any]:
    """Build exact trimmed/speed-adjusted video segment & narration cue plan."""
    timings = json.loads(raw_timings_path.read_text(encoding="utf-8"))
    raw_dur = _probe_duration(raw_video_path)
    phases = timings.get("phases", [])

    def _phase_span(substr: str) -> tuple[float, float]:
        for p in phases:
            if substr.lower() in str(p.get("label", "")).lower():
                return (float(p["start_sec"]), min(raw_dur, float(p["end_sec"])))
        raise RuntimeError(f"Phase matching '{substr}' not found in {raw_timings_path}")

    p1_s, p1_e = _phase_span("Hook:")
    p2_s, p2_e = _phase_span("Welcome Panel")
    p3_s, p3_e = _phase_span("Drawing Exterior Walls")
    p4_s, p4_e = _phase_span("Doors, Windows")
    p5_s, p5_e = _phase_span("Dimensions, Notes")
    p6_s, p6_e = _phase_span("Outro:")

    p3_len = p3_e - p3_s
    p4_len = p4_e - p4_s

    # Exact sub-segment split inside Phase 3 (Walls & Rooms):
    #   - Exterior walls + exact LengthInputDialog typing: 1.0x
    #   - Interior partition wall placement (repetitive): 1.75x
    #   - Auto room creation & naming in Properties Dock: 1.0x
    p3_ext_end = p3_s + p3_len * 0.32
    p3_int_end = p3_s + p3_len * 0.56

    # Exact sub-segment split inside Phase 4 (Doors, Windows & Checks):
    #   - Front door + window_door_sizes.json preset dropdown: 1.0x
    #   - Repetitive interior doors & 5 exterior windows: 1.75x
    #   - Window preset, Wall Cleanup dialog & Layout Checks dialog: 1.0x
    p4_first_door_end = p4_s + p4_len * 0.16
    p4_rep_end = p4_s + p4_len * 0.54

    raw_segments = [
        {"label": "Opener Hook (2D to 3D)", "start": p1_s, "end": p1_e, "speed": 1.0},
        {"label": "Welcome Panel & Units Setup", "start": p2_s, "end": p2_e, "speed": 1.0},
        {"label": "Exterior Walls & Exact Length Input", "start": p3_s, "end": p3_ext_end, "speed": 1.0},
        {"label": "Interior Partition Walls (1.75x)", "start": p3_ext_end, "end": p3_int_end, "speed": 1.75},
        {"label": "Automatic Rooms & Labels", "start": p3_int_end, "end": p3_e, "speed": 1.0},
        {"label": "Entry Door & Preset Sizes", "start": p4_s, "end": p4_first_door_end, "speed": 1.0},
        {"label": "Interior Doors & Windows (1.75x)", "start": p4_first_door_end, "end": p4_rep_end, "speed": 1.75},
        {"label": "Wall Cleanup & Layout Checks", "start": p4_rep_end, "end": p4_e, "speed": 1.0},
        {"label": "Dimensions & Annotations", "start": p5_s, "end": p5_e, "speed": 1.0},
        {"label": "Outro 2D Pan & 3D Flash", "start": p6_s, "end": min(raw_dur, p6_e + 0.4), "speed": 1.0},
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

    end_card_dur = 11.0
    end_card_start = cursor - 0.6  # subtle cross-dissolve overlap
    total_timeline_sec = round(end_card_start + end_card_dur, 3)

    # Conversational, grounded narration strictly about open-source EstiSketch core
    voiceover_cues = [
        {
            "start_sec": round(max(1.2, _tl_start(0) + 1.0), 2),
            "text": (
                "Welcome to EstiSketch. In this first episode, we're building a complete 2D floor plan "
                "from scratch, using only free, open-source EstiSketch core, and previewing it live in 3D."
            ),
        },
        {
            "start_sec": round(_tl_start(1) + 0.8, 2),
            "text": (
                "When you open EstiSketch, you can launch the Welcome Panel right from the menu. "
                "It gives you quick access to recent projects and bundled sample homes you can explore anytime."
            ),
        },
        {
            "start_sec": round(_tl_start(1) + 12.0, 2),
            "text": (
                "Let's start with a blank plan and check our units. In Settings, you can switch cleanly "
                "between metric meters, centimeters, millimeters, or imperial feet and inches. "
                "We'll leave it on Imperial for this build, and notice there's also a quick units switcher "
                "right down on the bottom status bar."
            ),
        },
        {
            "start_sec": round(_tl_start(2) + 0.8, 2),
            "text": (
                "Now let's grab the Draw Walls tool. Click your starting corner, move in the direction you want, "
                "and enter an exact length right into the dialog. Here we'll lay out a clean thirty-two by "
                "twenty-four foot perimeter—thirty-two across the north, twenty-four down the east, "
                "back thirty-two along the south, and twenty-four right back up to close the loop."
            ),
        },
        {
            "start_sec": round(_tl_start(3) + 0.4, 2),
            "text": (
                "Let's speed up slightly while we add the interior partition walls, snapping right to our "
                "exterior framing—and leaving one tiny gap so we can fix it automatically in a moment."
            ),
        },
        {
            "start_sec": round(_tl_start(4) + 0.8, 2),
            "text": (
                "With our walls enclosed, switch to Draw Rooms and double-click inside each space. "
                "EstiSketch detects the boundary automatically, calculates the square footage, and drops in "
                "room tags. Then we can give each room a clean name—Kitchen, Living Room, Bedroom, Bath, and Office—"
                "straight from the Properties panel."
            ),
        },
        {
            "start_sec": round(_tl_start(5) - 1.2, 2),
            "text": (
                "Next, let's place our doors and windows. Start with the Add Doors tool and click the south wall "
                "for our front entry. With the door selected, open the preset width dropdown to pick a standard "
                "thirty-six inch exterior door."
            ),
        },
        {
            "start_sec": round(_tl_start(6) + 2.4, 2),
            "text": (
                "We'll bump the speed up briefly while dropping in the remaining interior doors and exterior "
                "windows around the perimeter."
            ),
        },
        {
            "start_sec": round(_tl_start(7) + 0.8, 2),
            "text": (
                "You can dial in any window width using the same preset dropdown. Now let's run two essential "
                "tools from the Tools menu. First, Clean Up and Heal Walls finds that tiny near-miss gap we left "
                "at the bath partition and heals it in a single click. Second, Check Architectural Layout scans "
                "the plan for clearances and common layout issues."
            ),
        },
        {
            "start_sec": round(_tl_start(8) + 0.8, 2),
            "text": (
                "To make the drawing ready to share, open the Annotation flyout on the toolbar. "
                "A continuous Dimension Chain lays out the exterior wall runs in seconds, and individual "
                "dimension lines measure interior rooms. You can also drop in a text note for the plan title "
                "and attach a leader callout pointing directly to our three-foot entry door."
            ),
        },
        {
            "start_sec": round(_tl_start(9) + 0.8, 2),
            "text": (
                "Let's take a quick pan across our finished, dimensioned 2D floor plan—clean rooms, "
                "preset openings, healed walls, and crisp callouts. And with one click on 3D, "
                "the entire plan we just drafted comes to life in real time."
            ),
        },
        {
            "start_sec": round(end_card_start + 0.6, 2),
            "text": (
                "Thanks for watching! In Episode 2, we'll tackle multi-story homes, stairs, roofs, and framing. "
                "Subscribe so you don't miss it."
            ),
        },
    ]

    # Gentle piano ducking keyframes (in timeline seconds)
    duck_keyframes = [
        {"t": 0.0, "v": 0.28},
        {"t": 0.9, "v": 0.12},
        {"t": round(max(1.5, _tl_end(9) - 1.5), 2), "v": 0.12},
        {"t": round(end_card_start, 2), "v": 0.24},
        {"t": round(max(end_card_start + 1.0, total_timeline_sec - 3.8), 2), "v": 0.26},
        {"t": round(total_timeline_sec, 2), "v": 0.0},
    ]

    return {
        "raw_video": str(raw_video_path),
        "raw_duration_sec": round(raw_dur, 3),
        "total_timeline_sec": total_timeline_sec,
        "end_card_start_sec": round(end_card_start, 3),
        "end_card_duration_sec": end_card_dur,
        "title_card_duration_sec": 7.5,
        "segments": segments,
        "voiceover_cues": voiceover_cues,
        "music_duck_keyframes": duck_keyframes,
    }


def _data(res: dict[str, Any]) -> dict[str, Any]:
    r = res.get("result") or {}
    if isinstance(r, dict) and isinstance(r.get("data"), dict):
        return r["data"]
    return r if isinstance(r, dict) else {}


def assemble_and_export(plan: dict[str, Any]) -> None:
    """Create ep01.osp and export ep01_final.mp4 using headless OpenShot CLI."""
    for p in (RAW_VIDEO, TITLE_CARD, END_CARD, VOICEOVER_WAV, PIANO_WAV):
        if not p.is_file():
            raise FileNotFoundError(f"Required input asset missing: {p}")

    # Remove stale final mp4 so export never refuses to overwrite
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
        # 1. Set FHD 1080p 60 fps profile
        _os_cli(session_id, "project", "profile", "set", PROFILE_ID)
        proj = _data(_os_cli(session_id, "project", "get"))
        layers = sorted(proj.get("layers", []), key=lambda l: int(l.get("number", 0)))
        if len(layers) < 4:
            raise RuntimeError(f"Expected >=4 default layers in OpenShot, got {len(layers)}")

        layer_music = str(layers[0]["number"])
        layer_vo = str(layers[1]["number"])
        layer_video = str(layers[2]["number"])
        layer_overlay = str(layers[3]["number"])
        print(f"[openshot] Using layers music={layer_music}, vo={layer_vo}, video={layer_video}, overlay={layer_overlay}")

        # 2. Import all assets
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

        # 3. Place sequential main video clips (with 1.75x speed on repetitive segments)
        raw_src_dur = float(plan.get("raw_duration_sec") or _probe_duration(RAW_VIDEO))
        for seg in plan["segments"]:
            safe_end = min(float(seg["src_end"]), max(float(seg["src_start"]) + 0.1, raw_src_dur - 0.06))
            res = _os_cli(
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
            cid = _clip_id(res)
            if abs(float(seg["speed"]) - 1.0) > 1e-3:
                _os_cli(
                    session_id,
                    "clip",
                    "speed",
                    cid,
                    "--mode",
                    "forward",
                    "--factor",
                    f"{seg['speed']:.3f}",
                )
            _os_cli(session_id, "clip", "set", cid, "--json", json.dumps({"title": seg["label"]}))
            print(
                f"[openshot] Video clip '{seg['label']}': "
                f"src [{seg['src_start']:.2f}-{seg['src_end']:.2f}] @ {seg['speed']}x -> tl {seg['tl_start']:.2f}s"
            )

        # 4. Title card overlay on opener (0:00 -> 0:07.5, smooth fade in/out over 2D->3D hook)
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
            "1.1",
            "--value",
            "0.94",
        )
        _os_cli(session_id, "clip", "set", c_title, "--json", json.dumps({"title": "Title Card Overlay"}))

        # 5. End card outro with smooth fade-in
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
        _os_cli(session_id, "clip", "set", c_end, "--json", json.dumps({"title": "End Card (Ep 2 Teaser)"}))

        # 6. Voiceover track (clean full level)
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
        _os_cli(session_id, "clip", "set", c_vo, "--json", json.dumps({"title": "Episode 1 Voiceover"}))

        # 7. Background piano loop tiled across full timeline with ducking keyframes & fade-out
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
            return 0.12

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
            # Collect exact keyframes covering this tile (including start & end interpolated)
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

        # 8. Save editable OpenShot project (.osp)
        OSP_OUT.parent.mkdir(parents=True, exist_ok=True)
        _os_cli(session_id, "project", "save", str(OSP_OUT), "--overwrite")
        saved = True
        print(f"[openshot] Saved project: {OSP_OUT}")

        # 9. Export final 1080p 60fps H.264/AAC MP4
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
            "600",
            timeout=660,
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
    parser = argparse.ArgumentParser(description="Plan and assemble Episode 1 in OpenShot.")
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

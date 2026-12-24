#!/usr/bin/env python3
"""Plan timeline edits, build ep02.osp, and export ep02_final.mp4 via OpenShot CLI.

Usage::

    python3 assemble_openshot_ep2.py --mode plan
    python3 assemble_openshot_ep2.py --mode assemble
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

RAW_VIDEO = RAW_DIR / "ep02_raw.mp4"
RAW_TIMINGS = RAW_DIR / "ep02_raw_timings.json"
EDIT_PLAN_PATH = RAW_DIR / "ep02_edit_plan.json"

TITLE_CARD = ASSETS_DIR / "ep02_title_card.png"
END_CARD = ASSETS_DIR / "ep02_end_card.png"
VOICEOVER_WAV = ASSETS_DIR / "ep02_voiceover.wav"
PIANO_WAV = ASSETS_DIR / "bg_piano_loop.wav"

OSP_OUT = EP_DIR / "ep02.osp"
FINAL_MP4 = EP_DIR / "ep02_final.mp4"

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
    """Build exact trimmed/speed-adjusted video segment, lower-third & narration plan."""
    timings = json.loads(raw_timings_path.read_text(encoding="utf-8"))
    raw_dur = _probe_duration(raw_video_path)
    phases = timings.get("phases", [])

    def _phase_span(substr: str) -> tuple[float, float]:
        for p in phases:
            if substr.lower() in str(p.get("label", "")).lower():
                return (float(p["start_sec"]), min(raw_dur, float(p["end_sec"])))
        raise RuntimeError(f"Phase matching '{substr}' not found in {raw_timings_path}")

    p1_s, p1_e = _phase_span("Hook:")
    p2_s, p2_e = _phase_span("Layers & Levels")
    p3_s, p3_e = _phase_span("Floor Openings")
    p4_s, p4_e = _phase_span("Stairs, Winders")
    p5_s, p5_e = _phase_span("Structural Columns")
    p6_s, p6_e = _phase_span("Roof Lines")

    p4_len = p4_e - p4_s
    p5_len = p5_e - p5_s

    # Speed up repetitive railing & porch slab drawing slightly (1.6x–1.75x)
    # Keep all property panels, menus, dialogs, and 3D reveals at 1.0x.
    p4_rail_start = p4_s + p4_len * 0.50
    p4_rail_end = p4_s + p4_len * 0.65

    p5_slab_start = p5_s + p5_len * 0.05
    p5_slab_end = p5_s + p5_len * 0.16

    raw_segments = [
        {"label": "Opener Hook (2-Story Split 2D/3D)", "start": p1_s, "end": p1_e, "speed": 1.0},
        {"label": "Layers & Levels Organization", "start": p2_s, "end": p2_e, "speed": 1.0},
        {"label": "Floor Openings & 3D Cutaway", "start": p3_s, "end": p3_e, "speed": 1.0},
        {"label": "Stairs & Winder Geometry", "start": p4_s, "end": p4_rail_start, "speed": 1.0},
        {"label": "Guardrail Run (1.6x)", "start": p4_rail_start, "end": p4_rail_end, "speed": 1.6},
        {"label": "Railing Properties & 3D Cutaway", "start": p4_rail_end, "end": p4_e, "speed": 1.0},
        {"label": "Level 1 Prep", "start": p5_s, "end": p5_slab_start, "speed": 1.0},
        {"label": "Front Porch Slab (1.75x)", "start": p5_slab_start, "end": p5_slab_end, "speed": 1.75},
        {"label": "Columns, Array Dialog, Beam & 3D", "start": p5_slab_end, "end": p5_e, "speed": 1.0},
        {"label": "Roof Lines & Cathedral Chalet B-Roll", "start": p6_s, "end": min(raw_dur, p6_e + 0.4), "speed": 1.0},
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
    end_card_start = cursor - 0.6
    total_timeline_sec = round(end_card_start + end_card_dur, 3)

    lower_thirds = [
        {"file": "lt_01_layers_levels.png", "title": "Layers & Levels", "start_sec": round(_tl_start(1) + 0.6, 2), "duration_sec": 4.6},
        {"file": "lt_02_floor_openings.png", "title": "Floor Openings", "start_sec": round(_tl_start(2) + 0.6, 2), "duration_sec": 4.6},
        {"file": "lt_03_stairs_railings.png", "title": "Stairs & Railings", "start_sec": round(_tl_start(3) + 0.6, 2), "duration_sec": 4.8},
        {"file": "lt_04_columns_beams.png", "title": "Columns & Beams", "start_sec": round(_tl_start(6) + 0.6, 2), "duration_sec": 4.8},
        {"file": "lt_05_roof_lines.png", "title": "Roof Lines", "start_sec": round(_tl_start(9) + 0.6, 2), "duration_sec": 4.6},
    ]

    # Clear, practical builder-friendly narration strictly about open-source EstiSketch core
    voiceover_cues = [
        {
            "start_sec": round(max(1.2, _tl_start(0) + 1.0), 2),
            "text": (
                "Welcome back to EstiSketch. In Episode 2, we're stepping up to multi-story homes—"
                "covering floor levels, open-to-below cutouts, code-compliant stairs, guardrails, "
                "structural columns, beams, and complex roof lines."
            ),
        },
        {
            "start_sec": round(_tl_start(1) + 1.0, 2),
            "text": (
                "Keeping a two-story project clean starts in the Layers and Objects panel. "
                "Use the level switcher at the top to jump straight between Level 1 and Level 2. "
                "Click All to inspect layers across every story at once, toggle any layer's eye icon "
                "to isolate framing or partitions, and turn on Ghost Below to trace the upper floor "
                "directly over the load-bearing walls underneath."
            ),
        },
        {
            "start_sec": round(_tl_start(2) + 1.0, 2),
            "text": (
                "Next, let's cut a double-height foyer in our two-story open-foyer plan. "
                "Switch to Level 2, select Add Floor Opening, and click the four corners of the cutout "
                "right inside the Upper Gallery. Flip into split 2D and 3D view—with ceilings turned off "
                "for the interior cutaway—and you can look straight through the new floor opening into the foyer below."
            ),
        },
        {
            "start_sec": round(_tl_start(3) + 0.8, 2),
            "text": (
                "Now let's drop in our staircase on Level 1. For residential code compliance, "
                "we keep the run flush against a solid, doorless exterior wall with clear three-foot-plus "
                "landings at both top and bottom, and at least four feet of clearance from every doorway "
                "on either level."
            ),
        },
        {
            "start_sec": round(_tl_start(3) + 16.0, 2),
            "text": (
                "With the stair selected, open Stair Properties to switch to an L-shaped turn, "
                "set fourteen risers with three pie-shaped winders, and watch the IRC compliance readout update live."
            ),
        },
        {
            "start_sec": round(_tl_start(4) + 0.5, 2),
            "text": (
                "Back on Level 2, grab the Railing tool from the Structural flyout and run a guardrail "
                "right along the open edges of our foyer cutout."
            ),
        },
        {
            "start_sec": round(_tl_start(5) + 1.8, 2),
            "text": (
                "In Railing Properties, swap the style to Horizontal Cable and bump the height to forty-two inches. "
                "Jump into our 3D cutaway to verify the L-shaped winder stair and loft guardrail together."
            ),
        },
        {
            "start_sec": round(_tl_start(6) + 0.8, 2),
            "text": (
                "For structural support, let's add a front porch slab on Level 1 and set its ceiling type "
                "to None so no flat ceiling floats outside."
            ),
        },
        {
            "start_sec": round(_tl_start(8) + 0.6, 2),
            "text": (
                "Drop a single load-bearing Column right under the upper wall intersection, resize it to "
                "an eight-inch wood post, and turn on base trim and a capital. "
                "Then choose Columns Along Edge from the Structural menu and click the front porch edge. "
                "Set the mode to Number of Posts, choose five posts with base trim, and place the entire run in one click."
            ),
        },
        {
            "start_sec": round(_tl_start(8) + 27.0, 2),
            "text": (
                "Now select the Beam tool and span a structural header directly across the porch posts. "
                "In Beam Properties, classify it as a Header, switch the material to Glulam, "
                "and size the depth to eleven-and-a-quarter inches. "
                "Switch to a low exterior 3D angle to check the porch framing and roofline together."
            ),
        },
        {
            "start_sec": round(_tl_start(9) + 0.8, 2),
            "text": (
                "Finally, let's refine the roof on Level 2. Open Roof Properties to raise the pitch to an "
                "eight-twelve slope, extend the overhang to twenty-four inches, and switch to standing-seam metal. "
                "Use Draw Roof Line to sketch a manual ridge and let EstiSketch solve the roof geometry automatically."
            ),
        },
        {
            "start_sec": round(_tl_start(9) + 21.0, 2),
            "text": (
                "Here's the updated two-story metal roof—and to see how steep pitches handle vaulted spaces, "
                "take a look at the bundled Cathedral Sloped Chalet sample home in real-time 3D."
            ),
        },
        {
            "start_sec": round(end_card_start + 0.6, 2),
            "text": (
                "Thanks for watching! In Episode 3, we'll furnish interiors, design kitchens, place fixtures, "
                "and explore the 3D Asset Library. Subscribe so you don't miss it."
            ),
        },
    ]

    duck_keyframes = [
        {"t": 0.0, "v": 0.26},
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
        "lower_thirds": lower_thirds,
        "voiceover_cues": voiceover_cues,
        "music_duck_keyframes": duck_keyframes,
    }


def assemble_and_export(plan: dict[str, Any]) -> None:
    """Create ep02.osp and export ep02_final.mp4 using headless OpenShot CLI."""
    for p in (RAW_VIDEO, TITLE_CARD, END_CARD, VOICEOVER_WAV, PIANO_WAV):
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

        # Title card overlay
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

        # Chapter lower-third overlays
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
        _os_cli(session_id, "clip", "set", c_end, "--json", json.dumps({"title": "End Card (Ep 3 Teaser)"}))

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
        _os_cli(session_id, "clip", "set", c_vo, "--json", json.dumps({"title": "Episode 2 Voiceover"}))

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
            "720",
            timeout=780,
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
    parser = argparse.ArgumentParser(description="Plan and assemble Episode 2 in OpenShot.")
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

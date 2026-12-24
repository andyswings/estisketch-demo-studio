#!/usr/bin/env python3
"""Plan timeline edits, build ep05.osp, and export ep05_final.mp4 via OpenShot CLI.

Usage::

    python3 assemble_openshot_ep5.py --mode plan
    python3 assemble_openshot_ep5.py --mode assemble
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import subprocess
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
EP_DIR = SCRIPT_DIR.parent
RAW_DIR = EP_DIR / "raw"
ASSETS_DIR = EP_DIR / "assets"

RAW_VIDEO = RAW_DIR / "ep05_raw.mp4"
RAW_TIMINGS = RAW_DIR / "ep05_raw_timings.json"
EDIT_PLAN_PATH = RAW_DIR / "ep05_edit_plan.json"

BLENDER_BROLL = ASSETS_DIR / "blender_glb_preview.mp4"
MCP_BROLL = ASSETS_DIR / "mcp_live_demo.mp4"
EXPORTED_PNG = ASSETS_DIR / "exported_loft_2d.png"

TITLE_CARD = ASSETS_DIR / "ep05_title_card.png"
END_CARD = ASSETS_DIR / "ep05_end_card.png"
VOICEOVER_WAV = ASSETS_DIR / "ep05_voiceover.wav"
PIANO_WAV = ASSETS_DIR / "bg_piano_loop.wav"

OSP_OUT = EP_DIR / "ep05.osp"
FINAL_MP4 = EP_DIR / "ep05_final.mp4"

OPENSHOT = "/snap/bin/openshot-qt"
PROFILE_ID = "builtin:01920x1080p0060_16-09"
EXPORT_PRESET = "builtin:youtube_HD"


def _probe_duration(path: Path) -> float:
    proc = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=noprint_wrappers=1:nokey=1", str(path)],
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
    timings = json.loads(raw_timings_path.read_text(encoding="utf-8"))
    raw_dur = _probe_duration(raw_video_path)
    blender_dur = _probe_duration(BLENDER_BROLL)
    mcp_dur = _probe_duration(MCP_BROLL)
    phases = timings.get("phases", [])

    def _phase_span(substr: str) -> tuple[float, float]:
        for p in phases:
            if substr.lower() in str(p.get("label", "")).lower():
                return (float(p["start_sec"]), min(raw_dur, float(p["end_sec"])))
        raise RuntimeError(f"Phase matching '{substr}' not found in {raw_timings_path}")

    p1_s, p1_e = _phase_span("Hook:")
    p2_s, p2_e = _phase_span("High-Res Image Export")
    p3_s, p3_e = _phase_span("Blender")
    p4_s, p4_e = _phase_span("MCP Automation")
    p5_s, p5_e = _phase_span("Recovery & Diagnostics")
    p6_s, p6_e = _phase_span("Add-on Manager")

    # Split Phase 3 right after "Exported modern_flat_roof_loft.glb" (~25.4s) and before BlenderImportReviewDialog (~26.5s)
    p3_glb_cut = min(p3_e - 1.5, p3_s + 6.4)

    video_clips = [
        {"label": "Opener Hook (2D -> 3D Modern Loft)", "source": str(RAW_VIDEO), "start": p1_s, "end": p1_e, "speed": 1.0},
        {"label": "High-Res 2D Image Export (1x)", "source": str(RAW_VIDEO), "start": p2_s, "end": p2_e, "speed": 1.0},
        {"label": "3D .glb Export Dialog (1x)", "source": str(RAW_VIDEO), "start": p3_s, "end": p3_glb_cut, "speed": 1.0},
        {"label": "Blender 5.3 Orbit B-Roll (.glb)", "source": str(BLENDER_BROLL), "start": 0.0, "end": blender_dur, "speed": 1.0},
        {"label": "Blender Sync Review Dialog (1x)", "source": str(RAW_VIDEO), "start": p3_glb_cut, "end": p3_e, "speed": 1.0},
        {"label": "Local MCP Server Setup (1x)", "source": str(RAW_VIDEO), "start": p4_s, "end": p4_e, "speed": 1.0},
        {"label": "MCP Live Client Demo B-Roll", "source": str(MCP_BROLL), "start": 0.0, "end": mcp_dur, "speed": 1.0},
        {"label": "Recovery, Crash & Bug Report Dialogs (1x)", "source": str(RAW_VIDEO), "start": p5_s, "end": p5_e, "speed": 1.0},
        {"label": "Add-on Manager & Final Orbit (1x)", "source": str(RAW_VIDEO), "start": p6_s, "end": min(raw_dur, p6_e), "speed": 1.0},
    ]

    segments: list[dict[str, Any]] = []
    cursor = 0.0
    for seg in video_clips:
        src_path = Path(seg["source"])
        max_d = _probe_duration(src_path)
        s = max(0.0, min(max_d, float(seg["start"])))
        e = max(s + 0.2, min(max_d, float(seg["end"])))
        spd = float(seg["speed"])
        tl_dur = (e - s) / spd
        segments.append(
            {
                "label": seg["label"],
                "source": str(src_path),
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

    # Insert clean 3.4s reveal of the real exported 2D PNG right at end of Phase 2 overlay
    exp_png_start = round(max(_tl_start(1) + 4.0, _tl_end(1) - 2.8), 3)
    exp_png_dur = 2.6

    end_card_start = round(_tl_end(8) - 0.3, 3)
    end_card_dur = 12.0
    total_timeline_sec = round(end_card_start + end_card_dur, 3)

    lower_thirds = [
        {"file": "lt_01_image_export.png", "title": "High-Res Image Export", "start_sec": round(_tl_start(1) + 0.6, 2), "duration_sec": 4.4},
        {"file": "lt_02_blender_glb.png", "title": "Blender (.glb) Export", "start_sec": round(_tl_start(2) + 0.6, 2), "duration_sec": 4.4},
        {"file": "lt_03_mcp_automation.png", "title": "MCP Automation", "start_sec": round(_tl_start(5) + 0.6, 2), "duration_sec": 4.6},
        {"file": "lt_04_recovery_diagnostics.png", "title": "Recovery & Diagnostics", "start_sec": round(_tl_start(7) + 0.6, 2), "duration_sec": 4.6},
        {"file": "lt_05_addon_manager.png", "title": "Add-on Manager", "start_sec": round(_tl_start(8) + 0.6, 2), "duration_sec": 4.6},
    ]

    stills = [
        {
            "file": "exported_loft_2d.png",
            "title": "Exported 2D PNG Preview",
            "start_sec": exp_png_start,
            "duration_sec": exp_png_dur,
            "fade_in": 0.35,
            "fade_out": 0.35,
        },
    ]

    voiceover_cues = [
        {
            "start_sec": round(max(0.5, _tl_start(0) + 0.5), 2),
            "text": (
                "Welcome to Episode 5, the EstiSketch Core finale: "
                "exports, Blender GLB, live MCP automation, diagnostics, and add-ons."
            ),
        },
        {
            "start_sec": round(_tl_start(1) + 0.6, 2),
            "text": (
                "Under File, Export, Image, save crisp 2D plans or 3D snapshots "
                "in PNG or JPEG up to 4K Ultra."
            ),
        },
        {
            "start_sec": round(_tl_start(2) + 0.5, 2),
            "text": (
                "From the 3D toolbar, export a self-contained GLB with materials intact."
            ),
        },
        {
            "start_sec": round(_tl_start(3) + 0.5, 2),
            "text": (
                "Open it directly in Blender for custom lighting, rendering, or modeling—and review "
                "parametric changes back inside EstiSketch with the Blender Sync Delta dialog."
            ),
        },
        {
            "start_sec": round(_tl_start(5) + 0.5, 2),
            "text": (
                "Open Tools, Local MCP Server for a loopback JSON-RPC endpoint "
                "with optional Bearer auth and copy-ready config."
            ),
        },
        {
            "start_sec": round(_tl_start(6) + 0.4, 2),
            "text": (
                "Watch a connected MCP client query totals, place a dining table, add a label, "
                "and run layout checks live inside 2D and 3D."
            ),
        },
        {
            "start_sec": round(_tl_start(7) + 0.6, 2),
            "text": (
                "If something unexpected happens, autosave recovery protects unsaved work, "
                "crash notices capture scrubbed logs, and Report a Bug attaches a screenshot automatically."
            ),
        },
        {
            "start_sec": round(_tl_start(8) + 0.5, 2),
            "text": (
                "Finally, the Add-on Manager lets you install and manage extensions—including a future "
                "look at EstiSketch Pro for takeoffs, estimating, schedules, and CAD or PDF packages."
            ),
        },
        {
            "start_sec": round(end_card_start + 0.6, 2),
            "text": (
                "Thanks for completing the EstiSketch Core series! Download EstiSketch at estisketch.com, "
                "star us on GitHub, and subscribe for the upcoming EstiSketch Pro series."
            ),
        },
    ]

    duck_keyframes = [
        {"t": 0.0, "v": 0.25},
        {"t": 0.9, "v": 0.11},
        {"t": round(max(1.5, end_card_start - 0.5), 2), "v": 0.11},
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
    for p in (RAW_VIDEO, BLENDER_BROLL, MCP_BROLL, EXPORTED_PNG, TITLE_CARD, END_CARD, VOICEOVER_WAV, PIANO_WAV):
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

        file_ids: dict[str, str] = {}
        for p in (RAW_VIDEO, BLENDER_BROLL, MCP_BROLL, EXPORTED_PNG, TITLE_CARD, END_CARD, VOICEOVER_WAV, PIANO_WAV):
            file_ids[str(p)] = _imp(p)

        for seg in plan["segments"]:
            src = Path(seg["source"])
            max_d = _probe_duration(src)
            safe_end = min(float(seg["src_end"]), max(float(seg["src_start"]) + 0.1, max_d - 0.06))
            cid = _clip_id(
                _os_cli(
                    session_id,
                    "clip",
                    "add",
                    file_ids[str(src)],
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

        # Exported 2D PNG reveal still on overlay layer
        for st in plan.get("stills", []):
            cid_st = _clip_id(
                _os_cli(
                    session_id,
                    "clip",
                    "add",
                    file_ids[str(ASSETS_DIR / st["file"])],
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
                f"{float(st.get('fade_in', 0.35)):.2f}",
                "--out",
                f"{float(st.get('fade_out', 0.35)):.2f}",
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
                file_ids[str(TITLE_CARD)],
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
            "0.96",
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

        # Series finale end card outro
        end_start = float(plan["end_card_start_sec"])
        end_dur = float(plan["end_card_duration_sec"])
        c_end = _clip_id(
            _os_cli(
                session_id,
                "clip",
                "add",
                file_ids[str(END_CARD)],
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
        _os_cli(session_id, "clip", "set", c_end, "--json", json.dumps({"title": "End Card (Series Finale)"}))

        # Voiceover track
        total_sec = float(plan["total_timeline_sec"])
        c_vo = _clip_id(
            _os_cli(
                session_id,
                "clip",
                "add",
                file_ids[str(VOICEOVER_WAV)],
                "--layer",
                layer_vo,
                "--position",
                "0",
                "--audio-only",
                "--volume",
                "1.0",
            )
        )
        _os_cli(session_id, "clip", "set", c_vo, "--json", json.dumps({"title": "Episode 5 Voiceover"}))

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
                    file_ids[str(PIANO_WAV)],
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
            _os_cli(session_id, "clip", "set", c_music, "--json", json.dumps({"title": f"Background Piano ({tile_idx + 1})"}))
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
        if not saved and OSP_OUT.exists():
            pass
        try:
            _os_cli(session_id, "session", "stop", timeout=30)
            print(f"[openshot] Stopped headless session: {session_id}")
        except Exception:
            pass


def main() -> None:
    parser = argparse.ArgumentParser(description="Plan, assemble, and export Episode 5 in OpenShot.")
    parser.add_argument("--mode", choices=("plan", "assemble"), default="plan")
    args = parser.parse_args()

    if args.mode == "plan":
        plan = build_edit_plan(RAW_TIMINGS, RAW_VIDEO)
        EDIT_PLAN_PATH.write_text(json.dumps(plan, indent=2), encoding="utf-8")
        print(f"[plan] Wrote edit plan ({plan['total_timeline_sec']:.1f}s total): {EDIT_PLAN_PATH}")
        for seg in plan["segments"]:
            print(f"  {seg['tl_start']:6.2f}s -> {seg['tl_end']:6.2f}s ({seg['speed']:.2f}x)  {seg['label']}")
    else:
        if not EDIT_PLAN_PATH.is_file():
            plan = build_edit_plan(RAW_TIMINGS, RAW_VIDEO)
            EDIT_PLAN_PATH.write_text(json.dumps(plan, indent=2), encoding="utf-8")
        else:
            plan = json.loads(EDIT_PLAN_PATH.read_text(encoding="utf-8"))
        assemble_and_export(plan)


if __name__ == "__main__":
    main()

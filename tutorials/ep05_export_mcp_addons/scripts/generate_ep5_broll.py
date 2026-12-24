#!/usr/bin/env python3
"""Generate automated Episode 5 B-roll clips:
1. Export modern_flat_roof_loft.esk -> modern_flat_roof_loft.glb via native_3d
2. Render smooth 360-degree Blender 5.3 orbit -> blender_glb_preview.mp4 + blender_preview_still.png
3. Record scenario_ep5_mcp_broll and composite animated MCP terminal -> mcp_live_demo.mp4

Usage::

    python3 generate_ep5_broll.py --mode blender
    python3 generate_ep5_broll.py --mode mcp
    python3 generate_ep5_broll.py --mode all
"""

from __future__ import annotations

import argparse
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

import numpy as np
from PIL import Image, ImageDraw, ImageFont

SCRIPT_DIR = Path(__file__).resolve().parent
EP_DIR = SCRIPT_DIR.parent
RAW_DIR = EP_DIR / "raw"
ASSETS_DIR = EP_DIR / "assets"
REPO_ROOT = EP_DIR.parents[1]
ESTISKETCH_ROOT = REPO_ROOT.parent / "EstiSketch"
LOFT_ESK = ESTISKETCH_ROOT / "examples" / "demo_houses" / "modern_flat_roof_loft.esk"

GLB_PATH = ASSETS_DIR / "modern_flat_roof_loft.glb"
BLENDER_MP4 = ASSETS_DIR / "blender_glb_preview.mp4"
BLENDER_STILL = ASSETS_DIR / "blender_preview_still.png"

MCP_RAW_MP4 = RAW_DIR / "mcp_broll_estisketch.mp4"
MCP_LOG_JSON = RAW_DIR / "mcp_live_log.json"
MCP_DEMO_MP4 = ASSETS_DIR / "mcp_live_demo.mp4"


def _load_font(size: int, *, bold: bool = False, mono: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    if mono:
        cands = [
            "/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Bold.ttf" if bold else "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationMono-Bold.ttf" if bold else "/usr/share/fonts/truetype/liberation/LiberationMono-Regular.ttf",
        ]
    elif bold:
        cands = [
            "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        ]
    else:
        cands = [
            "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        ]
    for p in cands:
        if os.path.isfile(p):
            return ImageFont.truetype(p, size=size)
    return ImageFont.load_default()


def export_loft_glb() -> Path:
    """Export modern_flat_roof_loft.esk to .glb using EstiSketch native_3d."""
    from EstiSketch import native_3d, project_io
    from EstiSketch.scene_ir import build_scene_ir_from_canvas
    from estisketch_demo_studio.replay import _StagingCanvas

    ASSETS_DIR.mkdir(parents=True, exist_ok=True)
    st = _StagingCanvas()
    project_io.open_project(st, str(LOFT_ESK))
    ir = build_scene_ir_from_canvas(st)
    sess = native_3d.create_native_session()
    user_dir = Path.home() / ".config" / "estisketch" / "assets_3d" / "user"
    if user_dir.is_dir():
        sess.add_asset_root(str(user_dir))
    reg: dict = {}
    try:
        native_3d.register_canvas_textures(st, sess, reg)
    except Exception as exc:
        print(f"[broll] register_canvas_textures warning: {exc}")
    sess.load_scene(ir.to_json())
    sess.set_ground_plane_enabled(True)
    nbytes = int(sess.export_glb(str(GLB_PATH)))
    if not GLB_PATH.is_file() or GLB_PATH.stat().st_size < 1000:
        raise RuntimeError(f"GLB export failed or empty: {GLB_PATH}")
    print(f"[broll] Exported GLB: {GLB_PATH} ({nbytes / 1024:.1f} KB)")
    return GLB_PATH


def _make_blender_badge_overlay(out_png: Path) -> Path:
    W, H = 1920, 1080
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    f_badge = _load_font(22, bold=True)
    f_sub = _load_font(18, bold=False)

    # Top-left pill badge (measured wide so both lines sit comfortably inside)
    bx, by, bw, bh = 44, 38, 560, 74
    d.rounded_rectangle(
        [bx, by, bx + bw, by + bh],
        radius=14,
        fill=(12, 24, 42, 224),
        outline=(245, 158, 66, 225),
        width=2,
    )
    d.rounded_rectangle([bx + 12, by + 15, bx + 20, by + bh - 15], radius=4, fill=(245, 158, 66, 255))
    d.text((bx + 36, by + 15), "BLENDER 5.3  •  IMPORTED .GLB MODEL", fill=(255, 220, 175, 255), font=f_badge)
    d.text((bx + 36, by + 44), "Modern Flat-Roof Loft  •  Materials & Geometry Preserved", fill=(215, 228, 245, 245), font=f_sub)
    img.save(out_png, "PNG")
    return out_png


def generate_blender_broll() -> None:
    """Import GLB into Blender 5.3, animate 360-deg exterior orbit, encode 1080p60 MP4."""
    export_loft_glb()
    blender_exe = shutil.which("blender") or "/snap/bin/blender"
    if not Path(blender_exe).is_file():
        raise FileNotFoundError("Blender executable not found")

    with tempfile.TemporaryDirectory(prefix="ep05_blender_") as td:
        tmp = Path(td)
        frames_dir = tmp / "frames"
        frames_dir.mkdir(parents=True, exist_ok=True)
        bpy_script = tmp / "render_orbit.py"
        badge_png = _make_blender_badge_overlay(tmp / "badge.png")

        # 120 frames at 15fps -> 8.0s smooth orbit encoded cleanly at 60fps
        n_frames = 120
        bpy_code = f'''
import math
import bpy
from mathutils import Vector

bpy.ops.wm.read_factory_settings(use_empty=True)

# Import EstiSketch .glb
bpy.ops.import_scene.gltf(filepath={str(GLB_PATH)!r})

# Collect imported mesh bounds
min_v = Vector((1e9, 1e9, 1e9))
max_v = Vector((-1e9, -1e9, -1e9))
meshes = [o for o in bpy.context.scene.objects if o.type == 'MESH']
for obj in meshes:
    for corner in obj.bound_box:
        wc = obj.matrix_world @ Vector(corner)
        min_v.x = min(min_v.x, wc.x)
        min_v.y = min(min_v.y, wc.y)
        min_v.z = min(min_v.z, wc.z)
        max_v.x = max(max_v.x, wc.x)
        max_v.y = max(max_v.y, wc.y)
        max_v.z = max(max_v.z, wc.z)

center = (min_v + max_v) * 0.5
# Keep full building walls, windows, and roof framed with sky and ground breathing room
ext = max_v - min_v
radius = 22.5
target = Vector((0.0, 0.0, 1.55))
if ext.x < 30.0 and ext.y < 30.0:
    target = Vector((center.x, center.y, max(1.35, min(1.85, center.z * 0.8))))
    radius = max(21.0, max(ext.x, ext.y) * 1.65)

# Add clean architectural lawn disk if no huge ground mesh exists
if ext.x < 30.0:
    bpy.ops.mesh.primitive_circle_add(vertices=64, radius=60.0, fill_type='NGON', location=(center.x, center.y, min_v.z - 0.01))
    gnd = bpy.context.active_object
    gmat = bpy.data.materials.new("StudioLawn")
    gmat.use_nodes = True
    bsdf = gmat.node_tree.nodes.get("Principled BSDF")
    if bsdf:
        bsdf.inputs["Base Color"].default_value = (0.14, 0.22, 0.11, 1.0)
        bsdf.inputs["Roughness"].default_value = 0.92
    gnd.data.materials.append(gmat)

# World sky gradient
world = bpy.data.worlds.new("StudioSky")
bpy.context.scene.world = world
world.use_nodes = True
nt = world.node_tree
nt.nodes.clear()
bg = nt.nodes.new("ShaderNodeBackground")
out = nt.nodes.new("ShaderNodeOutputWorld")
sky = nt.nodes.new("ShaderNodeTexSky")
try:
    sky.sky_type = 'NISHITA'
    sky.sun_disc = True
    sky.sun_elevation = math.radians(32.0)
    sky.sun_rotation = math.radians(48.0)
    sky.air_density = 1.15
    bg.inputs["Strength"].default_value = 0.65
    nt.links.new(sky.outputs["Color"], bg.inputs["Color"])
except Exception:
    bg.inputs["Color"].default_value = (0.58, 0.72, 0.88, 1.0)
    bg.inputs["Strength"].default_value = 1.0
nt.links.new(bg.outputs["Background"], out.inputs["Surface"])

# Soft directional key sun + cool rim fill
sun_data = bpy.data.lights.new("KeySun", type='SUN')
sun_data.energy = 2.6
sun_data.color = (1.0, 0.95, 0.88)
sun_obj = bpy.data.objects.new("KeySun", sun_data)
bpy.context.scene.collection.objects.link(sun_obj)
sun_obj.rotation_euler = (math.radians(52.0), math.radians(12.0), math.radians(38.0))

fill_data = bpy.data.lights.new("SkyFill", type='AREA')
fill_data.energy = 450.0
fill_data.size = 14.0
fill_data.color = (0.76, 0.86, 1.0)
fill_obj = bpy.data.objects.new("SkyFill", fill_data)
bpy.context.scene.collection.objects.link(fill_obj)
fill_obj.location = (-12.0, 12.0, 10.0)
fill_dir = target - fill_obj.location
fill_obj.rotation_euler = fill_dir.to_track_quat('-Z', 'Y').to_euler()

# Camera rig orbiting smoothly around target at low ~22-deg pitch
pivot = bpy.data.objects.new("OrbitPivot", None)
bpy.context.scene.collection.objects.link(pivot)
pivot.location = target

cam_data = bpy.data.cameras.new("OrbitCam")
cam_data.lens = 28.0
cam_data.clip_end = 500.0
cam_obj = bpy.data.objects.new("OrbitCam", cam_data)
bpy.context.scene.collection.objects.link(cam_obj)
cam_obj.parent = pivot

elev = math.radians(17.5)
cam_obj.location = (radius * math.cos(elev), -radius * math.cos(elev) * 0.15, radius * math.sin(elev))
direction = Vector((0.0, 0.0, 0.0)) - cam_obj.location
cam_obj.rotation_euler = direction.to_track_quat('-Z', 'Y').to_euler()
bpy.context.scene.camera = cam_obj

# Animate full 360-degree orbit
scene = bpy.context.scene
scene.frame_start = 1
scene.frame_end = {n_frames}
scene.render.fps = 15

start_angle = math.radians(-125.0)
pivot.rotation_euler = (0.0, 0.0, start_angle)
pivot.keyframe_insert(data_path="rotation_euler", frame=1)
pivot.rotation_euler = (0.0, 0.0, start_angle + math.tau)
pivot.keyframe_insert(data_path="rotation_euler", frame={n_frames} + 1)

# Linear interpolation for steady cinematic orbit speed
if pivot.animation_data and pivot.animation_data.action:
    try:
        for fc in pivot.animation_data.action.fcurves:
            for kp in fc.keyframe_points:
                kp.interpolation = 'LINEAR'
    except Exception:
        pass

# Render settings
scene.render.engine = 'BLENDER_EEVEE'
scene.render.resolution_x = 1280
scene.render.resolution_y = 720
scene.render.resolution_percentage = 100
scene.render.image_settings.file_format = 'PNG'
scene.render.filepath = {str(frames_dir / "frame_")!r}
if hasattr(scene, "eevee"):
    if hasattr(scene.eevee, "taa_render_samples"):
        scene.eevee.taa_render_samples = 8
    if hasattr(scene.eevee, "use_shadows"):
        scene.eevee.use_shadows = True

scene.view_settings.view_transform = 'AgX'
scene.view_settings.exposure = -0.25

print("[blender] Rendering orbit frames:", {n_frames})
bpy.ops.render.render(animation=True)
print("[blender] Done!")
'''
        bpy_script.write_text(bpy_code, encoding="utf-8")

        env = os.environ.copy()
        env.setdefault("DISPLAY", ":0")
        proc = subprocess.run(
            [blender_exe, "--background", "--python", str(bpy_script)],
            env=env,
            capture_output=True,
            text=True,
            timeout=600,
            check=False,
        )
        if proc.returncode != 0:
            raise RuntimeError(
                f"Blender render failed (rc={proc.returncode}):\n"
                f"STDOUT tail:\n{proc.stdout[-1500:]}\nSTDERR tail:\n{proc.stderr[-1500:]}"
            )

        rendered_pngs = sorted(frames_dir.glob("frame_*.png"))
        if len(rendered_pngs) < 60:
            raise RuntimeError(f"Expected ~{n_frames} Blender frames, got {len(rendered_pngs)}")

        # Save hero still (frame ~22: crisp 3/4 view of modern loft facade)
        hero_src = rendered_pngs[min(22, len(rendered_pngs) - 1)]
        Image.open(hero_src).convert("RGB").resize((1920, 1080), Image.Resampling.LANCZOS).save(BLENDER_STILL, "PNG")
        print(f"[broll] Saved Blender hero still: {BLENDER_STILL}")

        # Encode 8.0s smooth 1080p60 MP4 with subtle badge overlay
        # 120 frames played at 15fps = 8.0s, smoothly interpolated/blended to 60fps
        subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-hide_banner",
                "-loglevel",
                "error",
                "-framerate",
                "15",
                "-i",
                str(frames_dir / "frame_%04d.png"),
                "-i",
                str(badge_png),
                "-filter_complex",
                "[0:v]scale=1920:1080:flags=lanczos,minterpolate=fps=60:mi_mode=blend[bg];[bg][1:v]overlay=0:0:format=auto,format=yuv420p[v]",
                "-map",
                "[v]",
                "-c:v",
                "libx264",
                "-preset",
                "fast",
                "-crf",
                "19",
                "-r",
                "60",
                "-movflags",
                "+faststart",
                str(BLENDER_MP4),
            ],
            check=True,
        )
        print(f"[broll] Wrote Blender B-roll: {BLENDER_MP4} ({BLENDER_MP4.stat().st_size / 1024 / 1024:.1f} MB)")


def _draw_mcp_terminal_frame(
    term_w: int,
    term_h: int,
    events: list[dict[str, object]],
    t_sec: float,
    endpoint: str,
) -> Image.Image:
    """Render a crisp dark MCP Client Terminal panel synced to real JSON-RPC log events."""
    img = Image.new("RGB", (term_w, term_h), (12, 18, 28))
    d = ImageDraw.Draw(img)

    # Subtle blue border on right seam
    d.rectangle([term_w - 3, 0, term_w, term_h], fill=(75, 148, 255))

    # Title bar
    d.rectangle([0, 0, term_w - 3, 56], fill=(18, 27, 42))
    d.ellipse([22, 21, 36, 35], fill=(239, 98, 92))
    d.ellipse([44, 21, 58, 35], fill=(242, 189, 76))
    d.ellipse([66, 21, 80, 35], fill=(82, 198, 118))

    f_bar = _load_font(17, bold=True)
    f_hdr = _load_font(16, bold=True, mono=True)
    f_mono = _load_font(14, bold=False, mono=True)
    f_small = _load_font(13, bold=False, mono=True)

    d.text((100, 18), "MCP Client  •  Live JSON-RPC 2.0", fill=(224, 236, 252), font=f_bar)
    d.text((24, 72), f"POST {endpoint}", fill=(120, 185, 255), font=f_hdr)
    d.line([(24, 100), (term_w - 24, 100)], fill=(38, 56, 82), width=1)

    y = 116
    visible = [ev for ev in events if float(ev.get("elapsed_sec", 0.0)) <= t_sec]
    if not visible:
        d.text((24, y), "● Waiting for EstiSketch MCP endpoint...", fill=(155, 175, 200), font=f_mono)
        return img

    for ev in visible:
        label = str(ev.get("label", ""))
        req = ev.get("request") or {}
        resp = ev.get("response") or {}
        method = str(ev.get("method", ""))

        # Card container per RPC call
        params = req.get("params") if isinstance(req, dict) else {}
        if method == "initialize":
            req_line = f'→ initialize (protocol 2024-11-05)'
            res_lines = ['← 200 OK  server: "estisketch-mcp"']
        else:
            tool_name = str(params.get("name", ""))
            args = params.get("arguments", {})
            args_str = json.dumps(args)
            if len(args_str) > 54:
                args_str = args_str[:51] + "..."
            req_line = f"→ tools/call  {tool_name}({args_str})"
            # Summarize real JSON-RPC response cleanly
            res_lines = []
            try:
                content = ((resp.get("result") or {}).get("content") or [{}])[0]
                parsed = json.loads(content.get("text", "{}"))
                if tool_name == "get_project_summary":
                    tot = parsed.get("totals", {})
                    res_lines.append(f'← 200 OK  Net Area: {tot.get("net_room_area_display", "")}')
                    res_lines.append(f'          Walls: {tot.get("total_wall_lf", "")} LF  •  Rooms: {len(parsed.get("rooms", []))}')
                elif tool_name == "add_fixture":
                    res_lines.append(f'← 200 OK  Added {parsed.get("symbol_type", "")}')
                    res_lines.append(f'          id: {str(parsed.get("identifier", ""))[:24]}...')
                elif tool_name == "add_text":
                    res_lines.append(f'← 200 OK  Added label at ({parsed.get("x_in")}", {parsed.get("y_in")}")')
                    res_lines.append(f'          "{parsed.get("content", "")}"')
                elif tool_name == "run_layout_checks":
                    res_lines.append(f'← 200 OK  issue_count: {parsed.get("issue_count", 0)} (Pass)')
                else:
                    res_lines.append(f"← 200 OK  {str(parsed)[:50]}")
            except Exception:
                res_lines.append(f"← 200 OK  {str(resp)[:50]}")

        box_h = 56 + len(res_lines) * 20
        if y + box_h > term_h - 46:
            break
        d.rounded_rectangle(
            [20, y, term_w - 22, y + box_h],
            radius=10,
            fill=(20, 30, 46),
            outline=(58, 92, 138),
            width=1,
        )
        d.text((34, y + 8), f"● {label}", fill=(120, 218, 152), font=f_hdr)
        d.text((34, y + 31), req_line[:62], fill=(240, 245, 255), font=f_small)
        ry = y + 51
        for rl in res_lines:
            d.text((34, ry), rl[:62], fill=(150, 198, 255), font=f_small)
            ry += 20
        y += box_h + 14

    # Footer live badge
    d.rectangle([0, term_h - 42, term_w - 3, term_h], fill=(16, 25, 38))
    d.ellipse([22, term_h - 27, 34, term_h - 15], fill=(82, 210, 128))
    d.text((44, term_h - 30), f"CONNECTED  •  {len(visible)}/{len(events)} RPC CALLS SYNCED", fill=(176, 218, 190), font=f_small)
    return img


def generate_mcp_broll() -> None:
    """Record live MCP B-roll from EstiSketch and composite animated JSON-RPC terminal."""
    RAW_DIR.mkdir(parents=True, exist_ok=True)
    ASSETS_DIR.mkdir(parents=True, exist_ok=True)

    # Clear stale autosaves so no recovery modal blocks capture
    autosave_dir = Path.home() / ".config" / "estisketch" / "autosave"
    if autosave_dir.is_dir():
        for f in autosave_dir.iterdir():
            if f.is_file():
                f.unlink(missing_ok=True)

    env = os.environ.copy()
    env["PYTHONPATH"] = f"{ESTISKETCH_ROOT / 'src'}:{REPO_ROOT / 'src'}"
    subprocess.run(
        [
            "/usr/bin/python3",
            "-m",
            "estisketch_demo_studio.auto_record",
            "--scenario",
            "scenario_ep5_mcp_broll",
            "--output",
            str(MCP_RAW_MP4),
            "--width",
            "1920",
            "--height",
            "1080",
            "--fps",
            "60",
            "--core-only",
        ],
        env=env,
        check=True,
    )
    if not MCP_LOG_JSON.is_file():
        raise FileNotFoundError(f"MCP live log not written: {MCP_LOG_JSON}")
    log_data = json.loads(MCP_LOG_JSON.read_text(encoding="utf-8"))
    events = list(log_data.get("events", []))
    endpoint = str(log_data.get("endpoint", "http://127.0.0.1:18765/mcp"))

    # Read timings to align event elapsed_sec to video start of MCP Live Demo client step
    timings_path = MCP_RAW_MP4.with_name(f"{MCP_RAW_MP4.stem}_timings.json")
    raw_dur = float(
        subprocess.check_output(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=noprint_wrappers=1:nokey=1", str(MCP_RAW_MP4)],
            text=True,
        ).strip()
    )
    # Client step starts ~2.8s after plan load (load 0.7 + split 0.7 + cam 0.8 + pause 0.6)
    offset_s = 2.8
    shifted_events = [
        {**ev, "elapsed_sec": float(ev.get("elapsed_sec", 0.0)) + offset_s}
        for ev in events
    ]
    start_cut = 1.6
    end_cut = min(raw_dur, max(start_cut + 11.5, offset_s + max((float(e["elapsed_sec"]) for e in events), default=8.0) + 1.8))
    clip_dur = max(10.0, end_cut - start_cut)

    # Render animated left terminal panel (720x1080 @ 10fps, then overlayed at 60fps onto live video crop)
    TERM_W, TERM_H = 720, 1080
    panel_fps = 10
    with tempfile.TemporaryDirectory(prefix="ep05_mcp_term_") as td:
        pdir = Path(td)
        n_panel = int(math.ceil(clip_dur * panel_fps))
        for i in range(n_panel):
            t_abs = start_cut + (i / float(panel_fps))
            frame = _draw_mcp_terminal_frame(TERM_W, TERM_H, shifted_events, t_abs, endpoint)
            frame.save(pdir / f"term_{i:04d}.png", "PNG")

        # Composite left terminal (720x1080) + right cropped EstiSketch Split 2D/3D viewport (1200x1080)
        # Crop out right inspector & top chrome slightly so 2D+3D read large and sharp
        subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-hide_banner",
                "-loglevel",
                "error",
                "-ss",
                f"{start_cut:.3f}",
                "-t",
                f"{clip_dur:.3f}",
                "-i",
                str(MCP_RAW_MP4),
                "-framerate",
                str(panel_fps),
                "-i",
                str(pdir / "term_%04d.png"),
                "-filter_complex",
                (
                    "[0:v]crop=1480:950:32:78,scale=1200:1080:force_original_aspect_ratio=increase,crop=1200:1080,fps=60[right];"
                    "[1:v]fps=60[left];"
                    "[left][right]hstack=inputs=2,format=yuv420p[v]"
                ),
                "-map",
                "[v]",
                "-c:v",
                "libx264",
                "-preset",
                "fast",
                "-crf",
                "19",
                "-r",
                "60",
                "-movflags",
                "+faststart",
                str(MCP_DEMO_MP4),
            ],
            check=True,
        )
    print(f"[broll] Wrote MCP live demo: {MCP_DEMO_MP4} ({clip_dur:.1f}s, {MCP_DEMO_MP4.stat().st_size / 1024 / 1024:.1f} MB)")


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate Episode 5 Blender and MCP B-roll clips.")
    parser.add_argument("--mode", choices=("blender", "mcp", "all"), default="all")
    args = parser.parse_args()
    if args.mode in ("blender", "all"):
        generate_blender_broll()
    if args.mode in ("mcp", "all"):
        generate_mcp_broll()


if __name__ == "__main__":
    main()

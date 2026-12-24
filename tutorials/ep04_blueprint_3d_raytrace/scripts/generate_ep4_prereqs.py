#!/usr/bin/env python3
"""Generate Episode 4 prerequisite assets:

1. sample_tilted_blueprint.png (+ sample_tilted_blueprint_meta.json)
   Clean B&W 24'-0" x 18'-0" residential floor plan rotated +3.5° so
   EstiSketch's Straighten tool produces an unmistakable correction.
2. raytrace_final_interior.png (1280x720 @ 128 spp via native Rust estisketch_3d_rt)
3. raytrace_final_exterior.png (1280x720 @ 128 spp via native Rust estisketch_3d_rt)
4. opengl_interior_ref.png (matching OpenGL render for split-screen card)
5. opengl_vs_raytrace_card.png (1920x1080 split comparison graphic)
6. raytrace_camera_presets.json (exact camera JSON reused by Episode 4 recording)
"""

from __future__ import annotations

import json
import math
import os
from pathlib import Path
import sys
import time

import numpy as np
from PIL import Image, ImageDraw, ImageFont

SCRIPT_DIR = Path(__file__).resolve().parent
EP_DIR = SCRIPT_DIR.parent
ASSETS_DIR = EP_DIR / "assets"
REPO_ROOT = EP_DIR.parent.parent
ESTISKETCH_ROOT = REPO_ROOT.parent / "EstiSketch"

sys.path.insert(0, str(ESTISKETCH_ROOT / "src"))
sys.path.insert(0, str(REPO_ROOT / "src"))

W_BP, H_BP = 1600, 1200
TILT_DEG = 3.5


def _load_font(size: int, *, bold: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates = (
        [
            "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        ]
        if bold
        else [
            "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        ]
    )
    for path in candidates:
        if os.path.isfile(path):
            return ImageFont.truetype(path, size=size)
    return ImageFont.load_default()


def generate_tilted_blueprint(out_png: Path, out_meta: Path) -> None:
    """Draw a crisp B&W architectural plan sheet, then rotate +3.5°."""
    paper = Image.new("RGB", (W_BP, H_BP), (247, 246, 241))
    d = ImageDraw.Draw(paper)

    # Outer dark sheet border (exact Straighten target rectangle!)
    bx0, by0, bx1, by1 = 140, 110, W_BP - 140, H_BP - 110
    d.rectangle([bx0, by0, bx1, by1], outline=(24, 24, 26), width=5)
    d.rectangle([bx0 + 12, by0 + 12, bx1 - 12, by1 - 12], outline=(90, 92, 98), width=2)

    # Bold corner registration targets so viewers clearly see where straighten handles snap
    tick = 32
    for cx, cy, sx, sy in (
        (bx0, by0, 1, 1),
        (bx1, by0, -1, 1),
        (bx1, by1, -1, -1),
        (bx0, by1, 1, -1),
    ):
        d.ellipse([cx - 10, cy - 10, cx + 10, cy + 10], outline=(18, 18, 20), width=3)
        d.line([(cx - sx * 16, cy), (cx + sx * tick, cy)], fill=(18, 18, 20), width=4)
        d.line([(cx, cy - sy * 16), (cx, cy + sy * tick)], fill=(18, 18, 20), width=4)

    # Floor plan scale: 24'-0" W x 18'-0" H => 36 px/ft = 3 px/in
    px_per_ft = 36
    fw = 24 * px_per_ft  # 864 px
    fh = 18 * px_per_ft  # 648 px
    ox = (W_BP - fw) // 2  # 368
    oy = (H_BP - fh) // 2 + 12  # 288
    x_r = ox + fw  # 1232
    y_b = oy + fh  # 936
    wt = 16  # exterior wall thickness px
    it = 11  # interior wall thickness px

    # Helper to draw solid architectural wall segment
    def ext_wall(x0, y0, x1, y1):
        d.rectangle([x0, y0, x1, y1], fill=(28, 30, 34))

    # Exterior perimeter with crisp openings for windows/door
    # North wall (with two windows)
    ext_wall(ox, oy, ox + 170, oy + wt)
    ext_wall(ox + 290, oy, ox + 550, oy + wt)
    ext_wall(ox + 670, oy, x_r, oy + wt)
    for wx0, wx1 in ((ox + 170, ox + 290), (ox + 550, ox + 670)):
        d.rectangle([wx0, oy + 2, wx1, oy + wt - 2], fill=(247, 246, 241), outline=(30, 30, 32), width=2)
        d.line([(wx0, oy + wt // 2), (wx1, oy + wt // 2)], fill=(30, 30, 32), width=2)

    # South wall (picture window under Bath? No: solid wall under Bath, front door & picture window in Living/Kitchen!)
    ext_wall(ox, y_b - wt, ox + 430, y_b)
    ext_wall(ox + 520, y_b - wt, ox + 600, y_b)
    ext_wall(ox + 750, y_b - wt, x_r, y_b)
    # Front door swing arc (opening inward into Living/Kitchen)
    dr_w = 90
    d.line([(ox + 430, y_b - wt), (ox + 430, y_b - wt - dr_w)], fill=(25, 25, 28), width=4)
    d.arc([ox + 430 - dr_w, y_b - wt - dr_w, ox + 430 + dr_w, y_b - wt + dr_w], start=270, end=360, fill=(55, 55, 60), width=2)
    # Picture window in Living/Kitchen
    d.rectangle([ox + 600, y_b - wt + 2, ox + 750, y_b - 2], fill=(247, 246, 241), outline=(30, 30, 32), width=2)
    d.line([(ox + 600, y_b - wt // 2), (ox + 750, y_b - wt // 2)], fill=(30, 30, 32), width=2)

    # West wall (solid + window)
    ext_wall(ox, oy, ox + wt, oy + 210)
    ext_wall(ox, oy + 330, ox + wt, y_b)
    d.rectangle([ox + 2, oy + 210, ox + wt - 2, oy + 330], fill=(247, 246, 241), outline=(30, 30, 32), width=2)
    d.line([(ox + wt // 2, oy + 210), (ox + wt // 2, oy + 330)], fill=(30, 30, 32), width=2)

    # East wall (solid + window)
    ext_wall(x_r - wt, oy, x_r, oy + 190)
    ext_wall(x_r - wt, oy + 310, x_r, y_b)
    d.rectangle([x_r - wt + 2, oy + 190, x_r - 2, oy + 310], fill=(247, 246, 241), outline=(30, 30, 32), width=2)
    d.line([(x_r - wt // 2, oy + 190), (x_r - wt // 2, oy + 310)], fill=(30, 30, 32), width=2)

    # Interior partitions (Bedroom/Bath on left 10'-0" width; Great Room on right 14'-0")
    px = ox + 10 * px_per_ft
    ext_wall(px, oy + wt, px + it, oy + 180)
    ext_wall(px, oy + 252, px + it, oy + 420)
    ext_wall(px, oy + 492, px + it, y_b - wt)
    # Horizontal wall separating Bedroom (north) & Bath (south)
    py = oy + 10 * px_per_ft
    ext_wall(ox + wt, py, px, py + it)
    # Interior door swings
    d.line([(px + it, oy + 180), (px + it + 68, oy + 180)], fill=(35, 35, 38), width=3)
    d.arc([px + it - 68, oy + 180, px + it + 68, oy + 180 + 136], start=270, end=360, fill=(65, 65, 70), width=2)
    d.line([(px + it, oy + 420), (px + it + 68, oy + 420)], fill=(35, 35, 38), width=3)
    d.arc([px + it - 68, oy + 420, px + it + 68, oy + 420 + 136], start=270, end=360, fill=(65, 65, 70), width=2)

    # Subtle kitchen counter linework on East wall
    d.rectangle([x_r - wt - 64, oy + wt + 8, x_r - wt - 2, oy + 240], outline=(80, 82, 86), width=2)
    d.rectangle([x_r - wt - 54, oy + 110, x_r - wt - 14, oy + 168], outline=(80, 82, 86), width=2)

    # Bold room labels
    f_room = _load_font(28, bold=True)
    f_sub = _load_font(20, bold=False)
    for label, sub, rx, ry in (
        ("LIVING / KITCHEN", "14'-0\" × 18'-0\"", ox + 610, oy + 320),
        ("BEDROOM", "10'-0\" × 10'-0\"", ox + 185, oy + 175),
        ("BATH", "10'-0\" × 8'-0\"", ox + 185, oy + 495),
    ):
        bb = d.textbbox((0, 0), label, font=f_room)
        sb = d.textbbox((0, 0), sub, font=f_sub)
        d.text((rx - (bb[2] - bb[0]) // 2, ry - 18), label, fill=(28, 30, 34), font=f_room)
        d.text((rx - (sb[2] - sb[0]) // 2, ry + 18), sub, fill=(75, 78, 84), font=f_sub)

    # Architectural dimension lines (top = 24'-0", left = 18'-0")
    f_dim = _load_font(28, bold=True)
    dim_y = oy - 62
    d.line([(ox, dim_y), (x_r, dim_y)], fill=(28, 30, 34), width=3)
    for tx in (ox, x_r):
        d.line([(tx, oy - 14), (tx, dim_y - 16)], fill=(45, 48, 52), width=2)
        d.line([(tx - 12, dim_y + 12), (tx + 12, dim_y - 12)], fill=(20, 20, 22), width=4)
    lbl_top = "24'-0\""
    tb = d.textbbox((0, 0), lbl_top, font=f_dim)
    tw, th = tb[2] - tb[0], tb[3] - tb[1]
    d.rectangle([ox + fw // 2 - tw // 2 - 12, dim_y - th // 2 - 8, ox + fw // 2 + tw // 2 + 12, dim_y + th // 2 + 8], fill=(247, 246, 241))
    d.text((ox + fw // 2 - tw // 2, dim_y - th // 2 - 6), lbl_top, fill=(18, 20, 24), font=f_dim)

    dim_x = ox - 74
    d.line([(dim_x, oy), (dim_x, y_b)], fill=(28, 30, 34), width=3)
    for ty in (oy, y_b):
        d.line([(ox - 14, ty), (dim_x - 16, ty)], fill=(45, 48, 52), width=2)
        d.line([(dim_x - 12, ty + 12), (dim_x + 12, ty - 12)], fill=(20, 20, 22), width=4)
    lbl_left = "18'-0\""
    lb = d.textbbox((0, 0), lbl_left, font=f_dim)
    lw, lh = lb[2] - lb[0], lb[3] - lb[1]
    d.rectangle([dim_x - lw // 2 - 10, oy + fh // 2 - lh // 2 - 8, dim_x + lw // 2 + 10, oy + fh // 2 + lh // 2 + 8], fill=(247, 246, 241))
    d.text((dim_x - lw // 2, oy + fh // 2 - lh // 2 - 6), lbl_left, fill=(18, 20, 24), font=f_dim)

    # Title block bottom right inside sheet border
    tbx0, tby0, tbx1, tby1 = bx1 - 410, by1 - 108, bx1 - 24, by1 - 24
    d.rectangle([tbx0, tby0, tbx1, tby1], fill=(247, 246, 241), outline=(28, 30, 34), width=2)
    f_tb1 = _load_font(22, bold=True)
    f_tb2 = _load_font(17, bold=False)
    d.text((tbx0 + 18, tby0 + 14), "SCANNED FLOOR PLAN — A101", fill=(24, 26, 30), font=f_tb1)
    d.text((tbx0 + 18, tby0 + 48), "24'-0\" × 18'-0\" COTTAGE  •  SCALE: NTS", fill=(78, 82, 88), font=f_tb2)

    # Rotate +3.5 degrees CCW (wait: PIL rotate(+deg) is CCW; -3.5 gives visible clockwise tilt!)
    rotated = paper.rotate(-TILT_DEG, resample=Image.Resampling.BICUBIC, expand=False, fillcolor=(212, 210, 204))
    out_png.parent.mkdir(parents=True, exist_ok=True)
    rotated.save(out_png, "PNG")

    # Compute exact rotated positions of the 4 border corners (matching PIL rotate(-TILT_DEG) = CW)
    cx_img, cy_img = W_BP * 0.5, H_BP * 0.5
    ang = math.radians(TILT_DEG)  # CW in screen Y-down coordinates
    ca, sa = math.cos(ang), math.sin(ang)

    def rot_pt(x: float, y: float) -> list[float]:
        dx, dy = x - cx_img, y - cy_img
        return [round(cx_img + dx * ca - dy * sa, 2), round(cy_img + dx * sa + dy * ca, 2)]

    orig_corners = [(bx0, by0), (bx1, by0), (bx1, by1), (bx0, by1)]
    rot_corners = [rot_pt(x, y) for x, y in orig_corners]

    # After straightening, the output PNG maps original (bx0, by0)->(0, 0) at scale ~1.0
    straight_w = bx1 - bx0
    straight_h = by1 - by0
    meta = {
        "image_size": [W_BP, H_BP],
        "tilt_deg": TILT_DEG,
        "rotated_sheet_corners_px": rot_corners,
        "straightened_size": [straight_w, straight_h],
        # Exterior wall centerline corners in straightened image pixel space
        "wall_corners_after_straighten_px": {
            "top_left": [round(ox - bx0 + wt * 0.5, 2), round(oy - by0 + wt * 0.5, 2)],
            "top_right": [round(x_r - bx0 - wt * 0.5, 2), round(oy - by0 + wt * 0.5, 2)],
            "bottom_right": [round(x_r - bx0 - wt * 0.5, 2), round(y_b - by0 - wt * 0.5, 2)],
            "bottom_left": [round(ox - bx0 + wt * 0.5, 2), round(y_b - by0 - wt * 0.5, 2)],
        },
        "calibration_distance_text": "24' 0\"",
        "calibration_distance_in": 288.0,
    }
    out_meta.write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
    print(f"[ep4] Wrote tilted blueprint: {out_png}")
    print(f"[ep4] Wrote blueprint metadata: {out_meta}")


def _save_rgba_png(rgba: bytes, width: int, height: int, out_path: Path) -> None:
    arr = np.frombuffer(rgba, dtype=np.uint8).reshape((height, width, 4))
    out_path.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray(arr[:, :, :3], mode="RGB").save(out_path, "PNG")


def _render_rt_pose(
    sess,
    cam_state: dict,
    time_of_day: float,
    out_path: Path,
    *,
    width: int = 1280,
    height: int = 720,
    samples: int = 128,
    exposure_ev: float = 0.2,
    tone_mapper: str = "aces",
) -> None:
    sess.set_camera_state_json(json.dumps(cam_state))
    sess.set_time_of_day(time_of_day)
    t0 = time.monotonic()
    job = sess.start_photo_render(
        width,
        height,
        samples=samples,
        max_bounces=4,
        tile_size=32,
        exposure_ev=exposure_ev,
        tone_mapper=tone_mapper,
        seed=0,
    )
    res_json = job.wait_json()
    rgba = job.copy_tonemapped_rgba(exposure_ev=exposure_ev, tone_mapper=tone_mapper)
    _save_rgba_png(rgba, width, height, out_path)
    print(f"[ep4] Rendered {out_path.name} ({width}x{height} @ {samples}spp) in {time.monotonic() - t0:.1f}s | {res_json[:120]}")


def generate_raytraces_and_comparison() -> None:
    from EstiSketch import native_3d, project_io
    from EstiSketch.scene_ir import build_scene_ir_from_canvas
    from estisketch_demo_studio.replay import _StagingCanvas

    plan_path = ESTISKETCH_ROOT / "examples" / "demo_houses" / "curved_sunroom_bay_window.esk"
    st = _StagingCanvas()
    project_io.open_project(st, str(plan_path))
    ir = build_scene_ir_from_canvas(st)

    sess = native_3d.create_native_session()
    user_dir = Path.home() / ".config" / "estisketch" / "assets_3d" / "user"
    if user_dir.is_dir():
        sess.add_asset_root(str(user_dir))
    reg: dict = {}
    try:
        native_3d.register_canvas_textures(st, sess, reg)
    except Exception as exc:
        print(f"[ep4] register_canvas_textures warning: {exc}")
    sess.load_scene(ir.to_json())
    sess.set_ground_plane_enabled(True)
    sess.set_ssao_enabled(True)
    sess.set_auto_hide_roofs(False)

    # Interior hero pose: bright sunlit dollhouse cutaway showcasing Great Room, Kitchen & Curved Sunroom
    interior_cam = {
        "mode": "orbit",
        "target": [1.55, 0.0, 1.15],
        "yaw_rad": -0.72,
        "pitch_rad": 0.78,
        "distance_m": 13.6,
        "walk_eye": [-1.25, -1.65, 1.52],
        "walk_yaw_rad": 0.30,
        "walk_pitch_rad": -0.04,
        "fov_deg": 48.0,
    }
    interior_tod = 10.5
    interior_ev = 0.15

    # Exterior hero pose: low golden-hour 3/4 view showcasing the Curved Sunroom bay window facade
    exterior_cam = {
        "mode": "orbit",
        "target": [1.8, 0.0, 1.65],
        "yaw_rad": 0.52,
        "pitch_rad": 0.24,
        "distance_m": 14.5,
        "walk_eye": [12.0, -8.0, 1.7],
        "walk_yaw_rad": 2.4,
        "walk_pitch_rad": -0.05,
        "fov_deg": 45.0,
    }
    exterior_tod = 15.8
    exterior_ev = 0.05

    int_png = ASSETS_DIR / "raytrace_final_interior.png"
    ext_png = ASSETS_DIR / "raytrace_final_exterior.png"
    ogl_png = ASSETS_DIR / "opengl_interior_ref.png"

    # Build cutaway copy (roofs hidden + auto_hide_roofs=True) for bright sunlit interior raytrace
    st_cut = _StagingCanvas()
    project_io.open_project(st_cut, str(plan_path))
    for rf in st_cut.roofs:
        rf.visible = False
    ir_cut = build_scene_ir_from_canvas(st_cut)
    sess.set_auto_hide_roofs(True)
    sess.load_scene(ir_cut.to_json())
    _render_rt_pose(sess, interior_cam, interior_tod, int_png, samples=128, exposure_ev=interior_ev, tone_mapper="aces")

    # Matching OpenGL cutaway ref at the exact same camera Pose & Sun Angle
    ogl_ok = False
    try:
        sess.set_camera_state_json(json.dumps(interior_cam))
        sess.set_time_of_day(interior_tod)
        rgba_gl = sess.render_offscreen_rgba(1280, 720)
        if len(rgba_gl) == 1280 * 720 * 4:
            _save_rgba_png(rgba_gl, 1280, 720, ogl_png)
            ogl_ok = True
            print(f"[ep4] Rendered matching OpenGL ref: {ogl_png.name}")
    except Exception as exc:
        print(f"[ep4] offscreen GL unavailable ({exc}); will fallback after recording")

    # Exterior full-roof render (golden hour)
    sess.set_auto_hide_roofs(False)
    sess.load_scene(ir.to_json())
    _render_rt_pose(sess, exterior_cam, exterior_tod, ext_png, samples=128, exposure_ev=exterior_ev, tone_mapper="aces")

    presets = {
        "interior": {
            "camera_state": interior_cam,
            "time_of_day": interior_tod,
            "exposure_ev": interior_ev,
            "tone_mapper": "aces",
            "hide_roofs_and_ceilings": True,
        },
        "exterior": {
            "camera_state": exterior_cam,
            "time_of_day": exterior_tod,
            "exposure_ev": exterior_ev,
            "tone_mapper": "aces",
        },
        "walk_path": {
            "start_eye": [-1.35, -1.75, 1.56],
            "start_yaw": 0.30,
            "start_pitch": -0.04,
            "mid_eye": [2.25, -0.35, 1.56],
            "mid_yaw": 0.08,
            "mid_pitch": -0.03,
            "end_eye": [4.95, 0.20, 1.56],
            "end_yaw": -0.25,
            "end_pitch": -0.04,
            "fov_deg": 56.0,
        },
        "opengl_ref_ready": ogl_ok,
    }
    presets_path = ASSETS_DIR / "raytrace_camera_presets.json"
    presets_path.write_text(json.dumps(presets, indent=2) + "\n", encoding="utf-8")
    print(f"[ep4] Wrote camera presets: {presets_path}")

    if ogl_ok:
        build_comparison_card(ogl_png, int_png, ASSETS_DIR / "opengl_vs_raytrace_card.png")


def build_comparison_card(opengl_png: Path, raytrace_png: Path, out_path: Path) -> None:
    """Create 1920x1080 split-screen comparison graphic (OpenGL vs Native Rust Raytracer)."""
    W, H = 1920, 1080
    # Dark architectural header + footer frame
    canvas = Image.new("RGB", (W, H), (11, 22, 38))
    d = ImageDraw.Draw(canvas)

    # Fit both aligned images inside the main 1920x864 window
    win_y0, win_h = 118, 864
    ogl = Image.open(opengl_png).convert("RGB").resize((W, win_h), Image.Resampling.LANCZOS)
    rt = Image.open(raytrace_png).convert("RGB").resize((W, win_h), Image.Resampling.LANCZOS)

    mid = W // 2
    comp = Image.new("RGB", (W, win_h))
    comp.paste(ogl.crop((0, 0, mid, win_h)), (0, 0))
    comp.paste(rt.crop((mid, 0, W, win_h)), (mid, 0))
    canvas.paste(comp, (0, win_y0))

    # Header bar
    d.rectangle([0, 0, W, 8], fill=(75, 148, 255))
    d.rectangle([0, H - 8, W, H], fill=(75, 148, 255))

    f_title = _load_font(40, bold=True)
    f_badge = _load_font(22, bold=True)
    f_sub = _load_font(19, bold=False)

    title = "REAL-TIME OPENGL VIEWPORT   vs   NATIVE RUST RAYTRACER"
    tb = d.textbbox((0, 0), title, font=f_title)
    d.text(((W - (tb[2] - tb[0])) // 2, 36), title, fill=(244, 248, 255), font=f_title)

    # Glowing vertical divider line
    for w_off, col in ((8, (40, 100, 190)), (4, (90, 165, 255)), (2, (255, 255, 255))):
        d.line([(mid, win_y0), (mid, win_y0 + win_h)], fill=col, width=w_off)

    # Left pill
    d.rounded_rectangle([54, win_y0 + win_h - 94, 490, win_y0 + win_h - 24], radius=12, fill=(10, 20, 34), outline=(120, 175, 255), width=2)
    d.text((76, win_y0 + win_h - 84), "REAL-TIME OPENGL VIEWPORT", fill=(160, 205, 255), font=f_badge)
    d.text((76, win_y0 + win_h - 54), "60 FPS Interactive Modeling & Walkthrough", fill=(220, 232, 248), font=f_sub)

    # Right pill (wider padding so full label fits comfortably)
    d.rounded_rectangle([W - 608, win_y0 + win_h - 94, W - 44, win_y0 + win_h - 24], radius=12, fill=(10, 20, 34), outline=(120, 175, 255), width=2)
    d.text((W - 582, win_y0 + win_h - 84), "NATIVE RUST RAYTRACER (estisketch_3d_rt)", fill=(160, 205, 255), font=f_badge)
    d.text((W - 582, win_y0 + win_h - 54), "128 spp • Path-Traced GI • ACES Filmic", fill=(220, 232, 248), font=f_sub)

    # Footer note
    foot = "Curved Sunroom & Bay Window  •  Exact Same Camera Pose & Sun Angle  •  Open-Source EstiSketch Core"
    fb = d.textbbox((0, 0), foot, font=f_sub)
    d.text(((W - (fb[2] - fb[0])) // 2, 1018), foot, fill=(168, 188, 214), font=f_sub)

    canvas.save(out_path, "PNG")
    print(f"[ep4] Wrote comparison card: {out_path}")


def main() -> None:
    ASSETS_DIR.mkdir(parents=True, exist_ok=True)
    generate_tilted_blueprint(
        ASSETS_DIR / "sample_tilted_blueprint.png",
        ASSETS_DIR / "sample_tilted_blueprint_meta.json",
    )
    generate_raytraces_and_comparison()


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""Reusable EstiSketch tutorial end-card generator with live episode preview stills.

Use this whenever a new episode finishes so the **previous** episode's end card
automatically showcases a clean cropped 3D screenshot from the new episode (with
no awkward "Recommended Video / YouTube End-Screen Slot" placeholder box).

Example (updating Episode 1's end card with a hero frame from Episode 2)::

    python3 tutorials/end_card_builder.py \
      --out tutorials/ep01_getting_started/assets/ep01_end_card.png \
      --next-ep 2 \
      --title "Multi-Story Homes, Stairs, Roofs & Framing" \
      --short-title "Multi-Story, Winders, Guardrails & Framing" \
      --highlights "Multi-Story Levels, Layers & Ghost Tracing" \
                   "Open-to-Below Floor Openings in 2D & 3D" \
                   "Code-Compliant Winder Stairs & Guardrails" \
                   "Porch Columns, Glulam Beams & Roof Lines" \
      --from-video tutorials/ep02_multistory_framing/ep02_final.mp4 \
      --timestamp 118.5 \
      --crop 150,175,1380,867 \
      --preview-out tutorials/ep01_getting_started/assets/ep02_preview_still.png
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import subprocess
from typing import Sequence

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parent
ESTISKETCH_ROOT = REPO_ROOT.parent / "EstiSketch"
LOGO_PATH = ESTISKETCH_ROOT / "src" / "EstiSketch" / "Icons" / "estisketch.png"

W, H = 1920, 1080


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


def _make_blueprint_base() -> Image.Image:
    """Create EstiSketch dark architectural blueprint 1920x1080 RGBA background."""
    yy = np.linspace(0.0, 1.0, H, dtype=np.float32)[:, None]
    xx = np.linspace(0.0, 1.0, W, dtype=np.float32)[None, :]

    t = 0.55 * yy + 0.45 * xx
    r = (10.0 * (1.0 - t) + 27.0 * t).astype(np.uint8)
    g = (23.0 * (1.0 - t) + 35.0 * t).astype(np.uint8)
    b = (43.0 * (1.0 - t) + 46.0 * t).astype(np.uint8)

    dx = (xx - 0.68) * 1.25
    dy = (yy - 0.48) * 1.15
    glow = np.exp(-(dx * dx + dy * dy) * 3.4)
    r = np.clip(r + glow * 24.0, 0, 255).astype(np.uint8)
    g = np.clip(g + glow * 54.0, 0, 255).astype(np.uint8)
    b = np.clip(b + glow * 96.0, 0, 255).astype(np.uint8)

    alpha = np.full((H, W), 255, dtype=np.uint8)
    img = Image.fromarray(np.stack([r, g, b, alpha], axis=-1), mode="RGBA")

    grid = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    gd = ImageDraw.Draw(grid)
    for x in range(0, W, 40):
        col = (120, 175, 255, 26) if x % 160 == 0 else (120, 175, 255, 11)
        gd.line([(x, 0), (x, H)], fill=col, width=1)
    for y in range(0, H, 40):
        col = (120, 175, 255, 26) if y % 160 == 0 else (120, 175, 255, 11)
        gd.line([(0, y), (W, y)], fill=col, width=1)

    mark_col = (122, 179, 255, 95)
    m, ml = 56, 28
    for cx, cy, sx, sy in (
        (m, m, 1, 1),
        (W - m, m, -1, 1),
        (m, H - m, 1, -1),
        (W - m, H - m, -1, -1),
    ):
        gd.line([(cx, cy), (cx + sx * ml, cy)], fill=mark_col, width=2)
        gd.line([(cx, cy), (cx, cy + sy * ml)], fill=mark_col, width=2)

    return Image.alpha_composite(img, grid)


def extract_hero_preview(
    video_path: Path,
    timestamp_sec: float,
    crop_box: tuple[int, int, int, int] | None,
    out_path: Path,
) -> Path:
    """Extract a crisp frame from ``video_path`` and optionally crop out UI chrome."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = out_path.with_suffix(".raw.png")
    try:
        subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-hide_banner",
                "-loglevel",
                "error",
                "-ss",
                f"{float(timestamp_sec):.3f}",
                "-i",
                str(video_path),
                "-frames:v",
                "1",
                str(tmp_path),
            ],
            check=True,
        )
        img = Image.open(tmp_path).convert("RGB")
        if crop_box is not None:
            x0, y0, x1, y1 = crop_box
            img = img.crop((x0, y0, x1, y1))
        img.save(out_path, "PNG")
        print(f"[end_card] Extracted preview still ({img.width}x{img.height}): {out_path}")
        return out_path
    finally:
        tmp_path.unlink(missing_ok=True)


def render_episode_end_card(
    out_path: Path,
    *,
    next_ep_number: int,
    next_ep_title: str,
    next_ep_short_title: str,
    highlights: Sequence[str] = (),
    preview_image_path: Path | None = None,
) -> None:
    """Render a polished 1920x1080 end card featuring a real next-episode screenshot."""
    base = _make_blueprint_base()
    overlay = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(overlay)

    # Top & bottom brand accent bars
    d.rectangle([0, 0, W, 8], fill=(75, 148, 255, 255))
    d.rectangle([0, H - 10, W, H], fill=(75, 148, 255, 255))

    # Header block
    f_eyebrow = _load_font(23, bold=True)
    eyebrow = "THANKS FOR WATCHING  •  UP NEXT IN THE SERIES"
    eb = d.textbbox((0, 0), eyebrow, font=f_eyebrow)
    d.text(((W - (eb[2] - eb[0])) // 2, 68), eyebrow, fill=(142, 185, 245, 240), font=f_eyebrow)

    f_title = _load_font(52, bold=True)
    headline = f"Episode {next_ep_number}: {next_ep_title}"
    hb = d.textbbox((0, 0), headline, font=f_title)
    if hb[2] - hb[0] > W - 180:
        f_title = _load_font(44, bold=True)
        hb = d.textbbox((0, 0), headline, font=f_title)
    d.text(((W - (hb[2] - hb[0])) // 2, 116), headline, fill=(255, 255, 255, 255), font=f_title)

    f_sub = _load_font(25, bold=False)
    sub = "Free & Open-Source EstiSketch Core  •  estisketch.com"
    sb = d.textbbox((0, 0), sub, font=f_sub)
    d.text(((W - (sb[2] - sb[0])) // 2, 188), sub, fill=(184, 202, 224, 228), font=f_sub)

    # ── Left Column: Subscribe badge + Next-Episode Highlights (no empty placeholder slot) ──
    left_cx = 472
    sub_cy, sub_r = 398, 106

    # Soft halo behind Subscribe circle
    halo = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    ImageDraw.Draw(halo).ellipse(
        [left_cx - sub_r - 12, sub_cy - sub_r - 12, left_cx + sub_r + 12, sub_cy + sub_r + 12],
        fill=(75, 148, 255, 58),
    )
    halo = halo.filter(ImageFilter.GaussianBlur(18))
    base = Image.alpha_composite(base, halo)

    d.ellipse(
        [left_cx - sub_r, sub_cy - sub_r, left_cx + sub_r, sub_cy + sub_r],
        fill=(14, 26, 44, 220),
        outline=(92, 160, 255, 230),
        width=4,
    )
    if LOGO_PATH.is_file():
        logo = Image.open(LOGO_PATH).convert("RGBA")
        logo.thumbnail((102, 102), Image.Resampling.LANCZOS)
        mask = Image.new("L", logo.size, 0)
        ImageDraw.Draw(mask).rounded_rectangle(
            [0, 0, logo.width - 1, logo.height - 1], radius=20, fill=255
        )
        logo.putalpha(mask)
        overlay.alpha_composite(logo, (left_cx - logo.width // 2, sub_cy - logo.height // 2 - 18))

    f_sub_btn = _load_font(22, bold=True)
    slb = d.textbbox((0, 0), "SUBSCRIBE", font=f_sub_btn)
    d.text(
        (left_cx - (slb[2] - slb[0]) // 2, sub_cy + 46),
        "SUBSCRIBE",
        fill=(255, 255, 255, 248),
        font=f_sub_btn,
    )

    # Highlights panel below Subscribe circle
    hl_x0, hl_y0, hl_w, hl_h = 128, 540, 688, 268
    d.rounded_rectangle(
        [hl_x0, hl_y0, hl_x0 + hl_w, hl_y0 + hl_h],
        radius=16,
        fill=(14, 26, 44, 198),
        outline=(118, 178, 255, 135),
        width=2,
    )
    f_hl_eye = _load_font(19, bold=True)
    f_hl_item = _load_font(25, bold=False)
    d.text(
        (hl_x0 + 32, hl_y0 + 24),
        f"WHAT'S IN EPISODE {next_ep_number}",
        fill=(136, 186, 252, 245),
        font=f_hl_eye,
    )
    d.rounded_rectangle(
        [hl_x0 + 32, hl_y0 + 54, hl_x0 + 138, hl_y0 + 58],
        radius=2,
        fill=(75, 148, 255, 230),
    )

    for idx, item in enumerate(list(highlights)[:4]):
        iy = hl_y0 + 78 + idx * 45
        # Clean blue checkmark dot
        d.ellipse([hl_x0 + 32, iy + 5, hl_x0 + 52, iy + 25], fill=(75, 148, 255, 235))
        d.line([(hl_x0 + 37, iy + 15), (hl_x0 + 41, iy + 19), (hl_x0 + 47, iy + 11)], fill=(255, 255, 255, 255), width=2)
        d.text((hl_x0 + 66, iy), item, fill=(235, 242, 252, 245), font=f_hl_item)

    # ── Right Hero Preview Card (exact 16:9: 896 x 504, aligns with YouTube Video slot) ──
    px, py, pw, ph = 886, 294, 896, 504
    shadow = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    ImageDraw.Draw(shadow).rounded_rectangle(
        [px + 6, py + 12, px + pw + 6, py + ph + 12],
        radius=22,
        fill=(0, 0, 0, 145),
    )
    shadow = shadow.filter(ImageFilter.GaussianBlur(18))
    base = Image.alpha_composite(base, shadow)

    card_mask = Image.new("L", (pw, ph), 0)
    ImageDraw.Draw(card_mask).rounded_rectangle([0, 0, pw - 1, ph - 1], radius=20, fill=255)

    if preview_image_path is not None and Path(preview_image_path).is_file():
        still = Image.open(preview_image_path).convert("RGBA")
        still = ImageOps.fit(still, (pw, ph), method=Image.Resampling.LANCZOS, centering=(0.5, 0.5))
    else:
        still = Image.new("RGBA", (pw, ph), (22, 38, 60, 255))

    # Subtle bottom gradient scrim for clean title legibility
    scrim = Image.new("RGBA", (pw, ph), (0, 0, 0, 0))
    s_arr = np.zeros((ph, pw, 4), dtype=np.uint8)
    grad_h = int(ph * 0.36)
    ys = np.linspace(0.0, 1.0, grad_h, dtype=np.float32)[:, None]
    s_arr[ph - grad_h :, :, 0] = 8
    s_arr[ph - grad_h :, :, 1] = 18
    s_arr[ph - grad_h :, :, 2] = 32
    s_arr[ph - grad_h :, :, 3] = (ys * ys * 215.0).astype(np.uint8)
    scrim = Image.fromarray(s_arr, mode="RGBA")
    still = Image.alpha_composite(still, scrim)

    # Subtle top-left pill badge
    sd = ImageDraw.Draw(still)
    badge = f"UP NEXT  •  EPISODE {next_ep_number}"
    f_badge = _load_font(20, bold=True)
    bb = sd.textbbox((0, 0), badge, font=f_badge)
    bw, bh = (bb[2] - bb[0]) + 34, (bb[3] - bb[1]) + 18
    sd.rounded_rectangle(
        [24, 22, 24 + bw, 22 + bh],
        radius=bh // 2,
        fill=(10, 22, 40, 215),
        outline=(118, 178, 255, 220),
        width=2,
    )
    sd.text((24 + 17 - bb[0], 22 + (bh - (bb[3] - bb[1])) // 2 - bb[1]), badge, fill=(182, 218, 255, 255), font=f_badge)

    # Bottom-left caption
    f_cap = _load_font(30, bold=True)
    sd.text((28, ph - 58), next_ep_short_title, fill=(255, 255, 255, 255), font=f_cap)

    # Subtle centered circular play indicator
    pcx, pcy, pr = pw // 2, ph // 2 - 8, 44
    sd.ellipse([pcx - pr, pcy - pr, pcx + pr, pcy + pr], fill=(12, 24, 42, 170), outline=(255, 255, 255, 225), width=3)
    sd.polygon(
        [(pcx - 12, pcy - 18), (pcx - 12, pcy + 18), (pcx + 19, pcy)],
        fill=(255, 255, 255, 240),
    )

    overlay.paste(still, (px, py), card_mask)

    # Crisp outer highlight border on preview card
    d.rounded_rectangle(
        [px, py, px + pw, py + ph],
        radius=20,
        outline=(118, 178, 255, 210),
        width=3,
    )

    # Clean footer callout
    foot = "Like & Subscribe for the full EstiSketch Core tutorial series"
    fb = d.textbbox((0, 0), foot, font=f_sub)
    d.text(((W - (fb[2] - fb[0])) // 2, 922), foot, fill=(184, 202, 224, 225), font=f_sub)

    out = Image.alpha_composite(base, overlay)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out.convert("RGB").save(out_path, "PNG")
    print(f"[end_card] Wrote end card: {out_path}")


def _parse_crop(raw: str | None) -> tuple[int, int, int, int] | None:
    if not raw:
        return None
    parts = [int(p.strip()) for p in raw.split(",")]
    if len(parts) != 4:
        raise ValueError("--crop must be x0,y0,x1,y1")
    return (parts[0], parts[1], parts[2], parts[3])


def main() -> None:
    parser = argparse.ArgumentParser(description="Render an EstiSketch episode end card with next-episode preview.")
    parser.add_argument("--out", required=True, help="Output 1920x1080 end-card PNG path")
    parser.add_argument("--next-ep", type=int, required=True, help="Next episode number")
    parser.add_argument("--title", required=True, help="Full next episode title (without 'Episode N: ')")
    parser.add_argument("--short-title", required=True, help="Concise caption shown on the preview still")
    parser.add_argument("--highlights", nargs="*", default=[], help="Up to 4 short bullet highlights")
    parser.add_argument("--from-video", default=None, help="Source MP4 to extract hero preview frame from")
    parser.add_argument("--timestamp", type=float, default=0.0, help="Timestamp (sec) in --from-video")
    parser.add_argument("--crop", default=None, help="Optional crop box x0,y0,x1,y1 to remove UI chrome")
    parser.add_argument("--preview-image", default=None, help="Use an existing PNG instead of extracting from video")
    parser.add_argument("--preview-out", default=None, help="Where to save extracted preview PNG")
    args = parser.parse_args()

    preview_path: Path | None = Path(args.preview_image) if args.preview_image else None
    if args.from_video:
        vid = Path(args.from_video)
        p_out = Path(args.preview_out) if args.preview_out else Path(args.out).with_name(f"ep{args.next_ep:02d}_preview_still.png")
        preview_path = extract_hero_preview(vid, args.timestamp, _parse_crop(args.crop), p_out)

    render_episode_end_card(
        Path(args.out),
        next_ep_number=args.next_ep,
        next_ep_title=args.title,
        next_ep_short_title=args.short_title,
        highlights=args.highlights,
        preview_image_path=preview_path,
    )


if __name__ == "__main__":
    main()

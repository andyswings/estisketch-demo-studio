#!/usr/bin/env python3
"""Generate Episode 2 title card, chapter lower-thirds, end card, piano copy & voiceover.

Usage::

    python3 generate_assets_ep2.py --mode cards
    python3 generate_assets_ep2.py --mode voiceover --edit-plan ../raw/ep02_edit_plan.json
    python3 generate_assets_ep2.py --mode all
"""

from __future__ import annotations

import argparse
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
from typing import Sequence

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

SCRIPT_DIR = Path(__file__).resolve().parent
EP_DIR = SCRIPT_DIR.parent
REPO_ROOT = EP_DIR.parent.parent
ESTISKETCH_ROOT = REPO_ROOT.parent / "EstiSketch"
LOGO_PATH = ESTISKETCH_ROOT / "src" / "EstiSketch" / "Icons" / "estisketch.png"
EP1_PIANO_WAV = REPO_ROOT / "tutorials" / "ep01_getting_started" / "assets" / "bg_piano_loop.wav"
ASSETS_DIR = EP_DIR / "assets"

W, H = 1920, 1080

LOWER_THIRDS: tuple[tuple[str, str, str], ...] = (
    ("lt_01_layers_levels.png", "01  •  MULTI-STORY ORGANIZATION", "Layers & Levels"),
    ("lt_02_floor_openings.png", "02  •  OPEN-TO-BELOW", "Floor Openings"),
    ("lt_03_stairs_railings.png", "03  •  CIRCULATION & SAFETY", "Stairs & Railings"),
    ("lt_04_columns_beams.png", "04  •  STRUCTURAL SUPPORT", "Columns & Beams"),
    ("lt_05_roof_lines.png", "05  •  ROOF GEOMETRY", "Roof Lines"),
)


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

    dx = (xx - 0.24) * 1.4
    dy = (yy - 0.40) * 1.1
    glow = np.exp(-(dx * dx + dy * dy) * 3.8)
    r = np.clip(r + glow * 26.0, 0, 255).astype(np.uint8)
    g = np.clip(g + glow * 58.0, 0, 255).astype(np.uint8)
    b = np.clip(b + glow * 102.0, 0, 255).astype(np.uint8)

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


def _draw_multistory_elevation(draw: ImageDraw.ImageDraw, ox: int, oy: int, scale: float, alpha: int = 76) -> None:
    """Draw decorative two-story elevation & gable roof CAD linework."""
    line = (145, 196, 255, alpha)
    dim = (122, 179, 255, max(20, alpha - 20))
    bw = int(380 * scale)
    fh = int(125 * scale)

    # Foundation + Level 1 + Level 2
    draw.rectangle([ox, oy, ox + bw, oy + fh * 2], outline=line, width=4)
    draw.line([(ox, oy + fh), (ox + bw, oy + fh)], fill=line, width=3)

    # Porch overhang + posts on left half
    px_end = ox + int(190 * scale)
    draw.line([(ox - int(22 * scale), oy + fh), (px_end, oy + fh)], fill=line, width=3)
    for k in range(4):
        px = ox - int(10 * scale) + int(k * 62 * scale)
        draw.line([(px, oy + fh), (px, oy + fh * 2)], fill=line, width=3)

    # Gable roof pitch lines
    peak_x = ox + bw // 2
    peak_y = oy - int(96 * scale)
    over = int(28 * scale)
    draw.polygon([(ox - over, oy), (peak_x, peak_y), (ox + bw + over, oy)], outline=line, width=4)

    # Windows on Level 1 & Level 2
    ww, wh = int(46 * scale), int(56 * scale)
    for wy in (oy + int(34 * scale), oy + fh + int(34 * scale)):
        for frac in (0.18, 0.45, 0.72):
            wx = ox + int(bw * frac) - ww // 2
            draw.rectangle([wx, wy, wx + ww, wy + wh], outline=dim, width=2)
            draw.line([(wx, wy + wh // 2), (wx + ww, wy + wh // 2)], fill=dim, width=1)
            draw.line([(wx + ww // 2, wy), (wx + ww // 2, wy + wh)], fill=dim, width=1)

    # Stair tread icon inside Level 1 right
    sx0 = ox + int(bw * 0.62)
    sy0 = oy + fh * 2 - int(8 * scale)
    for i in range(6):
        st_x = sx0 + int(i * 14 * scale)
        st_y = sy0 - int(i * 14 * scale)
        draw.line([(st_x, st_y), (st_x + int(14 * scale), st_y)], fill=dim, width=2)
        draw.line([(st_x + int(14 * scale), st_y), (st_x + int(14 * scale), st_y - int(14 * scale))], fill=dim, width=2)

    # Story elevation dimension marks
    dx = ox + bw + int(34 * scale)
    draw.line([(dx, oy), (dx, oy + fh * 2)], fill=dim, width=2)
    for ty in (oy, oy + fh, oy + fh * 2):
        draw.line([(ox + bw + 8, ty), (dx + 10, ty)], fill=dim, width=1)
    f_sm = _load_font(max(13, int(17 * scale)), bold=False)
    draw.text((dx + 12, oy + fh // 2 - 10), "LVL 2", fill=dim, font=f_sm)
    draw.text((dx + 12, oy + fh + fh // 2 - 10), "LVL 1", fill=dim, font=f_sm)


def generate_title_card(out_path: Path) -> None:
    """Render 1920x1080 EstiSketch Episode 2 title card PNG."""
    base = _make_blueprint_base()
    overlay = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(overlay)

    _draw_multistory_elevation(d, 1185, 360, 1.48, alpha=78)
    d.rectangle([0, H - 10, W, H], fill=(75, 148, 255, 255))

    logo_x, logo_y = 128, 165
    if LOGO_PATH.is_file():
        logo = Image.open(LOGO_PATH).convert("RGBA")
        logo.thumbnail((112, 112), Image.Resampling.LANCZOS)
        mask = Image.new("L", logo.size, 0)
        ImageDraw.Draw(mask).rounded_rectangle([0, 0, logo.width - 1, logo.height - 1], radius=22, fill=255)
        logo.putalpha(mask)
        glow = Image.new("RGBA", (150, 150), (0, 0, 0, 0))
        ImageDraw.Draw(glow).rounded_rectangle([16, 16, 134, 134], radius=26, fill=(75, 148, 255, 72))
        glow = glow.filter(ImageFilter.GaussianBlur(16))
        base.alpha_composite(glow, (logo_x - 19, logo_y - 19))
        overlay.alpha_composite(logo, (logo_x, logo_y))
        wm_x = logo_x + logo.width + 26
    else:
        wm_x = logo_x

    f_brand = _load_font(44, bold=True)
    f_tag = _load_font(22, bold=True)
    d.text((wm_x, logo_y + 14), "EstiSketch", fill=(242, 246, 252, 255), font=f_brand)
    d.text((wm_x, logo_y + 66), "OPEN-SOURCE 2D / 3D FLOOR PLAN DRAFTING", fill=(142, 185, 245, 230), font=f_tag)

    badge_text = "CORE TUTORIAL SERIES  •  EPISODE 2"
    f_badge = _load_font(24, bold=True)
    bbox = d.textbbox((0, 0), badge_text, font=f_badge)
    tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
    bw, bh = tw + 48, th + 28
    bx, by = 128, 340
    d.rounded_rectangle(
        [bx, by, bx + bw, by + bh],
        radius=bh // 2,
        fill=(75, 148, 255, 58),
        outline=(118, 178, 255, 190),
        width=2,
    )
    d.text((bx + 24 - bbox[0], by + (bh - th) // 2 - bbox[1]), badge_text, fill=(176, 214, 255, 255), font=f_badge)

    f_title = _load_font(74, bold=True)
    f_sub = _load_font(31, bold=False)
    d.text((128, 426), "Episode 2:", fill=(122, 179, 255, 255), font=f_title)
    d.text((128, 514), "Multi-Story Homes,\nStairs, Roofs & Framing", fill=(255, 255, 255, 255), font=f_title, spacing=10)

    d.rounded_rectangle([128, 742, 360, 750], radius=4, fill=(75, 148, 255, 255))
    d.text(
        (128, 782),
        "Levels  •  Floor Openings  •  Winders & Guardrails  •  Columns & Beams  •  Roof Lines",
        fill=(198, 212, 232, 240),
        font=f_sub,
    )

    out = Image.alpha_composite(base, overlay)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out.convert("RGB").save(out_path, "PNG")
    print(f"[assets] Wrote title card: {out_path}")


def generate_lower_third(out_path: Path, eyebrow: str, title: str) -> None:
    """Render transparent 1920x1080 chapter lower-third callout PNG."""
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)

    f_eye = _load_font(20, bold=True)
    f_title = _load_font(42, bold=True)

    eb = d.textbbox((0, 0), eyebrow, font=f_eye)
    tb = d.textbbox((0, 0), title, font=f_title)
    text_w = max(eb[2] - eb[0], tb[2] - tb[0])

    pad_x = 34
    card_w = max(420, text_w + pad_x * 2 + 18)
    card_h = 112
    x0, y0 = 72, H - 186

    # Soft drop shadow
    shadow = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    ImageDraw.Draw(shadow).rounded_rectangle(
        [x0 + 4, y0 + 8, x0 + card_w + 4, y0 + card_h + 8],
        radius=16,
        fill=(0, 0, 0, 110),
    )
    shadow = shadow.filter(ImageFilter.GaussianBlur(10))
    img = Image.alpha_composite(img, shadow)
    d = ImageDraw.Draw(img)

    # Frosted dark-navy card
    d.rounded_rectangle(
        [x0, y0, x0 + card_w, y0 + card_h],
        radius=14,
        fill=(12, 24, 42, 228),
        outline=(118, 178, 255, 165),
        width=2,
    )
    # Left accent bar
    d.rounded_rectangle(
        [x0 + 10, y0 + 16, x0 + 18, y0 + card_h - 16],
        radius=4,
        fill=(75, 148, 255, 255),
    )

    tx = x0 + 36
    d.text((tx, y0 + 20 - eb[1]), eyebrow, fill=(142, 185, 245, 255), font=f_eye)
    d.text((tx, y0 + 50 - tb[1]), title, fill=(255, 255, 255, 255), font=f_title)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    img.save(out_path, "PNG")
    print(f"[assets] Wrote lower-third: {out_path}")


def generate_end_card(out_path: Path) -> None:
    """Render 1920x1080 Episode 2 end card teasing Episode 3 with YouTube safe zones."""
    base = _make_blueprint_base()
    overlay = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(overlay)

    d.rectangle([0, 0, W, 8], fill=(75, 148, 255, 255))
    d.rectangle([0, H - 10, W, H], fill=(75, 148, 255, 255))

    f_eyebrow = _load_font(24, bold=True)
    eyebrow = "THANKS FOR WATCHING  •  UP NEXT IN THE SERIES"
    eb = d.textbbox((0, 0), eyebrow, font=f_eyebrow)
    d.text(((W - (eb[2] - eb[0])) // 2, 74), eyebrow, fill=(142, 185, 245, 235), font=f_eyebrow)

    f_title = _load_font(50, bold=True)
    headline = "Episode 3: Interiors, Kitchens, Fixtures & the 3D Asset Library"
    hb = d.textbbox((0, 0), headline, font=f_title)
    d.text(((W - (hb[2] - hb[0])) // 2, 126), headline, fill=(255, 255, 255, 255), font=f_title)

    f_sub = _load_font(26, bold=False)
    sub = "Free & Open-Source EstiSketch Core  •  estisketch.com"
    sb = d.textbbox((0, 0), sub, font=f_sub)
    d.text(((W - (sb[2] - sb[0])) // 2, 202), sub, fill=(184, 202, 224, 225), font=f_sub)

    card_fill = (16, 26, 40, 175)
    card_border = (118, 178, 255, 165)
    f_slot_title = _load_font(24, bold=True)
    f_slot_sub = _load_font(20, bold=False)

    lx, ly, lw, lh = 130, 355, 600, 338
    d.rounded_rectangle([lx, ly, lx + lw, ly + lh], radius=16, fill=card_fill, outline=card_border, width=3)
    d.text((lx + 34, ly + 132), "RECOMMENDED VIDEO", fill=(142, 185, 245, 220), font=f_slot_sub)
    d.text((lx + 34, ly + 168), "YouTube End-Screen Slot", fill=(235, 242, 252, 240), font=f_slot_title)

    scx, scy, sr = W // 2, 524, 122
    d.ellipse([scx - sr, scy - sr, scx + sr, scy + sr], fill=card_fill, outline=(75, 148, 255, 210), width=4)
    if LOGO_PATH.is_file():
        logo = Image.open(LOGO_PATH).convert("RGBA")
        logo.thumbnail((116, 116), Image.Resampling.LANCZOS)
        mask = Image.new("L", logo.size, 0)
        ImageDraw.Draw(mask).rounded_rectangle([0, 0, logo.width - 1, logo.height - 1], radius=24, fill=255)
        logo.putalpha(mask)
        overlay.alpha_composite(logo, (scx - logo.width // 2, scy - logo.height // 2 - 20))
    sub_lbl = "SUBSCRIBE"
    slb = d.textbbox((0, 0), sub_lbl, font=f_slot_title)
    d.text((scx - (slb[2] - slb[0]) // 2, scy + 52), sub_lbl, fill=(255, 255, 255, 245), font=f_slot_title)

    rx, ry, rw, rh = W - 130 - 600, 355, 600, 338
    d.rounded_rectangle([rx, ry, rx + rw, ry + rh], radius=16, fill=card_fill, outline=card_border, width=3)
    d.text((rx + 34, ry + 132), "NEXT EPISODE", fill=(142, 185, 245, 220), font=f_slot_sub)
    d.text((rx + 34, ry + 168), "Kitchens, Fixtures & 3D Asset Library", fill=(235, 242, 252, 240), font=f_slot_title)

    foot = "Like & Subscribe for the full EstiSketch Core tutorial series"
    fb = d.textbbox((0, 0), foot, font=f_sub)
    d.text(((W - (fb[2] - fb[0])) // 2, 920), foot, fill=(184, 202, 224, 220), font=f_sub)

    out = Image.alpha_composite(base, overlay)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out.convert("RGB").save(out_path, "PNG")
    print(f"[assets] Wrote end card: {out_path}")


def _write_pcm16_wav(path: Path, samples: np.ndarray, sr: int) -> None:
    import wave

    clipped = np.clip(samples, -1.0, 1.0)
    pcm = (clipped * 32767.0).astype(np.int16)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(2 if pcm.ndim == 2 else 1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(pcm.tobytes())


def _synthesize_cue_tts(text: str, out_mp3: Path) -> str:
    uvx = shutil.which("uvx")
    if uvx:
        proc = subprocess.run(
            [
                uvx,
                "--quiet",
                "edge-tts",
                "--voice",
                "en-US-AndrewNeural",
                "--rate=+2%",
                "--text",
                text,
                "--write-media",
                str(out_mp3),
            ],
            capture_output=True,
            text=True,
            timeout=45,
            check=False,
        )
        if proc.returncode == 0 and out_mp3.is_file() and out_mp3.stat().st_size > 1000:
            return "edge-tts"

    from gtts import gTTS

    tts = gTTS(text=text, lang="en", tld="com", slow=False)
    tts.save(str(out_mp3))
    return "gtts"


def _probe_audio_duration(path: Path) -> float:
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


def generate_voiceover(
    out_path: Path,
    cues: Sequence[tuple[float, str]],
    *,
    total_duration_sec: float,
    sr: int = 48000,
) -> list[dict[str, object]]:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="ep02_vo_") as td:
        tmp = Path(td)
        rendered: list[dict[str, object]] = []
        used_engine = "unknown"

        n_total = int(math.ceil(total_duration_sec * sr))
        master = np.zeros((n_total, 2), dtype=np.float32)

        for idx, (start_s, text) in enumerate(cues):
            mp3_p = tmp / f"cue_{idx:02d}.mp3"
            wav_p = tmp / f"cue_{idx:02d}.wav"
            used_engine = _synthesize_cue_tts(text, mp3_p)
            dur = _probe_audio_duration(mp3_p)
            next_start = cues[idx + 1][0] - 0.35 if (idx + 1) < len(cues) else total_duration_sec - 0.8
            avail = max(1.0, next_start - start_s)
            af_parts = []
            if dur > avail:
                tempo = min(1.22, dur / avail)
                af_parts.append(f"atempo={tempo:.3f}")
            cmd = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", str(mp3_p)]
            if af_parts:
                cmd += ["-af", ",".join(af_parts)]
            cmd += ["-ar", str(sr), "-ac", "2", "-c:a", "pcm_s16le", str(wav_p)]
            subprocess.run(cmd, check=True)

            import wave

            with wave.open(str(wav_p), "rb") as wf:
                raw = np.frombuffer(wf.readframes(wf.getnframes()), dtype=np.int16).astype(np.float32) / 32768.0
                ch = wf.getnchannels()
                arr = raw.reshape(-1, ch)
                if ch == 1:
                    arr = np.repeat(arr, 2, axis=1)

            pos = int(round(start_s * sr))
            end_pos = min(n_total, pos + arr.shape[0])
            if end_pos > pos:
                master[pos:end_pos] += arr[: end_pos - pos]

            actual_dur = arr.shape[0] / float(sr)
            rendered.append(
                {
                    "index": idx,
                    "start_sec": round(start_s, 2),
                    "end_sec": round(start_s + actual_dur, 2),
                    "duration_sec": round(actual_dur, 2),
                    "engine": used_engine,
                    "text": text,
                }
            )
            print(f"[vo] Cue {idx:02d} ({used_engine}) @ {start_s:6.2f}s ({actual_dur:4.1f}s / avail {avail:4.1f}s)")

        raw_mix = tmp / "vo_raw.wav"
        _write_pcm16_wav(raw_mix, np.clip(master, -1.0, 1.0), sr)

        subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-hide_banner",
                "-loglevel",
                "error",
                "-i",
                str(raw_mix),
                "-af",
                (
                    "highpass=f=80,"
                    "equalizer=f=220:t=q:w=1.2:g=1.8,"
                    "equalizer=f=3200:t=q:w=1.3:g=1.5,"
                    "acompressor=threshold=-20dB:ratio=2.8:attack=10:release=140,"
                    "loudnorm=I=-16:TP=-1.5:LRA=10"
                ),
                "-ar",
                str(sr),
                "-ac",
                "2",
                "-c:a",
                "pcm_s16le",
                str(out_path),
            ],
            check=True,
        )
        print(f"[assets] Wrote mastered voiceover ({total_duration_sec:.1f}s, engine={used_engine}): {out_path}")
        return rendered


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate Episode 2 visual cards and voiceover.")
    parser.add_argument("--mode", choices=("cards", "voiceover", "all"), default="cards")
    parser.add_argument("--edit-plan", default=str(EP_DIR / "raw" / "ep02_edit_plan.json"))
    args = parser.parse_args()

    ASSETS_DIR.mkdir(parents=True, exist_ok=True)
    if args.mode in ("cards", "all"):
        generate_title_card(ASSETS_DIR / "ep02_title_card.png")
        for fname, eye, title in LOWER_THIRDS:
            generate_lower_third(ASSETS_DIR / fname, eye, title)
        generate_end_card(ASSETS_DIR / "ep02_end_card.png")
        dst_piano = ASSETS_DIR / "bg_piano_loop.wav"
        if EP1_PIANO_WAV.is_file():
            shutil.copy2(EP1_PIANO_WAV, dst_piano)
            print(f"[assets] Reused piano loop: {dst_piano}")
        else:
            raise FileNotFoundError(f"Episode 1 piano loop missing: {EP1_PIANO_WAV}")

    if args.mode in ("voiceover", "all"):
        plan = json.loads(Path(args.edit_plan).read_text(encoding="utf-8"))
        total_dur = float(plan["total_timeline_sec"])
        cues = [(float(c["start_sec"]), str(c["text"])) for c in plan["voiceover_cues"]]
        rendered = generate_voiceover(
            ASSETS_DIR / "ep02_voiceover.wav",
            cues,
            total_duration_sec=total_dur,
        )
        (ASSETS_DIR / "ep02_voiceover_cues.json").write_text(
            json.dumps(rendered, indent=2), encoding="utf-8"
        )


if __name__ == "__main__":
    main()

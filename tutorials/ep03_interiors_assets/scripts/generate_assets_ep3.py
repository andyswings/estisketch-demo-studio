#!/usr/bin/env python3
"""Generate Episode 3 title card, chapter lower-thirds, end card, piano copy & voiceover.

Usage::

    python3 generate_assets_ep3.py --mode cards
    python3 generate_assets_ep3.py --mode voiceover --edit-plan ../raw/ep03_edit_plan.json
    python3 generate_assets_ep3.py --mode all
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

sys.path.insert(0, str(EP_DIR.parent))
from end_card_builder import render_episode_end_card  # noqa: E402

W, H = 1920, 1080

LOWER_THIRDS: tuple[tuple[str, str, str], ...] = (
    ("lt_01_kitchens_cabinets.png", "01  •  PARAMETRIC LAYOUTS & RUNS", "Kitchens & Cabinets"),
    ("lt_02_3d_asset_library.png", "02  •  FURNITURE, APPLIANCES & LIGHTING", "3D Asset Library"),
    ("lt_03_electrical_hvac.png", "03  •  MEP COORDINATION", "Electrical & HVAC"),
    ("lt_04_custom_materials_glb.png", "04  •  TEXTURES, PATTERNS & MESHES", "Custom Materials & .GLB Imports"),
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


def _draw_interior_kitchen_plan(draw: ImageDraw.ImageDraw, ox: int, oy: int, scale: float, alpha: int = 80) -> None:
    """Draw decorative top-down kitchen island & living sofa CAD linework."""
    line = (145, 196, 255, alpha)
    dim = (122, 179, 255, max(20, alpha - 22))
    rw, rh = int(380 * scale), int(280 * scale)

    # Outer kitchen/living shell
    draw.rectangle([ox, oy, ox + rw, oy + rh], outline=line, width=4)

    # North cabinet run + sink under window
    cab_h = int(46 * scale)
    draw.rectangle([ox + int(10 * scale), oy + int(10 * scale), ox + int(270 * scale), oy + int(10 * scale) + cab_h], outline=line, width=3)
    for k in range(4):
        cx = ox + int((10 + k * 65) * scale)
        draw.line([(cx, oy + int(10 * scale)), (cx, oy + int(10 * scale) + cab_h)], fill=dim, width=2)
    # Sink basin
    draw.rectangle([ox + int(90 * scale), oy + int(18 * scale), ox + int(152 * scale), oy + int(48 * scale)], outline=line, width=2)
    draw.rectangle([ox + int(96 * scale), oy + int(23 * scale), ox + int(146 * scale), oy + int(43 * scale)], outline=dim, width=1)

    # West cabinet run + fridge
    draw.rectangle([ox + int(10 * scale), oy + int(10 * scale) + cab_h, ox + int(56 * scale), oy + int(188 * scale)], outline=line, width=3)
    draw.rectangle([ox + int(10 * scale), oy + int(196 * scale), ox + int(62 * scale), oy + int(258 * scale)], outline=line, width=3)
    draw.line([(ox + int(10 * scale), oy + int(227 * scale)), (ox + int(62 * scale), oy + int(227 * scale))], fill=dim, width=2)

    # Center island + 2 pendant light circles
    ix0, iy0 = ox + int(112 * scale), oy + int(106 * scale)
    ix1, iy1 = ox + int(256 * scale), oy + int(172 * scale)
    draw.rectangle([ix0, iy0, ix1, iy1], outline=line, width=3)
    for px in (ox + int(154 * scale), ox + int(214 * scale)):
        py = (iy0 + iy1) // 2
        pr = int(14 * scale)
        draw.ellipse([px - pr, py - pr, px + pr, py + pr], outline=dim, width=2)
        draw.ellipse([px - 4, py - 4, px + 4, py + 4], fill=dim)

    # Herringbone accent lines bottom right
    for i in range(6):
        hx = ox + int((284 + i * 16) * scale)
        hy = oy + int(198 * scale)
        draw.line([(hx, hy), (hx + int(16 * scale), hy + int(24 * scale))], fill=dim, width=1)
        draw.line([(hx + int(16 * scale), hy + int(24 * scale)), (hx, hy + int(48 * scale))], fill=dim, width=1)


def generate_title_card(out_path: Path) -> None:
    """Render 1920x1080 EstiSketch Episode 3 title card PNG."""
    base = _make_blueprint_base()
    overlay = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(overlay)

    _draw_interior_kitchen_plan(d, 1175, 315, 1.56, alpha=82)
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

    badge_text = "CORE TUTORIAL SERIES  •  EPISODE 3"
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
    f_sub = _load_font(30, bold=False)
    d.text((128, 426), "Episode 3:", fill=(122, 179, 255, 255), font=f_title)
    d.text((128, 514), "Interiors, Kitchens &\nthe 3D Asset Library", fill=(255, 255, 255, 255), font=f_title, spacing=10)

    d.rounded_rectangle([128, 742, 360, 750], radius=4, fill=(75, 148, 255, 255))
    d.text(
        (128, 782),
        "Cabinets & Islands  •  Fixture Browser  •  Electrical & HVAC  •  Custom PBR & .GLB",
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
    card_w = max(440, text_w + pad_x * 2 + 18)
    card_h = 112
    x0, y0 = 72, H - 186

    shadow = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    ImageDraw.Draw(shadow).rounded_rectangle(
        [x0 + 4, y0 + 8, x0 + card_w + 4, y0 + card_h + 8],
        radius=16,
        fill=(0, 0, 0, 110),
    )
    shadow = shadow.filter(ImageFilter.GaussianBlur(10))
    img = Image.alpha_composite(img, shadow)
    d = ImageDraw.Draw(img)

    d.rounded_rectangle(
        [x0, y0, x0 + card_w, y0 + card_h],
        radius=14,
        fill=(12, 24, 42, 228),
        outline=(118, 178, 255, 165),
        width=2,
    )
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
    """Render 1920x1080 Episode 3 end card featuring Episode 4's native raytrace render."""
    preview_path = ASSETS_DIR / "ep04_preview_still.png"
    render_episode_end_card(
        out_path,
        next_ep_number=4,
        next_ep_title="Blueprint Tracing, Live 3D & Native Raytracing",
        next_ep_short_title="Blueprints, Walkthroughs & Rust Raytracing",
        highlights=(
            "Import, Straighten & Calibrate Blueprints",
            "Split 2D/3D Orbit & First-Person Walkthroughs",
            "Live Project Summary & Instant 3D Sync",
            "Native Rust Path Tracer (estisketch_3d_rt)",
        ),
        preview_image_path=preview_path if preview_path.is_file() else None,
    )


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
    import time

    uvx = shutil.which("uvx")
    if uvx:
        last_err = ""
        for attempt in range(4):
            proc = subprocess.run(
                [
                    uvx,
                    "--quiet",
                    "edge-tts",
                    "--voice",
                    "en-US-BrianNeural",
                    "--rate=+4%",
                    "--text",
                    text,
                    "--write-media",
                    str(out_mp3),
                ],
                capture_output=True,
                text=True,
                timeout=60,
                check=False,
            )
            if proc.returncode == 0 and out_mp3.is_file() and out_mp3.stat().st_size > 1000:
                return "edge-tts"
            last_err = (proc.stderr or proc.stdout or "").strip()
            time.sleep(1.5 * (attempt + 1))
        raise RuntimeError(f"edge-tts failed after 4 attempts for cue: {text[:40]!r} ({last_err})")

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
    with tempfile.TemporaryDirectory(prefix="ep03_vo_") as td:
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
            overlap_flag = "  [OVERLAP!]" if actual_dur > avail + 0.05 else ""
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
            print(f"[vo] Cue {idx:02d} ({used_engine}) @ {start_s:6.2f}s ({actual_dur:4.1f}s / avail {avail:4.1f}s){overlap_flag}")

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
    parser = argparse.ArgumentParser(description="Generate Episode 3 visual cards and voiceover.")
    parser.add_argument("--mode", choices=("cards", "voiceover", "all"), default="cards")
    parser.add_argument("--edit-plan", default=str(EP_DIR / "raw" / "ep03_edit_plan.json"))
    args = parser.parse_args()

    ASSETS_DIR.mkdir(parents=True, exist_ok=True)
    if args.mode in ("cards", "all"):
        generate_title_card(ASSETS_DIR / "ep03_title_card.png")
        for fname, eye, title in LOWER_THIRDS:
            generate_lower_third(ASSETS_DIR / fname, eye, title)
        generate_end_card(ASSETS_DIR / "ep03_end_card.png")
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
            ASSETS_DIR / "ep03_voiceover.wav",
            cues,
            total_duration_sec=total_dur,
        )
        (ASSETS_DIR / "ep03_voiceover_cues.json").write_text(
            json.dumps(rendered, indent=2), encoding="utf-8"
        )


if __name__ == "__main__":
    main()

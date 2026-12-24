#!/usr/bin/env python3
"""Generate Episode 5 (Core Series Finale) visual assets, finale end card, and voiceover.

Usage::

    python3 generate_assets_ep5.py --mode cards
    python3 generate_assets_ep5.py --mode voiceover --edit-plan ../raw/ep05_edit_plan.json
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
import time
from typing import Sequence

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

SCRIPT_DIR = Path(__file__).resolve().parent
EP_DIR = SCRIPT_DIR.parent
ASSETS_DIR = EP_DIR / "assets"
TUTORIALS_DIR = EP_DIR.parent
REPO_ROOT = TUTORIALS_DIR.parent
ESTISKETCH_ROOT = REPO_ROOT.parent / "EstiSketch"
LOGO_PATH = ESTISKETCH_ROOT / "src" / "EstiSketch" / "Icons" / "estisketch.png"
EP1_PIANO_WAV = TUTORIALS_DIR / "ep01_getting_started" / "assets" / "bg_piano_loop.wav"

W, H = 1920, 1080

LOWER_THIRDS: tuple[tuple[str, str, str], ...] = (
    ("lt_01_image_export.png", "01  •  CLIENT-READY 2D & 3D OUTPUT", "High-Res Image Export"),
    ("lt_02_blender_glb.png", "02  •  GLTF 2.0 BINARY & LIVE SYNC", "Blender (.glb) Export"),
    ("lt_03_mcp_automation.png", "03  •  LOCAL JSON-RPC 2.0 ENDPOINT", "MCP Automation"),
    ("lt_04_recovery_diagnostics.png", "04  •  AUTOSAVE, CRASH & BUG TOOLS", "Recovery & Diagnostics"),
    ("lt_05_addon_manager.png", "05  •  PLUGINS & EXTENSIONS", "Add-on Manager"),
)


def _load_font(size: int, *, bold: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    cands = (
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
    for p in cands:
        if os.path.isfile(p):
            return ImageFont.truetype(p, size=size)
    return ImageFont.load_default()


def _make_blueprint_bg() -> Image.Image:
    yy = np.linspace(0.0, 1.0, H, dtype=np.float32)[:, None]
    xx = np.linspace(0.0, 1.0, W, dtype=np.float32)[None, :]
    t = 0.55 * yy + 0.45 * xx
    r = (10.0 * (1.0 - t) + 27.0 * t).astype(np.uint8)
    g = (23.0 * (1.0 - t) + 35.0 * t).astype(np.uint8)
    b = (43.0 * (1.0 - t) + 48.0 * t).astype(np.uint8)

    dx = (xx - 0.5) * 1.15
    dy = (yy - 0.42) * 1.25
    glow = np.exp(-(dx * dx + dy * dy) * 3.0)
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

    mark_col = (122, 179, 255, 100)
    m, ml = 56, 28
    for cx, cy, sx, sy in ((m, m, 1, 1), (W - m, m, -1, 1), (m, H - m, 1, -1), (W - m, H - m, -1, -1)):
        gd.line([(cx, cy), (cx + sx * ml, cy)], fill=mark_col, width=2)
        gd.line([(cx, cy), (cx, cy + sy * ml)], fill=mark_col, width=2)

    return Image.alpha_composite(img, grid)


def generate_title_card(out_path: Path) -> None:
    """Create 1920x1080 transparent RGBA title card overlay for opener."""
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)

    # Bottom scrim for crisp readability over hook video
    arr = np.zeros((H, W, 4), dtype=np.uint8)
    gh = 440
    ys = np.linspace(0.0, 1.0, gh, dtype=np.float32)[:, None]
    arr[H - gh :, :, 0] = 8
    arr[H - gh :, :, 1] = 18
    arr[H - gh :, :, 2] = 34
    arr[H - gh :, :, 3] = (ys * ys * 228.0).astype(np.uint8)
    img = Image.alpha_composite(img, Image.fromarray(arr, mode="RGBA"))
    d = ImageDraw.Draw(img)

    # Subtle bottom-left brand card (wide enough for title + right logo with generous margin)
    cx, cy, cw, ch = 84, H - 296, 1580, 224
    shadow = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    ImageDraw.Draw(shadow).rounded_rectangle([cx + 4, cy + 8, cx + cw + 4, cy + ch + 8], radius=20, fill=(0, 0, 0, 120))
    shadow = shadow.filter(ImageFilter.GaussianBlur(12))
    img = Image.alpha_composite(img, shadow)
    d = ImageDraw.Draw(img)

    d.rounded_rectangle([cx, cy, cx + cw, cy + ch], radius=20, fill=(10, 22, 40, 226), outline=(112, 174, 255, 190), width=2)
    d.rounded_rectangle([cx + 18, cy + 26, cx + 28, cy + ch - 26], radius=5, fill=(75, 148, 255, 255))

    f_eye = _load_font(22, bold=True)
    f_title = _load_font(50, bold=True)
    f_sub = _load_font(26, bold=False)

    tx = cx + 56
    d.text((tx, cy + 32), "ESTISKETCH CORE TUTORIAL  •  SERIES FINALE", fill=(142, 192, 255, 255), font=f_eye)
    d.text((tx, cy + 74), "Episode 5: Exporting, Blender, MCP & Add-ons", fill=(255, 255, 255, 255), font=f_title)
    d.text((tx, cy + 148), "High-Res Images  •  .GLB Round-Trip  •  Live MCP  •  Diagnostics  •  Extensions", fill=(198, 216, 238, 245), font=f_sub)

    if LOGO_PATH.is_file():
        logo = Image.open(LOGO_PATH).convert("RGBA")
        logo.thumbnail((116, 116), Image.Resampling.LANCZOS)
        mask = Image.new("L", logo.size, 0)
        ImageDraw.Draw(mask).rounded_rectangle([0, 0, logo.width - 1, logo.height - 1], radius=22, fill=255)
        logo.putalpha(mask)
        img.alpha_composite(logo, (cx + cw - logo.width - 42, cy + (ch - logo.height) // 2))

    out_path.parent.mkdir(parents=True, exist_ok=True)
    img.save(out_path, "PNG")
    print(f"[assets] Wrote title card: {out_path}")


def generate_lower_third(out_path: Path, eyebrow: str, title: str) -> None:
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    f_eye = _load_font(18, bold=True)
    f_title = _load_font(34, bold=True)
    tmp_d = ImageDraw.Draw(img)
    eb = tmp_d.textbbox((0, 0), eyebrow, font=f_eye)
    tb = tmp_d.textbbox((0, 0), title, font=f_title)
    text_w = max(eb[2] - eb[0], tb[2] - tb[0])
    card_w = max(460, text_w + 88)
    card_h = 104
    x0, y0 = 64, H - card_h - 68

    shadow = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    ImageDraw.Draw(shadow).rounded_rectangle([x0 + 4, y0 + 8, x0 + card_w + 4, y0 + card_h + 8], radius=16, fill=(0, 0, 0, 110))
    shadow = shadow.filter(ImageFilter.GaussianBlur(10))
    img = Image.alpha_composite(img, shadow)
    d = ImageDraw.Draw(img)

    d.rounded_rectangle([x0, y0, x0 + card_w, y0 + card_h], radius=14, fill=(12, 24, 42, 228), outline=(118, 178, 255, 165), width=2)
    d.rounded_rectangle([x0 + 10, y0 + 16, x0 + 18, y0 + card_h - 16], radius=4, fill=(75, 148, 255, 255))

    tx = x0 + 36
    d.text((tx, y0 + 20 - eb[1]), eyebrow, fill=(142, 185, 245, 255), font=f_eye)
    d.text((tx, y0 + 50 - tb[1]), title, fill=(255, 255, 255, 255), font=f_title)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    img.save(out_path, "PNG")
    print(f"[assets] Wrote lower-third: {out_path}")


def generate_finale_end_card(out_path: Path) -> None:
    """Create 1920x1080 Series Finale end card (NO next-video slot / NO play button box)."""
    base = _make_blueprint_bg()
    ov = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(ov)

    # Top & bottom accent bars
    d.rectangle([0, 0, W, 8], fill=(75, 148, 255, 255))
    d.rectangle([0, H - 10, W, H], fill=(75, 148, 255, 255))

    # Centered Logo with soft glow
    logo_cy = 180
    halo = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    ImageDraw.Draw(halo).ellipse([W // 2 - 96, logo_cy - 96, W // 2 + 96, logo_cy + 96], fill=(75, 148, 255, 65))
    halo = halo.filter(ImageFilter.GaussianBlur(22))
    base = Image.alpha_composite(base, halo)

    if LOGO_PATH.is_file():
        logo = Image.open(LOGO_PATH).convert("RGBA")
        logo.thumbnail((132, 132), Image.Resampling.LANCZOS)
        mask = Image.new("L", logo.size, 0)
        ImageDraw.Draw(mask).rounded_rectangle([0, 0, logo.width - 1, logo.height - 1], radius=26, fill=255)
        logo.putalpha(mask)
        ov.alpha_composite(logo, (W // 2 - logo.width // 2, logo_cy - logo.height // 2))

    # Headline
    f_eye = _load_font(23, bold=True)
    f_title = _load_font(64, bold=True)
    f_sub = _load_font(28, bold=False)

    eye = "ESTISKETCH CORE TUTORIAL SERIES  •  COMPLETE"
    eb = d.textbbox((0, 0), eye, font=f_eye)
    d.text(((W - (eb[2] - eb[0])) // 2, 276), eye, fill=(142, 192, 255, 250), font=f_eye)

    title = "Thanks for Watching!"
    tb = d.textbbox((0, 0), title, font=f_title)
    d.text(((W - (tb[2] - tb[0])) // 2, 316), title, fill=(255, 255, 255, 255), font=f_title)

    sub = "Free & Open-Source Architectural Design for Builders, Remodelers & DIYers"
    sb = d.textbbox((0, 0), sub, font=f_sub)
    d.text(((W - (sb[2] - sb[0])) // 2, 398), sub, fill=(192, 210, 232, 240), font=f_sub)

    # 5-Episode Milestone Strip
    milestones = [
        ("EP 1", "2D Floor Plans"),
        ("EP 2", "Multi-Story & Roofs"),
        ("EP 3", "Kitchens & Assets"),
        ("EP 4", "Blueprints & Raytrace"),
        ("EP 5", "Export, MCP & Add-ons"),
    ]
    pill_w, pill_h, gap = 286, 86, 22
    strip_w = len(milestones) * pill_w + (len(milestones) - 1) * gap
    sx0 = (W - strip_w) // 2
    sy = 486
    f_ep = _load_font(18, bold=True)
    f_mtitle = _load_font(21, bold=False)

    for i, (ep_lbl, m_lbl) in enumerate(milestones):
        px = sx0 + i * (pill_w + gap)
        d.rounded_rectangle(
            [px, sy, px + pill_w, sy + pill_h],
            radius=14,
            fill=(14, 28, 48, 214),
            outline=(92, 160, 255, 195 if i == 4 else 120),
            width=2,
        )
        # Small checkmark badge
        d.ellipse([px + 18, sy + 20, px + 44, sy + 46], fill=(75, 148, 255, 235))
        d.line([(px + 25, sy + 33), (px + 30, sy + 38), (px + 37, sy + 28)], fill=(255, 255, 255, 255), width=2)
        d.text((px + 56, sy + 18), f"{ep_lbl}  •  DONE", fill=(146, 194, 255, 250), font=f_ep)
        d.text((px + 20, sy + 52), m_lbl, fill=(238, 244, 252, 248), font=f_mtitle)

    # CTA Cards Row: estisketch.com + GitHub / Open Source
    cta_w, cta_h, cta_gap = 456, 134, 44
    cx0 = (W - (2 * cta_w + cta_gap)) // 2
    cy = 626
    f_cta_eye = _load_font(18, bold=True)
    f_cta_main = _load_font(34, bold=True)
    f_cta_sub = _load_font(21, bold=False)

    ctas = [
        ("DOWNLOAD & DOCS", "estisketch.com", "Free installers, guides & add-on catalog"),
        ("OPEN-SOURCE CODE", "GitHub  •  EstiSketch", "Star the repo, report bugs & contribute"),
    ]
    for i, (c_eye, c_main, c_sub) in enumerate(ctas):
        x = cx0 + i * (cta_w + cta_gap)
        d.rounded_rectangle(
            [x, cy, x + cta_w, cy + cta_h],
            radius=18,
            fill=(16, 32, 56, 232),
            outline=(118, 178, 255, 210),
            width=2,
        )
        d.rounded_rectangle([x + 16, cy + 22, x + 23, cy + cta_h - 22], radius=3, fill=(75, 148, 255, 255))
        d.text((x + 42, cy + 20), c_eye, fill=(142, 192, 255, 245), font=f_cta_eye)
        d.text((x + 42, cy + 48), c_main, fill=(255, 255, 255, 255), font=f_cta_main)
        d.text((x + 42, cy + 92), c_sub, fill=(190, 208, 230, 235), font=f_cta_sub)

    # Subtle, non-pushy EstiSketch Pro future series badge
    bw, bh = 940, 72
    bx, by = (W - bw) // 2, 822
    d.rounded_rectangle(
        [bx, by, bx + bw, by + bh],
        radius=36,
        fill=(14, 24, 42, 200),
        outline=(245, 180, 72, 165),
        width=2,
    )
    f_pro = _load_font(22, bold=True)
    f_pro_sub = _load_font(21, bold=False)
    pro_tag = "UP NEXT: ESTISKETCH PRO SERIES"
    pro_desc = "   •   Takeoffs, Estimating, Schedules & CAD/PDF"
    ptb = d.textbbox((0, 0), pro_tag, font=f_pro)
    pdb = d.textbbox((0, 0), pro_desc, font=f_pro_sub)
    total_pw = (ptb[2] - ptb[0]) + (pdb[2] - pdb[0])
    px = (W - total_pw) // 2
    d.text((px, by + 23), pro_tag, fill=(255, 206, 118, 255), font=f_pro)
    d.text((px + (ptb[2] - ptb[0]), by + 24), pro_desc, fill=(214, 224, 238, 235), font=f_pro_sub)

    # Footer
    f_foot = _load_font(22, bold=False)
    foot = "Like & Subscribe for upcoming EstiSketch tutorials and release updates"
    fb = d.textbbox((0, 0), foot, font=f_foot)
    d.text(((W - (fb[2] - fb[0])) // 2, 948), foot, fill=(172, 192, 218, 225), font=f_foot)

    out = Image.alpha_composite(base, ov)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out.convert("RGB").save(out_path, "PNG")
    print(f"[assets] Wrote finale end card: {out_path}")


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
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=noprint_wrappers=1:nokey=1", str(path)],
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
    with tempfile.TemporaryDirectory(prefix="ep05_vo_") as td:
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
    parser = argparse.ArgumentParser(description="Generate Episode 5 visual assets and voiceover.")
    parser.add_argument("--mode", choices=("cards", "voiceover", "all"), default="cards")
    parser.add_argument("--edit-plan", default=str(EP_DIR / "raw" / "ep05_edit_plan.json"))
    args = parser.parse_args()

    ASSETS_DIR.mkdir(parents=True, exist_ok=True)
    if args.mode in ("cards", "all"):
        generate_title_card(ASSETS_DIR / "ep05_title_card.png")
        for fname, eye, title in LOWER_THIRDS:
            generate_lower_third(ASSETS_DIR / fname, eye, title)
        generate_finale_end_card(ASSETS_DIR / "ep05_end_card.png")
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
            ASSETS_DIR / "ep05_voiceover.wav",
            cues,
            total_duration_sec=total_dur,
        )
        (ASSETS_DIR / "ep05_voiceover_cues.json").write_text(
            json.dumps(rendered, indent=2), encoding="utf-8"
        )


if __name__ == "__main__":
    main()

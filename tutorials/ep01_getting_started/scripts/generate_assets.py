#!/usr/bin/env python3
"""Generate Episode 1 visual cards, warm piano loop, and synced narration WAV.

Usage::

    python3 generate_assets.py --mode cards-piano
    python3 generate_assets.py --mode voiceover --edit-plan ../raw/ep01_edit_plan.json
    python3 generate_assets.py --mode all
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
ASSETS_DIR = EP_DIR / "assets"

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

    # Deep navy (#0a172b) -> slate charcoal (#1b232c) diagonal gradient
    t = 0.55 * yy + 0.45 * xx
    r = (10.0 * (1.0 - t) + 27.0 * t).astype(np.uint8)
    g = (23.0 * (1.0 - t) + 35.0 * t).astype(np.uint8)
    b = (43.0 * (1.0 - t) + 46.0 * t).astype(np.uint8)

    # Subtle radial blue glow behind upper-left hero area
    dx = (xx - 0.24) * 1.4
    dy = (yy - 0.40) * 1.1
    glow = np.exp(-(dx * dx + dy * dy) * 3.8)
    r = np.clip(r + glow * 26.0, 0, 255).astype(np.uint8)
    g = np.clip(g + glow * 58.0, 0, 255).astype(np.uint8)
    b = np.clip(b + glow * 102.0, 0, 255).astype(np.uint8)

    alpha = np.full((H, W), 255, dtype=np.uint8)
    arr = np.stack([r, g, b, alpha], axis=-1)
    img = Image.fromarray(arr, mode="RGBA")

    grid = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    gd = ImageDraw.Draw(grid)
    minor = 40
    major = 160
    for x in range(0, W, minor):
        col = (120, 175, 255, 26) if x % major == 0 else (120, 175, 255, 11)
        gd.line([(x, 0), (x, H)], fill=col, width=1)
    for y in range(0, H, minor):
        col = (120, 175, 255, 26) if y % major == 0 else (120, 175, 255, 11)
        gd.line([(0, y), (W, y)], fill=col, width=1)

    # Subtle blueprint corner crop marks
    mark_col = (122, 179, 255, 95)
    m = 56
    ml = 28
    for cx, cy, sx, sy in (
        (m, m, 1, 1),
        (W - m, m, -1, 1),
        (m, H - m, 1, -1),
        (W - m, H - m, -1, -1),
    ):
        gd.line([(cx, cy), (cx + sx * ml, cy)], fill=mark_col, width=2)
        gd.line([(cx, cy), (cx, cy + sy * ml)], fill=mark_col, width=2)

    return Image.alpha_composite(img, grid)


def _draw_floorplan_lineart(draw: ImageDraw.ImageDraw, ox: int, oy: int, scale: float, alpha: int = 58) -> None:
    """Draw clean decorative CAD floor plan linework."""
    wall_col = (145, 196, 255, alpha)
    dim_col = (122, 179, 255, max(20, alpha - 18))
    pw = int(384 * scale)
    ph = int(288 * scale)

    # Outer walls double-stroke
    draw.rectangle([ox, oy, ox + pw, oy + ph], outline=wall_col, width=4)
    draw.rectangle([ox + 10, oy + 10, ox + pw - 10, oy + ph - 10], outline=wall_col, width=2)

    # Interior partitions
    cx = ox + int(192 * scale)
    ly = oy + int(144 * scale)
    ry = oy + int(168 * scale)
    bx = ox + int(288 * scale)
    draw.line([(cx, oy), (cx, oy + ph)], fill=wall_col, width=3)
    draw.line([(ox, ly), (cx, ly)], fill=wall_col, width=3)
    draw.line([(cx, ry), (ox + pw, ry)], fill=wall_col, width=3)
    draw.line([(bx, ry), (bx, oy + ph)], fill=wall_col, width=3)

    # Door swing arcs
    r_arc = int(36 * scale)
    dx = ox + int(80 * scale)
    draw.arc([dx, oy + ph - r_arc * 2, dx + r_arc * 2, oy + ph], start=180, end=270, fill=wall_col, width=2)
    draw.line([(dx + r_arc, oy + ph), (dx + r_arc, oy + ph - r_arc)], fill=wall_col, width=2)

    # Exterior dimension chain line
    dy = oy - int(36 * scale)
    draw.line([(ox, dy), (ox + pw, dy)], fill=dim_col, width=2)
    for tx in (ox, cx, ox + pw):
        draw.line([(tx, oy - 12), (tx, dy - 10)], fill=dim_col, width=1)
        draw.line([(tx - 6, dy + 6), (tx + 6, dy - 6)], fill=dim_col, width=2)

    f_small = _load_font(max(14, int(18 * scale)), bold=False)
    draw.text((ox + int(76 * scale), dy - 26), "16'-0\"", fill=dim_col, font=f_small)
    draw.text((cx + int(76 * scale), dy - 26), "16'-0\"", fill=dim_col, font=f_small)


def generate_title_card(out_path: Path) -> None:
    """Render 1920x1080 EstiSketch Episode 1 title card PNG."""
    base = _make_blueprint_base()
    overlay = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(overlay)

    # Right-side subtle architectural blueprint accent
    _draw_floorplan_lineart(d, 1185, 310, 1.55, alpha=70)

    # Bottom accent bar
    d.rectangle([0, H - 10, W, H], fill=(75, 148, 255, 255))

    # Official EstiSketch Logo + wordmark row
    logo_x, logo_y = 128, 175
    if LOGO_PATH.is_file():
        logo = Image.open(LOGO_PATH).convert("RGBA")
        logo.thumbnail((112, 112), Image.Resampling.LANCZOS)
        # Apply crisp rounded-corner app icon mask
        mask = Image.new("L", logo.size, 0)
        ImageDraw.Draw(mask).rounded_rectangle([0, 0, logo.width - 1, logo.height - 1], radius=22, fill=255)
        logo.putalpha(mask)
        # Soft glow behind logo
        glow = Image.new("RGBA", (150, 150), (0, 0, 0, 0))
        gd = ImageDraw.Draw(glow)
        gd.rounded_rectangle([16, 16, 134, 134], radius=26, fill=(75, 148, 255, 72))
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

    # Pill badge
    badge_text = "CORE TUTORIAL SERIES  •  EPISODE 1"
    f_badge = _load_font(24, bold=True)
    bbox = d.textbbox((0, 0), badge_text, font=f_badge)
    tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
    bw, bh = tw + 48, th + 28
    bx, by = 128, 355
    d.rounded_rectangle(
        [bx, by, bx + bw, by + bh],
        radius=bh // 2,
        fill=(75, 148, 255, 58),
        outline=(118, 178, 255, 190),
        width=2,
    )
    d.text((bx + 24 - bbox[0], by + (bh - th) // 2 - bbox[1]), badge_text, fill=(176, 214, 255, 255), font=f_badge)

    # Main Title
    f_title = _load_font(82, bold=True)
    f_sub = _load_font(34, bold=False)
    d.text((128, 442), "Episode 1:", fill=(122, 179, 255, 255), font=f_title)
    d.text((128, 536), "Your First Floor Plan\nin 2D", fill=(255, 255, 255, 255), font=f_title, spacing=10)

    # Accent divider
    d.rounded_rectangle([128, 756, 360, 764], radius=4, fill=(75, 148, 255, 255))

    # Subtitle & feature line
    d.text(
        (128, 796),
        "Walls  •  Rooms  •  Doors & Windows  •  Cleanup  •  Dimensions  •  Live 3D",
        fill=(198, 212, 232, 240),
        font=f_sub,
    )

    out = Image.alpha_composite(base, overlay)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out.convert("RGB").save(out_path, "PNG")
    print(f"[assets] Wrote title card: {out_path}")


def generate_end_card(out_path: Path) -> None:
    """Render 1920x1080 EstiSketch end card with YouTube end-screen safe zones."""
    base = _make_blueprint_base()
    overlay = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(overlay)

    # Top accent bar + bottom accent
    d.rectangle([0, 0, W, 8], fill=(75, 148, 255, 255))
    d.rectangle([0, H - 10, W, H], fill=(75, 148, 255, 255))

    # Header block centered above YouTube safe zone
    f_eyebrow = _load_font(24, bold=True)
    eyebrow = "THANKS FOR WATCHING  •  UP NEXT IN THE SERIES"
    eb = d.textbbox((0, 0), eyebrow, font=f_eyebrow)
    d.text(((W - (eb[2] - eb[0])) // 2, 76), eyebrow, fill=(142, 185, 245, 235), font=f_eyebrow)

    f_title = _load_font(56, bold=True)
    headline = "Episode 2: Multi-Story Homes, Stairs, Roofs & Framing"
    hb = d.textbbox((0, 0), headline, font=f_title)
    d.text(((W - (hb[2] - hb[0])) // 2, 126), headline, fill=(255, 255, 255, 255), font=f_title)

    f_sub = _load_font(26, bold=False)
    sub = "Free & Open-Source EstiSketch Core  •  estisketch.com"
    sb = d.textbbox((0, 0), sub, font=f_sub)
    d.text(((W - (sb[2] - sb[0])) // 2, 206), sub, fill=(184, 202, 224, 225), font=f_sub)

    # YouTube End-Screen Safe Zones (y: 300 -> 860)
    card_fill = (16, 26, 40, 175)
    card_border = (118, 178, 255, 165)
    f_slot_title = _load_font(24, bold=True)
    f_slot_sub = _load_font(20, bold=False)

    # Left Video Slot (600 x 338 = 16:9)
    lx, ly, lw, lh = 130, 355, 600, 338
    d.rounded_rectangle([lx, ly, lx + lw, ly + lh], radius=16, fill=card_fill, outline=card_border, width=3)
    d.text((lx + 34, ly + 132), "RECOMMENDED VIDEO", fill=(142, 185, 245, 220), font=f_slot_sub)
    d.text((lx + 34, ly + 168), "YouTube End-Screen Slot", fill=(235, 242, 252, 240), font=f_slot_title)

    # Center Subscribe Circle (240px diameter)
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

    # Right Next Episode / Playlist Slot (600 x 338 = 16:9)
    rx, ry, rw, rh = W - 130 - 600, 355, 600, 338
    d.rounded_rectangle([rx, ry, rx + rw, ry + rh], radius=16, fill=card_fill, outline=card_border, width=3)
    d.text((rx + 34, ry + 132), "NEXT EPISODE", fill=(142, 185, 245, 220), font=f_slot_sub)
    d.text((rx + 34, ry + 168), "Multi-Story, Stairs, Roofs & Framing", fill=(235, 242, 252, 240), font=f_slot_title)

    # Clean footer callout outside safe zones
    foot = "Like & Subscribe for the full EstiSketch Core tutorial series"
    fb = d.textbbox((0, 0), foot, font=f_sub)
    d.text(((W - (fb[2] - fb[0])) // 2, 920), foot, fill=(184, 202, 224, 220), font=f_sub)

    out = Image.alpha_composite(base, overlay)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out.convert("RGB").save(out_path, "PNG")
    print(f"[assets] Wrote end card: {out_path}")


def _midi_to_freq(midi: int) -> float:
    return 440.0 * (2.0 ** ((midi - 69) / 12.0))


def _synth_piano_note(
    freq: float,
    dur_sec: float,
    vel: float,
    sr: int,
) -> np.ndarray:
    """Synthesize a warm acoustic felt-piano tone with inharmonic partials."""
    n = int(round(dur_sec * sr))
    t = np.arange(n, dtype=np.float32) / float(sr)

    # Soft felt hammer attack (~6ms) + dual-stage warm decay
    attack = 1.0 - np.exp(-t / 0.0055)
    decay_base = 0.34 if freq > 450 else (0.55 if freq > 220 else 0.90)
    env = attack * (0.68 * np.exp(-t / decay_base) + 0.32 * np.exp(-t / (decay_base * 2.8)))

    # Mild inharmonic string partials
    inharm = 0.00018 * (freq / 261.63) ** 1.2
    sig = np.zeros(n, dtype=np.float32)
    partials = (
        (1, 1.00, 1.00),
        (2, 0.44, 0.78),
        (3, 0.21, 0.56),
        (4, 0.09, 0.38),
        (5, 0.04, 0.26),
        (6, 0.018, 0.18),
    )
    for k, amp, d_mult in partials:
        pk_freq = freq * k * math.sqrt(1.0 + inharm * k * k)
        if pk_freq >= sr * 0.42:
            continue
        p_env = np.exp(-t / max(0.08, decay_base * d_mult))
        sig += amp * np.sin(2.0 * math.pi * pk_freq * t) * p_env

    # Tiny warm wooden hammer thump
    thump = np.exp(-t / 0.008) * np.sin(2.0 * math.pi * (freq * 0.5 + 90.0) * t) * 0.04
    # Smooth end release taper to prevent clicks
    fade_len = min(int(0.03 * sr), n // 4)
    if fade_len > 1:
        sig[-fade_len:] *= np.linspace(1.0, 0.0, fade_len, dtype=np.float32)

    return ((sig * env) + thump) * float(vel)


def _apply_stereo_reverb(buf: np.ndarray, sr: int) -> np.ndarray:
    """Apply clean warm stereo room reverb via multi-tap feedback-free reflections."""
    out = buf.copy()
    taps_l = [(0.029, 0.18), (0.053, 0.14), (0.089, 0.11), (0.142, 0.08), (0.215, 0.05), (0.310, 0.03)]
    taps_r = [(0.034, 0.17), (0.061, 0.13), (0.097, 0.11), (0.158, 0.08), (0.238, 0.05), (0.340, 0.03)]
    n = buf.shape[0]
    for delay_s, gain in taps_l:
        d = int(delay_s * sr)
        if d < n:
            out[d:, 0] += buf[: n - d, 0] * gain + buf[: n - d, 1] * (gain * 0.35)
    for delay_s, gain in taps_r:
        d = int(delay_s * sr)
        if d < n:
            out[d:, 1] += buf[: n - d, 1] * gain + buf[: n - d, 0] * (gain * 0.35)
    return out


def generate_bg_piano_loop(out_path: Path, *, bars: int = 24, bpm: float = 104.0, sr: int = 48000) -> None:
    """Synthesize a mild, lively, seamlessly loopable acoustic piano track (no drums/vocals)."""
    beat_sec = 60.0 / float(bpm)
    bar_sec = beat_sec * 4.0
    total_sec = bars * bar_sec
    n_total = int(round(total_sec * sr))
    tail_sec = 2.5
    buf = np.zeros((n_total + int(tail_sec * sr), 2), dtype=np.float32)

    # Bright, friendly G major progression (G -> D/F# -> Em7 -> Cadd9)
    chords = [
        ([43, 50, 55, 59], [67, 71, 74, 71, 69, 67]),  # G
        ([42, 50, 57, 62], [69, 74, 73, 71, 69, 66]),  # D/F#
        ([40, 47, 55, 59], [67, 71, 74, 76, 74, 71]),  # Em7
        ([48, 55, 60, 62], [72, 74, 76, 74, 72, 67]),  # Cadd9
        ([43, 50, 55, 62], [74, 71, 67, 69, 71, 74]),  # G (variation)
        ([45, 52, 57, 60], [72, 69, 64, 67, 69, 72]),  # Am7
        ([48, 55, 60, 64], [76, 74, 72, 67, 72, 76]),  # C
        ([42, 50, 57, 62], [74, 73, 71, 69, 66, 69]),  # D
    ]

    rng = np.random.default_rng(42)

    def _add_note(start_s: float, midi: int, dur_s: float, vel: float) -> None:
        idx = int(round(start_s * sr))
        if idx < 0 or idx >= buf.shape[0]:
            return
        tone = _synth_piano_note(_midi_to_freq(midi), dur_s, vel, sr)
        # Natural piano stereo image: bass slightly left, treble slightly right
        pan = max(-0.48, min(0.48, (midi - 60) / 36.0 * 0.42))
        gl = math.sqrt(0.5 * (1.0 - pan))
        gr = math.sqrt(0.5 * (1.0 + pan))
        end_idx = min(buf.shape[0], idx + len(tone))
        seg = tone[: end_idx - idx]
        buf[idx:end_idx, 0] += seg * gl
        buf[idx:end_idx, 1] += seg * gr

    for b in range(bars):
        lh, rh = chords[b % len(chords)]
        t_bar = b * bar_sec
        phrase_lift = 1.0 + 0.14 * math.sin(2.0 * math.pi * b / 8.0)

        # Flowing lively eighth-note left-hand broken chord arpeggio
        lh_pattern = (0, 1, 2, 1, 3, 2, 1, 2)
        for step, chord_i in enumerate(lh_pattern):
            t = t_bar + step * (beat_sec * 0.5) + float(rng.uniform(-0.008, 0.008))
            vel = (0.19 if step % 2 == 0 else 0.13) * phrase_lift
            _add_note(t, lh[chord_i], beat_sec * (1.8 if step == 0 else 1.25), vel)

        # Gentle sparkling right-hand melody
        rh_times = (0.0, 0.75, 1.5, 2.0, 2.75, 3.5)
        for m_i, beat_off in enumerate(rh_times):
            # Subtle breath on occasional notes so it stays light & unobtrusive
            if b % 4 == 3 and m_i == 2:
                continue
            t = t_bar + beat_off * beat_sec + float(rng.uniform(-0.010, 0.010))
            midi = rh[m_i % len(rh)] + (12 if (b >= 8 and b % 8 in (4, 5) and m_i in (0, 3)) else 0)
            vel = (0.20 if m_i in (0, 3) else 0.15) * phrase_lift
            _add_note(t, midi, beat_sec * 1.45, vel)

    wet = _apply_stereo_reverb(buf, sr)

    # Fold reverb tail cleanly back onto head so loop seam is seamless
    loop = wet[:n_total].copy()
    tail = wet[n_total:]
    loop[: len(tail)] += tail

    # Soft peak limit
    peak = float(np.max(np.abs(loop))) or 1.0
    loop = loop / peak * 0.72

    # Write raw WAV then master via ffmpeg
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tf:
        raw_wav = Path(tf.name)
    try:
        _write_pcm16_wav(raw_wav, loop, sr)
        subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-hide_banner",
                "-loglevel",
                "error",
                "-i",
                str(raw_wav),
                "-af",
                (
                    "highpass=f=65,"
                    "equalizer=f=2200:t=q:w=1.2:g=-3.0,"
                    "lowpass=f=12000,"
                    "loudnorm=I=-21:TP=-2.0:LRA=9"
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
    finally:
        raw_wav.unlink(missing_ok=True)
    print(f"[assets] Wrote piano loop ({total_sec:.1f}s @ {bpm:.0f} BPM): {out_path}")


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
    """Synthesize conversational narration cue via edge-tts (if available) or gTTS."""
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
            timeout=35,
            check=False,
        )
        if proc.returncode == 0 and out_mp3.is_file() and out_mp3.stat().st_size > 1000:
            return "edge-tts"

    # Fallback: installed gTTS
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
    """Generate and time-align conversational voiceover cues into a mastered WAV."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="ep01_vo_") as td:
        tmp = Path(td)
        rendered: list[dict[str, object]] = []
        used_engine = "unknown"

        n_total = int(math.ceil(total_duration_sec * sr))
        master = np.zeros((n_total, 2), dtype=np.float32)

        for idx, (start_s, text) in enumerate(cues):
            mp3_p = tmp / f"cue_{idx:02d}.mp3"
            wav_p = tmp / f"cue_{idx:02d}.wav"
            used_engine = _synthesize_cue_tts(text, mp3_p)
            # Gentle tempo nudge only if cue would collide with next cue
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


def build_default_ep1_cues(edit_plan_path: Path | None = None) -> tuple[list[tuple[float, str]], float]:
    """Return Episode 1 narration cues aligned to the OpenShot edit timeline."""
    if edit_plan_path and edit_plan_path.is_file():
        plan = json.loads(edit_plan_path.read_text(encoding="utf-8"))
        total = float(plan["total_timeline_sec"])
        cues = [(float(c["start_sec"]), str(c["text"])) for c in plan["voiceover_cues"]]
        return cues, total
    raise FileNotFoundError(f"Edit plan JSON not found: {edit_plan_path}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate Episode 1 cards, piano loop, and voiceover.")
    parser.add_argument(
        "--mode",
        choices=("cards-piano", "voiceover", "all"),
        default="cards-piano",
    )
    parser.add_argument("--edit-plan", default=str(EP_DIR / "raw" / "ep01_edit_plan.json"))
    args = parser.parse_args()

    if args.mode in ("cards-piano", "all"):
        generate_title_card(ASSETS_DIR / "ep01_title_card.png")
        generate_end_card(ASSETS_DIR / "ep01_end_card.png")
        generate_bg_piano_loop(ASSETS_DIR / "bg_piano_loop.wav", bars=24, bpm=104.0)

    if args.mode in ("voiceover", "all"):
        cues, total_dur = build_default_ep1_cues(Path(args.edit_plan))
        rendered = generate_voiceover(
            ASSETS_DIR / "ep01_voiceover.wav",
            cues,
            total_duration_sec=total_dur,
        )
        (ASSETS_DIR / "ep01_voiceover_cues.json").write_text(
            json.dumps(rendered, indent=2), encoding="utf-8"
        )


if __name__ == "__main__":
    main()

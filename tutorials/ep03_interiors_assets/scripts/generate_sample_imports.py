#!/usr/bin/env python3
"""Generate sample custom import assets for EstiSketch Tutorial Episode 3.

Creates:
- tutorials/ep03_interiors_assets/sample_imports/custom_white_oak_plank.png
  (1024x1024 seamlessly tileable RGB white oak plank floor texture)
- tutorials/ep03_interiors_assets/sample_imports/custom_bench_prop.glb
  (lightweight valid glTF 2.0 binary mid-century wooden entryway bench,
   ~48" W x 16" D x 18" H in Y-up meters)
"""

from __future__ import annotations

import json
import math
import struct
from pathlib import Path

import numpy as np
from PIL import Image

OUT_DIR = (
    Path(__file__).resolve().parents[1] / "sample_imports"
)


def _generate_white_oak_texture(out_path: Path, size: int = 1024) -> Path:
    """Create a seamlessly tileable 1024x1024 white oak plank texture."""
    rng = np.random.default_rng(42)

    num_rows = 6
    row_edges = [round(i * size / num_rows) for i in range(num_rows + 1)]
    # Staggered vertical end joints per row (wrapped modulo size)
    joint_offsets = [0, 384, 712, 196, 548, 860]
    plank_counts = [2, 2, 2, 2, 2, 2]

    xs = np.arange(size, dtype=np.float32)
    ys = np.arange(size, dtype=np.float32)
    grid_x, grid_y = np.meshgrid(xs, ys)

    # Base warm white oak color palette (RGB 0..1)
    img = np.zeros((size, size, 3), dtype=np.float32)

    # Periodic horizontal grain frequencies (integer cycles across `size` for seamlessness)
    k1 = 2.0 * math.pi / size

    for r in range(num_rows):
        y0, y1 = row_edges[r], row_edges[r + 1]
        h = y1 - y0
        if h <= 0:
            continue
        local_y = (ys[y0:y1] - y0).astype(np.float32)[:, None]
        local_v = local_y / float(h)
        row_x = xs[None, :]

        # Build plank segments in this row (with modulo wrapping)
        n_planks = plank_counts[r]
        seg_len = size / n_planks
        j_off = joint_offsets[r] % size

        # Assign plank index seamlessly across x
        shifted_x = (row_x - j_off) % size
        plank_idx = np.floor(shifted_x / seg_len).astype(np.int32)
        dist_to_joint = np.minimum(
            shifted_x % seg_len,
            seg_len - (shifted_x % seg_len),
        )

        # Base color per plank
        row_rgb = np.zeros((h, size, 3), dtype=np.float32)
        for p in range(n_planks):
            mask = plank_idx == p
            # Subtle warm white oak variation (#C9B18B .. #DFCBA8)
            tone = rng.uniform(-0.045, 0.045)
            warm = rng.uniform(-0.015, 0.018)
            base_r = np.clip(0.835 + tone + warm, 0.72, 0.90)
            base_g = np.clip(0.745 + tone, 0.63, 0.82)
            base_b = np.clip(0.595 + tone - warm * 0.6, 0.49, 0.69)

            # Seamless wood grain wave along X and Y
            ph1 = rng.uniform(0.0, 2.0 * math.pi)
            ph2 = rng.uniform(0.0, 2.0 * math.pi)
            ph3 = rng.uniform(0.0, 2.0 * math.pi)
            freq_x1 = int(rng.integers(1, 3))
            freq_x2 = int(rng.integers(3, 6))
            freq_y1 = rng.uniform(5.0, 9.0) * math.pi
            freq_y2 = rng.uniform(16.0, 28.0) * math.pi

            warp = (
                0.08 * np.sin(row_x * k1 * freq_x1 + ph1)
                + 0.035 * np.sin(row_x * k1 * freq_x2 + ph2 + local_v * 2.5)
            )
            ring = 0.5 + 0.5 * np.sin((local_v + warp) * freq_y1 + ph3)
            fine_grain = 0.5 + 0.5 * np.sin(
                (local_v * 1.15 + warp * 0.7) * freq_y2
                + 0.25 * np.sin(row_x * k1 * 4.0 + ph1)
            )
            cathedral = 0.5 + 0.5 * np.sin(
                (local_v - 0.5) ** 2 * 18.0 * math.pi
                + row_x * k1 * 2.0
                + ph2
            )

            # Micro pores / streaks (tileable along X)
            streak_freq = np.fft.rfftfreq(size)
            noise_row = rng.normal(0.0, 1.0, (h, size))
            fft_n = np.fft.rfft(noise_row, axis=1)
            # Low-pass along X so grain stretches horizontally
            filter_x = np.exp(-((streak_freq * 55.0) ** 2))[None, :]
            streaks = np.fft.irfft(fft_n * filter_x, n=size, axis=1).astype(np.float32)
            streaks /= max(float(np.std(streaks)), 1e-5)

            # Subtle medullary rays (classic white oak fleck)
            ray_noise = rng.normal(0.0, 1.0, (h, size))
            fft_r = np.fft.rfft(ray_noise, axis=1)
            ray_filter = np.exp(-((streak_freq * 18.0) ** 2))[None, :]
            rays = np.fft.irfft(fft_r * ray_filter, n=size, axis=1).astype(np.float32)
            rays = np.clip((rays - 0.25) * 0.35, 0.0, 0.055)

            # Combine tonal grain modulation
            grain_mod = (
                -0.055 * (1.0 - ring)
                - 0.025 * (1.0 - fine_grain)
                - 0.018 * (1.0 - cathedral)
                + 0.014 * streaks
                + rays
            )

            # Slight edge darkening near plank bevels
            pr = np.clip(base_r + grain_mod * 0.95, 0.0, 1.0)
            pg = np.clip(base_g + grain_mod * 1.00, 0.0, 1.0)
            pb = np.clip(base_b + grain_mod * 1.10, 0.0, 1.0)

            row_rgb[:, :, 0] = np.where(mask, pr, row_rgb[:, :, 0])
            row_rgb[:, :, 1] = np.where(mask, pg, row_rgb[:, :, 1])
            row_rgb[:, :, 2] = np.where(mask, pb, row_rgb[:, :, 2])

        # Horizontal bevel groove at top/bottom edge of row (wraps seamlessly)
        dist_h = np.minimum(local_y, (h - 1) - local_y)
        groove_h = np.clip(dist_h / 3.0, 0.0, 1.0)
        dark_h = 0.52 + 0.48 * groove_h
        row_rgb *= dark_h[:, :, None]

        # Vertical bevel groove at end joints (wraps seamlessly)
        groove_v = np.clip(dist_to_joint / 2.2, 0.0, 1.0)
        dark_v = 0.58 + 0.42 * groove_v
        row_rgb *= dark_v[:, :, None]

        img[y0:y1] = row_rgb

    # Subtle periodic global micro-sheen so top/bottom & left/right match
    sheen = 0.012 * np.sin(grid_x * k1) * np.cos(grid_y * k1)
    img = np.clip(img + sheen[:, :, None], 0.0, 1.0)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray((img * 255.0).round().astype(np.uint8), mode="RGB").save(
        out_path, format="PNG", optimize=True
    )
    return out_path


def _add_box_mesh(
    positions: list[tuple[float, float, float]],
    normals: list[tuple[float, float, float]],
    uvs: list[tuple[float, float]],
    indices: list[int],
    center: tuple[float, float, float],
    size: tuple[float, float, float],
) -> None:
    """Append an axis-aligned box with sharp face normals and box UVs."""
    cx, cy, cz = center
    hx, hy, hz = size[0] * 0.5, size[1] * 0.5, size[2] * 0.5

    faces = [
        # (normal, 4 corners CCW looking at outside, uv_scale)
        ((0, 1, 0), [(-hx, hy, hz), (hx, hy, hz), (hx, hy, -hz), (-hx, hy, -hz)], (size[0], size[2])),
        ((0, -1, 0), [(-hx, -hy, -hz), (hx, -hy, -hz), (hx, -hy, hz), (-hx, -hy, hz)], (size[0], size[2])),
        ((0, 0, 1), [(-hx, -hy, hz), (hx, -hy, hz), (hx, hy, hz), (-hx, hy, hz)], (size[0], size[1])),
        ((0, 0, -1), [(hx, -hy, -hz), (-hx, -hy, -hz), (-hx, hy, -hz), (hx, hy, -hz)], (size[0], size[1])),
        ((1, 0, 0), [(hx, -hy, hz), (hx, -hy, -hz), (hx, hy, -hz), (hx, hy, hz)], (size[2], size[1])),
        ((-1, 0, 0), [(-hx, -hy, -hz), (-hx, -hy, hz), (-hx, hy, hz), (-hx, hy, -hz)], (size[2], size[1])),
    ]

    for nrm, corners, (su, sv) in faces:
        base = len(positions)
        for (ox, oy, oz), (u, v) in zip(
            corners,
            [(0.0, 0.0), (su, 0.0), (su, sv), (0.0, sv)],
        ):
            positions.append((cx + ox, cy + oy, cz + oz))
            normals.append((float(nrm[0]), float(nrm[1]), float(nrm[2])))
            uvs.append((float(u), float(v)))
        indices.extend([base, base + 1, base + 2, base, base + 2, base + 3])


def _pad4(data: bytes, fill: bytes = b"\x00") -> bytes:
    rem = len(data) % 4
    return data if rem == 0 else data + fill * (4 - rem)


def _generate_bench_glb(out_path: Path) -> Path:
    """Create a valid glTF 2.0 binary (.glb) mid-century wooden entryway bench.

    Overall footprint: 1.22 m W (48.0") x 0.41 m D (16.1") x 0.46 m H (18.1"),
    Y-up meters, centered on X/Z with bottom resting at y = 0.0.
    """
    # Material 0: WhiteOak (seat slab + slatted lower shelf)
    oak_pos: list[tuple[float, float, float]] = []
    oak_nrm: list[tuple[float, float, float]] = []
    oak_uv: list[tuple[float, float]] = []
    oak_idx: list[int] = []

    # Thick oak seat slab (1.22 x 0.055 x 0.41 m, top at y = 0.46)
    _add_box_mesh(oak_pos, oak_nrm, oak_uv, oak_idx, (0.0, 0.4325, 0.0), (1.22, 0.055, 0.41))
    # Lower slatted shoe shelf (5 slats spanning X, y = 0.14..0.165)
    slat_z_positions = (-0.125, -0.0625, 0.0, 0.0625, 0.125)
    for sz in slat_z_positions:
        _add_box_mesh(oak_pos, oak_nrm, oak_uv, oak_idx, (0.0, 0.1525, sz), (1.04, 0.025, 0.044))

    # Material 1: MatteBlackFrame (4 legs + apron rails + side stretchers)
    frm_pos: list[tuple[float, float, float]] = []
    frm_nrm: list[tuple[float, float, float]] = []
    frm_uv: list[tuple[float, float]] = []
    frm_idx: list[int] = []

    leg_x = 0.525
    leg_z = 0.145
    for lx in (-leg_x, leg_x):
        for lz in (-leg_z, leg_z):
            # Legs run from y = 0.0 to y = 0.405 (meeting underside of seat slab)
            _add_box_mesh(frm_pos, frm_nrm, frm_uv, frm_idx, (lx, 0.2025, lz), (0.052, 0.405, 0.052))

    # Upper apron rails beneath seat
    for lz in (-leg_z, leg_z):
        _add_box_mesh(frm_pos, frm_nrm, frm_uv, frm_idx, (0.0, 0.382, lz), (1.02, 0.045, 0.032))
    for lx in (-leg_x, leg_x):
        _add_box_mesh(frm_pos, frm_nrm, frm_uv, frm_idx, (lx, 0.382, 0.0), (0.032, 0.045, 0.26))

    # Lower cross stretchers supporting the slatted shelf
    for lx in (-leg_x, leg_x):
        _add_box_mesh(frm_pos, frm_nrm, frm_uv, frm_idx, (lx, 0.130, 0.0), (0.036, 0.026, 0.28))

    # Build binary buffer + bufferViews + accessors
    bin_chunks = bytearray()
    buffer_views: list[dict] = []
    accessors: list[dict] = []

    def append_array(data_bytes: bytes, target: int) -> int:
        # Ensure 4-byte alignment
        while len(bin_chunks) % 4 != 0:
            bin_chunks.append(0)
        offset = len(bin_chunks)
        bin_chunks.extend(data_bytes)
        bv_idx = len(buffer_views)
        buffer_views.append(
            {
                "buffer": 0,
                "byteOffset": offset,
                "byteLength": len(data_bytes),
                "target": target,
            }
        )
        return bv_idx

    def pack_primitive(
        pos: list[tuple[float, float, float]],
        nrm: list[tuple[float, float, float]],
        uv: list[tuple[float, float]],
        idx: list[int],
        material_idx: int,
    ) -> dict:
        pos_bytes = b"".join(struct.pack("<3f", *p) for p in pos)
        nrm_bytes = b"".join(struct.pack("<3f", *n) for n in nrm)
        uv_bytes = b"".join(struct.pack("<2f", *t) for t in uv)
        idx_bytes = b"".join(struct.pack("<H", i) for i in idx)

        bv_pos = append_array(pos_bytes, 34962)  # ARRAY_BUFFER
        bv_nrm = append_array(nrm_bytes, 34962)
        bv_uv = append_array(uv_bytes, 34962)
        bv_idx = append_array(idx_bytes, 34963)  # ELEMENT_ARRAY_BUFFER

        mins = [min(p[c] for p in pos) for c in range(3)]
        maxs = [max(p[c] for p in pos) for c in range(3)]

        a_pos = len(accessors)
        accessors.append(
            {
                "bufferView": bv_pos,
                "componentType": 5126,  # FLOAT
                "count": len(pos),
                "type": "VEC3",
                "min": mins,
                "max": maxs,
            }
        )
        a_nrm = len(accessors)
        accessors.append(
            {
                "bufferView": bv_nrm,
                "componentType": 5126,
                "count": len(nrm),
                "type": "VEC3",
            }
        )
        a_uv = len(accessors)
        accessors.append(
            {
                "bufferView": bv_uv,
                "componentType": 5126,
                "count": len(uv),
                "type": "VEC2",
            }
        )
        a_idx = len(accessors)
        accessors.append(
            {
                "bufferView": bv_idx,
                "componentType": 5123,  # UNSIGNED_SHORT
                "count": len(idx),
                "type": "SCALAR",
                "min": [min(idx)],
                "max": [max(idx)],
            }
        )
        return {
            "attributes": {
                "POSITION": a_pos,
                "NORMAL": a_nrm,
                "TEXCOORD_0": a_uv,
            },
            "indices": a_idx,
            "material": material_idx,
            "mode": 4,  # TRIANGLES
        }

    prim_oak = pack_primitive(oak_pos, oak_nrm, oak_uv, oak_idx, 0)
    prim_frm = pack_primitive(frm_pos, frm_nrm, frm_uv, frm_idx, 1)

    bin_data = _pad4(bytes(bin_chunks), b"\x00")

    gltf = {
        "asset": {
            "version": "2.0",
            "generator": "EstiSketch Demo Studio Sample Generator",
        },
        "scene": 0,
        "scenes": [{"name": "EntryBenchScene", "nodes": [0]}],
        "nodes": [{"name": "WhiteOakEntryBench", "mesh": 0}],
        "meshes": [
            {
                "name": "WhiteOakEntryBenchMesh",
                "primitives": [prim_oak, prim_frm],
            }
        ],
        "materials": [
            {
                "name": "WhiteOak",
                "pbrMetallicRoughness": {
                    "baseColorFactor": [0.76, 0.63, 0.46, 1.0],
                    "metallicFactor": 0.0,
                    "roughnessFactor": 0.62,
                },
            },
            {
                "name": "MatteBlackFrame",
                "pbrMetallicRoughness": {
                    "baseColorFactor": [0.16, 0.17, 0.19, 1.0],
                    "metallicFactor": 0.35,
                    "roughnessFactor": 0.45,
                },
            },
        ],
        "buffers": [{"byteLength": len(bin_data)}],
        "bufferViews": buffer_views,
        "accessors": accessors,
    }

    json_bytes = _pad4(json.dumps(gltf, separators=(",", ":")).encode("utf-8"), b" ")
    total_len = 12 + 8 + len(json_bytes) + 8 + len(bin_data)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open("wb") as f:
        f.write(struct.pack("<III", 0x46546C67, 2, total_len))  # magic='glTF', version=2
        f.write(struct.pack("<II", len(json_bytes), 0x4E4F534A))  # chunk='JSON'
        f.write(json_bytes)
        f.write(struct.pack("<II", len(bin_data), 0x004E4942))  # chunk='BIN\0'
        f.write(bin_data)
    return out_path


def main() -> None:
    tex = _generate_white_oak_texture(OUT_DIR / "custom_white_oak_plank.png")
    glb = _generate_bench_glb(OUT_DIR / "custom_bench_prop.glb")
    print(f"Generated texture: {tex} ({tex.stat().st_size:,} bytes)")
    print(f"Generated GLB prop: {glb} ({glb.stat().st_size:,} bytes)")


if __name__ == "__main__":
    main()

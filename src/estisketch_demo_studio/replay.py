"""Automated 3-act promo demo choreography and playback engine for EstiSketch.

Drives EstiSketch's native 2D drafting tools, live summary/properties panels,
native Rust-accelerated 3D viewport, and native ``.glb`` export dialog via
non-blocking ``GLib.timeout_add`` ticks (~60 FPS).

All coordinates inside the 2D drafting phase are in **inches** (model space)
converted to widget pixels (device space) through ``CanvasArea.model_to_device``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import copy
import csv
import io
import json
import math
import os
from pathlib import Path
import shutil
import sys
import tempfile
import time
import traceback
from typing import Any, Callable, Sequence

import EstiSketch
from EstiSketch import project_io
from EstiSketch.components import (
    Arc,
    Circle,
    CustomAsset,
    Dimension,
    DimensionChain,
    Door,
    Fixture,
    FloorOpening,
    Layer,
    LeaderCallout,
    Level,
    Polyline,
    Room,
    Stair,
    Text,
    Wall,
    Window,
)
from EstiSketch.geometry.room_holes import sync_stair_holes
from EstiSketch.roof_components import Roof, RoofEdge

DEFAULT_DEMO_REPLAY_PATH = "examples/demo_houses/simple_two_story_colonial.esk"

TARGET_ACT1_SEC = 110.0
TARGET_ACT2_SEC = 48.0
TARGET_ACT3_SEC = 16.0
DEFAULT_START_DELAY_SEC = 3.0

MIN_SPEED = 0.1
MAX_SPEED = 4.0
SPEED_LADDER: tuple[float, ...] = (0.1, 0.2, 0.3, 0.5, 0.75, 1.0, 1.25, 1.5, 2.0, 3.0, 4.0)


@dataclass
class DemoReplayConfig:
    """User-configurable timing and capture overlay options for demo playback."""

    act1_target_sec: float = TARGET_ACT1_SEC
    act2_target_sec: float = TARGET_ACT2_SEC
    act3_target_sec: float = TARGET_ACT3_SEC
    start_delay_sec: float = DEFAULT_START_DELAY_SEC
    show_virtual_cursor: bool = True
    show_snap_badges: bool = True
    show_canvas_status_pill: bool = False
    realistic_object_placement: bool = True
    timing_export_path: str | Path | None = None
    scenario_target_sec: float | None = None
    episode_target_durations: dict[str, float] = field(default_factory=dict)


class StartCountdown:
    """Manage a cancellable pre-start countdown before demo playback begins."""

    def __init__(self) -> None:
        self._active: bool = False
        self._duration_sec: float = 0.0
        self._deadline: float = 0.0
        self._action: Callable[[], None] | None = None

    @property
    def active(self) -> bool:
        """Whether a countdown is currently pending."""
        return self._active

    @property
    def duration_sec(self) -> float:
        """Configured duration of the active or last countdown in seconds."""
        return self._duration_sec

    def remaining(self, now: float | None = None) -> float:
        """Return remaining countdown seconds clamped to ``>= 0.0``."""
        if not self._active:
            return 0.0
        cur = time.monotonic() if now is None else float(now)
        return max(0.0, self._deadline - cur)

    def begin(
        self,
        duration_sec: float,
        action: Callable[[], None],
        *,
        now: float | None = None,
    ) -> bool:
        """Start a countdown or invoke ``action`` immediately when ``duration_sec <= 0``."""
        self.cancel()
        dur = max(0.0, float(duration_sec))
        if dur <= 0.0:
            action()
            return False
        cur = time.monotonic() if now is None else float(now)
        self._active = True
        self._duration_sec = dur
        self._deadline = cur + dur
        self._action = action
        return True

    def tick(self, now: float | None = None) -> tuple[bool, float]:
        """Advance countdown check; return ``(completed, remaining_sec)``."""
        if not self._active:
            return (True, 0.0)
        rem = self.remaining(now=now)
        if rem <= 1e-6:
            action = self._action
            self._active = False
            self._action = None
            if action is not None:
                action()
            return (True, 0.0)
        return (False, rem)

    def trigger_now(self) -> bool:
        """Immediately invoke the pending action and clear the countdown."""
        if not self._active:
            return False
        action = self._action
        self._active = False
        self._action = None
        if action is not None:
            action()
        return True

    def cancel(self) -> bool:
        """Cancel any pending countdown without invoking its action."""
        if not self._active:
            return False
        self._active = False
        self._action = None
        return True


@dataclass(frozen=True)
class DemoProgressState:
    """Immutable snapshot of live playback progress for GUI synchronization."""

    running: bool
    paused: bool
    finished: bool
    aborted: bool
    speed: float
    act: int
    phase: str
    elapsed_sec: float
    total_sec: float
    fraction: float
    cue_label: str = ""


def ease_in_out(u: float) -> float:
    """Return cubic smoothstep easing clamped to ``[0.0, 1.0]``."""
    t = max(0.0, min(1.0, float(u)))
    return t * t * (3.0 - 2.0 * t)


def _estisketch_search_roots() -> list[Path]:
    """Return candidate root directories where EstiSketch plans may live."""
    pkg_dir = Path(EstiSketch.__file__).resolve().parent
    file_path = Path(__file__).resolve()
    candidates: list[Path] = [
        pkg_dir.parent.parent,
        pkg_dir,
        file_path.parent,
    ]
    for idx in (1, 2, 3):
        if idx < len(file_path.parents):
            candidates.append(file_path.parents[idx])
    if len(file_path.parents) > 3:
        candidates.append(file_path.parents[3] / "EstiSketch")

    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.append(Path(meipass))
    candidates.append(Path(sys.prefix) / "share" / "estisketch")
    snap_root = os.environ.get("SNAP")
    if snap_root:
        candidates.append(Path(snap_root) / "share" / "estisketch")
    candidates.append(Path("/app/share/estisketch"))
    candidates.append(Path("/usr/share/estisketch"))

    roots: list[Path] = []
    for cand in candidates:
        if cand not in roots and cand.is_dir():
            roots.append(cand)
    return roots


def resolve_demo_plan_path(raw_path: str | None) -> Path:
    """Resolve a demo ``.esk`` or ``.xml`` path from CWD, EstiSketch, or plugin root.

    Args:
        raw_path: User-supplied project path, or ``None`` to use the default
            colonial demo plan.

    Returns:
        Existing ``Path`` to the target project file.

    Raises:
        FileNotFoundError: If no matching file exists in any search root.
    """
    target = (raw_path or "").strip() or DEFAULT_DEMO_REPLAY_PATH
    candidate = Path(target)
    if candidate.is_file():
        return candidate.resolve()

    checked = [str(candidate)]
    for root in _estisketch_search_roots():
        cand = root / target
        checked.append(str(cand))
        if cand.is_file():
            return cand.resolve()

    raise FileNotFoundError(
        f"Demo replay plan not found: '{target}' (checked {', '.join(checked)})"
    )


def discover_demo_plans() -> list[tuple[str, Path]]:
    """Discover bundled EstiSketch example and QA ``.esk`` plans for the Studio UI."""
    found: list[tuple[str, Path]] = []
    seen: set[Path] = set()
    for root in _estisketch_search_roots():
        for rel_dir, prefix in (
            ("examples/demo_houses", "Demo"),
            ("qa_test_plans", "QA"),
        ):
            folder = root / rel_dir
            if not folder.is_dir():
                continue
            for path in sorted(folder.glob("*.esk")):
                resolved = path.resolve()
                if resolved in seen:
                    continue
                seen.add(resolved)
                nice = path.stem.replace("_", " ").title()
                found.append((f"[{prefix}] {nice}", resolved))

    try:
        from EstiSketch.sample_projects import discover_sample_projects

        for sample in discover_sample_projects():
            resolved = sample.path.resolve()
            if resolved in seen or not resolved.is_file():
                continue
            seen.add(resolved)
            prefix = "Demo" if "demo_houses" in sample.sample_id else "Sample"
            found.append((f"[{prefix}] {sample.title}", resolved))
    except Exception:
        pass

    # Keep the default colonial plan at the top of the list when present.
    default_name = Path(DEFAULT_DEMO_REPLAY_PATH).name
    found.sort(key=lambda item: (0 if item[1].name == default_name else 1, item[0]))
    return found


class _StagingCanvas:
    """Minimal headless canvas stub compatible with ``project_io.open_project``."""

    def __init__(self) -> None:
        self.Wall = Wall
        self.Room = Room
        self.FloorOpening = FloorOpening
        self.Fixture = Fixture
        self.Text = Text
        self.Dimension = Dimension
        self.DimensionChain = DimensionChain
        self.LeaderCallout = LeaderCallout
        self.Circle = Circle
        self.Arc = Arc

        self.existing_ids: list[str] = []
        self.levels: list[Level] = []
        self.layers: list[Layer] = []
        self.active_level_id: str = ""
        self.active_layer_id: str = ""
        self.show_all_levels: bool = False
        self.ghost_level_id: str | None = None
        self.ghost_opacity: float = 0.25
        self.cut_lower_ceiling_under_stairs: bool = False
        self.north_angle: float = 0.0

        self.wall_sets: list[list[Wall]] = []
        self.walls: list[Wall] = []
        self.rooms: list[Room] = []
        self.floor_openings: list[FloorOpening] = []
        self.fixtures: list[Fixture] = []
        self.doors: list[tuple[Wall, Door, float]] = []
        self.windows: list[tuple[Wall, Window, float]] = []
        self.texts: list[Text] = []
        self.dimensions: list[Dimension] = []
        self.dimension_chains: list[DimensionChain] = []
        self.leader_callouts: list[LeaderCallout] = []
        self.polyline_sets: list[list[Polyline]] = []
        self.circles: list[Circle] = []
        self.arcs: list[Arc] = []
        self.stairs: list[Stair] = []
        self.roofs: list[Roof] = []
        self.groups: list[object] = []
        self.custom_assets: list[CustomAsset] = []
        self.blueprints: list[object] = []
        self._blueprint_surfaces: dict[str, object] = {}

        self.views_3d: dict[str, object] = {}
        self.overrides_3d: dict[str, dict[str, object]] = {}
        self.blender_sync_state: dict[str, object] = {}
        self.takeoff_state: dict[str, object] = {}
        self.print_settings: dict[str, object] | None = None
        self.plugin_extensions: dict[str, dict[str, bytes]] = {}
        self.plugin_xml_extensions: dict[str, str] = {}

    def _ensure_valid_active_layer(self) -> None:
        if not self.layers:
            return
        for layer in self.layers:
            if layer.id == self.active_layer_id:
                return
        self.active_layer_id = self.layers[0].id


@dataclass
class WallStepPlan:
    """Ordered wall segment prepared for continuous chain drafting."""

    source_wall: Wall
    start: tuple[float, float]
    end: tuple[float, float]
    reversed_from_source: bool = False


@dataclass
class DemoProjectSnapshot:
    """Headless parsed snapshot of an ``.esk`` or ``.xml`` project for replay."""

    source_path: Path
    levels: list[Level]
    layers: list[Layer]
    wall_sets: list[list[Wall]]
    rooms: list[Room]
    floor_openings: list[FloorOpening]
    fixtures: list[Fixture]
    doors: list[tuple[Wall, Door, float]]
    windows: list[tuple[Wall, Window, float]]
    stairs: list[Stair]
    roofs: list[Roof]
    dimensions: list[Dimension]
    dimension_chains: list[DimensionChain]
    leader_callouts: list[LeaderCallout]
    texts: list[Text]
    polyline_sets: list[list[Polyline]]
    circles: list[Circle]
    arcs: list[Arc]
    custom_assets: list[CustomAsset]
    north_angle: float
    cut_lower_ceiling_under_stairs: bool
    views_3d: dict[str, object]


def load_demo_snapshot(filepath: str | Path) -> DemoProjectSnapshot:
    """Load an ``.esk`` or ``.xml`` project into a ``DemoProjectSnapshot`` headlessly."""
    resolved = resolve_demo_plan_path(str(filepath))
    staging = _StagingCanvas()
    project_io.open_project(staging, str(resolved))
    return DemoProjectSnapshot(
        source_path=resolved,
        levels=list(staging.levels),
        layers=list(staging.layers),
        wall_sets=list(staging.wall_sets),
        rooms=list(staging.rooms),
        floor_openings=list(staging.floor_openings),
        fixtures=list(staging.fixtures),
        doors=list(staging.doors),
        windows=list(staging.windows),
        stairs=list(staging.stairs),
        roofs=list(staging.roofs),
        dimensions=list(staging.dimensions),
        dimension_chains=list(staging.dimension_chains),
        leader_callouts=list(staging.leader_callouts),
        texts=list(staging.texts),
        polyline_sets=list(staging.polyline_sets),
        circles=list(staging.circles),
        arcs=list(staging.arcs),
        custom_assets=list(staging.custom_assets),
        north_angle=float(staging.north_angle),
        cut_lower_ceiling_under_stairs=bool(staging.cut_lower_ceiling_under_stairs),
        views_3d=dict(staging.views_3d),
    )


def _pts_close(
    p1: tuple[float, float], p2: tuple[float, float], tol: float = 1.5
) -> bool:
    return math.hypot(p1[0] - p2[0], p1[1] - p2[1]) <= tol


def _wall_length(wall: Wall) -> float:
    return math.hypot(wall.end[0] - wall.start[0], wall.end[1] - wall.start[1])


def _rotate_closed_chain(chain: list[WallStepPlan]) -> list[WallStepPlan]:
    """Rotate a closed loop so drafting starts at the top-leftmost vertex."""
    if len(chain) < 3 or not _pts_close(chain[-1].end, chain[0].start, tol=1.5):
        return chain
    best_idx = min(
        range(len(chain)),
        key=lambda i: (round(chain[i].start[1], 3), round(chain[i].start[0], 3)),
    )
    return chain[best_idx:] + chain[:best_idx]


def order_walls_into_chains(
    walls: Sequence[Wall], tol: float = 1.5
) -> list[list[WallStepPlan]]:
    """Order walls head-to-tail into continuous drafting chains.

    Closed perimeter loops are rotated to start at the top-leftmost corner and
    chains are sorted closed-first, longest total length first.

    Args:
        walls: Input wall objects (in inches).
        tol: Endpoint snap tolerance in **inches**.

    Returns:
        Ordered list of wall chains, each containing :class:`WallStepPlan` items.
    """
    remaining: list[WallStepPlan] = [
        WallStepPlan(
            source_wall=w,
            start=(float(w.start[0]), float(w.start[1])),
            end=(float(w.end[0]), float(w.end[1])),
            reversed_from_source=False,
        )
        for w in walls
        if _wall_length(w) > 1e-4
    ]
    chains: list[list[WallStepPlan]] = []

    while remaining:
        chain: list[WallStepPlan] = [remaining.pop(0)]
        changed = True
        while changed and remaining:
            changed = False
            tail = chain[-1].end
            for idx, cand in enumerate(remaining):
                if _pts_close(cand.start, tail, tol):
                    remaining.pop(idx)
                    chain.append(
                        WallStepPlan(
                            source_wall=cand.source_wall,
                            start=tail,
                            end=cand.end,
                            reversed_from_source=cand.reversed_from_source,
                        )
                    )
                    changed = True
                    break
                if _pts_close(cand.end, tail, tol):
                    remaining.pop(idx)
                    chain.append(
                        WallStepPlan(
                            source_wall=cand.source_wall,
                            start=tail,
                            end=cand.start,
                            reversed_from_source=not cand.reversed_from_source,
                        )
                    )
                    changed = True
                    break
            if changed:
                continue

            head = chain[0].start
            for idx, cand in enumerate(remaining):
                if _pts_close(cand.end, head, tol):
                    remaining.pop(idx)
                    chain.insert(
                        0,
                        WallStepPlan(
                            source_wall=cand.source_wall,
                            start=cand.start,
                            end=head,
                            reversed_from_source=cand.reversed_from_source,
                        ),
                    )
                    changed = True
                    break
                if _pts_close(cand.start, head, tol):
                    remaining.pop(idx)
                    chain.insert(
                        0,
                        WallStepPlan(
                            source_wall=cand.source_wall,
                            start=cand.end,
                            end=head,
                            reversed_from_source=not cand.reversed_from_source,
                        ),
                    )
                    changed = True
                    break

        chain = _rotate_closed_chain(chain)
        chains.append(chain)

    def _chain_sort_key(ch: list[WallStepPlan]) -> tuple[int, float]:
        is_closed = 1 if (len(ch) >= 3 and _pts_close(ch[-1].end, ch[0].start, tol)) else 0
        total_len = sum(math.hypot(s.end[0] - s.start[0], s.end[1] - s.start[1]) for s in ch)
        return (-is_closed, -total_len)

    chains.sort(key=_chain_sort_key)
    return chains


def _point_in_polygon(pt: tuple[float, float], poly: Sequence[tuple[float, float]]) -> bool:
    if len(poly) < 3:
        return False
    x, y = pt
    inside = False
    j = len(poly) - 1
    for i in range(len(poly)):
        xi, yi = poly[i]
        xj, yj = poly[j]
        if ((yi > y) != (yj > y)) and (
            x < (xj - xi) * (y - yi) / ((yj - yi) if abs(yj - yi) > 1e-12 else 1e-12) + xi
        ):
            inside = not inside
        j = i
    return inside


def order_fixtures_spatially(
    fixtures: Sequence[Fixture], rooms: Sequence[Room]
) -> list[Fixture]:
    """Group fixtures by enclosing room and order via nearest-neighbor traversal."""
    if not fixtures:
        return []

    buckets: dict[int, list[Fixture]] = {}
    for fx in fixtures:
        pos = (float(fx.x), float(fx.y))
        room_idx = -1
        for idx, rm in enumerate(rooms):
            if _point_in_polygon(pos, rm.points):
                room_idx = idx
                break
        buckets.setdefault(room_idx, []).append(fx)

    ordered: list[Fixture] = []
    cur_pos: tuple[float, float] = (0.0, 0.0)
    for bucket_idx in sorted(buckets.keys()):
        rem = list(buckets[bucket_idx])
        while rem:
            best_i = min(
                range(len(rem)),
                key=lambda i: math.hypot(rem[i].x - cur_pos[0], rem[i].y - cur_pos[1]),
            )
            chosen = rem.pop(best_i)
            ordered.append(chosen)
            cur_pos = (float(chosen.x), float(chosen.y))
    return ordered


def compute_plan_bounds(
    snapshot: DemoProjectSnapshot,
) -> tuple[float, float, float, float]:
    """Compute ``(min_x, min_y, max_x, max_y)`` in **inches** across all plan objects."""
    xs: list[float] = []
    ys: list[float] = []

    for ws in snapshot.wall_sets:
        for w in ws:
            xs.extend((float(w.start[0]), float(w.end[0])))
            ys.extend((float(w.start[1]), float(w.end[1])))
    for rm in snapshot.rooms:
        for pt in rm.points:
            xs.append(float(pt[0]))
            ys.append(float(pt[1]))
    for fx in snapshot.fixtures:
        xs.append(float(fx.x))
        ys.append(float(fx.y))
    for st in snapshot.stairs:
        xs.append(float(st.start_point[0]))
        ys.append(float(st.start_point[1]))
    for rf in snapshot.roofs:
        for pt in getattr(rf, "outline_points", []) or []:
            xs.append(float(pt[0]))
            ys.append(float(pt[1]))

    if not xs or not ys:
        return (0.0, 0.0, 480.0, 360.0)
    return (min(xs), min(ys), max(xs), max(ys))


def compute_canvas_fit(
    bounds: tuple[float, float, float, float],
    width_px: float,
    height_px: float,
    pixels_per_inch: float = 2.0,
) -> tuple[float, float, float]:
    """Compute ``(zoom, offset_x, offset_y)`` framing ``bounds`` inside ``width_px x height_px``."""
    min_x, min_y, max_x, max_y = bounds
    span_x = max(60.0, max_x - min_x)
    span_y = max(60.0, max_y - min_y)

    w = max(320.0, float(width_px))
    h = max(240.0, float(height_px))
    margin_left = 72.0
    margin_top = 72.0
    margin_right = 88.0
    margin_bottom = 56.0
    avail_w = max(120.0, w - margin_left - margin_right)
    avail_h = max(120.0, h - margin_top - margin_bottom)

    ppi = max(0.1, float(pixels_per_inch))
    zoom_x = avail_w / (span_x * ppi)
    zoom_y = avail_h / (span_y * ppi)
    zoom = max(0.2, min(2.0, min(zoom_x, zoom_y) * 0.88))

    t_scale = zoom * ppi
    cx_model = 0.5 * (min_x + max_x)
    cy_model = 0.5 * (min_y + max_y)
    cx_dev = margin_left + 0.5 * avail_w
    cy_dev = margin_top + 0.5 * avail_h
    offset_x = cx_dev - cx_model * t_scale
    offset_y = cy_dev - cy_model * t_scale
    return (zoom, offset_x, offset_y)


@dataclass
class DemoStep:
    """Single timed choreography step across Act 1, Act 2, or Act 3."""

    act: int
    phase: str
    kind: str
    duration: float
    payload: dict[str, Any] = field(default_factory=dict)


@dataclass
class DemoChoreography:
    """Complete ordered playback plan and act duration summary."""

    snapshot: DemoProjectSnapshot
    steps: list[DemoStep]
    act1_duration: float
    act2_duration: float
    act3_duration: float

    @property
    def total_duration(self) -> float:
        """Total planned demo duration in **seconds**."""
        return self.act1_duration + self.act2_duration + self.act3_duration


@dataclass(frozen=True)
class ActTimingRecord:
    """Observed or planned timing segment for timestamp reporting."""

    act: int
    label: str
    start_sec: float
    end_sec: float
    demo_start_sec: float | None = None
    demo_end_sec: float | None = None

    @property
    def duration_sec(self) -> float:
        """Elapsed duration in **seconds**."""
        return max(0.0, self.end_sec - self.start_sec)


def format_timestamp(seconds: float) -> str:
    """Format elapsed seconds as ``MM:SS.s``."""
    s = max(0.0, float(seconds))
    mins = int(s // 60)
    rem = s - mins * 60.0
    return f"{mins:02d}:{rem:04.1f}"


def format_srt_timestamp(seconds: float) -> str:
    """Format elapsed seconds as ``HH:MM:SS,mmm`` for SRT subtitle files."""
    total_ms = max(0, int(round(float(seconds) * 1000.0)))
    hours, rem_ms = divmod(total_ms, 3_600_000)
    mins, rem_ms = divmod(rem_ms, 60_000)
    secs, ms = divmod(rem_ms, 1000)
    return f"{hours:02d}:{mins:02d}:{secs:02d},{ms:03d}"


def format_youtube_chapters(records: Sequence[ActTimingRecord]) -> str:
    """Format records as ``MM:SS Act N — Label`` chapter markers."""
    lines: list[str] = []
    for rec in records:
        s = max(0, int(rec.start_sec))
        mins, secs = divmod(s, 60)
        lines.append(f"{mins:02d}:{secs:02d} Act {rec.act} — {rec.label}")
    return "\n".join(lines)


def compute_planned_timing_records(
    choreography: DemoChoreography, speed: float = 1.0
) -> list[ActTimingRecord]:
    """Compute planned phase timing records scaled by ``speed``."""
    eff_speed = max(MIN_SPEED, float(speed))
    records: list[ActTimingRecord] = []
    active_key: tuple[int, str] | None = None
    demo_start = 0.0
    demo_cursor = 0.0

    for step in choreography.steps:
        key = (step.act, step.phase)
        if active_key is None:
            active_key = key
            demo_start = demo_cursor
        elif key != active_key:
            records.append(
                ActTimingRecord(
                    act=active_key[0],
                    label=active_key[1],
                    start_sec=demo_start / eff_speed,
                    end_sec=demo_cursor / eff_speed,
                    demo_start_sec=demo_start,
                    demo_end_sec=demo_cursor,
                )
            )
            active_key = key
            demo_start = demo_cursor
        demo_cursor += float(step.duration)

    if active_key is not None:
        records.append(
            ActTimingRecord(
                act=active_key[0],
                label=active_key[1],
                start_sec=demo_start / eff_speed,
                end_sec=demo_cursor / eff_speed,
                demo_start_sec=demo_start,
                demo_end_sec=demo_cursor,
            )
        )
    return records


def format_timestamp_report(records: Sequence[ActTimingRecord]) -> str:
    """Format a readable timestamp breakdown across all recorded acts/phases."""
    lines = ["=== EstiSketch Automated Promo Demo — Timestamp Breakdown ==="]
    for rec in records:
        lines.append(
            f"  Act {rec.act} | {rec.label:<42s} "
            f"{format_timestamp(rec.start_sec)} -> {format_timestamp(rec.end_sec)} "
            f"({rec.duration_sec:5.2f}s)"
        )
    if records:
        total_end = max(r.end_sec for r in records)
        act_totals: dict[int, float] = {}
        for r in records:
            act_totals[r.act] = act_totals.get(r.act, 0.0) + r.duration_sec
        lines.append("  --- Act Totals ---")
        for act_num in sorted(act_totals):
            lines.append(f"  Act {act_num}: {act_totals[act_num]:5.2f}s")
        lines.append(f"  Total Runtime: {format_timestamp(total_end)} ({total_end:5.2f}s)")
    return "\n".join(lines)


def format_timing_csv(records: Sequence[ActTimingRecord]) -> str:
    """Serialize timing records to CSV format."""
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(
        [
            "act",
            "phase",
            "start_timecode",
            "end_timecode",
            "start_sec",
            "end_sec",
            "duration_sec",
            "demo_start_sec",
            "demo_end_sec",
        ]
    )
    for rec in records:
        writer.writerow(
            [
                rec.act,
                rec.label,
                format_timestamp(rec.start_sec),
                format_timestamp(rec.end_sec),
                f"{rec.start_sec:.3f}",
                f"{rec.end_sec:.3f}",
                f"{rec.duration_sec:.3f}",
                "" if rec.demo_start_sec is None else f"{rec.demo_start_sec:.3f}",
                "" if rec.demo_end_sec is None else f"{rec.demo_end_sec:.3f}",
            ]
        )
    return buf.getvalue()


def format_timing_json(
    records: Sequence[ActTimingRecord],
    *,
    metadata: dict[str, Any] | None = None,
) -> str:
    """Serialize timing records and act totals to pretty-printed JSON."""
    act_totals: dict[str, float] = {}
    for rec in records:
        key = str(rec.act)
        act_totals[key] = round(act_totals.get(key, 0.0) + rec.duration_sec, 3)

    total_runtime = max((rec.end_sec for rec in records), default=0.0)
    payload = {
        "metadata": dict(metadata or {}),
        "total_runtime_sec": round(total_runtime, 3),
        "total_runtime_timecode": format_timestamp(total_runtime),
        "act_totals": act_totals,
        "phases": [
            {
                "act": rec.act,
                "label": rec.label,
                "start_sec": round(rec.start_sec, 3),
                "end_sec": round(rec.end_sec, 3),
                "duration_sec": round(rec.duration_sec, 3),
                "start_timecode": format_timestamp(rec.start_sec),
                "end_timecode": format_timestamp(rec.end_sec),
                "demo_start_sec": (
                    None if rec.demo_start_sec is None else round(rec.demo_start_sec, 3)
                ),
                "demo_end_sec": (
                    None if rec.demo_end_sec is None else round(rec.demo_end_sec, 3)
                ),
            }
            for rec in records
        ],
    }
    return json.dumps(payload, indent=2) + "\n"


def format_timing_srt(records: Sequence[ActTimingRecord]) -> str:
    """Serialize timing records as SubRip (.srt) cue blocks."""
    blocks: list[str] = []
    for idx, rec in enumerate(records, start=1):
        start_tc = format_srt_timestamp(rec.start_sec)
        end_sec = max(rec.end_sec, rec.start_sec + 0.05)
        end_tc = format_srt_timestamp(end_sec)
        blocks.append(f"{idx}\n{start_tc} --> {end_tc}\nAct {rec.act}: {rec.label}")
    return ("\n\n".join(blocks) + "\n") if blocks else ""


def export_timing_records(
    records: Sequence[ActTimingRecord],
    output_path: str | Path,
    *,
    fmt: str | None = None,
    metadata: dict[str, Any] | None = None,
) -> Path:
    """Write ``records`` to ``output_path`` in ``json``, ``csv``, ``srt``, or ``txt`` format."""
    target = Path(output_path)
    resolved_fmt = (fmt or target.suffix.lstrip(".")).strip().lower()
    if resolved_fmt not in ("json", "csv", "srt", "txt"):
        resolved_fmt = "txt"

    if resolved_fmt == "json":
        content = format_timing_json(records, metadata=metadata)
    elif resolved_fmt == "csv":
        content = format_timing_csv(records)
    elif resolved_fmt == "srt":
        content = format_timing_srt(records)
    else:
        sections = [format_timestamp_report(records)]
        chapters = format_youtube_chapters(records)
        if chapters:
            sections.append("=== Chapters ===\n" + chapters)
        content = "\n\n".join(sections) + "\n"

    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    return target.resolve()


def _layer_level_map(snapshot: DemoProjectSnapshot) -> dict[str, str]:
    return {layer.id: (layer.level_id or "") for layer in snapshot.layers}


def _obj_level_id(
    obj: object,
    layer_to_level: dict[str, str],
    default_level_id: str,
) -> str:
    lid = getattr(obj, "layer_id", "") or ""
    if lid and lid in layer_to_level and layer_to_level[lid]:
        return layer_to_level[lid]
    return default_level_id


def _opening_model_point(
    wall: Wall, ratio: float, reversed_from_source: bool = False
) -> tuple[float, float]:
    eff_ratio = (1.0 - float(ratio)) if reversed_from_source else float(ratio)
    eff_ratio = max(0.05, min(0.95, eff_ratio))
    return (
        float(wall.start[0]) + (float(wall.end[0]) - float(wall.start[0])) * eff_ratio,
        float(wall.start[1]) + (float(wall.end[1]) - float(wall.start[1])) * eff_ratio,
    )


def _rescale_steps(steps: list[DemoStep], target_total: float, min_step: float = 0.04) -> float:
    """Scale step durations proportionally so their sum equals ``target_total`` seconds."""
    raw = sum(s.duration for s in steps)
    if raw <= 0.0 or target_total <= 0.0:
        return raw
    scale = target_total / raw
    for step in steps:
        step.duration = max(min_step, step.duration * scale)
    clamped_sum = sum(s.duration for s in steps)
    if clamped_sum > 0.0:
        renorm = target_total / clamped_sum
        for step in steps:
            step.duration *= renorm
    return sum(s.duration for s in steps)


def build_demo_choreography(
    snapshot: DemoProjectSnapshot,
    config: DemoReplayConfig | None = None,
) -> DemoChoreography:
    """Build a complete 3-act choreography plan from ``snapshot``."""
    cfg = config or DemoReplayConfig()
    realistic = bool(cfg.realistic_object_placement)
    layer_to_level = _layer_level_map(snapshot)
    ordered_levels = sorted(
        snapshot.levels, key=lambda lv: (float(getattr(lv, "elevation", 0.0)), lv.id)
    )
    default_level_id = ordered_levels[0].id if ordered_levels else ""

    all_walls: list[Wall] = [w for ws in snapshot.wall_sets for w in ws]
    wall_level_by_id: dict[str, str] = {
        w.identifier: _obj_level_id(w, layer_to_level, default_level_id)
        for w in all_walls
    }

    act1_steps: list[DemoStep] = []
    obj_seq = 0

    def _next_step_key(prefix: str) -> str:
        nonlocal obj_seq
        obj_seq += 1
        return f"{prefix}_{obj_seq}"

    if not ordered_levels:
        ordered_levels = [Level(id="level_0", name="Level 1", elevation=0.0)]

    for lvl_idx, level in enumerate(ordered_levels):
        lid = level.id
        if lvl_idx > 0:
            act1_steps.append(
                DemoStep(
                    act=1,
                    phase="2D Drafting — Upper Level",
                    kind="switch_level",
                    duration=0.65,
                    payload={"level_id": lid, "ghost_below": True},
                )
            )

        lvl_walls = [
            w for w in all_walls
            if _obj_level_id(w, layer_to_level, default_level_id) == lid
        ]
        ext_walls = [w for w in lvl_walls if bool(getattr(w, "exterior_wall", False))]
        int_walls = [w for w in lvl_walls if not bool(getattr(w, "exterior_wall", False))]

        for is_ext, wall_group, phase_label in (
            (True, ext_walls, "2D Drafting — Exterior Walls"),
            (False, int_walls, "2D Drafting — Interior Walls"),
        ):
            chains = order_walls_into_chains(wall_group)
            if not chains:
                continue
            act1_steps.append(
                DemoStep(
                    act=1,
                    phase=phase_label,
                    kind="select_tool",
                    duration=0.12,
                    payload={"tool": "draw_walls"},
                )
            )
            for chain in chains:
                chain_config_segs: list[WallStepPlan] = []
                union_stages: list[str] = []
                if realistic:
                    for seg in chain:
                        seg_stages = _wall_diff_stages(seg.source_wall)
                        if seg_stages:
                            chain_config_segs.append(seg)
                            for stg in seg_stages:
                                if stg not in union_stages:
                                    union_stages.append(stg)
                will_configure_chain = realistic and bool(chain_config_segs)

                act1_steps.append(
                    DemoStep(
                        act=1,
                        phase=phase_label,
                        kind="move_cursor",
                        duration=0.35,
                        payload={"target": chain[0].start},
                    )
                )
                act1_steps.append(
                    DemoStep(
                        act=1,
                        phase=phase_label,
                        kind="wall_start",
                        duration=0.22,
                        payload={
                            "point": chain[0].start,
                            "layer_id": chain[0].source_wall.layer_id,
                        },
                    )
                )
                for seg in chain:
                    seg_len = math.hypot(
                        seg.end[0] - seg.start[0], seg.end[1] - seg.start[1]
                    )
                    seg_dur = (0.85 if is_ext else 0.65) + min(0.45, seg_len / 480.0)
                    act1_steps.append(
                        DemoStep(
                            act=1,
                            phase=phase_label,
                            kind="wall_segment",
                            duration=seg_dur,
                            payload={
                                "seg": seg,
                                "will_configure": will_configure_chain,
                            },
                        )
                    )
                    act1_steps.append(
                        DemoStep(
                            act=1,
                            phase=phase_label,
                            kind="pause",
                            duration=0.28 if is_ext else 0.22,
                            payload={},
                        )
                    )
                act1_steps.append(
                    DemoStep(
                        act=1,
                        phase=phase_label,
                        kind="wall_finish_chain",
                        duration=0.24,
                        payload={"end": chain[-1].end},
                    )
                )
                if will_configure_chain:
                    act1_steps.append(
                        DemoStep(
                            act=1,
                            phase=phase_label,
                            kind="configure_walls",
                            duration=0.80 + 0.35 * len(union_stages),
                            payload={
                                "segments": chain_config_segs,
                                "stages": union_stages,
                            },
                        )
                    )

        lvl_doors = [
            entry for entry in snapshot.doors
            if wall_level_by_id.get(getattr(entry[0], "identifier", ""), default_level_id) == lid
        ]
        if lvl_doors:
            act1_steps.append(
                DemoStep(
                    act=1,
                    phase="2D Drafting — Doors & Windows",
                    kind="select_tool",
                    duration=0.12,
                    payload={"tool": "add_doors"},
                )
            )
            for host_wall, door_obj, ratio in lvl_doors:
                target_pt = _opening_model_point(host_wall, ratio)
                step_key = _next_step_key("door")
                op_stages = _opening_diff_stages(door_obj) if realistic else []
                will_cfg = realistic and bool(op_stages)
                act1_steps.append(
                    DemoStep(
                        act=1,
                        phase="2D Drafting — Doors & Windows",
                        kind="place_opening",
                        duration=0.55,
                        payload={
                            "kind": "door",
                            "step_key": step_key,
                            "source_wall": host_wall,
                            "opening": door_obj,
                            "ratio": float(ratio),
                            "target": target_pt,
                            "will_configure": will_cfg,
                        },
                    )
                )
                if will_cfg:
                    act1_steps.append(
                        DemoStep(
                            act=1,
                            phase="2D Drafting — Doors & Windows",
                            kind="configure_opening",
                            duration=0.50 + 0.22 * len(op_stages),
                            payload={
                                "kind": "door",
                                "step_key": step_key,
                                "opening": door_obj,
                                "stages": op_stages,
                                "target": target_pt,
                            },
                        )
                    )
                act1_steps.append(
                    DemoStep(
                        act=1,
                        phase="2D Drafting — Doors & Windows",
                        kind="pause",
                        duration=0.18,
                        payload={},
                    )
                )

        lvl_windows = [
            entry for entry in snapshot.windows
            if wall_level_by_id.get(getattr(entry[0], "identifier", ""), default_level_id) == lid
        ]
        if lvl_windows:
            act1_steps.append(
                DemoStep(
                    act=1,
                    phase="2D Drafting — Doors & Windows",
                    kind="select_tool",
                    duration=0.12,
                    payload={"tool": "add_windows"},
                )
            )
            for host_wall, win_obj, ratio in lvl_windows:
                target_pt = _opening_model_point(host_wall, ratio)
                step_key = _next_step_key("window")
                op_stages = _opening_diff_stages(win_obj) if realistic else []
                will_cfg = realistic and bool(op_stages)
                act1_steps.append(
                    DemoStep(
                        act=1,
                        phase="2D Drafting — Doors & Windows",
                        kind="place_opening",
                        duration=0.50,
                        payload={
                            "kind": "window",
                            "step_key": step_key,
                            "source_wall": host_wall,
                            "opening": win_obj,
                            "ratio": float(ratio),
                            "target": target_pt,
                            "will_configure": will_cfg,
                        },
                    )
                )
                if will_cfg:
                    act1_steps.append(
                        DemoStep(
                            act=1,
                            phase="2D Drafting — Doors & Windows",
                            kind="configure_opening",
                            duration=0.50 + 0.22 * len(op_stages),
                            payload={
                                "kind": "window",
                                "step_key": step_key,
                                "opening": win_obj,
                                "stages": op_stages,
                                "target": target_pt,
                            },
                        )
                    )
                act1_steps.append(
                    DemoStep(
                        act=1,
                        phase="2D Drafting — Doors & Windows",
                        kind="pause",
                        duration=0.16,
                        payload={},
                    )
                )

        lvl_rooms = [
            rm for rm in snapshot.rooms
            if _obj_level_id(rm, layer_to_level, default_level_id) == lid and (
                len(rm.points) >= 3
            )
        ]
        if lvl_rooms:
            act1_steps.append(
                DemoStep(
                    act=1,
                    phase="2D Drafting — Rooms & Finishes",
                    kind="select_tool",
                    duration=0.12,
                    payload={"tool": "draw_rooms"},
                )
            )
            for rm in lvl_rooms:
                step_key = _next_step_key("room")
                rm_stages = _room_diff_stages(rm) if realistic else []
                will_cfg = realistic and bool(rm_stages)
                act1_steps.append(
                    DemoStep(
                        act=1,
                        phase="2D Drafting — Rooms & Finishes",
                        kind="place_room",
                        duration=0.55 + 0.12 * min(8, len(rm.points)),
                        payload={
                            "step_key": step_key,
                            "room": rm,
                            "will_configure": will_cfg,
                        },
                    )
                )
                if will_cfg:
                    act1_steps.append(
                        DemoStep(
                            act=1,
                            phase="2D Drafting — Rooms & Finishes",
                            kind="configure_room",
                            duration=0.60 + 0.28 * len(rm_stages),
                            payload={
                                "step_key": step_key,
                                "room": rm,
                                "stages": rm_stages,
                            },
                        )
                    )
                act1_steps.append(
                    DemoStep(
                        act=1,
                        phase="2D Drafting — Rooms & Finishes",
                        kind="pause",
                        duration=0.25,
                        payload={},
                    )
                )

        lvl_stairs = [
            st for st in snapshot.stairs
            if (getattr(st, "start_level_id", "") or default_level_id) == lid
        ]
        if lvl_stairs:
            act1_steps.append(
                DemoStep(
                    act=1,
                    phase="2D Drafting — Stairs",
                    kind="select_tool",
                    duration=0.12,
                    payload={"tool": "add_stair"},
                )
            )
            for st in lvl_stairs:
                step_key = _next_step_key("stair")
                st_stages = _stair_diff_stages(st) if realistic else []
                will_cfg = realistic and bool(st_stages)
                act1_steps.append(
                    DemoStep(
                        act=1,
                        phase="2D Drafting — Stairs",
                        kind="place_stair",
                        duration=0.80,
                        payload={
                            "step_key": step_key,
                            "stair": st,
                            "will_configure": will_cfg,
                        },
                    )
                )
                if will_cfg:
                    act1_steps.append(
                        DemoStep(
                            act=1,
                            phase="2D Drafting — Stairs",
                            kind="configure_stair",
                            duration=0.65 + 0.25 * len(st_stages),
                            payload={
                                "step_key": step_key,
                                "stair": st,
                                "stages": st_stages,
                            },
                        )
                    )

        lvl_fixtures = order_fixtures_spatially(
            [
                fx for fx in snapshot.fixtures
                if _obj_level_id(fx, layer_to_level, default_level_id) == lid
            ],
            lvl_rooms,
        )
        if lvl_fixtures:
            act1_steps.append(
                DemoStep(
                    act=1,
                    phase="2D Drafting — Fixtures & Cabinetry",
                    kind="select_tool",
                    duration=0.12,
                    payload={"tool": "add_fixture"},
                )
            )
            for fx in lvl_fixtures:
                step_key = _next_step_key("fixture")
                fx_stages = _fixture_diff_stages(fx) if realistic else []
                will_cfg = realistic and bool(fx_stages)
                act1_steps.append(
                    DemoStep(
                        act=1,
                        phase="2D Drafting — Fixtures & Cabinetry",
                        kind="place_fixture",
                        duration=0.28,
                        payload={
                            "step_key": step_key,
                            "fixture": fx,
                            "will_configure": will_cfg,
                        },
                    )
                )
                if will_cfg:
                    act1_steps.append(
                        DemoStep(
                            act=1,
                            phase="2D Drafting — Fixtures & Cabinetry",
                            kind="configure_fixture",
                            duration=0.35 + 0.16 * len(fx_stages),
                            payload={
                                "step_key": step_key,
                                "fixture": fx,
                                "stages": fx_stages,
                            },
                        )
                    )

        lvl_openings = [
            fo for fo in snapshot.floor_openings
            if _obj_level_id(fo, layer_to_level, default_level_id) == lid
        ]
        lvl_dim_chains = [
            dc for dc in snapshot.dimension_chains
            if _obj_level_id(dc, layer_to_level, default_level_id) == lid
        ]
        lvl_dims = [
            dm for dm in snapshot.dimensions
            if _obj_level_id(dm, layer_to_level, default_level_id) == lid
        ]
        lvl_leaders = [
            lc for lc in snapshot.leader_callouts
            if _obj_level_id(lc, layer_to_level, default_level_id) == lid
        ]
        lvl_texts = [
            tx for tx in snapshot.texts
            if _obj_level_id(tx, layer_to_level, default_level_id) == lid
        ]
        lvl_polys = [
            pl for ps in snapshot.polyline_sets for pl in ps
            if _obj_level_id(pl, layer_to_level, default_level_id) == lid
        ]
        lvl_circles = [
            c for c in snapshot.circles
            if _obj_level_id(c, layer_to_level, default_level_id) == lid
        ]
        lvl_arcs = [
            a for a in snapshot.arcs
            if _obj_level_id(a, layer_to_level, default_level_id) == lid
        ]
        lvl_assets = [
            ca for ca in snapshot.custom_assets
            if _obj_level_id(ca, layer_to_level, default_level_id) == lid
        ]
        if any((
            lvl_openings,
            lvl_dim_chains,
            lvl_dims,
            lvl_leaders,
            lvl_texts,
            lvl_polys,
            lvl_circles,
            lvl_arcs,
            lvl_assets,
        )):
            act1_steps.append(
                DemoStep(
                    act=1,
                    phase="2D Drafting — Dimensions & Callouts",
                    kind="place_annotations",
                    duration=0.75,
                    payload={
                        "floor_openings": lvl_openings,
                        "dimension_chains": lvl_dim_chains,
                        "dimensions": lvl_dims,
                        "leader_callouts": lvl_leaders,
                        "texts": lvl_texts,
                        "polylines": lvl_polys,
                        "circles": lvl_circles,
                        "arcs": lvl_arcs,
                        "custom_assets": lvl_assets,
                    },
                )
            )

    if snapshot.roofs:
        act1_steps.append(
            DemoStep(
                act=1,
                phase="2D Drafting — Roof Generation",
                kind="select_tool",
                duration=0.14,
                payload={"tool": "design_roof"},
            )
        )
        for roof in snapshot.roofs:
            roof_lvl = _obj_level_id(roof, layer_to_level, default_level_id)
            if getattr(roof, "edges", None):
                for edge in roof.edges:
                    act1_steps.append(
                        DemoStep(
                            act=1,
                            phase="2D Drafting — Roof Generation",
                            kind="mark_roof_edge",
                            duration=0.22,
                            payload={
                                "wall_id": edge.wall_identifier,
                                "edge_type": edge.edge_type,
                                "pitch_rise": edge.pitch_rise,
                                "level_id": roof_lvl,
                            },
                        )
                    )
            act1_steps.append(
                DemoStep(
                    act=1,
                    phase="2D Drafting — Roof Generation",
                    kind="generate_roof",
                    duration=0.65,
                    payload={"roof": roof, "level_id": roof_lvl},
                )
            )

    act1_steps.append(
        DemoStep(
            act=1,
            phase="2D Summary Review",
            kind="finalize_2d",
            duration=1.10,
            payload={},
        )
    )

    act1_total = _rescale_steps(act1_steps, float(cfg.act1_target_sec))

    level_ids_for_3d = [lv.id for lv in ordered_levels]
    act2_steps: list[DemoStep] = [
        DemoStep(
            act=2,
            phase="3D Switch & Framing",
            kind="enter_3d",
            duration=0.70,
            payload={"time_of_day": 13.5},
        ),
        DemoStep(
            act=2,
            phase="3D Exterior Orbit",
            kind="orbit_3d",
            duration=6.30,
            payload={
                "orbit_dx": 230.0,
                "orbit_dy": -14.0,
                "zoom_delta": 0.6,
                "sun_start": 13.5,
                "sun_end": 14.8,
                "hud": "Native 3D View — Textured PBR & Shadows",
            },
        ),
        DemoStep(
            act=2,
            phase="3D Interior Cutaway",
            kind="toggle_roofs_3d",
            duration=0.35,
            payload={
                "visible": False,
                "auto_hide": True,
                "hud": "Roofs Hidden — Interior Rooms & Cabinetry",
            },
        ),
        DemoStep(
            act=2,
            phase="3D Interior Cutaway",
            kind="orbit_3d",
            duration=4.20,
            payload={
                "orbit_dx": 140.0,
                "orbit_dy": 76.0,
                "pan_dx": 8.0,
                "pan_dy": 4.0,
                "zoom_delta": 2.4,
            },
        ),
        DemoStep(
            act=2,
            phase="3D Interior Cutaway",
            kind="dollhouse_slice_3d",
            duration=3.95,
            payload={
                "level_id": level_ids_for_3d[0] if len(level_ids_for_3d) > 1 else None,
                "orbit_dx": 120.0,
                "orbit_dy": 10.0,
                "zoom_delta": 0.4,
                "hud": (
                    f"Dollhouse Slice — {ordered_levels[0].name}"
                    if len(level_ids_for_3d) > 1
                    else "Interior Fixtures & Finishes"
                ),
            },
        ),
        DemoStep(
            act=2,
            phase="3D Roof Restore & Hero Shot",
            kind="toggle_roofs_3d",
            duration=0.35,
            payload={
                "visible": True,
                "auto_hide": False,
                "dollhouse_level_id": None,
                "hud": "Full Exterior — Three-Quarter Hero View",
            },
        ),
        DemoStep(
            act=2,
            phase="3D Roof Restore & Hero Shot",
            kind="orbit_3d",
            duration=6.15,
            payload={
                "orbit_dx": 155.0,
                "orbit_dy": -72.0,
                "pan_dx": -8.0,
                "pan_dy": -4.0,
                "zoom_delta": -2.6,
                "sun_start": 14.8,
                "sun_end": 14.0,
            },
        ),
    ]
    act2_total = _rescale_steps(act2_steps, float(cfg.act2_target_sec), min_step=0.10)

    plan_stem = snapshot.source_path.stem or "house"
    act3_steps: list[DemoStep] = [
        DemoStep(
            act=3,
            phase="File / Export Menu Highlight",
            kind="open_file_menu",
            duration=1.80,
            payload={},
        ),
        DemoStep(
            act=3,
            phase="Native .glb Export Dialog",
            kind="open_glb_dialog",
            duration=3.40,
            payload={"initial_name": f"{plan_stem}.glb"},
        ),
        DemoStep(
            act=3,
            phase="Hero 3D Outro Hold",
            kind="close_glb_dialog",
            duration=0.60,
            payload={},
        ),
        DemoStep(
            act=3,
            phase="Hero 3D Outro Hold",
            kind="hero_hold",
            duration=2.70,
            payload={"orbit_dx": 32.0},
        ),
    ]
    act3_total = _rescale_steps(act3_steps, float(cfg.act3_target_sec), min_step=0.10)

    return DemoChoreography(
        snapshot=snapshot,
        steps=act1_steps + act2_steps + act3_steps,
        act1_duration=act1_total,
        act2_duration=act2_total,
        act3_duration=act3_total,
    )


def _wall_diff_stages(src: Wall) -> list[str]:
    """Return ordered property stages where ``src`` differs from a default wall."""
    stages: list[str] = []
    if (
        abs(float(src.width) - 5.5) > 0.05
        or abs(float(src.height) - 96.0) > 0.05
        or abs(float(getattr(src, "height_at_end", src.height)) - float(src.height)) > 0.05
        or bool(src.exterior_wall)
        or (src.material or "wood") != "wood"
        or int(getattr(src, "stud_spacing", 16)) != 16
        or (getattr(src, "insulation_type", "fiberglass") or "fiberglass") != "fiberglass"
        or str(getattr(src, "fire_rating", "1") or "1") != "1"
        or bool(getattr(src, "is_curved", False))
    ):
        stages.append("structure")

    if (
        (src.interior_finish or "drywall") != "drywall"
        or (src.exterior_finish or "stucco") != "stucco"
        or (getattr(src, "left_finish", "Drywall") or "Drywall") != "Drywall"
        or (getattr(src, "right_finish", "Drywall") or "Drywall") != "Drywall"
        or getattr(src, "left_color", None) is not None
        or getattr(src, "right_color", None) is not None
        or bool(getattr(src, "left_baseboard", False))
        or bool(getattr(src, "right_baseboard", False))
    ):
        stages.append("finishes")

    if (
        bool(src.footer)
        or bool(getattr(src, "symbolic", False))
        or not bool(getattr(src, "visible", True))
        or bool(getattr(src, "locked", False))
        or bool((getattr(src, "custom_name", "") or "").strip())
        or bool((getattr(src, "comment", "") or "").strip())
    ):
        stages.append("foundation")
    return stages


def _apply_wall_stage(
    src: Wall,
    dst: Wall,
    stage: str,
    *,
    reversed_from_source: bool = False,
) -> str:
    """Apply a single property stage from ``src`` onto ``dst`` idempotently."""
    if stage == "structure":
        dst.width = float(src.width)
        dst.height = float(src.height)
        dst.height_at_end = float(getattr(src, "height_at_end", src.height))
        dst.exterior_wall = bool(src.exterior_wall)
        dst.material = src.material
        dst.stud_spacing = src.stud_spacing
        dst.insulation_type = src.insulation_type
        dst.fire_rating = src.fire_rating
        dst.is_curved = bool(getattr(src, "is_curved", False))
        dst.arc_center = getattr(src, "arc_center", None)
        dst.arc_radius = getattr(src, "arc_radius", None)
        kind_lbl = "Exterior" if dst.exterior_wall else "Interior"
        return f"Wall properties: {kind_lbl}, {dst.width:g}\" thick, {dst.height:g}\" tall"

    if stage == "finishes":
        dst.interior_finish = src.interior_finish
        dst.exterior_finish = src.exterior_finish
        lf = getattr(src, "left_finish", "Drywall")
        rf = getattr(src, "right_finish", "Drywall")
        lc = getattr(src, "left_color", None)
        rc = getattr(src, "right_color", None)
        lb = bool(getattr(src, "left_baseboard", False))
        rb = bool(getattr(src, "right_baseboard", False))
        if reversed_from_source:
            dst.left_finish, dst.right_finish = rf, lf
            dst.left_color, dst.right_color = rc, lc
            dst.left_baseboard, dst.right_baseboard = rb, lb
        else:
            dst.left_finish, dst.right_finish = lf, rf
            dst.left_color, dst.right_color = lc, rc
            dst.left_baseboard, dst.right_baseboard = lb, rb
        return f"Wall finishes: {dst.left_finish} / {dst.right_finish}"

    dst.footer = bool(src.footer)
    fl = float(src.footer_left_offset)
    fr = float(src.footer_right_offset)
    if reversed_from_source:
        dst.footer_left_offset, dst.footer_right_offset = fr, fl
    else:
        dst.footer_left_offset, dst.footer_right_offset = fl, fr
    dst.footer_depth = float(src.footer_depth)
    dst.symbolic = bool(getattr(src, "symbolic", False))
    dst.visible = bool(getattr(src, "visible", True))
    dst.locked = bool(getattr(src, "locked", False))
    dst.custom_name = getattr(src, "custom_name", "") or ""
    dst.comment = getattr(src, "comment", "") or ""
    return "Wall foundation footer enabled" if dst.footer else "Wall properties updated"


def _opening_diff_stages(src: Door | Window) -> list[str]:
    """Return ordered property stages where ``src`` differs from a default opening."""
    stages: list[str] = []
    if isinstance(src, Door):
        if (src.door_type or "single") != "single":
            stages.append("type")
        if abs(float(src.width) - 36.0) > 0.05 or abs(float(src.height) - 80.0) > 0.05:
            stages.append("dimensions")
        if (src.swing or "left") != "left" or (src.orientation or "inswing") != "inswing":
            stages.append("swing")
    elif isinstance(src, Window):
        if (src.window_type or "sliding") != "sliding":
            stages.append("type")
        if abs(float(src.width) - 48.0) > 0.05 or abs(float(src.height) - 36.0) > 0.05:
            stages.append("dimensions")

    if (
        not bool(getattr(src, "visible", True))
        or bool(getattr(src, "locked", False))
        or bool((getattr(src, "custom_name", "") or "").strip())
        or bool((getattr(src, "comment", "") or "").strip())
    ):
        stages.append("metadata")
    return stages


def _apply_opening_stage(src: Door | Window, dst: Door | Window, stage: str) -> str:
    """Apply a single property stage from ``src`` onto ``dst`` door/window."""
    if stage == "type":
        if isinstance(src, Door) and isinstance(dst, Door):
            dst.door_type = src.door_type
            return f"Door type: {dst.door_type}"
        if isinstance(src, Window) and isinstance(dst, Window):
            dst.window_type = src.window_type
            return f"Window type: {dst.window_type}"

    if stage == "dimensions":
        dst.width = float(src.width)
        dst.height = float(src.height)
        kind = "Door" if isinstance(dst, Door) else "Window"
        return f"{kind} size: {dst.width:g}\" × {dst.height:g}\""

    if stage == "swing" and isinstance(src, Door) and isinstance(dst, Door):
        dst.swing = src.swing
        dst.orientation = src.orientation
        return f"Door swing: {dst.swing} ({dst.orientation})"

    dst.visible = bool(getattr(src, "visible", True))
    dst.locked = bool(getattr(src, "locked", False))
    dst.custom_name = getattr(src, "custom_name", "") or ""
    dst.comment = getattr(src, "comment", "") or ""
    return "Opening details updated"


def _room_diff_stages(src: Room) -> list[str]:
    """Return ordered property stages where ``src`` differs from a default room."""
    stages: list[str] = []
    if (
        (src.name or "") != ""
        or (src.room_type or "undefined") != "undefined"
        or bool((getattr(src, "room_number", "") or "").strip())
        or not bool(getattr(src, "show_tag", True))
        or not bool(getattr(src, "show_area", True))
        or bool(getattr(src, "show_perimeter", False))
    ):
        stages.append("identity")

    if (
        (src.floor_type or "default") != "default"
        or (getattr(src, "floor_pattern", "none") or "none") != "none"
        or abs(float(getattr(src, "pattern_rotation", 0.0))) > 0.05
        or abs(float(getattr(src, "pattern_scale", 1.0)) - 1.0) > 0.01
        or (src.wall_finish or "default") != "default"
    ):
        stages.append("finishes")

    if (
        abs(float(src.height) - 96.0) > 0.05
        or (getattr(src, "ceiling_type", "flat") or "flat") != "flat"
        or bool(getattr(src, "is_slab", False))
        or not bool(getattr(src, "visible", True))
        or bool(getattr(src, "locked", False))
        or bool((getattr(src, "custom_name", "") or "").strip())
        or bool((getattr(src, "comment", "") or "").strip())
    ):
        stages.append("structure")
    return stages


def _apply_room_stage(src: Room, dst: Room, stage: str) -> str:
    """Apply a single property stage from ``src`` onto ``dst`` room."""
    if stage == "identity":
        dst.room_type = src.room_type
        dst.name = src.name
        dst.room_number = getattr(src, "room_number", "") or ""
        dst.show_tag = bool(getattr(src, "show_tag", True))
        dst.show_area = bool(getattr(src, "show_area", True))
        dst.show_perimeter = bool(getattr(src, "show_perimeter", False))
        return f"Room: {dst.name or dst.room_type}"

    if stage == "finishes":
        dst.floor_type = src.floor_type
        dst.floor_pattern = getattr(src, "floor_pattern", "none") or "none"
        dst.pattern_rotation = float(getattr(src, "pattern_rotation", 0.0))
        dst.pattern_scale = float(getattr(src, "pattern_scale", 1.0))
        dst.wall_finish = src.wall_finish
        return f"Room floor: {dst.floor_type} ({dst.floor_pattern})"

    dst.height = float(src.height)
    dst.ceiling_type = getattr(src, "ceiling_type", "flat") or "flat"
    dst.is_slab = bool(getattr(src, "is_slab", False))
    dst.slab_thickness = float(getattr(src, "slab_thickness", 4.0))
    dst.slab_reinforcement = getattr(src, "slab_reinforcement", "wire_mesh")
    dst.slab_edge_type = getattr(src, "slab_edge_type", "thickened")
    dst.visible = bool(getattr(src, "visible", True))
    dst.locked = bool(getattr(src, "locked", False))
    dst.custom_name = getattr(src, "custom_name", "") or ""
    dst.comment = getattr(src, "comment", "") or ""
    return f"Room structure: {dst.height:g}\" ceiling"


def _stair_diff_stages(src: Stair) -> list[str]:
    """Return ordered property stages where ``src`` differs from a default stair."""
    stages: list[str] = []
    if (
        (src.stair_type or "straight") != "straight"
        or abs(float(src.width) - 36.0) > 0.05
        or abs(float(src.total_rise) - 106.0) > 0.1
        or abs(float(src.total_run) - 143.0) > 0.1
    ):
        stages.append("geometry")

    if (
        int(src.num_steps) != 14
        or abs(float(src.riser_height) - 7.57) > 0.05
        or abs(float(src.tread_depth) - 11.0) > 0.05
    ):
        stages.append("steps")

    if (
        bool(src.has_opening_railing)
        or abs(float(getattr(src, "rail_height", 36.0)) - 36.0) > 0.05
        or not bool(getattr(src, "visible", True))
        or bool(getattr(src, "locked", False))
        or bool((getattr(src, "custom_name", "") or "").strip())
        or bool((getattr(src, "comment", "") or "").strip())
    ):
        stages.append("details")
    return stages


def _apply_stair_stage(
    src: Stair,
    dst: Stair,
    stage: str,
    level_map: dict[str, str],
    layer_map: dict[str, str],
) -> str:
    """Apply a single property stage from ``src`` onto ``dst`` stair."""
    if stage == "geometry":
        dst.start_point = tuple(src.start_point)
        dst.direction_angle = float(src.direction_angle)
        dst.stair_type = src.stair_type
        dst.width = float(src.width)
        dst.total_rise = float(src.total_rise)
        dst.total_run = float(src.total_run)
        dst.start_level_id = level_map.get(src.start_level_id, src.start_level_id)
        dst.end_level_id = level_map.get(src.end_level_id, src.end_level_id)
        dst.layer_id = layer_map.get(src.layer_id, dst.layer_id)
        return f"Stair: {dst.stair_type}, {dst.width:g}\" wide"

    if stage == "steps":
        dst.num_steps = int(src.num_steps)
        dst.riser_height = float(src.riser_height)
        dst.tread_depth = float(src.tread_depth)
        dst.total_run = float(src.total_run)
        return f"Stair steps: {dst.num_steps} steps"

    dst.has_opening_railing = bool(src.has_opening_railing)
    dst.rail_height = float(getattr(src, "rail_height", 36.0))
    dst.visible = bool(getattr(src, "visible", True))
    dst.locked = bool(getattr(src, "locked", False))
    dst.custom_name = getattr(src, "custom_name", "") or ""
    dst.comment = getattr(src, "comment", "") or ""
    return "Stair railings & details updated"


def _fixture_diff_stages(src: Fixture) -> list[str]:
    """Return ordered property stages where ``src`` differs from catalog defaults."""
    default_fx = Fixture(symbol_type=src.symbol_type)
    stages: list[str] = []
    if abs(float(src.rotation) % 360.0) > 0.05:
        stages.append("rotation")

    if (
        abs(float(src.width) - float(default_fx.width)) > 0.05
        or abs(float(src.depth) - float(default_fx.depth)) > 0.05
        or abs(float(src.height) - float(default_fx.height)) > 0.05
        or abs(float(src.elevation) - float(default_fx.elevation)) > 0.05
        or (src.mount_surface or "") != (default_fx.mount_surface or "")
        or abs(float(src.base_elevation) - float(default_fx.base_elevation)) > 0.05
    ):
        stages.append("dimensions")

    if (
        bool(src.has_countertop) != bool(default_fx.has_countertop)
        or abs(float(src.countertop_overhang) - float(default_fx.countertop_overhang)) > 0.05
        or abs(float(src.countertop_thickness) - float(default_fx.countertop_thickness)) > 0.05
        or (src.countertop_material or "quartz") != (default_fx.countertop_material or "quartz")
        or bool(src.has_backsplash) != bool(default_fx.has_backsplash)
        or (src.door_swing or "left") != (default_fx.door_swing or "left")
        or src.fill_color != default_fx.fill_color
        or src.countertop_color != default_fx.countertop_color
    ):
        stages.append("finishes")

    if (
        not bool(getattr(src, "visible", True))
        or bool(getattr(src, "locked", False))
        or bool((getattr(src, "custom_name", "") or "").strip())
        or bool((getattr(src, "comment", "") or "").strip())
    ):
        stages.append("metadata")
    return stages


def _apply_fixture_stage(src: Fixture, dst: Fixture, stage: str) -> str:
    """Apply a single property stage from ``src`` onto ``dst`` fixture."""
    if stage == "rotation":
        dst.rotation = float(src.rotation) % 360.0
        return f"Fixture rotation: {dst.rotation:g}°"

    if stage == "dimensions":
        dst.width = float(src.width)
        dst.depth = float(src.depth)
        dst.height = float(src.height)
        dst.elevation = float(src.elevation)
        dst.mount_surface = src.mount_surface
        dst.base_elevation = float(src.base_elevation)
        return f"Fixture size: {dst.width:g}\" × {dst.depth:g}\""

    if stage == "finishes":
        dst.has_countertop = bool(src.has_countertop)
        dst.countertop_overhang = float(src.countertop_overhang)
        dst.countertop_thickness = float(src.countertop_thickness)
        dst.countertop_material = src.countertop_material
        dst.has_backsplash = bool(src.has_backsplash)
        dst.door_swing = src.door_swing
        dst.fill_color = src.fill_color
        dst.countertop_color = src.countertop_color
        return f"Fixture finish: {dst.countertop_material}"

    dst.visible = bool(getattr(src, "visible", True))
    dst.locked = bool(getattr(src, "locked", False))
    dst.custom_name = getattr(src, "custom_name", "") or ""
    dst.comment = getattr(src, "comment", "") or ""
    return "Fixture details updated"


def _copy_wall_properties(src: Wall, dst: Wall) -> None:
    """Copy exact architectural properties from ``src`` onto live ``dst``."""
    dst.width = float(src.width)
    dst.height = float(src.height)
    dst.height_at_end = float(getattr(src, "height_at_end", src.height))
    dst.exterior_wall = bool(src.exterior_wall)
    dst.material = src.material
    dst.interior_finish = src.interior_finish
    dst.exterior_finish = src.exterior_finish
    dst.left_finish = getattr(src, "left_finish", "Drywall")
    dst.right_finish = getattr(src, "right_finish", "Drywall")
    dst.left_color = getattr(src, "left_color", None)
    dst.right_color = getattr(src, "right_color", None)
    dst.left_baseboard = bool(getattr(src, "left_baseboard", False))
    dst.right_baseboard = bool(getattr(src, "right_baseboard", False))
    dst.stud_spacing = src.stud_spacing
    dst.insulation_type = src.insulation_type
    dst.fire_rating = src.fire_rating
    dst.footer = bool(src.footer)
    dst.footer_left_offset = float(src.footer_left_offset)
    dst.footer_right_offset = float(src.footer_right_offset)
    dst.footer_depth = float(src.footer_depth)
    dst.symbolic = bool(getattr(src, "symbolic", False))
    dst.is_curved = bool(getattr(src, "is_curved", False))
    dst.arc_center = getattr(src, "arc_center", None)
    dst.arc_radius = getattr(src, "arc_radius", None)
    dst.visible = bool(getattr(src, "visible", True))
    dst.locked = bool(getattr(src, "locked", False))
    dst.custom_name = getattr(src, "custom_name", "") or ""
    dst.comment = getattr(src, "comment", "") or ""


def _swap_wall_sides(wall: Wall) -> None:
    """Swap left/right finishes and footers when traversing a wall end->start."""
    wall.left_finish, wall.right_finish = wall.right_finish, wall.left_finish
    wall.left_color, wall.right_color = wall.right_color, wall.left_color
    wall.left_baseboard, wall.right_baseboard = (
        wall.right_baseboard,
        wall.left_baseboard,
    )
    wall.footer_left_offset, wall.footer_right_offset = (
        wall.footer_right_offset,
        wall.footer_left_offset,
    )


def _copy_room_properties(src: Room, dst: Room) -> None:
    """Copy exact room metadata, finishes, and tags from ``src`` to ``dst``."""
    dst.points = [tuple(pt) for pt in src.points]
    dst.height = float(src.height)
    dst.ceiling_type = getattr(src, "ceiling_type", "flat") or "flat"
    dst.floor_type = src.floor_type
    dst.floor_pattern = getattr(src, "floor_pattern", "none") or "none"
    dst.pattern_rotation = float(getattr(src, "pattern_rotation", 0.0))
    dst.pattern_scale = float(getattr(src, "pattern_scale", 1.0))
    dst.wall_finish = src.wall_finish
    dst.room_type = src.room_type
    dst.name = src.name
    dst.room_number = getattr(src, "room_number", "") or ""
    dst.show_tag = bool(getattr(src, "show_tag", True))
    dst.show_area = bool(getattr(src, "show_area", True))
    dst.show_perimeter = bool(getattr(src, "show_perimeter", False))
    dst.is_slab = bool(getattr(src, "is_slab", False))
    dst.slab_thickness = float(getattr(src, "slab_thickness", 4.0))
    dst.slab_reinforcement = getattr(src, "slab_reinforcement", "wire_mesh")
    dst.slab_edge_type = getattr(src, "slab_edge_type", "thickened")
    dst.visible = bool(getattr(src, "visible", True))
    dst.locked = bool(getattr(src, "locked", False))
    dst.custom_name = getattr(src, "custom_name", "") or ""
    dst.comment = getattr(src, "comment", "") or ""


def _copy_fixture_properties(src: Fixture, dst: Fixture) -> None:
    """Copy exact fixture geometry and finishes from ``src`` onto live ``dst``."""
    dst.symbol_type = src.symbol_type
    dst.category = src.category
    dst.x = float(src.x)
    dst.y = float(src.y)
    dst.width = float(src.width)
    dst.depth = float(src.depth)
    dst.height = float(src.height)
    dst.rotation = float(src.rotation) % 360.0
    dst.elevation = float(src.elevation)
    dst.mount_surface = src.mount_surface
    dst.base_elevation = float(src.base_elevation)
    dst.has_countertop = bool(src.has_countertop)
    dst.countertop_overhang = float(src.countertop_overhang)
    dst.countertop_thickness = float(src.countertop_thickness)
    dst.countertop_material = src.countertop_material
    dst.has_backsplash = bool(src.has_backsplash)
    dst.door_swing = src.door_swing
    dst.fill_color = src.fill_color
    dst.countertop_color = src.countertop_color
    dst.visible = bool(getattr(src, "visible", True))
    dst.locked = bool(getattr(src, "locked", False))
    dst.custom_name = getattr(src, "custom_name", "") or ""
    dst.comment = getattr(src, "comment", "") or ""


class DemoReplayController:
    """Non-blocking 60 FPS state machine driving promo and Pro walkthrough demos."""

    def __init__(
        self,
        app: Any,
        plan_path: str | Path | None = None,
        *,
        speed: float = 1.0,
        exit_on_finish: bool = False,
        config: DemoReplayConfig | None = None,
        on_finished: Callable[[list[ActTimingRecord]], None] | None = None,
        on_state_changed: Callable[[DemoProgressState], None] | None = None,
        scenario_id: str | None = None,
        on_cue_changed: Callable[[str], None] | None = None,
        export_output_dir: str | Path | None = None,
    ) -> None:
        self.app = app
        self.canvas = app.canvas
        self.viewport_3d = app.viewport_3d
        self._scenario_id: str | None = scenario_id
        self._scenario_obj: Any = None
        if scenario_id is not None:
            from .scenarios import get_scenario

            self._scenario_obj = get_scenario(scenario_id)
            if plan_path is None:
                plan_path = self._scenario_obj.plan_rel_path

        self.plan_path = resolve_demo_plan_path(
            str(plan_path) if plan_path is not None else None
        )
        self.config = config or DemoReplayConfig()
        self.snapshot = load_demo_snapshot(self.plan_path)
        if self._scenario_obj is not None and self._scenario_obj.builder is not None:
            self.choreography = self._scenario_obj.builder(self.snapshot, self.config)
        else:
            self.choreography = build_demo_choreography(self.snapshot, self.config)

        self._speed: float = max(MIN_SPEED, min(8.0, float(speed)))
        self._exit_on_finish: bool = bool(exit_on_finish)
        self._on_finished = on_finished
        self._on_state_changed = on_state_changed
        self._on_cue_changed = on_cue_changed

        self._running: bool = False
        self._paused: bool = False
        self._finished: bool = False
        self._aborted: bool = False
        self._timer_id: int | None = None
        self._last_wall_clock: float = 0.0
        self._demo_elapsed: float = 0.0
        self._wall_elapsed: float = 0.0

        self._step_index: int = -1
        self._step_elapsed: float = 0.0
        self._step_initialized: bool = False

        self._cursor_model: tuple[float, float] = (0.0, 0.0)
        self._cursor_start_model: tuple[float, float] = (0.0, 0.0)
        self._cursor_visible: bool = False
        self._click_pulse_age: float = 99.0

        self._wall_map: dict[str, tuple[Wall, bool]] = {}
        self._room_map: dict[str, Room] = {}
        self._opening_map: dict[str, tuple[Wall, Any, float]] = {}
        self._room_step_map: dict[str, Room] = {}
        self._stair_map: dict[str, Stair] = {}
        self._fixture_map: dict[str, Fixture] = {}
        self._layer_map: dict[str, str] = {}
        self._level_map: dict[str, str] = {}

        self._saved_config_vals: dict[str, object] = {}
        self._saved_pro_config_vals: dict[str, object] = {}
        self._glb_cancellable: Any = None
        self._key_controller: Any = None

        self._phase_records: list[ActTimingRecord] = []
        self._active_phase_key: tuple[int, str] | None = None
        self._active_phase_start: float = 0.0
        self._active_phase_wall_start: float = 0.0

        self._orbit_applied: dict[str, float] = {}
        self._room_vertex_idx: int = 0
        self._stair_clicked_start: bool = False
        self._config_stage_idx: int = 0

        self._active_cue_label: str = ""
        self._open_pro_dialogs: dict[str, Any] = {}
        self._exported_files: dict[str, list[Path]] = {}
        self._export_output_dir: Path | None = (
            Path(export_output_dir) if export_output_dir is not None else None
        )
        self._temp_work_dir: Path | None = None
        self._temp_price_book_path: Path | None = None
        self._pro_action_idx: int = 0
        self._camera_anim: dict[str, float] = {}
        self._target_window_hint: tuple[float, float] | None = None
        self._ui_actor: Any = None
        self._ui_actor_active: bool = False
        self._ui_step_done: bool = True
        self._ui_step_timeout_sec: float = 12.0
        self._run_start_wall: float = 0.0

    @property
    def speed(self) -> float:
        """Current playback speed multiplier."""
        return self._speed

    @property
    def paused(self) -> bool:
        """Whether playback is currently paused."""
        return self._paused

    def get_progress_state(self) -> DemoProgressState:
        """Return a snapshot of current playback state, act/phase, and progress."""
        total = max(0.001, self.choreography.total_duration)
        eff_speed = max(MIN_SPEED, self._speed)
        if 0 <= self._step_index < len(self.choreography.steps):
            step = self.choreography.steps[self._step_index]
            act = step.act
            phase = step.phase
        elif self._finished:
            act = 3
            phase = "Complete"
        elif self._aborted:
            act = 1
            phase = "Stopped"
        else:
            act = 1
            phase = "Ready"

        if self._running:
            remaining_demo = max(0.0, total - self._demo_elapsed)
            est_total_wall = self._wall_elapsed + (remaining_demo / eff_speed)
            elapsed_wall = self._wall_elapsed
        elif self._finished or (self._aborted and self._wall_elapsed > 0.0):
            elapsed_wall = self._wall_elapsed
            est_total_wall = self._wall_elapsed
        else:
            elapsed_wall = 0.0
            est_total_wall = self.choreography.total_duration / eff_speed

        return DemoProgressState(
            running=self._running,
            paused=self._paused,
            finished=self._finished,
            aborted=self._aborted,
            speed=self._speed,
            act=act,
            phase=phase,
            elapsed_sec=elapsed_wall,
            total_sec=est_total_wall,
            fraction=max(0.0, min(1.0, self._demo_elapsed / total)),
            cue_label=self._active_cue_label,
        )

    def get_timing_records(self) -> list[ActTimingRecord]:
        """Return a copy of recorded timing segments (including active phase if running)."""
        records = list(self._phase_records)
        if (
            self._active_phase_key is not None
            and self._wall_elapsed > self._active_phase_wall_start + 1e-4
        ):
            records.append(
                ActTimingRecord(
                    act=self._active_phase_key[0],
                    label=self._active_phase_key[1],
                    start_sec=self._active_phase_wall_start,
                    end_sec=self._wall_elapsed,
                    demo_start_sec=self._active_phase_start,
                    demo_end_sec=self._demo_elapsed,
                )
            )
        return records

    def export_timings(
        self,
        output_path: str | Path,
        *,
        fmt: str | None = None,
    ) -> Path:
        """Export recorded timings (or planned timings if not yet run) to a file."""
        records = self.get_timing_records()
        recorded = bool(records)
        if not records:
            records = compute_planned_timing_records(self.choreography, speed=self._speed)
        metadata = {
            "plan": self.plan_path.name,
            "plan_path": str(self.plan_path),
            "scenario_id": self._scenario_id,
            "scenario_target_sec": (
                round(self.choreography.total_duration, 3)
                if self._scenario_id is not None
                else None
            ),
            "speed": round(self._speed, 3),
            "recorded": recorded,
            "realistic_object_placement": bool(self.config.realistic_object_placement),
            "act_targets": {
                "act1_sec": float(self.config.act1_target_sec),
                "act2_sec": float(self.config.act2_target_sec),
                "act3_sec": float(self.config.act3_target_sec),
            },
        }
        return export_timing_records(records, output_path, fmt=fmt, metadata=metadata)

    def get_timestamp_report(self) -> str:
        """Return formatted timestamp report for completed/recorded phases."""
        return format_timestamp_report(self.get_timing_records())

    def _notify_state_changed(self) -> None:
        if self._on_state_changed is not None:
            self._on_state_changed(self.get_progress_state())

    def set_speed(self, speed: float) -> float:
        """Set playback speed multiplier clamped to ``[MIN_SPEED, MAX_SPEED]``."""
        self._speed = max(MIN_SPEED, min(MAX_SPEED, float(speed)))
        if hasattr(self.canvas, "queue_draw"):
            self.canvas.queue_draw()
        self._notify_state_changed()
        return self._speed

    def set_paused(self, paused: bool) -> bool:
        """Explicitly pause or resume playback."""
        self._paused = bool(paused)
        self._last_wall_clock = time.monotonic()
        if hasattr(self.canvas, "queue_draw"):
            self.canvas.queue_draw()
        self._notify_state_changed()
        return self._paused

    def toggle_pause(self) -> bool:
        """Toggle pause/resume state and return the new ``paused`` state."""
        return self.set_paused(not self._paused)

    def adjust_speed(self, direction: int) -> float:
        """Step playback speed up (``+1``) or down (``-1``) along ``SPEED_LADDER``."""
        cur = self._speed
        if direction > 0:
            higher = [s for s in SPEED_LADDER if s > cur + 1e-6]
            return self.set_speed(higher[0] if higher else SPEED_LADDER[-1])
        if direction < 0:
            lower = [s for s in SPEED_LADDER if s < cur - 1e-6]
            return self.set_speed(lower[-1] if lower else SPEED_LADDER[0])
        return self._speed

    def update_config(self, config: DemoReplayConfig) -> None:
        """Update overlay options live (and timings for the next restart)."""
        self.config = config
        if hasattr(self.canvas, "queue_draw"):
            self.canvas.queue_draw()

    def _reset_after_start_failure(self) -> None:
        self._running = False
        self._paused = False
        self._aborted = True
        self._stop_timer()
        self._cancel_glb_dialog()
        self._close_file_menu_if_open()
        self._cleanup_ui_hooks()
        self._notify_state_changed()

    def start(self) -> None:
        """Initialize workspace, attach shortcuts, and begin the 60 FPS replay loop."""
        if self._running:
            return
        self._running = True
        self._paused = False
        self._finished = False
        self._aborted = False
        self._phase_records.clear()
        self._active_phase_key = None
        self._active_phase_start = 0.0
        self._active_phase_wall_start = 0.0

        try:
            self._prepare_workspace()
            self._attach_key_controller()
            self._run_start_wall = time.monotonic()
            self._last_wall_clock = self._run_start_wall
            self._demo_elapsed = 0.0
            self._wall_elapsed = 0.0
            self._step_index = -1
            self._advance_to_next_step()
            self._notify_state_changed()

            from gi.repository import GLib  # noqa: WPS433

            self._timer_id = int(GLib.timeout_add(16, self._on_tick))
        except Exception:
            self._reset_after_start_failure()
            raise

    def restart(self) -> None:
        """Reset workspace, rebuild choreography with current config, and play from Act 1."""
        self._stop_timer()
        self._cancel_glb_dialog()
        self._close_file_menu_if_open()
        self._cleanup_ui_hooks()
        self._running = False
        if self._scenario_obj is not None and self._scenario_obj.builder is not None:
            self.choreography = self._scenario_obj.builder(self.snapshot, self.config)
        else:
            self.choreography = build_demo_choreography(self.snapshot, self.config)
        self.start()

    def jump_to_act(self, act_number: int) -> None:
        """Jump playback cleanly to Act 1, 2, or 3, fast-completing prior acts if needed."""
        if act_number not in (1, 2, 3):
            return
        if act_number == 1:
            self.restart()
            return

        try:
            was_running = self._running
            if not was_running:
                self._prepare_workspace()
                self._attach_key_controller()
                self._running = True
                self._finished = False
                self._aborted = False
                self._phase_records.clear()
                self._active_phase_key = None
                self._active_phase_start = 0.0
                self._active_phase_wall_start = 0.0
                self._step_index = 0
                self._step_elapsed = 0.0
                self._step_initialized = False
                self._demo_elapsed = 0.0
                self._wall_elapsed = 0.0
            else:
                self._cancel_glb_dialog()
                self._close_file_menu_if_open()
                self._close_all_pro_dialogs()

            target_idx = next(
                (i for i, st in enumerate(self.choreography.steps) if st.act == act_number),
                len(self.choreography.steps),
            )
            if self._step_index > target_idx:
                # Already past target act: rebuild cleanly from start up to target_idx.
                self._cleanup_ui_hooks()
                self._prepare_workspace()
                self._attach_key_controller()
                self._phase_records.clear()
                self._active_phase_key = None
                self._active_phase_start = 0.0
                self._active_phase_wall_start = 0.0
                self._step_index = 0
                self._step_elapsed = 0.0
                self._step_initialized = False
                self._demo_elapsed = 0.0
                self._wall_elapsed = 0.0

            # Synchronously execute prior construction or setup steps so later acts have state.
            while self._step_index < target_idx and self._step_index < len(self.choreography.steps):
                step = self.choreography.steps[self._step_index]
                if self._scenario_id is not None:
                    if step.kind in ("load_plan", "modify_canvas_element", "set_view_mode"):
                        if not self._step_initialized:
                            self._step_initialized = True
                            self._begin_step(step)
                        self._update_step(step, 1.0, 0.0)
                        self._end_step(step)
                else:
                    if not self._step_initialized:
                        self._step_initialized = True
                        self._begin_step(step)
                    if step.act == 1 or step.kind in ("enter_3d", "toggle_roofs_3d"):
                        self._update_step(step, 1.0, 0.0)
                        self._end_step(step)
                self._demo_elapsed += step.duration
                self._advance_to_next_step(
                    boundary_elapsed=self._demo_elapsed,
                    wall_boundary_elapsed=0.0,
                )

            # Reset recording timestamps to 00:00.0 for the jumped-to act.
            self._phase_records.clear()
            self._wall_elapsed = 0.0
            self._active_phase_wall_start = 0.0
            self._active_phase_start = self._demo_elapsed

            if act_number == 3 and self._scenario_id is None:
                btn_3d = getattr(self.app, "_view_mode_buttons", {}).get("3d")
                if btn_3d is not None and not btn_3d.get_active():
                    btn_3d.set_active(True)
                self._cursor_visible = False
                self.viewport_3d.sync_from_canvas()
                self.viewport_3d.demo_set_dollhouse_level(None)
                self.viewport_3d.demo_set_roofs_visible(True)
                self.viewport_3d.demo_set_auto_hide_roofs(False)

            self._last_wall_clock = time.monotonic()
            if self._timer_id is None:
                from gi.repository import GLib  # noqa: WPS433

                self._timer_id = int(GLib.timeout_add(16, self._on_tick))
            self._notify_state_changed()
        except Exception:
            self._reset_after_start_failure()
            raise

    def _finalize_active_phase_record(self) -> None:
        if (
            self._active_phase_key is not None
            and self._wall_elapsed > self._active_phase_wall_start + 1e-4
        ):
            self._phase_records.append(
                ActTimingRecord(
                    act=self._active_phase_key[0],
                    label=self._active_phase_key[1],
                    start_sec=self._active_phase_wall_start,
                    end_sec=self._wall_elapsed,
                    demo_start_sec=self._active_phase_start,
                    demo_end_sec=self._demo_elapsed,
                )
            )
        self._active_phase_key = None

    def abort(self) -> None:
        """Cancel timers, close any modal dialog, restore config, and exit demo cleanly."""
        if self._aborted and not self._running:
            return
        self._finalize_active_phase_record()
        self._aborted = True
        self._running = False
        self._paused = False
        self._stop_timer()
        self._cancel_glb_dialog()
        self._close_file_menu_if_open()
        self._cleanup_ui_hooks()
        if hasattr(self.canvas, "update_hint"):
            self.canvas.update_hint("Demo replay stopped — interactive mode restored")
        self._notify_state_changed()

    def _stop_timer(self) -> None:
        if self._timer_id is not None:
            from gi.repository import GLib  # noqa: WPS433

            try:
                GLib.source_remove(self._timer_id)
            except Exception:
                pass
            self._timer_id = None

    def _cancel_glb_dialog(self) -> None:
        if self._glb_cancellable is not None:
            try:
                self._glb_cancellable.cancel()
            except Exception:
                pass
            self._glb_cancellable = None

    def _close_file_menu_if_open(self) -> None:
        btn = getattr(self.app, "file_menu_button", None)
        if btn is not None and hasattr(btn, "popdown"):
            try:
                btn.popdown()
            except Exception:
                pass

    def _attach_key_controller(self) -> None:
        win = getattr(self.app, "window", None)
        if win is None or self._key_controller is not None:
            return
        from gi.repository import Gtk  # noqa: WPS433

        ctrl = Gtk.EventControllerKey.new()
        ctrl.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        ctrl.connect("key-pressed", self._on_key_pressed)
        win.add_controller(ctrl)
        self._key_controller = ctrl

    def _detach_key_controller(self) -> None:
        win = getattr(self.app, "window", None)
        if win is not None and self._key_controller is not None:
            try:
                win.remove_controller(self._key_controller)
            except Exception:
                pass
            self._key_controller = None

    def _on_key_pressed(
        self, _ctrl: object, keyval: int, _keycode: int, _state: object
    ) -> bool:
        from gi.repository import Gdk  # noqa: WPS433

        if keyval == Gdk.KEY_space:
            self.toggle_pause()
            return True
        if keyval == Gdk.KEY_Up:
            self.adjust_speed(+1)
            return True
        if keyval == Gdk.KEY_Down:
            self.adjust_speed(-1)
            return True
        if keyval == Gdk.KEY_Escape:
            self.abort()
            return True
        return False

    def _prepare_workspace(self) -> None:
        """Reset canvas, configure levels/layers, fit zoom, and override prompt settings."""
        setattr(self.app, "_demo_mode_active", True)
        self._active_cue_label = ""
        self._exported_files.clear()
        self._target_window_hint = None

        cfg = self.canvas.config
        for key, demo_val in (
            ("WALL_NEAR_FOOT_BEHAVIOR", "auto"),
            ("WALL_AUTO_SNAP_NEAR_FOOT", False),
            ("WALL_QUANTIZE_INCH", 0.0),
        ):
            if hasattr(cfg, key) and key not in self._saved_config_vals:
                self._saved_config_vals[key] = getattr(cfg, key)
            setattr(cfg, key, demo_val)

        if self._scenario_id is not None:
            for p_key in (
                "DRYWALL_THICKNESS",
                "FLOORING_WASTE_PCT",
                "OPTIMIZE_LUMBER_LENGTHS",
                "MAX_WALL_PLATE_INCHES",
                "SHEATHING_MATERIAL_TYPE",
            ):
                if hasattr(cfg, p_key) and p_key not in self._saved_pro_config_vals:
                    self._saved_pro_config_vals[p_key] = getattr(cfg, p_key)

        # Return to 2D view when starting / restarting
        self._apply_view_mode("2d")

        self.app.clear_canvas_and_reset()
        self.app.current_filepath = None
        self.app._project_display_name = self.snapshot.source_path.stem
        self.app._update_window_title()

        if self._scenario_id is not None:
            from .ui_actor import UIActor

            is_core_ui = any(
                st.kind.startswith("ui_") or st.kind == "reset_blank_plan"
                for st in self.choreography.steps
            )
            if is_core_ui and getattr(self.app, "window", None) is not None:
                self._ui_actor = UIActor(self.app)
                self._ui_actor_active = True
                setattr(self.app, "_demo_ui_actor", self._ui_actor)
            self.canvas._demo_overlay_draw = self._draw_canvas_overlay
            self._cursor_visible = not self._ui_actor_active
            self.canvas.queue_draw()
            return

        self._wall_map.clear()
        self._room_map.clear()
        self._opening_map.clear()
        self._room_step_map.clear()
        self._stair_map.clear()
        self._fixture_map.clear()
        self._level_map.clear()
        self._layer_map.clear()
        self.canvas.levels = []
        for idx, src_lvl in enumerate(
            sorted(
                self.snapshot.levels,
                key=lambda lv: (float(getattr(lv, "elevation", 0.0)), lv.id),
            )
        ):
            lvl_copy = Level(
                id=src_lvl.id,
                name=src_lvl.name,
                elevation=float(src_lvl.elevation),
                height=float(src_lvl.height),
                floor_thickness=float(getattr(src_lvl, "floor_thickness", 10.0)),
            )
            self.canvas.levels.append(lvl_copy)
            self.canvas.existing_ids.append(lvl_copy.id)
            self._level_map[src_lvl.id] = lvl_copy.id
            if idx == 0:
                self.canvas.active_level_id = lvl_copy.id

        if not self.canvas.levels:
            fallback_lvl = Level(id="level_0", name="Level 1", elevation=0.0)
            self.canvas.levels.append(fallback_lvl)
            self.canvas.active_level_id = fallback_lvl.id
            self._level_map["level_0"] = fallback_lvl.id

        self.canvas.layers = []
        for idx, src_layer in enumerate(self.snapshot.layers):
            layer_copy = Layer(
                id=src_layer.id,
                name=src_layer.name,
                visible=True,
                locked=False,
                opacity=float(getattr(src_layer, "opacity", 1.0)),
                level_id=getattr(src_layer, "level_id", "") or "",
            )
            self.canvas.layers.append(layer_copy)
            self.canvas.existing_ids.append(layer_copy.id)
            self._layer_map[src_layer.id] = layer_copy.id
            if idx == 0:
                self.canvas.active_layer_id = layer_copy.id

        if not self.canvas.layers:
            default_layer = Layer(
                id="layer_0",
                name="Level 1 — Plan",
                visible=True,
                locked=False,
                opacity=1.0,
                level_id=self.canvas.active_level_id,
            )
            self.canvas.layers.append(default_layer)
            self.canvas.active_layer_id = default_layer.id

        self.canvas.cut_lower_ceiling_under_stairs = (
            self.snapshot.cut_lower_ceiling_under_stairs
        )
        self.canvas.north_angle = self.snapshot.north_angle
        self.canvas.show_all_levels = False
        self.canvas.set_active_level(self.canvas.active_level_id)

        if hasattr(self.app, "_refresh_sidebar_layers"):
            self.app._refresh_sidebar_layers()

        bounds = compute_plan_bounds(self.snapshot)
        alloc_w = float(self.canvas.get_width() or getattr(cfg, "WINDOW_WIDTH", 1200))
        alloc_h = float(self.canvas.get_height() or getattr(cfg, "WINDOW_HEIGHT", 800))
        ppi = float(getattr(cfg, "PIXELS_PER_INCH", 2.0))
        zoom, ox, oy = compute_canvas_fit(bounds, alloc_w, alloc_h, ppi)
        self.canvas.zoom = zoom
        self.canvas.offset_x = ox
        self.canvas.offset_y = oy

        cx = 0.5 * (bounds[0] + bounds[2])
        cy = 0.5 * (bounds[1] + bounds[3])
        self._cursor_model = (cx, cy)
        self._cursor_visible = True
        self.canvas._demo_overlay_draw = self._draw_canvas_overlay

        if hasattr(self.app, "properties_dock") and self.app.properties_dock:
            self.app.properties_dock.refresh_tabs([])
        self.canvas.queue_draw()

    def _cleanup_ui_hooks(self) -> None:
        setattr(self.app, "_demo_mode_active", False)
        self._close_all_pro_dialogs()
        self._set_cue_label("")
        cfg = self.canvas.config
        for key, orig_val in self._saved_config_vals.items():
            setattr(cfg, key, orig_val)
        self._saved_config_vals.clear()
        for key, orig_val in self._saved_pro_config_vals.items():
            setattr(cfg, key, orig_val)
        self._saved_pro_config_vals.clear()

        if self._temp_work_dir is not None:
            shutil.rmtree(self._temp_work_dir, ignore_errors=True)
            self._temp_work_dir = None
            self._temp_price_book_path = None

        if hasattr(self.canvas, "_demo_overlay_draw"):
            self.canvas._demo_overlay_draw = None
        if self._ui_actor is not None:
            try:
                self._ui_actor.dispose()
            except Exception:
                pass
            self._ui_actor = None
        self._ui_actor_active = False
        if getattr(self.app, "_demo_ui_actor", None) is not None:
            try:
                delattr(self.app, "_demo_ui_actor")
            except Exception:
                pass
        self._cursor_visible = False
        if hasattr(self.canvas, "queue_draw"):
            self.canvas.queue_draw()
        self._detach_key_controller()

    def _set_cue_label(self, cue_label: str) -> None:
        clean = str(cue_label or "").strip()
        self._active_cue_label = clean
        if self._on_cue_changed is not None:
            try:
                self._on_cue_changed(clean)
            except Exception:
                pass
        if clean and hasattr(self.canvas, "update_hint"):
            self.canvas.update_hint(clean)

    def _apply_view_mode(self, mode: str) -> None:
        norm = str(mode or "2d").strip().lower()
        btn = getattr(self.app, "_view_mode_buttons", {}).get(norm)
        if btn is not None and hasattr(btn, "set_active"):
            if not btn.get_active():
                btn.set_active(True)
        elif hasattr(self.app, "set_view_mode"):
            self.app.set_view_mode(norm)

    def _ensure_temp_work_dir(self) -> Path:
        if self._temp_work_dir is None:
            self._temp_work_dir = Path(tempfile.mkdtemp(prefix="estisketch_demo_"))
            self._temp_price_book_path = self._temp_work_dir / "demo_price_book.json"
        return self._temp_work_dir

    def _close_all_pro_dialogs(self) -> None:
        if not self._open_pro_dialogs:
            return
        from .pro_helpers import close_dialog_cleanly

        for win in list(self._open_pro_dialogs.values()):
            close_dialog_cleanly(win)
        self._open_pro_dialogs.clear()

    def _load_plan_into_canvas(
        self,
        plan_path: Path | None = None,
        *,
        clear_for_demo: tuple[str, ...] | list[str] = (),
        clear_fixtures_in_rects: Sequence[tuple[float, float, float, float]] = (),
        fit_bounds: tuple[float, float, float, float] | None = None,
    ) -> None:
        """Load ``plan_path`` (or ``self.plan_path``) onto ``self.canvas`` and fit 2D camera."""
        c = self.canvas
        target_path = Path(plan_path) if plan_path is not None else self.plan_path
        defaults: dict[str, Any] = {
            "_blueprint_surfaces": {},
            "blueprints": [],
            "overrides_3d": {},
            "views_3d": {},
            "blender_sync_state": {},
            "takeoff_state": {},
            "print_settings": None,
            "plugin_extensions": {},
            "plugin_xml_extensions": {},
            "groups": [],
            "custom_assets": [],
        }
        for attr, default_val in defaults.items():
            if not hasattr(c, attr):
                setattr(c, attr, copy.deepcopy(default_val))
        if not hasattr(c, "_ensure_valid_active_layer"):
            def _ensure_layer() -> None:
                layers = getattr(c, "layers", []) or []
                if layers and not any(
                    getattr(ly, "id", None) == getattr(c, "active_layer_id", None)
                    for ly in layers
                ):
                    c.active_layer_id = layers[0].id
            setattr(c, "_ensure_valid_active_layer", _ensure_layer)

        project_io.open_project(c, str(target_path))
        if clear_for_demo:
            cleared_stairs = False
            for coll_name in clear_for_demo:
                name = str(coll_name or "").strip()
                if name and hasattr(c, name):
                    setattr(c, name, [])
                    if name == "stairs":
                        cleared_stairs = True
            if cleared_stairs:
                try:
                    from EstiSketch.geometry.room_holes import sync_stair_holes

                    sync_stair_holes(c)
                except Exception:
                    pass
        if clear_fixtures_in_rects and hasattr(c, "fixtures"):
            rects = [tuple(float(v) for v in r) for r in clear_fixtures_in_rects if len(r) == 4]
            if rects:
                def _inside_any(fx: Any) -> bool:
                    fx_x = float(getattr(fx, "x", 0.0))
                    fx_y = float(getattr(fx, "y", 0.0))
                    return any(x0 <= fx_x <= x1 and y0 <= fx_y <= y1 for x0, y0, x1, y1 in rects)

                c.fixtures = [fx for fx in list(getattr(c, "fixtures", []) or []) if not _inside_any(fx)]
                if hasattr(c, "emit"):
                    try:
                        c.emit("content-changed")
                    except Exception:
                        pass
        if getattr(c, "levels", None):
            c.active_level_id = c.levels[0].id
            c.show_all_levels = False
            if hasattr(c, "_ensure_valid_active_layer"):
                c._ensure_valid_active_layer()
        if hasattr(c, "project_name"):
            c.project_name = target_path.stem
        self.app.current_filepath = None
        self.app._project_display_name = target_path.stem
        if hasattr(self.app, "_update_window_title"):
            self.app._update_window_title()
        if hasattr(self.app, "_refresh_sidebar_layers"):
            self.app._refresh_sidebar_layers()
        lp = getattr(self.app, "layers_panel", None) or getattr(
            getattr(self.app, "properties_dock", None), "layers_page", None
        ) or getattr(
            getattr(self.app, "properties_dock", None), "layers_panel", None
        )
        if lp is not None:
            if hasattr(lp, "refresh_level_ui"):
                try:
                    lp.refresh_level_ui()
                except Exception:
                    pass
            if hasattr(lp, "show_all_btn"):
                try:
                    lp.show_all_btn.set_active(False)
                except Exception:
                    pass
        if hasattr(self.viewport_3d, "_last_ir"):
            self.viewport_3d._last_ir = None
        if hasattr(self.viewport_3d, "reset_for_new_project"):
            self.viewport_3d.reset_for_new_project(getattr(c, "views_3d", {}))
        if hasattr(self.viewport_3d, "mark_dirty"):
            self.viewport_3d.mark_dirty()

        live_snap = DemoProjectSnapshot(
            source_path=target_path,
            levels=list(getattr(c, "levels", []) or []),
            layers=list(getattr(c, "layers", []) or []),
            wall_sets=list(getattr(c, "wall_sets", []) or []),
            rooms=list(getattr(c, "rooms", []) or []),
            floor_openings=list(getattr(c, "floor_openings", []) or []),
            fixtures=list(getattr(c, "fixtures", []) or []),
            doors=list(getattr(c, "doors", []) or []),
            windows=list(getattr(c, "windows", []) or []),
            stairs=list(getattr(c, "stairs", []) or []),
            roofs=list(getattr(c, "roofs", []) or []),
            dimensions=list(getattr(c, "dimensions", []) or []),
            dimension_chains=list(getattr(c, "dimension_chains", []) or []),
            leader_callouts=list(getattr(c, "leader_callouts", []) or []),
            texts=list(getattr(c, "texts", []) or []),
            polyline_sets=list(getattr(c, "polyline_sets", []) or []),
            circles=list(getattr(c, "circles", []) or []),
            arcs=list(getattr(c, "arcs", []) or []),
            custom_assets=list(getattr(c, "custom_assets", []) or []),
            north_angle=float(getattr(c, "north_angle", 0.0) or 0.0),
            cut_lower_ceiling_under_stairs=bool(
                getattr(c, "cut_lower_ceiling_under_stairs", False)
            ),
            views_3d=dict(getattr(c, "views_3d", {}) or {}),
        )
        bounds = (
            tuple(float(v) for v in fit_bounds)
            if fit_bounds is not None and len(fit_bounds) == 4
            else compute_plan_bounds(live_snap)
        )
        cfg = c.config
        alloc_w = float(c.get_width() or getattr(cfg, "WINDOW_WIDTH", 1200))
        alloc_h = float(c.get_height() or getattr(cfg, "WINDOW_HEIGHT", 800))
        ppi = float(getattr(cfg, "PIXELS_PER_INCH", 2.0))
        zoom, ox, oy = compute_canvas_fit(bounds, alloc_w, alloc_h, ppi)
        c.zoom = zoom
        c.offset_x = ox
        c.offset_y = oy
        self._cursor_model = (0.5 * (bounds[0] + bounds[2]), 0.5 * (bounds[1] + bounds[3]))
        self._cursor_visible = True
        if hasattr(self.app, "properties_dock") and self.app.properties_dock:
            self.app.properties_dock.refresh_tabs([])
        if hasattr(c, "emit"):
            c.emit("content-changed")
        if hasattr(c, "queue_draw"):
            c.queue_draw()

    def _find_rear_living_window_entry(self) -> tuple[int, Any, Any, float] | None:
        windows = list(getattr(self.canvas, "windows", []) or [])
        if not windows:
            return None
        living_pts: list[tuple[float, float]] = []
        for rm in getattr(self.canvas, "rooms", []) or []:
            if "living" in (getattr(rm, "name", "") or "").lower() or (
                getattr(rm, "room_type", "") == "living"
            ):
                living_pts = list(getattr(rm, "points", []) or [])
                break

        best_idx = 0
        best_score = (-1e9, -1e9)
        for idx, entry in enumerate(windows):
            wall, _win, ratio = entry
            if wall is None:
                continue
            pt = _opening_model_point(wall, ratio)
            near_living = 0
            if living_pts:
                cx = sum(p[0] for p in living_pts) / len(living_pts)
                cy = sum(p[1] for p in living_pts) / len(living_pts)
                if math.hypot(pt[0] - cx, pt[1] - cy) < 220.0:
                    near_living = 1
            score = (near_living, pt[1])
            if score > best_score:
                best_score = score
                best_idx = idx
        wall, win, ratio = windows[best_idx]
        return (best_idx, wall, win, float(ratio))

    @staticmethod
    def _room_centroid(rm: Any) -> tuple[float, float] | None:
        pts = list(getattr(rm, "points", None) or ())
        if not pts:
            return None
        return (
            sum(float(p[0]) for p in pts) / len(pts),
            sum(float(p[1]) for p in pts) / len(pts),
        )

    def _compute_camera_zoom_target(self, target_key: str) -> tuple[float, float, float]:
        cfg = self.canvas.config
        alloc_w = float(self.canvas.get_width() or getattr(cfg, "WINDOW_WIDTH", 1200))
        alloc_h = float(self.canvas.get_height() or getattr(cfg, "WINDOW_HEIGHT", 800))
        ppi = float(getattr(cfg, "PIXELS_PER_INCH", 2.0))
        focus_pt: tuple[float, float] | None = None
        target_zoom = 1.65
        rooms = list(getattr(self.canvas, "rooms", []) or [])

        if target_key == "rear_living_window":
            if self._target_window_hint is not None:
                focus_pt = self._target_window_hint
            else:
                found = self._find_rear_living_window_entry()
                if found is not None and found[1] is not None:
                    focus_pt = _opening_model_point(found[1], found[3])
                    self._target_window_hint = focus_pt
        elif target_key in ("plan_left_pan", "plan_right_pan"):
            min_x, min_y, max_x, max_y = compute_plan_bounds(self.snapshot)
            span_x = max(120.0, max_x - min_x)
            frac_x = 0.28 if target_key == "plan_left_pan" else 0.72
            focus_pt = (min_x + frac_x * span_x, 0.5 * (min_y + max_y))
            target_zoom = 1.35
        elif target_key == "bathroom_center":
            bath = next(
                (rm for rm in rooms if getattr(rm, "room_type", "") == "bathroom"),
                rooms[0] if rooms else None,
            )
            focus_pt = self._room_centroid(bath)
        elif target_key == "kitchen_zone":
            kitchen = next(
                (
                    rm
                    for rm in rooms
                    if "kitchen" in (getattr(rm, "name", "") or "").lower()
                    or "kitchen" in (getattr(rm, "room_type", "") or "").lower()
                ),
                rooms[0] if rooms else None,
            )
            focus_pt = self._room_centroid(kitchen)
            target_zoom = 1.75
        elif target_key == "master_bath_zone":
            mbath = next(
                (
                    rm
                    for rm in rooms
                    if any(
                        tok in (getattr(rm, "name", "") or "").lower()
                        for tok in ("full bath", "master", "primary bath")
                    )
                ),
                next(
                    (rm for rm in rooms if getattr(rm, "room_type", "") == "bathroom"),
                    rooms[0] if rooms else None,
                ),
            )
            focus_pt = self._room_centroid(mbath)
            target_zoom = 1.85
        elif target_key == "bedroom_zone":
            bed = next(
                (
                    rm
                    for rm in rooms
                    if any(
                        tok in (getattr(rm, "name", "") or "").lower()
                        for tok in ("bedroom", "primary")
                    )
                ),
                rooms[0] if rooms else None,
            )
            focus_pt = self._room_centroid(bed)
            target_zoom = 1.70
        elif target_key == "labeled_opening":
            windows = list(getattr(self.canvas, "windows", []) or [])
            if windows and windows[0][0] is not None:
                focus_pt = _opening_model_point(windows[0][0], float(windows[0][2]))
                target_zoom = 1.75
            else:
                doors = list(getattr(self.canvas, "doors", []) or [])
                if doors and doors[0][0] is not None:
                    focus_pt = _opening_model_point(doors[0][0], float(doors[0][2]))
                    target_zoom = 1.75

        if focus_pt is None or target_key == "fit_all":
            bounds = compute_plan_bounds(self.snapshot)
            return compute_canvas_fit(bounds, alloc_w, alloc_h, ppi)

        t_scale = target_zoom * ppi
        ox = 0.5 * alloc_w - focus_pt[0] * t_scale
        oy = 0.5 * alloc_h - focus_pt[1] * t_scale
        return (target_zoom, ox, oy)

    def _apply_canvas_mutation(self, op: str, payload: dict[str, Any]) -> None:
        if op == "widen_window":
            found = self._find_rear_living_window_entry()
            if found is None:
                return
            _idx, wall, win, ratio = found
            delta = float(payload.get("delta_width", 24.0))
            win.width = min(144.0, float(win.width) + delta)
            if payload.get("window_type"):
                win.window_type = str(payload["window_type"])
            if wall is not None:
                pt = _opening_model_point(wall, ratio)
                self._target_window_hint = pt
                self._emit_motion_at(pt)
            self._select_items_for_properties(
                [{"type": "window", "object": (wall, win, ratio)}],
                f'Window widened to {win.width:g}" — takeoff updating...',
            )
            self._refresh_properties_and_canvas(
                f'Window widened to {win.width:g}" — headers & sheathing recalculated'
            )
            if hasattr(self.canvas, "save_state"):
                self.canvas.save_state()
            return

        if op == "swap_bathroom_finish_and_fixture":
            rooms = list(getattr(self.canvas, "rooms", []) or [])
            bath = next(
                (rm for rm in rooms if getattr(rm, "room_type", "") == "bathroom"),
                rooms[0] if rooms else None,
            )
            if bath is not None:
                bath.floor_type = "tile"
                cur_pat = getattr(bath, "floor_pattern", "tile_12") or "tile_12"
                req_pat = str(payload.get("floor_pattern", "") or "").strip()
                if req_pat:
                    bath.floor_pattern = "tile_hex" if cur_pat == req_pat else req_pat
                else:
                    bath.floor_pattern = (
                        "tile_hex" if cur_pat == "herringbone" else "herringbone"
                    )
                center = self._room_centroid(bath)
                if center is not None:
                    self._emit_motion_at(center)
            fixtures = list(getattr(self.canvas, "fixtures", []) or [])
            vanity = next(
                (
                    fx
                    for fx in fixtures
                    if "vanity" in (getattr(fx, "symbol_type", "") or "").lower()
                ),
                fixtures[0] if fixtures else None,
            )
            if vanity is not None:
                if vanity.symbol_type == "vanity_single":
                    vanity.symbol_type = "vanity_double"
                vanity.width = max(float(getattr(vanity, "width", 48.0)), 60.0)
                vanity.countertop_material = "marble"
            sel_items: list[dict[str, Any]] = []
            if bath is not None:
                sel_items.append({"type": "room", "object": bath})
            elif vanity is not None:
                sel_items.append({"type": "fixture", "object": vanity})
            if sel_items:
                self._select_items_for_properties(
                    sel_items,
                    "Swapped bathroom tile pattern & upgraded vanity spec",
                )
            self._refresh_properties_and_canvas(
                "Updated bathroom finish & vanity fixture for bid refresh"
            )
            if hasattr(self.canvas, "save_state"):
                self.canvas.save_state()
            return

        if op == "duplicate_window_and_flip_door":
            windows = getattr(self.canvas, "windows", None)
            new_entry = None
            if isinstance(windows, list) and windows:
                src_wall, src_win, src_ratio = max(
                    windows,
                    key=lambda item: _wall_length(item[0]) if item[0] is not None else 0.0,
                )
                new_win = copy.deepcopy(src_win)
                existing = getattr(self.canvas, "existing_ids", [])
                if hasattr(self.canvas, "generate_identifier"):
                    new_id = self.canvas.generate_identifier("window", existing)
                else:
                    new_id = f"window_dup_{len(windows) + 1}"
                if isinstance(existing, list):
                    existing.append(new_id)
                new_win.identifier = new_id
                new_ratio = 0.25 if float(src_ratio) > 0.5 else 0.75
                new_entry = (src_wall, new_win, new_ratio)
                windows.append(new_entry)

            doors = getattr(self.canvas, "doors", None)
            if isinstance(doors, list) and doors:
                _dw, d_obj, _dr = next(
                    (
                        item
                        for item in doors
                        if getattr(item[1], "door_type", "") == "single"
                    ),
                    doors[0],
                )
                d_obj.swing = "right" if getattr(d_obj, "swing", "left") == "left" else "left"
                d_obj.orientation = (
                    "outswing"
                    if getattr(d_obj, "orientation", "inswing") == "inswing"
                    else "inswing"
                )

            if new_entry is not None and new_entry[0] is not None:
                self._emit_motion_at(_opening_model_point(new_entry[0], new_entry[2]))
                self._select_items_for_properties(
                    [{"type": "window", "object": new_entry}],
                    "Duplicated window & flipped door swing",
                )
            self._refresh_properties_and_canvas(
                "Duplicated window & flipped door swing — schedule count incremented"
            )
            if hasattr(self.canvas, "save_state"):
                self.canvas.save_state()

    def _run_pro_dialog_action(self, dialog_key: str, action: dict[str, Any]) -> None:
        from . import pro_helpers

        win = self._open_pro_dialogs.get(dialog_key)
        if win is None:
            return
        act_name = str(action.get("action", "")).strip().lower()
        if act_name == "switch_tab":
            pro_helpers.switch_tab(win, action.get("tab", 0))
        elif act_name == "set_expander":
            pro_helpers.set_expander_expanded(
                win, str(action.get("label", "")), bool(action.get("expanded", True))
            )
        elif act_name == "set_spin_button":
            pro_helpers.set_spin_button(
                win, str(action.get("label", "")), float(action.get("value", 0.0))
            )
        elif act_name == "set_entry":
            pro_helpers.set_entry_text(
                win,
                str(action.get("label", "")),
                str(action.get("text", "")),
                activate=bool(action.get("activate", True)),
            )
        elif act_name == "set_dropdown":
            pro_helpers.set_dropdown_selection(
                win,
                str(action.get("label", "")),
                action.get("selection", 0),
            )
        elif act_name == "set_check_button":
            pro_helpers.set_check_button(
                win,
                str(action.get("label", "")),
                bool(action.get("active", True)),
            )
        elif act_name == "select_listbox_row":
            pro_helpers.select_listbox_row(win, str(action.get("text", "")))
        elif act_name == "click_button":
            pro_helpers.click_button(win, str(action.get("label", "")))
        elif act_name == "scroll":
            pro_helpers.scroll_widget_to_fraction(win, float(action.get("fraction", 0.5)))
        elif act_name == "set_cost_overrides":
            ctrl = getattr(win, "_controller", None)
            overrides = action.get("overrides") or {}
            if ctrl is not None and isinstance(overrides, dict):
                for item_id, vals in overrides.items():
                    if isinstance(vals, dict):
                        ctrl.set_item_override(item_id, **vals)
                pro_helpers.click_button(win, "Recalculate")
        elif act_name == "toggle_dxf_layers":
            layers = action.get("layers") or []
            visible = bool(action.get("visible", True))
            ctrl = getattr(win, "_controller", None)
            for layer_name in layers:
                if not pro_helpers.set_check_button(win, str(layer_name), visible):
                    if ctrl is not None and hasattr(ctrl, "set_layer_visible"):
                        ctrl.set_layer_visible(str(layer_name), visible)
        if hasattr(win, "queue_draw"):
            win.queue_draw()

    def _model_to_device(self, pt: tuple[float, float]) -> tuple[float, float]:
        ppi = float(getattr(self.canvas.config, "PIXELS_PER_INCH", 2.0))
        return self.canvas.model_to_device(pt[0], pt[1], ppi)

    def _emit_motion_at(self, model_pt: tuple[float, float]) -> None:
        self._cursor_model = (float(model_pt[0]), float(model_pt[1]))
        dx, dy = self._model_to_device(self._cursor_model)
        self.canvas.on_motion(None, dx, dy)

    def _emit_click_at(self, model_pt: tuple[float, float], n_press: int = 1) -> None:
        self._cursor_model = (float(model_pt[0]), float(model_pt[1]))
        self._click_pulse_age = 0.0
        dx, dy = self._model_to_device(self._cursor_model)
        self.canvas.on_click(None, n_press, dx, dy)

    def _set_active_layer_for_source(self, source_layer_id: str) -> None:
        if source_layer_id and source_layer_id in self._layer_map:
            self.canvas.active_layer_id = self._layer_map[source_layer_id]

    def _draw_canvas_overlay(self, cr: Any, _width: int, _height: int) -> None:
        """Render clean virtual pointer, click pulse, and snap badge in device space."""
        draw_arrow = self._cursor_visible and self.config.show_virtual_cursor and not self._ui_actor_active
        draw_snap_only = self._ui_actor_active and self.config.show_snap_badges
        draw_pill = self.config.show_canvas_status_pill and (
            self._paused or abs(self._speed - 1.0) > 1e-3
        )
        if not draw_arrow and not draw_snap_only and not draw_pill:
            return

        cr.new_path()
        if draw_arrow or draw_snap_only:
            cx, cy = self._model_to_device(self._cursor_model)

            if draw_arrow and self._click_pulse_age < 0.28:
                u = self._click_pulse_age / 0.28
                radius = 5.0 + 19.0 * u
                alpha = 0.75 * (1.0 - u)
                cr.save()
                cr.new_path()
                cr.set_source_rgba(0.10, 0.55, 0.92, alpha)
                cr.set_line_width(2.0)
                cr.arc(cx, cy, radius, 0, 2.0 * math.pi)
                cr.stroke()
                cr.restore()

            snap_type = getattr(self.canvas, "snap_type", "none") or "none"
            if self.config.show_snap_badges and snap_type not in ("none", ""):
                badge_map = {
                    "endpoint": "Endpoint",
                    "midpoint": "Midpoint",
                    "wall_centerline": "Centerline",
                    "face_flush": "Flush",
                    "wall_edge": "Wall Edge",
                    "alignment": "Align",
                    "perpendicular": "90°",
                    "axis": "Ortho",
                    "angle": "Angle",
                    "grid": "Grid",
                    "tangent": "Tangent",
                }
                badge = badge_map.get(snap_type, snap_type.title())
                cr.save()
                cr.new_path()
                cr.set_source_rgba(0.08, 0.68, 0.48, 0.85)
                cr.set_line_width(2.0)
                cr.arc(cx, cy, 8.0, 0, 2.0 * math.pi)
                cr.stroke()
                cr.select_font_face("Sans", 0, 1)
                cr.set_font_size(11.0)
                ext = cr.text_extents(badge)
                bx = cx + 16.0
                by = cy - 14.0
                pad_x, pad_y = 6.0, 3.0
                cr.set_source_rgba(0.10, 0.14, 0.20, 0.82)
                cr.rectangle(
                    bx - pad_x,
                    by - ext.height - pad_y,
                    ext.width + 2.0 * pad_x,
                    ext.height + 2.0 * pad_y,
                )
                cr.fill()
                cr.set_source_rgb(0.95, 0.99, 0.98)
                cr.move_to(bx, by)
                cr.show_text(badge)
                cr.restore()

            if not draw_arrow:
                if not draw_pill:
                    return
                arrow = []
            else:
                arrow = [
                    (0.0, 0.0),
                    (0.0, 17.0),
                    (4.2, 13.4),
                    (7.2, 20.0),
                    (9.6, 18.8),
                    (6.6, 12.2),
                    (11.8, 12.2),
                ]
            if arrow:
                cr.save()
                cr.new_path()
                cr.translate(cx, cy)
                cr.move_to(arrow[0][0] + 1.2, arrow[0][1] + 1.5)
                for ax, ay in arrow[1:]:
                    cr.line_to(ax + 1.2, ay + 1.5)
                cr.close_path()
                cr.set_source_rgba(0.0, 0.0, 0.0, 0.28)
                cr.fill()

                cr.move_to(arrow[0][0], arrow[0][1])
                for ax, ay in arrow[1:]:
                    cr.line_to(ax, ay)
                cr.close_path()
                cr.set_source_rgb(1.0, 1.0, 1.0)
                cr.fill_preserve()
                cr.set_source_rgb(0.12, 0.14, 0.18)
                cr.set_line_width(1.6)
                cr.stroke()
                cr.restore()

        if draw_pill:
            status_parts: list[str] = []
            if self._paused:
                status_parts.append("PAUSED (Space to resume)")
            if abs(self._speed - 1.0) > 1e-3:
                status_parts.append(f"{self._speed:g}x")
            label = "  •  ".join(status_parts)
            cr.save()
            cr.new_path()
            cr.select_font_face("Sans", 0, 1)
            cr.set_font_size(12.0)
            ext = cr.text_extents(label)
            px, py = 42.0, float(_height) - 18.0
            cr.set_source_rgba(0.08, 0.10, 0.14, 0.80)
            cr.rectangle(px - 8.0, py - ext.height - 5.0, ext.width + 16.0, ext.height + 10.0)
            cr.fill()
            cr.set_source_rgb(1.0, 1.0, 1.0)
            cr.move_to(px, py)
            cr.show_text(label)
            cr.restore()

    def _on_tick(self) -> bool:
        if self._aborted or not self._running:
            self._timer_id = None
            return False

        now = time.monotonic()
        raw_dt = min(0.05, max(0.0, now - self._last_wall_clock))
        self._last_wall_clock = now
        if self._paused:
            return True

        dt = raw_dt * self._speed
        if self._ui_actor_active and self._run_start_wall > 0.0:
            self._wall_elapsed = max(self._wall_elapsed, now - self._run_start_wall)
        else:
            self._wall_elapsed += raw_dt
        self._demo_elapsed += dt
        self._click_pulse_age += raw_dt

        try:
            while self._running and not self._aborted:
                if self._step_index >= len(self.choreography.steps):
                    self._finish_replay()
                    return False

                step = self.choreography.steps[self._step_index]
                if not self._step_initialized:
                    self._step_initialized = True
                    self._step_elapsed = 0.0
                    self._begin_step(step)

                self._step_elapsed += dt
                u = 1.0 if step.duration <= 1e-6 else min(1.0, self._step_elapsed / step.duration)
                ready_to_finish = self._update_step(step, u, dt)

                if self._step_elapsed >= step.duration and ready_to_finish:
                    overflow = max(0.0, self._step_elapsed - step.duration)
                    wall_overflow = overflow / max(1e-6, self._speed)
                    boundary_elapsed = self._demo_elapsed - overflow
                    wall_boundary = max(
                        self._active_phase_wall_start, self._wall_elapsed - wall_overflow
                    )
                    self._end_step(step)
                    self._advance_to_next_step(
                        boundary_elapsed=boundary_elapsed,
                        wall_boundary_elapsed=wall_boundary,
                    )
                    if overflow <= 1e-6:
                        break
                    dt = overflow
                    continue
                break

            self._notify_state_changed()
            return True
        except Exception as exc:
            traceback.print_exc()
            self._timer_id = None
            self.abort()
            if hasattr(self.canvas, "update_hint"):
                self.canvas.update_hint(f"Demo replay error: {exc}")
            return False

    def _advance_to_next_step(
        self,
        boundary_elapsed: float | None = None,
        wall_boundary_elapsed: float | None = None,
    ) -> None:
        stamp = self._demo_elapsed if boundary_elapsed is None else boundary_elapsed
        wall_stamp = (
            self._wall_elapsed if wall_boundary_elapsed is None else wall_boundary_elapsed
        )
        self._step_index += 1
        self._step_elapsed = 0.0
        self._step_initialized = False
        if self._step_index < len(self.choreography.steps):
            nxt = self.choreography.steps[self._step_index]
            key = (nxt.act, nxt.phase)
            if key != self._active_phase_key:
                if self._active_phase_key is not None:
                    self._phase_records.append(
                        ActTimingRecord(
                            act=self._active_phase_key[0],
                            label=self._active_phase_key[1],
                            start_sec=self._active_phase_wall_start,
                            end_sec=wall_stamp,
                            demo_start_sec=self._active_phase_start,
                            demo_end_sec=stamp,
                        )
                    )
                self._active_phase_key = key
                self._active_phase_start = stamp
                self._active_phase_wall_start = wall_stamp
        else:
            if self._active_phase_key is not None:
                self._phase_records.append(
                    ActTimingRecord(
                        act=self._active_phase_key[0],
                        label=self._active_phase_key[1],
                        start_sec=self._active_phase_wall_start,
                        end_sec=wall_stamp,
                        demo_start_sec=self._active_phase_start,
                        demo_end_sec=stamp,
                    )
                )
                self._active_phase_key = None

    def _finish_replay(self) -> None:
        self._finalize_active_phase_record()
        self._running = False
        self._finished = True
        self._timer_id = None
        self._cleanup_ui_hooks()
        report = format_timestamp_report(self._phase_records)
        print(report)
        if self.config.timing_export_path:
            try:
                self.export_timings(self.config.timing_export_path)
            except OSError as exc:
                print(f"Warning: failed to export demo timings: {exc}")
        self._notify_state_changed()
        if self._on_finished is not None:
            self._on_finished(list(self._phase_records))
        if self._exit_on_finish:
            from gi.repository import GLib  # noqa: WPS433

            GLib.timeout_add(300, lambda: (self.app.quit(), False)[1])

    def _clear_selection_and_select_tool(self, tool_name: str) -> None:
        if getattr(self.canvas, "selected_items", None):
            self.canvas.selected_items = []
            self.canvas.emit("selection-changed", [])
            dock = getattr(self.app, "properties_dock", None)
            if dock is not None and hasattr(dock, "refresh_tabs"):
                dock.refresh_tabs([])
        if getattr(self.canvas, "tool_mode", None) != tool_name:
            self.app.select_tool_for_demo(tool_name)

    def _select_items_for_properties(
        self, items: list[dict[str, Any]], hint: str = ""
    ) -> None:
        if getattr(self.canvas, "tool_mode", None) != "pointer":
            self.app.select_tool_for_demo("pointer")
        self.canvas.selected_items = list(items)
        self.canvas.emit("selection-changed", self.canvas.selected_items)
        dock = getattr(self.app, "properties_dock", None)
        if dock is not None and hasattr(dock, "refresh_tabs"):
            dock.refresh_tabs(self.canvas.selected_items)
        if hint and hasattr(self.canvas, "update_hint"):
            self.canvas.update_hint(hint)
        self.canvas.queue_draw()

    def _refresh_properties_and_canvas(self, hint: str = "") -> None:
        dock = getattr(self.app, "properties_dock", None)
        if dock is not None and hasattr(dock, "refresh_tabs"):
            dock.refresh_tabs(self.canvas.selected_items)
        if hint and hasattr(self.canvas, "update_hint"):
            self.canvas.update_hint(hint)
        self.canvas.emit("content-changed")
        self.canvas.queue_draw()

    def _apply_config_stage(self, step: DemoStep, stage: str) -> None:
        kind = step.kind
        payload = step.payload
        hint = ""
        if kind == "configure_walls":
            for seg in payload["segments"]:
                entry = self._wall_map.get(seg.source_wall.identifier)
                if entry is None:
                    continue
                live_wall, was_reversed = entry
                if stage in _wall_diff_stages(seg.source_wall):
                    hint = _apply_wall_stage(
                        seg.source_wall,
                        live_wall,
                        stage,
                        reversed_from_source=was_reversed,
                    )
        elif kind == "configure_opening":
            entry = self._opening_map.get(str(payload["step_key"]))
            if entry is not None:
                _, live_op, _ = entry
                hint = _apply_opening_stage(payload["opening"], live_op, stage)
        elif kind == "configure_room":
            live_rm = self._room_step_map.get(str(payload["step_key"]))
            if live_rm is not None:
                hint = _apply_room_stage(payload["room"], live_rm, stage)
                if stage == "structure":
                    sync_stair_holes(self.canvas)
        elif kind == "configure_stair":
            live_st = self._stair_map.get(str(payload["step_key"]))
            if live_st is not None:
                hint = _apply_stair_stage(
                    payload["stair"],
                    live_st,
                    stage,
                    self._level_map,
                    self._layer_map,
                )
                sync_stair_holes(self.canvas)
        elif kind == "configure_fixture":
            live_fx = self._fixture_map.get(str(payload["step_key"]))
            if live_fx is not None:
                hint = _apply_fixture_stage(payload["fixture"], live_fx, stage)
        self._refresh_properties_and_canvas(hint)

    def _set_properties_dock_visible(self, visible: bool) -> None:
        dock = getattr(self.app, "properties_dock", None)
        if dock is None:
            return
        stack = getattr(dock, "stack", None)
        if stack is not None and hasattr(stack, "set_visible"):
            try:
                stack.set_visible(bool(visible))
            except Exception:
                pass
        toggle_fn = getattr(self.app, "on_sidebar_toggled", None)
        if callable(toggle_fn):
            try:
                toggle_fn(dock, bool(visible))
            except Exception:
                pass

    def _begin_step(self, step: DemoStep) -> None:
        kind = step.kind
        payload = step.payload
        self._cursor_start_model = self._cursor_model
        self._orbit_applied = {
            "orbit_dx": 0.0,
            "orbit_dy": 0.0,
            "pan_dx": 0.0,
            "pan_dy": 0.0,
            "zoom_delta": 0.0,
        }
        self._room_vertex_idx = 0
        self._stair_clicked_start = False
        self._config_stage_idx = 0
        self._pro_action_idx = 0
        self._camera_anim = {}

        if kind == "voiceover_beat":
            self._set_cue_label(str(payload.get("cue_label", step.phase)))
        elif kind == "load_plan":
            self._close_lingering_dialogs()
            rel_path = str(payload.get("plan_rel_path", "") or "").strip()
            target_path = None
            if rel_path:
                cand = Path(rel_path)
                if not cand.is_file():
                    repo_root = Path("/home/andrew/Documents/Python_Projects/EstiSketch")
                    if (repo_root / rel_path).is_file():
                        cand = repo_root / rel_path
                    elif len(self.plan_path.parents) >= 3 and (self.plan_path.parents[2] / rel_path).is_file():
                        cand = self.plan_path.parents[2] / rel_path
                target_path = cand if cand.is_file() else None
            clear_items = list(payload.get("clear_for_demo") or ())
            clear_fx_rects = list(payload.get("clear_fixtures_in_rects") or ())
            fit_bounds = payload.get("fit_bounds")
            if "show_properties" in payload:
                self._set_properties_dock_visible(bool(payload["show_properties"]))
            self._load_plan_into_canvas(
                target_path,
                clear_for_demo=clear_items,
                clear_fixtures_in_rects=clear_fx_rects,
                fit_bounds=tuple(fit_bounds) if fit_bounds and len(fit_bounds) == 4 else None,
            )
        elif kind == "set_view_mode":
            self._apply_view_mode(str(payload.get("mode", "2d")))
        elif kind == "pro_sync_plan_tags":
            from . import pro_helpers

            enabled = bool(payload.get("enabled", True))
            include_room = bool(payload.get("include_room_tags", True))
            count = pro_helpers.sync_canvas_plan_tags(
                self.canvas,
                enabled=enabled,
                include_room_tags=include_room,
            )
            if hasattr(self.canvas, "queue_draw"):
                self.canvas.queue_draw()
            if hasattr(self.canvas, "update_hint"):
                msg = (
                    f"Plan tags enabled on canvas ({count} tag{'s' if count != 1 else ''})"
                    if enabled
                    else "Plan tags cleared from 2D canvas"
                )
                self.canvas.update_hint(msg)
        elif kind == "camera_zoom_to":
            tz, tox, toy = self._compute_camera_zoom_target(str(payload.get("target", "fit_all")))
            self._camera_anim = {
                "start_zoom": float(getattr(self.canvas, "zoom", 1.0)),
                "start_ox": float(getattr(self.canvas, "offset_x", 0.0)),
                "start_oy": float(getattr(self.canvas, "offset_y", 0.0)),
                "target_zoom": tz,
                "target_ox": tox,
                "target_oy": toy,
            }
        elif kind == "pro_open_dialog":
            from . import pro_helpers

            dkey = str(payload.get("dialog", ""))
            existing = self._open_pro_dialogs.pop(dkey, None)
            if existing is not None:
                pro_helpers.close_dialog_cleanly(existing)
            dxf_path = None
            if payload.get("use_exported_dxf") and self._exported_files.get("dxf"):
                dxf_path = str(self._exported_files["dxf"][-1])
            xlsx_paths = None
            if dkey == "xlsx_preview" or payload.get("use_exported_xlsx"):
                xlsx_paths = list(self._exported_files.get("xlsx") or ())
            self._ensure_temp_work_dir()
            win = pro_helpers.open_pro_dialog(
                dkey,
                parent=getattr(self.app, "window", None),
                canvas=self.canvas,
                config=getattr(self.canvas, "config", None),
                dxf_path=dxf_path,
                temp_price_book_path=self._temp_price_book_path,
                xlsx_paths=xlsx_paths,
            )
            if win is not None:
                self._open_pro_dialogs[dkey] = win
            elif hasattr(self.canvas, "update_hint"):
                self.canvas.update_hint(f"EstiSketch Pro unavailable for dialog '{dkey}'")
        elif kind == "pro_close_dialog":
            from . import pro_helpers

            dkey = str(payload.get("dialog", ""))
            win = self._open_pro_dialogs.pop(dkey, None)
            if win is not None:
                resp = str(payload.get("response", "")).lower()
                if resp == "ok":
                    try:
                        from gi.repository import Gtk

                        pro_helpers.set_dialog_response(win, int(Gtk.ResponseType.OK))
                    except Exception:
                        pro_helpers.close_dialog_cleanly(win)
                else:
                    pro_helpers.close_dialog_cleanly(win)
        elif kind == "pro_export_file":
            from . import pro_helpers

            fmt = str(payload.get("format", "dxf")).lower()
            out_dir = self._export_output_dir or self._ensure_temp_work_dir()
            try:
                self._ensure_temp_work_dir()
                written = pro_helpers.run_pro_export(
                    fmt,
                    canvas=self.canvas,
                    config=getattr(self.canvas, "config", None),
                    output_dir=out_dir,
                    stem=self.snapshot.source_path.stem or "estisketch_pro",
                    temp_price_book_path=self._temp_price_book_path,
                )
                self._exported_files[fmt] = written
                if written and hasattr(self.canvas, "update_hint"):
                    names = ", ".join(p.name for p in written)
                    self.canvas.update_hint(f"Exported {fmt.upper()}: {names}")
            except ImportError:
                if hasattr(self.canvas, "update_hint"):
                    self.canvas.update_hint(f"EstiSketch Pro unavailable for {fmt.upper()} export")
        elif kind == "select_tool":
            self._clear_selection_and_select_tool(str(payload["tool"]))
        elif kind == "switch_level":
            lid = str(payload["level_id"])
            self.canvas.set_active_level(lid)
            if payload.get("ghost_below"):
                if hasattr(self.canvas, "set_ghost_level"):
                    self.canvas.set_ghost_level("below")
                else:
                    self.canvas.ghost_level_id = "below"
            if hasattr(self.app, "_refresh_sidebar_layers"):
                self.app._refresh_sidebar_layers()
            self.canvas.queue_draw()
        elif kind == "wall_start":
            self._clear_selection_and_select_tool("draw_walls")
            self._set_active_layer_for_source(str(payload.get("layer_id", "")))
            pt = payload["point"]
            self._emit_click_at(pt, n_press=1)
            if self.canvas.current_wall is not None:
                self.canvas.current_wall.start = pt
                self.canvas.current_wall.end = pt
        elif kind == "place_opening":
            tool = "add_doors" if payload["kind"] == "door" else "add_windows"
            self._clear_selection_and_select_tool(tool)
        elif kind == "place_room":
            self._clear_selection_and_select_tool("draw_rooms")
        elif kind == "place_stair":
            self._clear_selection_and_select_tool("add_stair")
        elif kind == "place_fixture":
            self._clear_selection_and_select_tool("add_fixture")
            fx: Fixture = payload["fixture"]
            self._set_active_layer_for_source(fx.layer_id)
            self.canvas.active_fixture_type = fx.symbol_type
            self.canvas.active_fixture_rotation = (
                0.0 if payload.get("will_configure") else fx.rotation
            )
        elif kind == "configure_walls":
            items = [
                {"type": "wall", "object": self._wall_map[seg.source_wall.identifier][0]}
                for seg in payload["segments"]
                if seg.source_wall.identifier in self._wall_map
            ]
            self._select_items_for_properties(
                items, "Selecting walls to configure properties..."
            )
        elif kind == "configure_opening":
            entry = self._opening_map.get(str(payload["step_key"]))
            if entry is not None:
                op_kind = str(payload["kind"])
                self._select_items_for_properties(
                    [{"type": op_kind, "object": entry}],
                    f"Selecting {op_kind} to configure properties...",
                )
        elif kind == "configure_room":
            live_rm = self._room_step_map.get(str(payload["step_key"]))
            if live_rm is not None:
                self._select_items_for_properties(
                    [{"type": "room", "object": live_rm}],
                    "Selecting room to configure finishes & label...",
                )
        elif kind == "configure_stair":
            live_st = self._stair_map.get(str(payload["step_key"]))
            if live_st is not None:
                self._select_items_for_properties(
                    [{"type": "stair", "object": live_st}],
                    "Selecting stair to configure geometry...",
                )
        elif kind == "configure_fixture":
            live_fx = self._fixture_map.get(str(payload["step_key"]))
            if live_fx is not None:
                self._select_items_for_properties(
                    [{"type": "fixture", "object": live_fx}],
                    "Selecting fixture to adjust placement & settings...",
                )
        elif kind == "enter_3d":
            self._close_lingering_dialogs()
            self._cursor_visible = False
            if self._ui_actor is not None:
                self._ui_actor.state.cursor_visible = False
            self.canvas.queue_draw()
            if not payload.get("keep_view_mode", False):
                self._apply_view_mode("3d")
            self.viewport_3d.mark_dirty()
            self._orbit_applied["configured"] = 0.0
        elif kind == "reset_blank_plan" or kind.startswith("ui_"):
            self._begin_ui_step(step)
        elif kind == "toggle_roofs_3d":
            if "dollhouse_level_id" in payload:
                self.viewport_3d.demo_set_dollhouse_level(payload["dollhouse_level_id"])
            self.viewport_3d.demo_set_roofs_visible(bool(payload.get("visible", True)))
            self.viewport_3d.demo_set_auto_hide_roofs(bool(payload.get("auto_hide", False)))
            if payload.get("hud"):
                self.viewport_3d.demo_set_hud_message(str(payload["hud"]))
        elif kind == "dollhouse_slice_3d":
            lvl_id = payload.get("level_id")
            if lvl_id:
                self.viewport_3d.demo_set_dollhouse_level(str(lvl_id))
            if payload.get("hud"):
                self.viewport_3d.demo_set_hud_message(str(payload["hud"]))
        elif kind == "orbit_3d" and payload.get("hud"):
            self.viewport_3d.demo_set_hud_message(str(payload["hud"]))
        elif kind == "open_file_menu":
            self.viewport_3d.demo_set_hud_message("")
            btn = getattr(self.app, "file_menu_button", None)
            if btn is not None and hasattr(btn, "popup"):
                btn.popup()
        elif kind == "open_glb_dialog":
            self._close_file_menu_if_open()
            from gi.repository import Gio  # noqa: WPS433

            self._glb_cancellable = Gio.Cancellable()
            self.app.show_export_glb_dialog(
                cancellable=self._glb_cancellable,
                initial_name=str(payload.get("initial_name", "house.glb")),
            )
        elif kind == "close_glb_dialog":
            self._cancel_glb_dialog()

    def _update_step(self, step: DemoStep, u: float, _dt: float) -> bool:
        kind = step.kind
        payload = step.payload
        eu = ease_in_out(u)

        if kind == "reset_blank_plan" or kind.startswith("ui_"):
            return self._ui_step_done or (self._step_elapsed >= self._ui_step_timeout_sec)

        if kind == "camera_zoom_to" and self._camera_anim:
            sz = self._camera_anim["start_zoom"]
            sox = self._camera_anim["start_ox"]
            soy = self._camera_anim["start_oy"]
            tz = self._camera_anim["target_zoom"]
            tox = self._camera_anim["target_ox"]
            toy = self._camera_anim["target_oy"]
            self.canvas.zoom = sz + (tz - sz) * eu
            self.canvas.offset_x = sox + (tox - sox) * eu
            self.canvas.offset_y = soy + (toy - soy) * eu
            if hasattr(self.canvas, "queue_draw"):
                self.canvas.queue_draw()
            return True

        if kind == "pro_interact_dialog":
            actions = payload.get("actions", [])
            if actions and u >= 0.05:
                prog = min(1.0, (u - 0.05) / 0.85)
                target_count = min(len(actions), int(prog * len(actions)) + 1)
                dkey = str(payload.get("dialog", ""))
                while self._pro_action_idx < target_count:
                    self._run_pro_dialog_action(dkey, actions[self._pro_action_idx])
                    self._pro_action_idx += 1
            return True

        if kind in (
            "configure_walls",
            "configure_opening",
            "configure_room",
            "configure_stair",
            "configure_fixture",
        ):
            stages = payload.get("stages", ())
            if stages and u >= 0.22:
                prog = min(1.0, (u - 0.22) / 0.66)
                target_count = min(len(stages), int(prog * len(stages)) + 1)
                while self._config_stage_idx < target_count:
                    self._apply_config_stage(step, stages[self._config_stage_idx])
                    self._config_stage_idx += 1
            return True

        if kind == "move_cursor":
            tx, ty = payload["target"]
            sx, sy = self._cursor_start_model
            self._emit_motion_at((sx + (tx - sx) * eu, sy + (ty - sy) * eu))
            return True

        if kind == "wall_segment":
            seg: WallStepPlan = payload["seg"]
            sx, sy = seg.start
            ex, ey = seg.end
            self._emit_motion_at((sx + (ex - sx) * eu, sy + (ey - sy) * eu))
            return True

        if kind in ("place_opening", "place_fixture", "mark_roof_edge"):
            if kind == "mark_roof_edge":
                entry = self._wall_map.get(str(payload["wall_id"]))
                if entry is None:
                    return True
                live_wall, _ = entry
                tx = 0.5 * (float(live_wall.start[0]) + float(live_wall.end[0]))
                ty = 0.5 * (float(live_wall.start[1]) + float(live_wall.end[1]))
            else:
                tx, ty = payload["target"] if kind == "place_opening" else (
                    float(payload["fixture"].x),
                    float(payload["fixture"].y),
                )
            sx, sy = self._cursor_start_model
            self._emit_motion_at((sx + (tx - sx) * eu, sy + (ty - sy) * eu))
            return True

        if kind == "place_room":
            rm: Room = payload["room"]
            pts = rm.points
            n_pts = len(pts)
            if n_pts < 3:
                return True
            target_idx = min(n_pts - 1, int(u * n_pts))
            while self._room_vertex_idx < target_idx:
                v_pt = pts[self._room_vertex_idx]
                self._emit_motion_at(v_pt)
                self._emit_click_at(v_pt, n_press=1)
                if self.canvas.current_room_points:
                    self.canvas.current_room_points[-1] = tuple(v_pt)
                self._room_vertex_idx += 1
            cur_target = pts[min(self._room_vertex_idx, n_pts - 1)]
            prev_pt = (
                pts[self._room_vertex_idx - 1]
                if self._room_vertex_idx > 0
                else self._cursor_start_model
            )
            local_u = (u * n_pts) - self._room_vertex_idx
            leu = ease_in_out(local_u)
            self._emit_motion_at((
                prev_pt[0] + (cur_target[0] - prev_pt[0]) * leu,
                prev_pt[1] + (cur_target[1] - prev_pt[1]) * leu,
            ))
            return True

        if kind == "place_stair":
            st: Stair = payload["stair"]
            if not self._stair_clicked_start:
                self._set_active_layer_for_source(st.layer_id)
                self._emit_motion_at(st.start_point)
                self._emit_click_at(st.start_point, n_press=1)
                self._stair_clicked_start = True
            run_dist = min(float(st.total_run), 72.0)
            ex = st.start_point[0] + run_dist * math.cos(st.direction_angle)
            ey = st.start_point[1] + run_dist * math.sin(st.direction_angle)
            self._emit_motion_at((
                st.start_point[0] + (ex - st.start_point[0]) * eu,
                st.start_point[1] + (ey - st.start_point[1]) * eu,
            ))
            return True

        if kind == "enter_3d":
            if not self.viewport_3d.is_ready_for_camera():
                return False
            if self._orbit_applied.get("configured", 0.0) < 0.5:
                self.viewport_3d.sync_from_canvas()
                self.viewport_3d.demo_reset_camera_preset("iso")
                init_deltas = {
                    key: float(payload[f"initial_{key}"])
                    for key in ("orbit_dx", "orbit_dy", "pan_dx", "pan_dy", "zoom_delta")
                    if f"initial_{key}" in payload
                }
                if init_deltas:
                    self.viewport_3d.demo_step_camera(**init_deltas)
                self.viewport_3d.demo_set_render_style("textured")
                if bool(payload.get("hide_roofs_and_ceilings", False)):
                    level_ids = getattr(self.viewport_3d, "_level_ids", None) or []
                    self.viewport_3d.demo_set_auto_hide_roofs(True)
                    if len(level_ids) > 1:
                        self.viewport_3d.demo_set_dollhouse_level(level_ids[-1])
                else:
                    has_visible_roof = any(
                        getattr(r, "visible", True)
                        for r in (getattr(self.canvas, "roofs", None) or [])
                    )
                    hide_ceilings = bool(payload.get("hide_ceilings", False)) and not has_visible_roof
                    self.viewport_3d.demo_set_auto_hide_roofs(hide_ceilings)
                    if hide_ceilings:
                        level_ids = getattr(self.viewport_3d, "_level_ids", None) or []
                        active_lvl = getattr(self.canvas, "active_level_id", None)
                        target_lvl = (
                            active_lvl
                            if active_lvl and active_lvl in level_ids
                            else (level_ids[1] if len(level_ids) > 1 else None)
                        )
                        if target_lvl:
                            self.viewport_3d.demo_set_dollhouse_level(target_lvl)
                    else:
                        self.viewport_3d.demo_set_dollhouse_level(None)
                self.viewport_3d.demo_set_time_of_day(float(payload.get("time_of_day", 13.5)))
                self._orbit_applied["configured"] = 1.0
            return True

        if kind in ("orbit_3d", "dollhouse_slice_3d", "hero_hold"):
            if not self.viewport_3d.is_ready_for_camera():
                return True
            deltas: dict[str, float] = {}
            for key in ("orbit_dx", "orbit_dy", "pan_dx", "pan_dy", "zoom_delta"):
                total = float(payload.get(key, 0.0))
                target_val = total * eu
                step_val = target_val - self._orbit_applied.get(key, 0.0)
                self._orbit_applied[key] = target_val
                deltas[key] = step_val
            self.viewport_3d.demo_step_camera(**deltas)
            if "sun_start" in payload and "sun_end" in payload:
                s0 = float(payload["sun_start"])
                s1 = float(payload["sun_end"])
                self.viewport_3d.demo_set_time_of_day(s0 + (s1 - s0) * eu)
            return True

        if kind == "walk_3d":
            sess = getattr(self.viewport_3d, "_session", None)
            gl_area = getattr(self.viewport_3d, "_gl_area", None)
            if sess is not None and self.viewport_3d.is_ready_for_camera():
                try:
                    cur = json.loads(sess.get_camera_state_json())
                except Exception:
                    cur = {}
                se = payload.get("start_eye") or cur.get("walk_eye") or [0.0, 0.0, 1.56]
                ee = payload.get("end_eye") or se
                sy = float(payload.get("start_yaw", cur.get("walk_yaw_rad", 0.0)))
                ey = float(payload.get("end_yaw", sy))
                sp = float(payload.get("start_pitch", cur.get("walk_pitch_rad", 0.0)))
                ep = float(payload.get("end_pitch", sp))
                cur["mode"] = "walkthrough"
                cur["walk_eye"] = [
                    float(se[i]) + (float(ee[i]) - float(se[i])) * eu for i in range(3)
                ]
                cur["walk_yaw_rad"] = sy + (ey - sy) * eu
                cur["walk_pitch_rad"] = sp + (ep - sp) * eu
                if "fov_deg" in payload:
                    cur["fov_deg"] = float(payload["fov_deg"])
                sess.set_camera_state_json(json.dumps(cur))
                if gl_area is not None:
                    gl_area.queue_render()
            if "sun_start" in payload and "sun_end" in payload:
                s0 = float(payload["sun_start"])
                s1 = float(payload["sun_end"])
                self.viewport_3d.demo_set_time_of_day(s0 + (s1 - s0) * eu)
            return True

        return True

    def _end_step(self, step: DemoStep) -> None:
        kind = step.kind
        payload = step.payload

        if kind == "wall_segment":
            seg: WallStepPlan = payload["seg"]
            self._set_active_layer_for_source(seg.source_wall.layer_id)
            if self.canvas.current_wall is not None:
                self.canvas.current_wall.start = seg.start
            self._emit_motion_at(seg.end)
            self._emit_click_at(seg.end, n_press=1)

            if self.canvas.walls:
                live_wall = self.canvas.walls[-1]
                live_wall.start = seg.start
                live_wall.end = seg.end
                if not payload.get("will_configure", False):
                    _copy_wall_properties(seg.source_wall, live_wall)
                    if seg.reversed_from_source:
                        _swap_wall_sides(live_wall)
                live_wall.layer_id = self._layer_map.get(
                    seg.source_wall.layer_id, self.canvas.active_layer_id
                )
                self._wall_map[seg.source_wall.identifier] = (
                    live_wall,
                    seg.reversed_from_source,
                )
            if self.canvas.current_wall is not None:
                self.canvas.current_wall.start = seg.end
                self.canvas.current_wall.end = seg.end
            self.canvas.emit("content-changed")
            self.canvas.queue_draw()

        elif kind == "wall_finish_chain":
            end_pt = payload["end"]
            self._emit_click_at(end_pt, n_press=2)
            if getattr(self.canvas, "drawing_wall", False):
                if self.canvas.walls:
                    self.canvas.wall_sets.append(self.canvas.walls.copy())
                self.canvas.walls = []
                self.canvas.current_wall = None
                self.canvas.drawing_wall = False
                self.canvas.snap_type = "none"
                self.canvas.alignment_candidate = None
                self.canvas.raw_current_end = None
                self.canvas.save_state()
                self.canvas.emit("content-changed")
                self.canvas.queue_draw()

        elif kind == "configure_walls":
            for seg in payload["segments"]:
                entry = self._wall_map.get(seg.source_wall.identifier)
                if entry is None:
                    continue
                live_wall, was_reversed = entry
                _copy_wall_properties(seg.source_wall, live_wall)
                if was_reversed:
                    _swap_wall_sides(live_wall)
            self._refresh_properties_and_canvas()

        elif kind == "place_opening":
            op_kind = str(payload["kind"])
            src_wall: Wall = payload["source_wall"]
            src_op = payload["opening"]
            ratio = float(payload["ratio"])
            will_configure = bool(payload.get("will_configure", False))
            entry = self._wall_map.get(src_wall.identifier)
            if entry is None:
                return
            live_wall, was_reversed = entry
            eff_ratio = (1.0 - ratio) if was_reversed else ratio
            target_pt = _opening_model_point(src_wall, ratio, reversed_from_source=False)
            self._set_active_layer_for_source(getattr(src_op, "layer_id", ""))
            self._emit_motion_at(target_pt)

            lst = self.canvas.doors if op_kind == "door" else self.canvas.windows
            before_len = len(lst)
            self._emit_click_at(target_pt, n_press=1)

            if len(lst) > before_len:
                _, live_op, _ = lst[-1]
                if not will_configure:
                    _copy_opening_properties(src_op, live_op)
                live_op.layer_id = self._layer_map.get(
                    getattr(src_op, "layer_id", ""), self.canvas.active_layer_id
                )
                placed_entry = (live_wall, live_op, eff_ratio)
                lst[-1] = placed_entry
            else:
                if will_configure:
                    if op_kind == "door":
                        builder = getattr(self.canvas, "_build_default_door", None)
                        live_op = (
                            builder(identifier="")
                            if callable(builder)
                            else Door("single", 36.0, 80.0, "left", "inswing")
                        )
                    else:
                        builder = getattr(self.canvas, "_build_default_window", None)
                        live_op = (
                            builder(identifier="")
                            if callable(builder)
                            else Window(48.0, 36.0, "sliding")
                        )
                else:
                    live_op = copy.deepcopy(src_op)
                live_op.identifier = self.canvas.generate_identifier(
                    op_kind, self.canvas.existing_ids
                )
                self.canvas.existing_ids.append(live_op.identifier)
                live_op.layer_id = self._layer_map.get(
                    getattr(src_op, "layer_id", ""), self.canvas.active_layer_id
                )
                placed_entry = (live_wall, live_op, eff_ratio)
                lst.append(placed_entry)
                self.canvas.save_state()
            step_key = payload.get("step_key")
            if step_key:
                self._opening_map[str(step_key)] = placed_entry
            self.canvas.emit("content-changed")
            self.canvas.queue_draw()

        elif kind == "configure_opening":
            entry = self._opening_map.get(str(payload["step_key"]))
            if entry is not None:
                _, live_op, _ = entry
                _copy_opening_properties(payload["opening"], live_op)
                self._refresh_properties_and_canvas()

        elif kind == "place_room":
            rm: Room = payload["room"]
            will_configure = bool(payload.get("will_configure", False))
            self._set_active_layer_for_source(rm.layer_id)
            while self._room_vertex_idx < len(rm.points):
                v_pt = rm.points[self._room_vertex_idx]
                self._emit_motion_at(v_pt)
                self._emit_click_at(v_pt, n_press=1)
                if self.canvas.current_room_points:
                    self.canvas.current_room_points[-1] = tuple(v_pt)
                self._room_vertex_idx += 1

            before_rooms = len(self.canvas.rooms)
            self._emit_click_at(rm.points[-1], n_press=2)
            if len(self.canvas.rooms) == before_rooms and self.canvas.current_room_points:
                self.canvas.finalize_room()
            if len(self.canvas.rooms) > before_rooms:
                live_room = self.canvas.rooms[-1]
                live_room.points = [tuple(pt) for pt in rm.points]
                if not will_configure:
                    _copy_room_properties(rm, live_room)
                live_room.layer_id = self._layer_map.get(
                    rm.layer_id, self.canvas.active_layer_id
                )
                self._room_map[rm.identifier] = live_room
                step_key = payload.get("step_key")
                if step_key:
                    self._room_step_map[str(step_key)] = live_room
                sync_stair_holes(self.canvas)
                self.canvas.emit("content-changed")
                self.canvas.queue_draw()

        elif kind == "configure_room":
            live_room = self._room_step_map.get(str(payload["step_key"]))
            if live_room is not None:
                _copy_room_properties(payload["room"], live_room)
                sync_stair_holes(self.canvas)
                self._refresh_properties_and_canvas()

        elif kind == "place_stair":
            st: Stair = payload["stair"]
            will_configure = bool(payload.get("will_configure", False))
            self._set_active_layer_for_source(st.layer_id)
            run_dist = min(float(st.total_run), 72.0)
            ex = st.start_point[0] + run_dist * math.cos(st.direction_angle)
            ey = st.start_point[1] + run_dist * math.sin(st.direction_angle)
            before_stairs = len(self.canvas.stairs)
            self._emit_click_at((ex, ey), n_press=1)
            live_st: Stair | None = None
            if len(self.canvas.stairs) > before_stairs:
                live_st = self.canvas.stairs[-1]
            elif len(self.canvas.stairs) == before_stairs:
                sid = self.canvas.generate_identifier("stair", self.canvas.existing_ids)
                self.canvas.existing_ids.append(sid)
                live_st = Stair(
                    identifier=sid,
                    layer_id=self._layer_map.get(st.layer_id, self.canvas.active_layer_id),
                    start_point=tuple(st.start_point),
                    direction_angle=float(st.direction_angle),
                    start_level_id=self._level_map.get(st.start_level_id, st.start_level_id),
                    end_level_id=self._level_map.get(st.end_level_id, st.end_level_id),
                )
                self.canvas.stairs.append(live_st)
                self.canvas.save_state()
            if live_st is not None:
                if not will_configure:
                    _copy_stair_properties(st, live_st, self._level_map, self._layer_map)
                step_key = payload.get("step_key")
                if step_key:
                    self._stair_map[str(step_key)] = live_st
                sync_stair_holes(self.canvas)
                self.canvas.emit("content-changed")
                self.canvas.queue_draw()

        elif kind == "configure_stair":
            live_st = self._stair_map.get(str(payload["step_key"]))
            if live_st is not None:
                _copy_stair_properties(
                    payload["stair"], live_st, self._level_map, self._layer_map
                )
                sync_stair_holes(self.canvas)
                self._refresh_properties_and_canvas()

        elif kind == "place_fixture":
            fx: Fixture = payload["fixture"]
            will_configure = bool(payload.get("will_configure", False))
            self._set_active_layer_for_source(fx.layer_id)
            self.canvas.active_fixture_type = fx.symbol_type
            self.canvas.active_fixture_rotation = 0.0 if will_configure else fx.rotation
            self._emit_motion_at((fx.x, fx.y))
            before_fx = len(self.canvas.fixtures)
            self._emit_click_at((fx.x, fx.y), n_press=1)
            if len(self.canvas.fixtures) > before_fx:
                live_fx = self.canvas.fixtures[-1]
                if will_configure:
                    live_fx.x = float(fx.x)
                    live_fx.y = float(fx.y)
                    live_fx.rotation = 0.0
                else:
                    _copy_fixture_properties(fx, live_fx)
                live_fx.layer_id = self._layer_map.get(
                    fx.layer_id, self.canvas.active_layer_id
                )
                step_key = payload.get("step_key")
                if step_key:
                    self._fixture_map[str(step_key)] = live_fx
                self.canvas.emit("content-changed")
                self.canvas.queue_draw()

        elif kind == "configure_fixture":
            live_fx = self._fixture_map.get(str(payload["step_key"]))
            if live_fx is not None:
                _copy_fixture_properties(payload["fixture"], live_fx)
                self._refresh_properties_and_canvas()

        elif kind == "place_annotations":
            _place_level_annotations(
                self.canvas, payload, self._layer_map, self._level_map
            )
            self.canvas.emit("content-changed")
            self.canvas.queue_draw()

        elif kind == "mark_roof_edge":
            entry = self._wall_map.get(str(payload["wall_id"]))
            if entry is not None:
                live_wall, _ = entry
                etype = str(payload["edge_type"])
                markings = self.canvas.get_walls_marked_for_roof()
                markings[live_wall.identifier] = etype
                if payload.get("pitch_rise") is not None:
                    live_wall.pitch_rise = float(payload["pitch_rise"])
                self.canvas.queue_draw()

        elif kind == "generate_roof":
            src_roof: Roof = payload["roof"]
            _generate_roof_for_demo(
                self.canvas,
                src_roof,
                self._wall_map,
                self._room_map,
                self._layer_map,
            )

        elif kind == "camera_zoom_to" and self._camera_anim:
            self.canvas.zoom = self._camera_anim["target_zoom"]
            self.canvas.offset_x = self._camera_anim["target_ox"]
            self.canvas.offset_y = self._camera_anim["target_oy"]
            if hasattr(self.canvas, "queue_draw"):
                self.canvas.queue_draw()

        elif kind == "modify_canvas_element":
            self._apply_canvas_mutation(str(payload.get("op", "")), payload)

        elif kind == "pro_interact_dialog":
            actions = payload.get("actions", [])
            dkey = str(payload.get("dialog", ""))
            while self._pro_action_idx < len(actions):
                self._run_pro_dialog_action(dkey, actions[self._pro_action_idx])
                self._pro_action_idx += 1

        elif kind == "finalize_2d":
            if hasattr(self.canvas, "set_ghost_level"):
                self.canvas.set_ghost_level(None)
            else:
                self.canvas.ghost_level_id = None
            self.canvas.selected_items = []
            self.app.select_tool_for_demo("pointer")
            self.canvas.emit("selection-changed", [])
            self.canvas.emit("content-changed")
            self.canvas.queue_draw()

    # ------------------------------------------------------------------
    # Human-like UIActor step execution (core tutorials)
    # ------------------------------------------------------------------

    def _finish_ui_step(self) -> None:
        self._ui_step_done = True

    def _fit_canvas_bounds(self, bounds: tuple[float, float, float, float]) -> None:
        cfg = self.canvas.config
        alloc_w = float(self.canvas.get_width() or getattr(cfg, "WINDOW_WIDTH", 1200))
        alloc_h = float(self.canvas.get_height() or getattr(cfg, "WINDOW_HEIGHT", 800))
        ppi = float(getattr(cfg, "PIXELS_PER_INCH", 2.0))
        zoom, ox, oy = compute_canvas_fit(bounds, alloc_w, alloc_h, ppi)
        self.canvas.zoom = zoom
        self.canvas.offset_x = ox
        self.canvas.offset_y = oy
        if hasattr(self.canvas, "queue_draw"):
            self.canvas.queue_draw()

    def _resolve_active_dialog(self, title_hint: str = "") -> Any | None:
        actor = self._ui_actor
        if actor is None:
            return None
        dialogs = actor.find_transient_dialogs()
        if not dialogs:
            return None
        needle = str(title_hint or "").strip().lower()
        if needle:
            for dlg in reversed(dialogs):
                try:
                    title = str(dlg.get_title() or "").lower()
                    if needle in title:
                        return dlg
                except Exception:
                    continue
        return dialogs[-1]

    def _resolve_ui_widget(self, target: str) -> Any | None:
        from .pro_helpers import iter_widget_tree
        from .ui_actor import _extract_widget_label

        spec = str(target or "").strip()
        if not spec:
            return None

        prefix, _, name = spec.partition(":")
        if prefix == "tool":
            return (getattr(self.app, "tool_buttons", None) or {}).get(name)
        if prefix == "view":
            return (getattr(self.app, "_view_mode_buttons", None) or {}).get(name.lower())
        if prefix == "extra":
            # settings / help live in toolbar extra_buttons or main window tree
            extra = getattr(self.app, "extra_buttons", None) or {}
            if name in extra:
                return extra[name]
            win = getattr(self.app, "window", None)
            if win is not None:
                needle = name.lower()
                for w in iter_widget_tree(win):
                    tip = ""
                    try:
                        tip = str(w.get_tooltip_text() or "").lower()
                    except Exception:
                        pass
                    if needle in tip and type(w).__name__ in ("Button", "ToggleButton"):
                        return w
            return None
        if prefix == "flyout":
            ts = getattr(self.app, "toolset_info", None) or {}
            fg = (ts.get("flyout_groups") or {}).get(name) or {}
            return fg.get("menu_button")
        if prefix == "header":
            hm = getattr(self.app, "header_menus", None)
            if hm is None:
                return None
            return {
                "file": hm.file_button,
                "tools": hm.tools_button,
                "app": hm.app_button,
            }.get(name.lower())
        if prefix == "status":
            if name == "units":
                return getattr(self.app, "units_dropdown", None)
            return None
        if prefix == "layers":
            dock = getattr(self.app, "properties_dock", None)
            lp = (
                getattr(self.app, "layers_panel", None)
                or getattr(dock, "layers_page", None)
                or getattr(dock, "layers_panel", None)
            )
            if lp is None:
                return None
            if name == "level_btn":
                return getattr(lp, "level_btn", None)
            if name == "show_all":
                return getattr(lp, "show_all_btn", None)
            if name.startswith("eye_"):
                idx = int(name.split("_", 1)[1] or "0")
                eyes = [
                    w for w in iter_widget_tree(lp)
                    if type(w).__name__ == "ToggleButton"
                    and "toggle layer visibility" in str(w.get_tooltip_text() or "").lower()
                ]
                if 0 <= idx < len(eyes):
                    return eyes[idx]
            if name in ("bp_straighten", "bp_calibrate", "bp_apply"):
                target_lbl = {"bp_straighten": "straighten", "bp_calibrate": "calibrate", "bp_apply": "apply"}[name]
                bp_list = getattr(lp, "blueprint_list", None) or lp
                for w in iter_widget_tree(bp_list):
                    if type(w).__name__ in ("Button", "ToggleButton"):
                        lbl = _extract_widget_label(w).strip().lower()
                        if lbl == target_lbl or (target_lbl in lbl and len(lbl) < 20):
                            return w
            return None
        if prefix == "3d_hud":
            vp = self.viewport_3d
            if vp is None:
                return None
            direct_map = {
                "orbit": getattr(vp, "_orbit_btn", None),
                "walk": getattr(vp, "_walk_btn", None),
                "select": getattr(vp, "_select_btn", None),
                "paint": getattr(vp, "_paint_btn", None),
            }
            low = name.strip().lower()
            if direct_map.get(low) is not None:
                return direct_map[low]
            for w in iter_widget_tree(vp):
                if type(w).__name__ in ("Button", "ToggleButton", "MenuButton"):
                    lbl = _extract_widget_label(w).strip().lower()
                    if lbl == low or (low and low in lbl):
                        return w
            return None
        if prefix == "prop":
            dock = getattr(self.app, "properties_dock", None)
            if dock is None or not name:
                return None
            parts = name.split(".")
            cur = getattr(dock, f"{parts[0]}_page", None)
            for attr in parts[1:]:
                if cur is None:
                    return None
                cur = getattr(cur, attr, None)
            return cur
        if prefix == "dialog_widget":
            if "|" not in name:
                return None
            title_hint, attr = name.split("|", 1)
            dlg = self._resolve_active_dialog(title_hint.strip())
            if dlg is None:
                return None
            return getattr(dlg, attr.strip(), None)
        if prefix == "welcome":
            wp = getattr(self.app, "_welcome_panel", None) or self._resolve_active_dialog("welcome")
            if wp is None:
                return None
            if name == "new_blank":
                direct = getattr(wp, "_new_plan_btn", None)
                if direct is not None:
                    return direct
                for w in iter_widget_tree(wp):
                    if type(w).__name__ == "Button" and "new blank" in _extract_widget_label(w).lower():
                        return w
            elif name == "close":
                direct = getattr(wp, "_close_btn", None)
                if direct is not None:
                    return direct
                for w in iter_widget_tree(wp):
                    if type(w).__name__ == "Button" and _extract_widget_label(w).lower() == "close":
                        return w
            elif name.startswith("sample_"):
                idx = int(name.split("_", 1)[1] or "0")
                samples = [
                    w for w in iter_widget_tree(wp)
                    if type(w).__name__ == "Button"
                    and hasattr(w, "has_css_class")
                    and w.has_css_class("welcome-template-btn")
                ]
                if 0 <= idx < len(samples):
                    return samples[idx]
            return None
        if prefix == "dialog_btn":
            if "|" in name:
                title_hint, btn_label = name.split("|", 1)
                dlg = self._resolve_active_dialog(title_hint.strip())
                needle = btn_label.strip().lower()
            else:
                dlg = self._resolve_active_dialog()
                needle = name.strip().lower()
            if dlg is None:
                return None
            buttons = [w for w in iter_widget_tree(dlg) if type(w).__name__ in ("Button", "ToggleButton")]
            for exact in (True, False):
                for b in buttons:
                    lbl = _extract_widget_label(b).strip().lower()
                    if lbl and ((exact and lbl == needle) or (not exact and needle in lbl)):
                        return b
            return None
        return None

    def _resolve_ui_dropdown(self, target: str) -> Any | None:
        from .pro_helpers import iter_widget_tree

        spec = str(target or "").strip()
        prefix, _, name = spec.partition(":")
        if prefix == "settings":
            dlg = self._resolve_active_dialog("settings")
            if dlg is None:
                return None
            if name.upper() == "UNITS":
                for w in iter_widget_tree(dlg):
                    if type(w).__name__ == "ComboBoxText":
                        try:
                            cur_id = w.get_active_id()
                            if cur_id in ("feet_inches", "meters", "centimeters", "millimeters"):
                                return w
                        except Exception:
                            pass
            return None
        dock = getattr(self.app, "properties_dock", None)
        if prefix == "door" and dock is not None:
            page = getattr(dock, "door_page", None)
            if page is not None:
                return getattr(page, f"{name}_combo", None)
        if prefix == "window" and dock is not None:
            page = getattr(dock, "window_page", None)
            if page is not None:
                return getattr(page, f"{name}_combo", None)
        if prefix == "status" and name == "units":
            return getattr(self.app, "units_dropdown", None)
        if prefix == "layers" and name == "ghost":
            lp = (
                getattr(self.app, "layers_panel", None)
                or getattr(dock, "layers_page", None)
                or getattr(dock, "layers_panel", None)
            )
            return getattr(lp, "ghost_level_dropdown", None) if lp is not None else None
        if prefix == "prop" and name:
            parts = name.split(".")
            cur = getattr(dock, f"{parts[0]}_page", None) if dock is not None else None
            for attr in parts[1:]:
                if cur is None:
                    return None
                cur = getattr(cur, attr, None)
            return cur
        if prefix == "dialog_widget" and "|" in name:
            title_hint, attr = name.split("|", 1)
            dlg = self._resolve_active_dialog(title_hint.strip())
            return getattr(dlg, attr.strip(), None) if dlg is not None else None
        return None

    def _find_opening_on_canvas(
        self, kind: str, model_pt: tuple[float, float]
    ) -> tuple[Any, Any, float] | None:
        lst = list(getattr(self.canvas, "doors" if kind == "door" else "windows", []) or [])
        if not lst:
            return None
        best = None
        best_d = 1e9
        for entry in lst:
            wall, _obj, ratio = entry
            if wall is None:
                continue
            pt = _opening_model_point(wall, float(ratio))
            d = math.hypot(pt[0] - model_pt[0], pt[1] - model_pt[1])
            if d < best_d:
                best_d = d
                best = entry
        return best

    def _close_lingering_dialogs(self) -> None:
        """Close any open transient dialogs/floating browsers before 3D reveals or plan loads."""
        if self._ui_actor is not None:
            for dlg in list(self._ui_actor.find_transient_dialogs()):
                try:
                    dlg.close()
                except Exception:
                    pass
        for attr in ("_fixture_browser_win", "_kitchen_layout_win"):
            win = getattr(self.app, attr, None)
            if win is not None:
                try:
                    win.close()
                except Exception:
                    pass
                try:
                    setattr(self.app, attr, None)
                except Exception:
                    pass

    def _begin_ui_step(self, step: DemoStep) -> None:
        from .pro_helpers import iter_widget_tree

        kind = step.kind
        payload = step.payload or {}
        actor = self._ui_actor
        self._ui_step_done = False
        self._ui_step_timeout_sec = max(6.0, float(step.duration) + 8.0)

        if kind == "reset_blank_plan":
            # Close any lingering transient dialogs before starting fresh
            if actor is not None:
                for dlg in actor.find_transient_dialogs():
                    try:
                        dlg.close()
                    except Exception:
                        pass
            self._apply_view_mode("2d")
            self.app.clear_canvas_and_reset()
            self.app.current_filepath = None
            self.app._project_display_name = "My First Floor Plan"
            if hasattr(self.app, "_update_window_title"):
                self.app._update_window_title()
            if hasattr(self.canvas.config, "UNITS"):
                self.canvas.config.UNITS = "feet_inches"
            try:
                from EstiSketch.measurement_utils import set_unit_system

                set_unit_system("feet_inches")
            except Exception:
                pass
            if hasattr(self.app, "_sync_units_dropdown"):
                self.app._sync_units_dropdown()
            self._set_properties_dock_visible(bool(payload.get("show_properties", True)))
            bounds = payload.get("bounds")
            if bounds and len(bounds) == 4:
                self._fit_canvas_bounds(tuple(float(v) for v in bounds))
            else:
                self._fit_canvas_bounds((-64.0, -72.0, 448.0, 376.0))
            if hasattr(self.app, "_refresh_sidebar_layers"):
                self.app._refresh_sidebar_layers()
            dock = getattr(self.app, "properties_dock", None)
            if dock is not None and hasattr(dock, "refresh_tabs"):
                dock.refresh_tabs([])
            if hasattr(self.canvas, "emit"):
                self.canvas.emit("selection-changed", [])
                self.canvas.emit("content-changed")
            if actor is not None:
                actor.state.cursor_visible = True
            self.canvas.queue_draw()
            self._finish_ui_step()
            return

        if actor is None:
            self._finish_ui_step()
            return

        if payload.get("cue_label"):
            self._set_cue_label(str(payload["cue_label"]))

        if kind == "ui_click_widget":
            target = str(payload.get("target", ""))
            widget = self._resolve_ui_widget(target)
            if target.startswith("view:2d"):
                actor.state.cursor_visible = True

            # Capture owning dialog so we can verify clean closure for OK/Cancel/Close
            owning_dlg = None
            btn_name = ""
            if target.startswith("dialog_btn:"):
                raw = target.split(":", 1)[1]
                if "|" in raw:
                    thint, btn_name = raw.split("|", 1)
                    owning_dlg = self._resolve_active_dialog(thint.strip())
                else:
                    btn_name = raw
                    owning_dlg = self._resolve_active_dialog()
            elif target.startswith("welcome:new_blank") or target.startswith("welcome:close"):
                btn_name = "close"
                owning_dlg = getattr(self.app, "_welcome_panel", None) or self._resolve_active_dialog("welcome")

            def _after_click_widget() -> None:
                low_btn = btn_name.strip().lower()
                if owning_dlg is not None and low_btn in ("ok", "cancel", "close"):
                    from gi.repository import GLib, Gtk

                    def _ensure_closed() -> bool:
                        try:
                            if owning_dlg.get_visible():
                                if isinstance(owning_dlg, Gtk.Dialog):
                                    resp = (
                                        Gtk.ResponseType.OK
                                        if low_btn == "ok"
                                        else Gtk.ResponseType.CANCEL
                                    )
                                    owning_dlg.response(resp)
                                else:
                                    owning_dlg.close()
                        except Exception:
                            pass
                        self._finish_ui_step()
                        return False

                    GLib.timeout_add(90, _ensure_closed)
                else:
                    self._finish_ui_step()

            actor.click_widget(
                widget,
                move_duration=float(payload.get("move_duration", 0.38)),
                hold_ms=int(payload.get("hold_ms", 160)),
                on_done=_after_click_widget,
            )
            return

        if kind == "ui_open_menu":
            menu_target = str(payload.get("menu", ""))
            btn = self._resolve_ui_widget(menu_target)
            item_label = str(payload.get("item", ""))
            hold_ms = int(payload.get("hold_open_ms", 520))
            actor.open_menu_and_select(
                btn,
                item_label,
                hold_open_ms=hold_ms,
                move_duration=float(payload.get("move_duration", 0.38)),
                on_done=self._finish_ui_step,
            )
            return

        if kind == "ui_select_dropdown":
            dd_target = str(payload.get("target", ""))
            dd = self._resolve_ui_dropdown(dd_target)
            selection = str(payload.get("selection", ""))
            hold_ms = int(payload.get("hold_open_ms", 500))
            actor.select_dropdown_item(
                dd,
                selection,
                hold_open_ms=hold_ms,
                move_duration=float(payload.get("move_duration", 0.35)),
                on_done=self._finish_ui_step,
            )
            return

        if kind == "ui_hover_widget":
            targets = payload.get("targets") or ([payload["target"]] if "target" in payload else [])
            widgets = [w for t in targets if (w := self._resolve_ui_widget(str(t))) is not None]
            actor.hover_widgets(
                widgets,
                dwell_ms=int(payload.get("dwell_ms", 650)),
                move_duration=float(payload.get("move_duration", 0.36)),
                on_done=self._finish_ui_step,
            )
            return

        if kind == "ui_type_into_dialog":
            title_hint = str(payload.get("dialog_title", "Enter Wall Length"))
            text = str(payload.get("text", ""))
            confirm_label = str(payload.get("button", "OK"))
            ms_per_char = int(payload.get("ms_per_char", 58))
            retries = {"n": 0}

            def _try_type() -> bool:
                dlg = self._resolve_active_dialog(title_hint)
                if dlg is None:
                    retries["n"] += 1
                    if retries["n"] < 15:
                        return True
                    self._finish_ui_step()
                    return False

                entry = getattr(dlg, "entry", None)
                if entry is None:
                    for w in iter_widget_tree(dlg):
                        if type(w).__name__ == "Entry":
                            entry = w
                            break

                def _after_type() -> None:
                    btn = self._resolve_ui_widget(f"dialog_btn:{title_hint}|{confirm_label}")
                    if btn is not None:
                        def _after_confirm() -> None:
                            from gi.repository import GLib, Gtk

                            def _ensure_resp() -> bool:
                                try:
                                    if dlg.get_visible():
                                        if isinstance(dlg, Gtk.Dialog):
                                            resp = (
                                                Gtk.ResponseType.OK
                                                if confirm_label.strip().lower() == "ok"
                                                else Gtk.ResponseType.CANCEL
                                            )
                                            dlg.response(resp)
                                        else:
                                            dlg.close()
                                except Exception:
                                    pass
                                self._finish_ui_step()
                                return False

                            GLib.timeout_add(80, _ensure_resp)

                        actor.click_widget(
                            btn,
                            move_duration=0.30,
                            hold_ms=140,
                            on_done=_after_confirm,
                        )
                    else:
                        self._finish_ui_step()

                actor.type_into_entry(
                    entry,
                    text,
                    ms_per_char=ms_per_char,
                    clear_first=True,
                    activate=False,
                    move_duration=0.28,
                    on_done=_after_type,
                )
                return False

            if _try_type():
                from gi.repository import GLib

                GLib.timeout_add(60, _try_type)
            return

        if kind == "ui_click_canvas":
            pt = payload.get("point", (0.0, 0.0))
            n_press = int(payload.get("n_press", 1))
            move_dur = float(payload.get("move_duration", 0.40))
            self._cursor_model = (float(pt[0]), float(pt[1]))
            actor.click_canvas(
                float(pt[0]),
                float(pt[1]),
                n_press=n_press,
                move_duration=move_dur,
                on_done=self._finish_ui_step,
            )
            return

        if kind == "ui_drag_canvas":
            sp = tuple(float(v) for v in payload.get("start", (0.0, 0.0)))
            ep = tuple(float(v) for v in payload.get("end", (0.0, 0.0)))
            actor.drag_canvas(
                sp,
                ep,
                duration_sec=float(payload.get("duration_sec", max(0.5, step.duration * 0.85))),
                mode=str(payload.get("mode", "pan")),
                on_done=self._finish_ui_step,
            )
            return

        if kind == "ui_trigger_wall_length":
            dir_pt = payload.get("direction_point", (140.0, 0.0))
            wx, wy = actor.model_to_window(float(dir_pt[0]), float(dir_pt[1]))

            def _open_len_dlg() -> None:
                self.canvas.auto_dimension_mode = False
                if hasattr(self.canvas, "enter_wall_length"):
                    self.canvas.enter_wall_length()
                self._finish_ui_step()

            actor.move_to_point(wx, wy, duration_sec=0.45, emit_canvas_motion=True, on_done=_open_len_dlg)
            return

        if kind == "ui_finish_wall_chain":
            if hasattr(self.canvas, "finish_wall_chain"):
                self.canvas.finish_wall_chain()
            elif getattr(self.canvas, "drawing_wall", False):
                if getattr(self.canvas, "walls", None):
                    self.canvas.wall_sets.append(self.canvas.walls.copy())
                self.canvas.walls = []
                self.canvas.current_wall = None
                self.canvas.drawing_wall = False
                self.canvas.save_state()
                self.canvas.emit("content-changed")
                self.canvas.queue_draw()
            self._finish_ui_step()
            return

        if kind == "ui_fit_bounds":
            bounds = payload.get("bounds")
            if bounds and len(bounds) == 4:
                self._fit_canvas_bounds(tuple(float(v) for v in bounds))
                self.canvas.queue_draw()
            self._finish_ui_step()
            return

        if kind == "ui_open_dialog_action":
            from gi.repository import GLib

            action = str(payload.get("action", "")).strip().lower()
            settle_ms = int(payload.get("settle_ms", 260))

            def _invoke_action() -> None:
                if action == "fixture_browser" and hasattr(self.app, "_open_fixture_browser"):
                    self.app._open_fixture_browser()
                elif action == "kitchen_layout" and hasattr(self.app, "_open_kitchen_layout_dialog"):
                    self.app._open_kitchen_layout_dialog()
                elif action == "import_material" and hasattr(self.app, "show_import_material_dialog"):
                    self.app.show_import_material_dialog()
                elif action == "import_3d_asset" and hasattr(self.app, "show_import_3d_asset_dialog"):
                    self.app.show_import_3d_asset_dialog()
                elif action == "image_export" and hasattr(self.app, "show_image_export_dialog"):
                    self.app.show_image_export_dialog(initial_source="2d")
                elif action == "mcp_server" and hasattr(self.app, "on_mcp_server"):
                    self.app.on_mcp_server()
                elif action == "addon_manager" and hasattr(self.app, "on_addon_manager_clicked"):
                    self.app.on_addon_manager_clicked()
                elif action == "report_bug" and hasattr(self.app, "on_report_bug"):
                    self.app.on_report_bug()
                elif action == "demo_blender_import_review":
                    from EstiSketch.Dialogs.blender_import_dialog import BlenderImportReviewDialog
                    from EstiSketch.blender_bridge.blender_sync import DeltaImportPlan, DeltaItem

                    plan = DeltaImportPlan(
                        items=[
                            DeltaItem(
                                tier="parametric",
                                entity_id="wall-south-loft",
                                entity_kind="wall",
                                name="South Window Wall",
                                summary="Updated window sill height to 2'-6\" (parametric sync)",
                            ),
                            DeltaItem(
                                tier="override_3d",
                                entity_id="fixture-island",
                                entity_kind="fixture",
                                name="Kitchen Island",
                                summary="Updated countertop material tint & roughness override",
                            ),
                            DeltaItem(
                                tier="custom_asset",
                                entity_id="blender-pendant-cluster",
                                entity_kind="fixture",
                                name="Sculpted Pendant Cluster",
                                summary="New custom mesh imported as reusable .GLB asset",
                            ),
                        ],
                        ignored_count=2,
                        ignored_reasons=["camera helper", "studio fill light"],
                        plan_center_in=(240.0, 168.0),
                    )
                    dlg = BlenderImportReviewDialog(
                        getattr(self.app, "window", None),
                        plan,
                        on_apply=lambda _accepted: None,
                    )
                    dlg.present()
                elif action == "demo_recovery_dialog":
                    from EstiSketch.autosave import RecoveryEntry
                    from EstiSketch.Dialogs.recovery_dialog import show_recovery_dialog

                    entry = RecoveryEntry(
                        session_id="demo-recovery-session",
                        snapshot_path=Path("/tmp/modern_flat_roof_loft_autosave.esk"),
                        metadata_path=None,
                        source_filepath="examples/demo_houses/modern_flat_roof_loft.esk",
                        project_name="Modern Flat-Roof Loft",
                        saved_utc="2026-12-24T15:30:00+00:00",
                        pid=12345,
                        size_bytes=4612,
                    )
                    show_recovery_dialog(
                        getattr(self.app, "window", None),
                        [entry],
                        on_recover=lambda _e: None,
                        on_discard_all=lambda _es: None,
                    )
                elif action == "demo_crash_dialog":
                    from EstiSketch.crash_handler import CrashReport
                    from EstiSketch.Dialogs.crash_dialog import create_crash_dialog

                    report = CrashReport(
                        title="Sample Diagnostic Crash Report",
                        summary="RuntimeError: Demo preview trace (no actual crash occurred)",
                        traceback_text=(
                            "EstiSketch Diagnostic Notice (Demo Preview)\n"
                            "Platform: Linux  •  GTK 4  •  Open-Source Core\n\n"
                            "Traceback (most recent call last):\n"
                            "  File \"estisketch/view3d/preview.py\", line 42, in render\n"
                            "    validate_shader_uniforms()\n"
                            "RuntimeError: Demo preview trace (safe to dismiss)\n"
                        ),
                        log_path=Path("~/.config/estisketch/crashes/last_fault.log"),
                        is_previous_session=True,
                        timestamp_utc="2026-12-24T15:28:12Z",
                    )
                    win = create_crash_dialog(
                        getattr(self.app, "window", None),
                        report,
                        on_report=lambda _r: None,
                    )
                    win.present()
                GLib.timeout_add(max(40, settle_ms), lambda: (self._finish_ui_step(), False)[1])

            target = str(payload.get("move_to_target", "") or "").strip()
            if target:
                widget = self._resolve_ui_widget(target)
                if widget is not None:
                    actor.move_to_widget(
                        widget,
                        duration_sec=float(payload.get("move_duration", 0.34)),
                        on_done=_invoke_action,
                    )
                    return
            _invoke_action()
            return

        if kind == "ui_load_dialog_file":
            from gi.repository import GLib

            title_hint = str(payload.get("dialog_title", ""))
            file_path = str(payload.get("path", "") or "").strip()
            settle_ms = int(payload.get("settle_ms", 480))
            retries = {"n": 0}

            def _try_load_file() -> bool:
                dlg = self._resolve_active_dialog(title_hint)
                if dlg is None:
                    retries["n"] += 1
                    if retries["n"] < 20:
                        return True
                    self._finish_ui_step()
                    return False
                entry = (
                    getattr(dlg, "path_entry", None)
                    or getattr(dlg, "file_entry", None)
                )

                def _apply_file() -> None:
                    def _do_set() -> bool:
                        try:
                            if hasattr(dlg, "_set_selected_path"):
                                dlg._set_selected_path(file_path)
                            elif hasattr(dlg, "_set_source_file"):
                                dlg._set_source_file(file_path)
                        except Exception as exc:
                            print(f"[demo-replay] ui_load_dialog_file warning: {exc}")
                        GLib.timeout_add(
                            max(60, settle_ms),
                            lambda: (self._finish_ui_step(), False)[1],
                        )
                        return False

                    GLib.timeout_add(220, _do_set)

                if entry is not None:
                    actor.move_to_widget(
                        entry,
                        duration_sec=float(payload.get("move_duration", 0.34)),
                        on_done=_apply_file,
                    )
                else:
                    _apply_file()
                return False

            if _try_load_file():
                GLib.timeout_add(60, _try_load_file)
            return

        if kind == "ui_dialog_type":
            from gi.repository import GLib

            title_hint = str(payload.get("dialog_title", ""))
            widget_attr = str(payload.get("widget_attr", "entry"))
            text = str(payload.get("text", ""))
            ms_per_char = int(payload.get("ms_per_char", 55))
            clear_first = bool(payload.get("clear_first", True))
            retries = {"n": 0}

            def _try_dlg_type() -> bool:
                dlg = self._resolve_active_dialog(title_hint)
                if dlg is None:
                    retries["n"] += 1
                    if retries["n"] < 20:
                        return True
                    self._finish_ui_step()
                    return False
                entry = getattr(dlg, widget_attr, None)
                if entry is None:
                    self._finish_ui_step()
                    return False
                actor.type_into_entry(
                    entry,
                    text,
                    ms_per_char=ms_per_char,
                    clear_first=clear_first,
                    activate=False,
                    move_duration=float(payload.get("move_duration", 0.32)),
                    on_done=self._finish_ui_step,
                )
                return False

            if _try_dlg_type():
                GLib.timeout_add(60, _try_dlg_type)
            return

        if kind == "ui_dialog_select_combo":
            from gi.repository import GLib

            title_hint = str(payload.get("dialog_title", ""))
            widget_attr = str(payload.get("widget_attr", ""))
            selection = str(payload.get("selection", ""))
            hold_ms = int(payload.get("hold_open_ms", 480))
            retries = {"n": 0}

            def _try_dlg_combo() -> bool:
                dlg = self._resolve_active_dialog(title_hint)
                if dlg is None:
                    retries["n"] += 1
                    if retries["n"] < 20:
                        return True
                    self._finish_ui_step()
                    return False
                combo = getattr(dlg, widget_attr, None)
                if combo is None:
                    self._finish_ui_step()
                    return False
                actor.select_dropdown_item(
                    combo,
                    selection,
                    hold_open_ms=hold_ms,
                    move_duration=float(payload.get("move_duration", 0.34)),
                    on_done=self._finish_ui_step,
                )
                return False

            if _try_dlg_combo():
                GLib.timeout_add(60, _try_dlg_combo)
            return

        if kind == "ui_dialog_toggle_switch":
            from gi.repository import GLib

            title_hint = str(payload.get("dialog_title", ""))
            widget_attr = str(payload.get("widget_attr", ""))
            desired = payload.get("active")
            retries = {"n": 0}

            def _try_dlg_toggle() -> bool:
                dlg = self._resolve_active_dialog(title_hint)
                if dlg is None:
                    retries["n"] += 1
                    if retries["n"] < 20:
                        return True
                    self._finish_ui_step()
                    return False
                sw = getattr(dlg, widget_attr, None)
                if sw is None:
                    self._finish_ui_step()
                    return False
                cur = bool(sw.get_active()) if hasattr(sw, "get_active") else False
                should_click = desired is None or (cur != bool(desired))
                if should_click:
                    actor.click_widget(
                        sw,
                        move_duration=float(payload.get("move_duration", 0.32)),
                        hold_ms=160,
                        on_done=self._finish_ui_step,
                    )
                else:
                    actor.move_to_widget(sw, duration_sec=0.28, on_done=self._finish_ui_step)
                return False

            if _try_dlg_toggle():
                GLib.timeout_add(60, _try_dlg_toggle)
            return

        if kind == "ui_fixture_browser_pick":
            from gi.repository import GLib

            title_hint = str(payload.get("dialog_title", "Cabinet, Fixture"))
            symbol = str(payload.get("symbol", "") or "").strip()
            click_place = bool(payload.get("click_place", True))
            rot_deg = payload.get("rotation_deg")
            close_after = bool(payload.get("close_after", False))
            retries = {"n": 0}

            def _try_pick() -> bool:
                dlg = self._resolve_active_dialog(title_hint)
                if dlg is None:
                    retries["n"] += 1
                    if retries["n"] < 20:
                        return True
                    self._finish_ui_step()
                    return False
                card_map = getattr(dlg, "_card_symbols", {}) or {}
                target_child = None
                for child, sym in card_map.items():
                    if symbol and sym == symbol:
                        target_child = child
                        break
                if target_child is None and not symbol and card_map:
                    target_child = next(iter(card_map.keys()))

                def _after_card_click() -> None:
                    if target_child is not None and hasattr(dlg, "flowbox"):
                        try:
                            dlg.flowbox.select_child(target_child)
                        except Exception:
                            pass
                    if symbol:
                        dlg.selected_symbol = symbol
                        self.canvas.active_fixture_type = symbol

                    def _do_place_btn() -> bool:
                        place_btn = getattr(dlg, "place_btn", None)
                        def _finalize_pick() -> None:
                            if rot_deg is not None:
                                self.canvas.active_fixture_rotation = float(rot_deg) % 360.0
                            if symbol:
                                self.canvas.active_fixture_type = symbol
                            if hasattr(self.canvas, "set_tool_mode"):
                                self.canvas.set_tool_mode("add_fixture")
                            if close_after:
                                try:
                                    dlg.close()
                                except Exception:
                                    pass
                            self._finish_ui_step()

                        if click_place and place_btn is not None:
                            actor.click_widget(
                                place_btn,
                                move_duration=0.34,
                                hold_ms=150,
                                on_done=_finalize_pick,
                            )
                        else:
                            _finalize_pick()
                        return False

                    GLib.timeout_add(300, _do_place_btn)

                if target_child is not None:
                    actor.click_widget(
                        target_child,
                        move_duration=float(payload.get("move_duration", 0.36)),
                        hold_ms=160,
                        on_done=_after_card_click,
                    )
                else:
                    _after_card_click()
                return False

            if _try_pick():
                GLib.timeout_add(80, _try_pick)
            return

        if kind == "ui_set_fixture_tool":
            symbol = str(payload.get("symbol", "") or "").strip()
            rot_deg = float(payload.get("rotation_deg", 0.0)) % 360.0
            if symbol:
                self.canvas.active_fixture_type = symbol
            self.canvas.active_fixture_rotation = rot_deg
            if hasattr(self.canvas, "set_tool_mode"):
                self.canvas.set_tool_mode("add_fixture")
            if payload.get("close_browser", False):
                fb = getattr(self.app, "_fixture_browser_win", None)
                if fb is not None:
                    try:
                        fb.close()
                    except Exception:
                        pass
            self.canvas.queue_draw()
            self._finish_ui_step()
            return

        if kind == "ui_import_blueprint":
            bp_path = str(payload.get("path", "") or "").strip()
            opacity = float(payload.get("opacity", 0.65))
            if bp_path and Path(bp_path).is_file():
                bp = self.canvas.import_blueprint(bp_path, start_calibration=False)
                bp.opacity = max(0.1, min(1.0, opacity))
                # Fit cleanly around the imported blueprint sheet
                bw = float(bp.pixel_width) * float(bp.scale_x)
                bh = float(bp.pixel_height) * float(bp.scale_y)
                pad = float(payload.get("pad_in", 42.0))
                self._fit_canvas_bounds((bp.x - pad, bp.y - pad, bp.x + bw + pad, bp.y + bh + pad))
                dock = getattr(self.app, "properties_dock", None)
                lp = getattr(self.app, "layers_panel", None) or getattr(dock, "layers_page", None)
                if lp is not None and hasattr(lp, "refresh_blueprints"):
                    try:
                        lp.refresh_blueprints()
                    except Exception:
                        pass
                self.canvas.emit("content-changed")
                self.canvas.queue_draw()
            self._finish_ui_step()
            return

        if kind == "ui_blueprint_straighten_drag":
            from gi.repository import GLib

            bp = getattr(self.canvas, "straighten_bp", None)
            c_idx = int(payload.get("corner_index", 0))
            tgt_px = payload.get("target_px", (0.0, 0.0))
            dur = max(0.25, float(payload.get("duration_sec", 0.55)))
            if bp is None or not (0 <= c_idx < len(getattr(self.canvas, "straighten_corners", []))):
                self._finish_ui_step()
                return
            start_px = list(self.canvas.straighten_corners[c_idx])
            end_px = [float(tgt_px[0]), float(tgt_px[1])]
            sm = self.canvas._bp_img_to_model(bp, start_px[0], start_px[1])
            em = self.canvas._bp_img_to_model(bp, end_px[0], end_px[1])
            sx, sy = actor.model_to_window(sm[0], sm[1])
            ex, ey = actor.model_to_window(em[0], em[1])

            def _start_drag_anim() -> None:
                t_start = time.monotonic()

                def _tick_drag() -> bool:
                    frac = min(1.0, (time.monotonic() - t_start) / dur)
                    ef = ease_in_out(frac)
                    cx = start_px[0] + (end_px[0] - start_px[0]) * ef
                    cy = start_px[1] + (end_px[1] - start_px[1]) * ef
                    self.canvas.straighten_corners[c_idx] = [cx, cy]
                    actor.state.x = sx + (ex - sx) * ef
                    actor.state.y = sy + (ey - sy) * ef
                    actor.state.pressed = frac < 0.96
                    actor._queue_redraw()
                    self.canvas.queue_draw()
                    if frac >= 1.0:
                        actor.state.pressed = False
                        actor._queue_redraw()
                        self._finish_ui_step()
                        return False
                    return True

                GLib.timeout_add(16, _tick_drag)

            actor.move_to_point(sx, sy, duration_sec=0.34, emit_canvas_motion=True, on_done=_start_drag_anim)
            return

        if kind == "ui_blueprint_apply_straighten":
            btn = self._resolve_ui_widget("layers:bp_apply")
            def _do_apply() -> None:
                if getattr(self.canvas, "straighten_bp", None) is not None:
                    self.canvas.apply_straighten()
                if payload.get("refit", True) and getattr(self.canvas, "blueprints", None):
                    bp = self.canvas.blueprints[-1]
                    bw = float(bp.pixel_width) * float(bp.scale_x)
                    bh = float(bp.pixel_height) * float(bp.scale_y)
                    pad = float(payload.get("pad_in", 42.0))
                    self._fit_canvas_bounds((bp.x - pad, bp.y - pad, bp.x + bw + pad, bp.y + bh + pad))
                self.canvas.queue_draw()
                self._finish_ui_step()

            if btn is not None:
                actor.click_widget(btn, move_duration=0.38, hold_ms=160, on_done=_do_apply)
            else:
                _do_apply()
            return

        if kind == "ui_blueprint_click_px":
            bps = list(getattr(self.canvas, "blueprints", []) or [])
            if not bps:
                self._finish_ui_step()
                return
            bp = bps[-1]
            px, py = float(payload.get("px", 0.0)), float(payload.get("py", 0.0))
            mx, my = self.canvas._bp_img_to_model(bp, px, py)
            self._cursor_model = (mx, my)
            actor.click_canvas(
                mx,
                my,
                n_press=int(payload.get("n_press", 1)),
                move_duration=float(payload.get("move_duration", 0.42)),
                on_done=self._finish_ui_step,
            )
            return

        if kind == "ui_3d_set_camera_state":
            from gi.repository import GLib

            vp = self.viewport_3d
            cam_state = payload.get("camera_state")
            tod = payload.get("time_of_day")
            if "hide_roofs_and_ceilings" in payload:
                hide_rc = bool(payload["hide_roofs_and_ceilings"])
                vp.demo_set_auto_hide_roofs(hide_rc)
                vp.demo_set_roofs_visible(not hide_rc)
                if hide_rc:
                    level_ids = getattr(vp, "_level_ids", None) or []
                    if len(level_ids) > 1:
                        vp.demo_set_dollhouse_level(level_ids[-1])
                else:
                    vp.demo_set_dollhouse_level(None)
            elif "roofs_visible" in payload:
                rv = bool(payload["roofs_visible"])
                vp.demo_set_roofs_visible(rv)
                vp.demo_set_auto_hide_roofs(not rv)
                if rv:
                    vp.demo_set_dollhouse_level(None)
            if "hide_ceilings" in payload:
                hc = bool(payload["hide_ceilings"])
                vp.demo_set_auto_hide_roofs(hc)
                if hc:
                    level_ids = getattr(vp, "_level_ids", None) or []
                    active_lvl = getattr(self.canvas, "active_level_id", None)
                    tgt = active_lvl if active_lvl and active_lvl in level_ids else (level_ids[1] if len(level_ids) > 1 else None)
                    if tgt:
                        vp.demo_set_dollhouse_level(tgt)
                else:
                    vp.demo_set_dollhouse_level(None)
            if tod is not None:
                vp.demo_set_time_of_day(float(tod))
            if hasattr(vp, "sync_from_canvas"):
                try:
                    vp.sync_from_canvas()
                except Exception:
                    pass
            if isinstance(cam_state, dict):
                mode = str(cam_state.get("mode", "orbit")).lower()
                if hasattr(vp, "set_interaction_mode"):
                    vp.set_interaction_mode("walk" if "walk" in mode else "orbit")
                retries = {"n": 0}

                def _apply_cam() -> bool:
                    sess = getattr(vp, "_session", None)
                    if sess is None or not vp.is_ready_for_camera():
                        retries["n"] += 1
                        if retries["n"] < 25:
                            return True
                        self._finish_ui_step()
                        return False
                    sess.set_camera_state_json(json.dumps(cam_state))
                    if tod is not None:
                        sess.set_time_of_day(float(tod))
                    gl_area = getattr(vp, "_gl_area", None)
                    if gl_area is not None:
                        gl_area.queue_render()
                    self._finish_ui_step()
                    return False

                if _apply_cam():
                    GLib.timeout_add(60, _apply_cam)
                return
            self._finish_ui_step()
            return

        if kind == "ui_3d_click_hud":
            btn = self._resolve_ui_widget(f"3d_hud:{payload.get('button', '')}")
            if btn is not None:
                actor.click_widget(
                    btn,
                    move_duration=float(payload.get("move_duration", 0.36)),
                    hold_ms=int(payload.get("hold_ms", 160)),
                    on_done=self._finish_ui_step,
                )
            else:
                self._finish_ui_step()
            return

        if kind == "ui_3d_set_sun_time":
            from gi.repository import GLib

            vp = self.viewport_3d
            scale = getattr(vp, "_sun_scale", None)
            start_h = float(scale.get_value()) if scale is not None else 13.5
            end_h = float(payload.get("target_hour", 10.2))
            dur = max(0.3, float(payload.get("duration_sec", 1.8)))
            t0 = time.monotonic()

            def _tick_sun() -> bool:
                frac = min(1.0, (time.monotonic() - t0) / dur)
                ef = ease_in_out(frac)
                vp.demo_set_time_of_day(start_h + (end_h - start_h) * ef)
                if frac >= 1.0:
                    self._finish_ui_step()
                    return False
                return True

            GLib.timeout_add(20, _tick_sun)
            return

        if kind == "ui_open_summary_panel":
            from gi.repository import GLib

            if hasattr(self.app, "on_project_summary"):
                self.app.on_project_summary(None, None)
            GLib.timeout_add(
                int(payload.get("settle_ms", 350)),
                lambda: (self._finish_ui_step(), False)[1],
            )
            return

        if kind == "ui_photo_render_configure_and_run":
            from gi.repository import GLib

            res_idx = int(payload.get("resolution_index", 2))
            samp_idx = int(payload.get("samples_index", 1))
            map_idx = int(payload.get("mapper_index", 0))
            ev_val = float(payload.get("exposure_ev", 0.5))
            retries = {"n": 0}

            def _try_photo_dlg() -> bool:
                dlg = self._resolve_active_dialog("Render Image")
                if dlg is None:
                    retries["n"] += 1
                    if retries["n"] < 25:
                        return True
                    self._finish_ui_step()
                    return False

                def _step_ev() -> None:
                    ev_scale = getattr(dlg, "_ev_scale", None)
                    def _step_render() -> None:
                        rbtn = getattr(dlg, "_render_btn", None)
                        if rbtn is not None:
                            actor.click_widget(rbtn, move_duration=0.38, hold_ms=160, on_done=self._finish_ui_step)
                        else:
                            self._finish_ui_step()

                    if ev_scale is not None:
                        actor.move_to_widget(
                            ev_scale,
                            duration_sec=0.34,
                            on_done=lambda: (
                                ev_scale.set_value(ev_val),
                                GLib.timeout_add(260, lambda: (_step_render(), False)[1]),
                            ),
                        )
                    else:
                        _step_render()

                def _step_mapper() -> None:
                    mc = getattr(dlg, "_mapper_combo", None)
                    if mc is not None:
                        actor.move_to_widget(
                            mc,
                            duration_sec=0.34,
                            on_done=lambda: (
                                mc.set_selected(1 if map_idx == 0 else 0),
                                GLib.timeout_add(
                                    420,
                                    lambda: (
                                        mc.set_selected(map_idx),
                                        GLib.timeout_add(260, lambda: (_step_ev(), False)[1]),
                                        False,
                                    )[2],
                                ),
                            ),
                        )
                    else:
                        _step_ev()

                def _step_samples() -> None:
                    sc = getattr(dlg, "_samples_combo", None)
                    if sc is not None:
                        actor.move_to_widget(
                            sc,
                            duration_sec=0.34,
                            on_done=lambda: (
                                sc.set_selected(samp_idx),
                                GLib.timeout_add(260, lambda: (_step_mapper(), False)[1]),
                            ),
                        )
                    else:
                        _step_mapper()

                rc = getattr(dlg, "_res_combo", None)
                if rc is not None:
                    actor.move_to_widget(
                        rc,
                        duration_sec=0.34,
                        on_done=lambda: (
                            rc.set_selected(res_idx),
                            GLib.timeout_add(260, lambda: (_step_samples(), False)[1]),
                        ),
                    )
                else:
                    _step_samples()
                return False

            if _try_photo_dlg():
                GLib.timeout_add(60, _try_photo_dlg)
            return

        if kind == "ui_photo_render_save":
            from gi.repository import GLib
            from EstiSketch import image_export

            save_path = Path(str(payload.get("path", "") or ""))
            dlg = self._resolve_active_dialog("Render Image")
            if dlg is None:
                self._finish_ui_step()
                return
            sbtn = getattr(dlg, "_save_btn", None)

            def _do_save() -> None:
                rgba = getattr(dlg, "_latest_rgba", b"")
                sz = getattr(dlg, "_latest_size", (0, 0))
                if rgba and sz[0] > 0 and sz[1] > 0 and str(save_path):
                    save_path.parent.mkdir(parents=True, exist_ok=True)
                    try:
                        written = image_export.write_image_from_rgba(save_path, sz[0], sz[1], rgba)
                        lbl = getattr(dlg, "_status_label", None)
                        if lbl is not None:
                            lbl.set_text(f"Saved {save_path.name} ({written // 1024} KB)")
                    except Exception as exc:
                        print(f"[demo-replay] ui_photo_render_save warning: {exc}")
                GLib.timeout_add(300, lambda: (self._finish_ui_step(), False)[1])

            if sbtn is not None:
                actor.move_to_widget(sbtn, duration_sec=0.36, on_done=_do_save)
            else:
                _do_save()
            return

        if kind == "ui_image_export_configure_and_save":
            from gi.repository import GLib, Gtk
            from EstiSketch import image_export
            from .ui_actor import _extract_widget_label, iter_widget_tree

            out_path = Path(str(payload.get("path", "") or ""))
            width = int(payload.get("width", 2400))
            height = int(payload.get("height", 1600))
            retries = {"n": 0}

            def _try_img_dlg() -> bool:
                dlg = self._resolve_active_dialog("Export Image")
                if dlg is None:
                    retries["n"] += 1
                    if retries["n"] < 25:
                        return True
                    self._finish_ui_step()
                    return False

                combos = [w for w in iter_widget_tree(dlg) if isinstance(w, Gtk.ComboBoxText)]
                preset_combo = combos[3] if len(combos) > 3 else None
                switches = [w for w in iter_widget_tree(dlg) if isinstance(w, Gtk.Switch)]
                compass_sw = switches[1] if len(switches) > 1 else (switches[0] if switches else None)
                export_btn = None
                for w in iter_widget_tree(dlg):
                    if isinstance(w, Gtk.Button) and "export" in _extract_widget_label(w).lower():
                        export_btn = w
                        break

                def _finish_export() -> None:
                    try:
                        if str(out_path):
                            out_path.parent.mkdir(parents=True, exist_ok=True)
                            sz = image_export.export_2d_plan_image(
                                self.canvas,
                                out_path,
                                width=width,
                                height=height,
                                include_compass=True,
                            )
                            if hasattr(self.canvas, "update_hint"):
                                self.canvas.update_hint(f"Exported {out_path.name} ({sz // 1024} KB)")
                    except Exception as exc:
                        print(f"[demo-replay] ui_image_export_configure_and_save warning: {exc}")
                    try:
                        dlg.destroy()
                    except Exception:
                        pass
                    GLib.timeout_add(320, lambda: (self._finish_ui_step(), False)[1])

                def _step_export_btn() -> None:
                    if export_btn is not None:
                        actor.move_to_widget(
                            export_btn,
                            duration_sec=0.38,
                            on_done=lambda: (
                                actor.spawn_click_ripple_on_widget(export_btn) if hasattr(actor, "spawn_click_ripple_on_widget") else None,
                                GLib.timeout_add(480, lambda: (_finish_export(), False)[1]),
                            ),
                        )
                    else:
                        _finish_export()

                def _step_compass() -> None:
                    if compass_sw is not None:
                        actor.move_to_widget(
                            compass_sw,
                            duration_sec=0.32,
                            on_done=lambda: GLib.timeout_add(420, lambda: (_step_export_btn(), False)[1]),
                        )
                    else:
                        _step_export_btn()

                if preset_combo is not None:
                    actor.move_to_widget(
                        preset_combo,
                        duration_sec=0.34,
                        on_done=lambda: (
                            preset_combo.set_active_id("uhd_4k"),
                            GLib.timeout_add(
                                680,
                                lambda: (
                                    preset_combo.set_active_id("print_2k"),
                                    GLib.timeout_add(450, lambda: (_step_compass(), False)[1]),
                                    False,
                                )[2],
                            ),
                        ),
                    )
                else:
                    _step_compass()
                return False

            if _try_img_dlg():
                GLib.timeout_add(60, _try_img_dlg)
            return

        if kind == "ui_export_glb_direct":
            from gi.repository import GLib, Gtk
            from .ui_actor import _extract_widget_label, iter_widget_tree

            out_path = Path(str(payload.get("path", "") or ""))
            export_hud = self._resolve_ui_widget("3d_hud:export")

            def _do_export() -> None:
                try:
                    vp = self.viewport_3d
                    if vp is not None and str(out_path):
                        out_path.parent.mkdir(parents=True, exist_ok=True)
                        nbytes = vp.export_glb_to_path(str(out_path))
                        if hasattr(self.canvas, "update_hint"):
                            self.canvas.update_hint(f"Exported {out_path.name} ({nbytes // 1024} KB)")
                except Exception as exc:
                    print(f"[demo-replay] ui_export_glb_direct warning: {exc}")
                GLib.timeout_add(420, lambda: (self._finish_ui_step(), False)[1])

            if export_hud is not None:
                def _after_open_hud() -> None:
                    def _find_glb_btn() -> bool:
                        vp = self.viewport_3d
                        pop = export_hud.get_popover() if hasattr(export_hud, "get_popover") else None
                        roots = [r for r in (pop, vp) if r is not None]
                        glb_btn = None
                        for root in roots:
                            for w in iter_widget_tree(root):
                                if isinstance(w, Gtk.Button) and ".glb" in _extract_widget_label(w).lower():
                                    glb_btn = w
                                    break
                            if glb_btn is not None:
                                break
                        if glb_btn is not None:
                            def _dismiss_and_export() -> None:
                                try:
                                    if pop is not None:
                                        pop.popdown()
                                    if vp is not None and hasattr(vp, "_close_hud_panel"):
                                        vp._close_hud_panel()
                                except Exception:
                                    pass
                                _do_export()

                            actor.move_to_widget(
                                glb_btn,
                                duration_sec=0.38,
                                on_done=lambda: GLib.timeout_add(420, lambda: (_dismiss_and_export(), False)[1]),
                            )
                        else:
                            try:
                                if pop is not None:
                                    pop.popdown()
                            except Exception:
                                pass
                            _do_export()
                        return False

                    GLib.timeout_add(620, _find_glb_btn)

                actor.click_widget(export_hud, move_duration=0.38, hold_ms=160, on_done=_after_open_hud)
            else:
                _do_export()
            return

        if kind == "ui_mcp_dialog_demo":
            from gi.repository import GLib, Gtk
            from EstiSketch import config as es_config
            from .ui_actor import _extract_widget_label, iter_widget_tree

            cfg = getattr(self.app, "config", None)
            orig_state = {
                "MCP_ENABLED": bool(getattr(cfg, "MCP_ENABLED", False)),
                "MCP_PORT": int(getattr(cfg, "MCP_PORT", 8765) or 8765),
                "MCP_READ_ONLY": bool(getattr(cfg, "MCP_READ_ONLY", False)),
                "MCP_AUTH_TOKEN": str(getattr(cfg, "MCP_AUTH_TOKEN", "") or ""),
            }
            demo_port = int(payload.get("port", 18765))
            retries = {"n": 0}

            def _restore_mcp() -> None:
                if cfg is not None:
                    for k, v in orig_state.items():
                        setattr(cfg, k, v)
                    try:
                        es_config.save_config(cfg.__dict__)
                    except Exception:
                        pass
                    conf_fn = getattr(self.app, "configure_mcp_server", None)
                    if callable(conf_fn):
                        try:
                            conf_fn()
                        except Exception:
                            pass

            def _try_mcp_dlg() -> bool:
                dlg = self._resolve_active_dialog("Local MCP Server")
                if dlg is None:
                    retries["n"] += 1
                    if retries["n"] < 25:
                        return True
                    self._finish_ui_step()
                    return False

                btns: dict[str, Gtk.Button] = {}
                for w in iter_widget_tree(dlg):
                    if isinstance(w, Gtk.Button):
                        lbl = _extract_widget_label(w).strip().lower()
                        if lbl:
                            btns[lbl] = w
                switches = [w for w in iter_widget_tree(dlg) if isinstance(w, Gtk.Switch)]
                spins = [w for w in iter_widget_tree(dlg) if isinstance(w, Gtk.SpinButton)]
                enable_sw = switches[0] if switches else None
                port_spin = spins[0] if spins else None
                if port_spin is not None:
                    port_spin.set_value(demo_port)

                def _close_and_done() -> None:
                    close_btn = btns.get("close")

                    def _do_close() -> None:
                        try:
                            dlg.close()
                        except Exception:
                            pass
                        _restore_mcp()
                        GLib.timeout_add(280, lambda: (self._finish_ui_step(), False)[1])

                    if close_btn is not None:
                        actor.click_widget(close_btn, move_duration=0.32, hold_ms=140, on_done=_do_close)
                    else:
                        _do_close()

                def _step_copy() -> None:
                    copy_btn = btns.get("copy config")
                    if copy_btn is not None:
                        actor.click_widget(
                            copy_btn,
                            move_duration=0.34,
                            hold_ms=160,
                            on_done=lambda: GLib.timeout_add(900, lambda: (_close_and_done(), False)[1]),
                        )
                    else:
                        GLib.timeout_add(900, lambda: (_close_and_done(), False)[1])

                def _step_apply() -> None:
                    apply_btn = btns.get("apply")

                    def _ensure_listening_status() -> None:
                        try:
                            from EstiSketch.mcp import LocalMcpHttpServer, McpSession, build_mcp_server

                            if getattr(self.app, "_mcp_http_server", None) is None:
                                sess = McpSession(canvas=self.canvas, app=self.app)
                                srv = build_mcp_server(sess, read_only=False, executor=getattr(self.app, "_run_on_main_thread", None))
                                http_srv = LocalMcpHttpServer(srv, host="127.0.0.1", port=demo_port, auth_token="")
                                http_srv.start()
                                self.app._mcp_http_server = http_srv
                                for w in iter_widget_tree(dlg):
                                    if isinstance(w, Gtk.Label) and "status:" in str(w.get_text() or "").lower():
                                        w.set_text(f"Status: Listening on http://127.0.0.1:{demo_port}/mcp")
                                        break
                        except Exception as exc:
                            print(f"[demo-replay] ui_mcp_dialog_demo listener warn: {exc}")

                    if apply_btn is not None:
                        actor.click_widget(
                            apply_btn,
                            move_duration=0.34,
                            hold_ms=160,
                            on_done=lambda: (
                                _ensure_listening_status(),
                                GLib.timeout_add(2200, lambda: (_step_copy(), False)[1]),
                            ),
                        )
                    else:
                        _ensure_listening_status()
                        GLib.timeout_add(1600, lambda: (_step_copy(), False)[1])

                def _step_enable() -> None:
                    if enable_sw is not None:
                        actor.move_to_widget(
                            enable_sw,
                            duration_sec=0.34,
                            on_done=lambda: (
                                enable_sw.set_active(True),
                                GLib.timeout_add(480, lambda: (_step_apply(), False)[1]),
                            ),
                        )
                    else:
                        _step_apply()

                gen_btn = btns.get("generate")
                if gen_btn is not None:
                    actor.click_widget(
                        gen_btn,
                        move_duration=0.36,
                        hold_ms=160,
                        on_done=lambda: GLib.timeout_add(580, lambda: (_step_enable(), False)[1]),
                    )
                else:
                    _step_enable()
                return False

            if _try_mcp_dlg():
                GLib.timeout_add(60, _try_mcp_dlg)
            return

        if kind == "ui_crash_dialog_inspect":
            from gi.repository import GLib, Gtk
            from .ui_actor import _extract_widget_label, iter_widget_tree

            retries = {"n": 0}

            def _try_crash_dlg() -> bool:
                dlg = self._resolve_active_dialog("EstiSketch Encountered an Error")
                if dlg is None:
                    retries["n"] += 1
                    if retries["n"] < 25:
                        return True
                    self._finish_ui_step()
                    return False

                expander = next((w for w in iter_widget_tree(dlg) if isinstance(w, Gtk.Expander)), None)
                dismiss_btn = next(
                    (
                        w
                        for w in iter_widget_tree(dlg)
                        if isinstance(w, Gtk.Button)
                        and _extract_widget_label(w).strip().lower() in ("dismiss", "continue")
                    ),
                    None,
                )

                def _step_dismiss() -> None:
                    if dismiss_btn is not None:
                        actor.click_widget(
                            dismiss_btn,
                            move_duration=0.34,
                            hold_ms=150,
                            on_done=lambda: GLib.timeout_add(240, lambda: (self._finish_ui_step(), False)[1]),
                        )
                    else:
                        dlg.close()
                        GLib.timeout_add(240, lambda: (self._finish_ui_step(), False)[1])

                if expander is not None:
                    actor.move_to_widget(
                        expander,
                        duration_sec=0.34,
                        on_done=lambda: (
                            expander.set_expanded(True),
                            GLib.timeout_add(1900, lambda: (_step_dismiss(), False)[1]),
                        ),
                    )
                else:
                    GLib.timeout_add(1400, lambda: (_step_dismiss(), False)[1])
                return False

            if _try_crash_dlg():
                GLib.timeout_add(60, _try_crash_dlg)
            return

        if kind == "ui_addon_manager_browse":
            from gi.repository import GLib, Gtk
            from .ui_actor import _extract_widget_label, iter_widget_tree

            retries = {"n": 0}

            def _try_addon_dlg() -> bool:
                dlg = self._resolve_active_dialog("Add-on Manager")
                if dlg is None:
                    retries["n"] += 1
                    if retries["n"] < 25:
                        return True
                    self._finish_ui_step()
                    return False

                browse_btn = None
                site_btn = None
                close_btn = None
                for w in iter_widget_tree(dlg):
                    if isinstance(w, (Gtk.Button, Gtk.ToggleButton)):
                        lbl = _extract_widget_label(w).strip().lower()
                        if "browse" in lbl and "install" in lbl:
                            browse_btn = w
                        elif "estisketch.com" in lbl:
                            site_btn = w
                        elif lbl == "close":
                            close_btn = w

                def _step_close() -> None:
                    if close_btn is not None:
                        actor.click_widget(
                            close_btn,
                            move_duration=0.34,
                            hold_ms=150,
                            on_done=lambda: GLib.timeout_add(260, lambda: (self._finish_ui_step(), False)[1]),
                        )
                    else:
                        dlg.close()
                        GLib.timeout_add(260, lambda: (self._finish_ui_step(), False)[1])

                def _step_site_teaser() -> None:
                    if site_btn is not None:
                        actor.move_to_widget(
                            site_btn,
                            duration_sec=0.40,
                            on_done=lambda: GLib.timeout_add(2400, lambda: (_step_close(), False)[1]),
                        )
                    else:
                        GLib.timeout_add(1600, lambda: (_step_close(), False)[1])

                def _step_browse() -> None:
                    if browse_btn is not None:
                        actor.click_widget(
                            browse_btn,
                            move_duration=0.36,
                            hold_ms=150,
                            on_done=lambda: GLib.timeout_add(1700, lambda: (_step_site_teaser(), False)[1]),
                        )
                    else:
                        stack = getattr(dlg, "_stack", None)
                        if stack is not None:
                            stack.set_visible_child_name("browse")
                        GLib.timeout_add(1500, lambda: (_step_site_teaser(), False)[1])

                GLib.timeout_add(1600, lambda: (_step_browse(), False)[1])
                return False

            if _try_addon_dlg():
                GLib.timeout_add(60, _try_addon_dlg)
            return

        if kind == "ui_run_mcp_broll_client":
            import json as _json
            import threading
            import time as _time
            import urllib.request
            from gi.repository import GLib
            from EstiSketch.mcp import LocalMcpHttpServer, McpSession, build_mcp_server

            log_path = Path(str(payload.get("log_path", "") or ""))
            port = int(payload.get("port", 18765))

            def _exec_on_main(fn):
                done = threading.Event()
                box: dict[str, object] = {}

                def _cb() -> bool:
                    try:
                        box["res"] = fn()
                    except Exception as exc:
                        box["err"] = exc
                    finally:
                        done.set()
                    return False

                GLib.idle_add(_cb)
                done.wait(timeout=10.0)
                if "err" in box:
                    raise box["err"]  # type: ignore[misc]
                return box.get("res")

            session = McpSession(
                canvas=self.canvas,
                app=self.app,
                on_mutated=lambda: GLib.idle_add(lambda: (getattr(self.app, "_refresh_sidebar_layers", lambda: None)(), False)[1]),
            )
            mcp_srv = build_mcp_server(session, read_only=False, executor=_exec_on_main)
            http_srv = LocalMcpHttpServer(mcp_srv, host="127.0.0.1", port=port, auth_token="")
            http_srv.start()

            url = f"http://127.0.0.1:{http_srv.port}/mcp"
            events: list[dict[str, object]] = []
            t0 = _time.monotonic()

            def _rpc(req_id: int, method: str, params: dict[str, object]) -> dict[str, object]:
                body = {"jsonrpc": "2.0", "id": req_id, "method": method, "params": params}
                data = _json.dumps(body).encode("utf-8")
                req = urllib.request.Request(
                    url,
                    data=data,
                    headers={"Content-Type": "application/json", "Accept": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=10.0) as resp:
                    raw = resp.read().decode("utf-8")
                    return _json.loads(raw)

            def _worker() -> None:
                try:
                    _time.sleep(0.8)
                    calls = [
                        (
                            1,
                            "initialize",
                            {
                                "protocolVersion": "2024-11-05",
                                "clientInfo": {"name": "estisketch-demo-client", "version": "1.0"},
                                "capabilities": {},
                            },
                            "Connected to EstiSketch Live MCP",
                        ),
                        (2, "tools/call", {"name": "get_project_summary", "arguments": {}}, "Query live project summary"),
                        (
                            3,
                            "tools/call",
                            {
                                "name": "add_fixture",
                                "arguments": {"symbol_type": "dining_table_round", "position": [228.0, 118.0], "unit": "in"},
                            },
                            "Place dining table via MCP",
                        ),
                        (
                            4,
                            "tools/call",
                            {
                                "name": "add_text",
                                "arguments": {
                                    "position": [28.0, 298.0],
                                    "content": "MCP Live Update",
                                    "font_size": 14.0,
                                    "unit": "in",
                                },
                            },
                            "Add annotation label via MCP",
                        ),
                        (5, "tools/call", {"name": "run_layout_checks", "arguments": {}}, "Verify architectural layout"),
                    ]
                    for req_id, method, params, label in calls:
                        ts = round(_time.monotonic() - t0, 3)
                        try:
                            resp = _rpc(req_id, method, params)
                        except Exception as exc:
                            resp = {"error": str(exc)}
                        events.append(
                            {
                                "elapsed_sec": ts,
                                "label": label,
                                "method": method,
                                "request": {"method": method, "params": params},
                                "response": resp,
                            }
                        )
                        if method != "initialize":
                            def _refresh_views() -> bool:
                                try:
                                    if hasattr(self.canvas, "queue_draw"):
                                        self.canvas.queue_draw()
                                    if self.viewport_3d is not None:
                                        if hasattr(self.viewport_3d, "sync_from_canvas"):
                                            self.viewport_3d.sync_from_canvas()
                                        elif hasattr(self.viewport_3d, "mark_dirty"):
                                            self.viewport_3d.mark_dirty()
                                        elif hasattr(self.viewport_3d, "refresh_scene"):
                                            self.viewport_3d.refresh_scene()
                                        if hasattr(self.viewport_3d, "queue_draw"):
                                            self.viewport_3d.queue_draw()
                                except Exception:
                                    pass
                                return False

                            GLib.idle_add(_refresh_views)
                        _time.sleep(0.5 if method == "initialize" else 2.2)

                    if str(log_path):
                        log_path.parent.mkdir(parents=True, exist_ok=True)
                        log_path.write_text(
                            _json.dumps({"endpoint": url, "events": events}, indent=2),
                            encoding="utf-8",
                        )
                finally:
                    try:
                        http_srv.stop()
                    except Exception:
                        pass
                    GLib.idle_add(lambda: (self._finish_ui_step(), False)[1])

            threading.Thread(target=_worker, daemon=True).start()
            return

        if kind == "ui_set_spin":
            widget = self._resolve_ui_widget(str(payload.get("target", "")))
            actor.set_spin_value(
                widget,
                float(payload.get("value", 0.0)),
                move_duration=float(payload.get("move_duration", 0.34)),
                hold_ms=int(payload.get("hold_ms", 160)),
                on_done=self._finish_ui_step,
            )
            return

        if kind == "ui_edit_selected_property":
            obj_type = str(payload.get("object_type", "room"))
            dock = getattr(self.app, "properties_dock", None)
            self._set_properties_dock_visible(True)
            item = None
            idx = int(payload.get("index", -1))
            if obj_type == "room":
                rooms = list(getattr(self.canvas, "rooms", []) or [])
                room_name = str(payload.get("room_name", "") or "").strip().lower()
                if room_name:
                    for rm in rooms:
                        if room_name in str(getattr(rm, "name", "") or "").lower():
                            item = {"type": "room", "object": rm}
                            break
                if item is None and rooms and (-len(rooms) <= idx < len(rooms)):
                    item = {"type": "room", "object": rooms[idx]}
            elif obj_type == "fixture":
                fixtures = list(getattr(self.canvas, "fixtures", []) or [])
                if "point" in payload and fixtures:
                    px, py = float(payload["point"][0]), float(payload["point"][1])
                    sym_hint = str(payload.get("symbol", "") or "").strip()
                    cands = [f for f in fixtures if not sym_hint or getattr(f, "symbol_type", "") == sym_hint] or fixtures
                    best_f = min(cands, key=lambda f: math.hypot(float(getattr(f, "x", 0.0)) - px, float(getattr(f, "y", 0.0)) - py))
                    item = {"type": "fixture", "object": best_f}
                elif fixtures and (-len(fixtures) <= idx < len(fixtures)):
                    item = {"type": "fixture", "object": fixtures[idx]}
            elif obj_type == "text":
                texts = list(getattr(self.canvas, "texts", []) or [])
                if texts:
                    item = {"type": "text", "object": texts[-1]}
            elif obj_type == "leader_callout":
                leaders = list(getattr(self.canvas, "leader_callouts", []) or [])
                if leaders:
                    item = {"type": "leader_callout", "object": leaders[-1]}
            elif obj_type in ("door", "window"):
                pt = tuple(float(v) for v in payload.get("point", (0.0, 0.0)))
                found = self._find_opening_on_canvas(obj_type, pt)
                if found is not None:
                    item = {"type": obj_type, "object": found}
            elif obj_type == "stair":
                stairs = list(getattr(self.canvas, "stairs", []) or [])
                if stairs and (-len(stairs) <= idx < len(stairs)):
                    item = {"type": "stair", "object": stairs[idx]}
            elif obj_type == "railing":
                rails = list(getattr(self.canvas, "railings", []) or [])
                if rails and (-len(rails) <= idx < len(rails)):
                    item = {"type": "railing", "object": rails[idx]}
            elif obj_type == "column":
                cols = list(getattr(self.canvas, "columns", []) or [])
                if cols and (-len(cols) <= idx < len(cols)):
                    item = {"type": "column", "object": cols[idx]}
            elif obj_type == "beam":
                beams = list(getattr(self.canvas, "beams", []) or [])
                if beams and (-len(beams) <= idx < len(beams)):
                    item = {"type": "beam", "object": beams[idx]}
            elif obj_type == "roof":
                roofs = list(getattr(self.canvas, "roofs", []) or [])
                if roofs and (-len(roofs) <= idx < len(roofs)):
                    item = {"type": "roof", "object": roofs[idx]}
            elif obj_type == "roof_line":
                roofs = list(getattr(self.canvas, "roofs", []) or [])
                if roofs:
                    roof = roofs[0]
                    lines = list(getattr(roof, "manual_lines", []) or [])
                    if lines and (-len(lines) <= idx < len(lines)):
                        item = {"type": "roof_line", "object": lines[idx], "roof": roof}
            elif obj_type == "floor_opening":
                fos = list(getattr(self.canvas, "floor_openings", []) or [])
                if fos and (-len(fos) <= idx < len(fos)):
                    item = {"type": "floor_opening", "object": fos[idx]}

            if item is not None:
                self._select_items_for_properties([item])

            if dock is None or item is None:
                self._finish_ui_step()
                return

            page_key = "roof" if obj_type == "roof_line" else obj_type
            page = getattr(dock, f"{page_key}_page", None)

            # Type text into the corresponding PropertiesDock entry/TextView
            field_text = payload.get("text")
            if field_text is not None:
                entry = None
                if obj_type == "room":
                    entry = getattr(getattr(dock, "room_page", None), "name_entry", None)
                elif obj_type == "text":
                    entry = getattr(getattr(dock, "text_page", None), "content_entry", None)
                elif obj_type == "leader_callout":
                    entry = getattr(getattr(dock, "leader_page", None), "text_view", None)
                if entry is not None:
                    actor.type_into_entry(
                        entry,
                        str(field_text),
                        ms_per_char=int(payload.get("ms_per_char", 55)),
                        clear_first=True,
                        activate=False,
                        move_duration=0.35,
                        on_done=self._finish_ui_step,
                    )
                    return

            # Set SpinButton value
            spin_field = payload.get("spin_field")
            if spin_field is not None and page is not None:
                spin = getattr(page, str(spin_field), None) or getattr(page, f"{spin_field}_spin", None)
                if spin is not None:
                    actor.set_spin_value(
                        spin,
                        float(payload.get("spin_value", 0.0)),
                        hold_ms=int(payload.get("hold_ms", 180)),
                        move_duration=0.34,
                        on_done=self._finish_ui_step,
                    )
                    return

            # Toggle CheckButton
            check_field = payload.get("check_field")
            if check_field is not None and page is not None:
                chk = getattr(page, str(check_field), None)
                if chk is not None:
                    desired = payload.get("check_active")
                    should_click = desired is None or (bool(chk.get_active()) != bool(desired))
                    if should_click:
                        actor.click_widget(
                            chk,
                            move_duration=0.34,
                            hold_ms=160,
                            on_done=self._finish_ui_step,
                        )
                    else:
                        actor.move_to_widget(chk, duration_sec=0.30, on_done=self._finish_ui_step)
                    return

            # Click Button on property page (by attribute name or visible label)
            button_field = payload.get("button_field")
            button_label = payload.get("button_label")
            if (button_field is not None or button_label is not None) and page is not None:
                btn = getattr(page, str(button_field), None) if button_field is not None else None
                if btn is None and button_label:
                    from .ui_actor import _extract_widget_label

                    needle = str(button_label).strip().lower()
                    for w in iter_widget_tree(page):
                        if type(w).__name__ in ("Button", "ToggleButton"):
                            lbl = _extract_widget_label(w).strip().lower()
                            if needle in lbl:
                                btn = w
                                break
                if btn is not None:
                    actor.click_widget(
                        btn,
                        move_duration=0.34,
                        hold_ms=160,
                        on_done=self._finish_ui_step,
                    )
                    return

            # Or select dropdown value (door/window presets, stair type/turn, railing style, etc.)
            dd_val = payload.get("dropdown_selection")
            dd_field = str(payload.get("dropdown_field", "width"))
            if dd_val is not None and page is not None:
                combo = getattr(page, dd_field, None) or getattr(page, f"{dd_field}_combo", None)
                if combo is not None:
                    actor.select_dropdown_item(
                        combo,
                        str(dd_val),
                        hold_open_ms=int(payload.get("hold_open_ms", 520)),
                        move_duration=0.35,
                        on_done=self._finish_ui_step,
                    )
                    return

            self._finish_ui_step()
            return

        self._finish_ui_step()


def _copy_opening_properties(src: Any, dst: Any) -> None:
    if isinstance(src, Door):
        dst.door_type = src.door_type
        dst.swing = src.swing
        dst.orientation = src.orientation
    elif isinstance(src, Window):
        dst.window_type = src.window_type
    dst.width = float(src.width)
    dst.height = float(src.height)
    dst.visible = bool(getattr(src, "visible", True))
    dst.locked = bool(getattr(src, "locked", False))
    dst.custom_name = getattr(src, "custom_name", "") or ""
    dst.comment = getattr(src, "comment", "") or ""


def _copy_stair_properties(
    src: Stair,
    dst: Stair,
    level_map: dict[str, str],
    layer_map: dict[str, str],
) -> None:
    dst.start_point = tuple(src.start_point)
    dst.direction_angle = float(src.direction_angle)
    dst.stair_type = src.stair_type
    dst.width = float(src.width)
    dst.num_steps = int(src.num_steps)
    dst.riser_height = float(src.riser_height)
    dst.tread_depth = float(src.tread_depth)
    dst.total_rise = float(src.total_rise)
    dst.total_run = float(src.total_run)
    dst.start_level_id = level_map.get(src.start_level_id, src.start_level_id)
    dst.end_level_id = level_map.get(src.end_level_id, src.end_level_id)
    dst.has_opening_railing = bool(src.has_opening_railing)
    dst.rail_height = float(getattr(src, "rail_height", 36.0))
    dst.layer_id = layer_map.get(src.layer_id, dst.layer_id)
    dst.visible = bool(getattr(src, "visible", True))
    dst.locked = bool(getattr(src, "locked", False))
    dst.custom_name = getattr(src, "custom_name", "") or ""
    dst.comment = getattr(src, "comment", "") or ""


def _place_level_annotations(
    canvas: Any,
    payload: dict[str, Any],
    layer_map: dict[str, str],
    level_map: dict[str, str],
) -> None:
    """Copy floor openings, dimension chains, callouts, texts, and assets onto ``canvas``."""
    for fo in payload.get("floor_openings", ()):
        cloned = copy.deepcopy(fo)
        cloned.identifier = canvas.generate_identifier("opening", canvas.existing_ids)
        canvas.existing_ids.append(cloned.identifier)
        cloned.layer_id = layer_map.get(fo.layer_id, canvas.active_layer_id)
        canvas.floor_openings.append(cloned)

    for dc in payload.get("dimension_chains", ()):
        cloned = copy.deepcopy(dc)
        cloned.identifier = canvas.generate_identifier("dim_chain", canvas.existing_ids)
        canvas.existing_ids.append(cloned.identifier)
        cloned.layer_id = layer_map.get(dc.layer_id, canvas.active_layer_id)
        canvas.dimension_chains.append(cloned)

    for dm in payload.get("dimensions", ()):
        cloned = copy.deepcopy(dm)
        cloned.identifier = canvas.generate_identifier("dimension", canvas.existing_ids)
        canvas.existing_ids.append(cloned.identifier)
        cloned.layer_id = layer_map.get(dm.layer_id, canvas.active_layer_id)
        canvas.dimensions.append(cloned)

    for lc in payload.get("leader_callouts", ()):
        cloned = copy.deepcopy(lc)
        cloned.identifier = canvas.generate_identifier("leader", canvas.existing_ids)
        canvas.existing_ids.append(cloned.identifier)
        cloned.layer_id = layer_map.get(lc.layer_id, canvas.active_layer_id)
        canvas.leader_callouts.append(cloned)

    for tx in payload.get("texts", ()):
        cloned = copy.deepcopy(tx)
        cloned.identifier = canvas.generate_identifier("text", canvas.existing_ids)
        canvas.existing_ids.append(cloned.identifier)
        cloned.layer_id = layer_map.get(tx.layer_id, canvas.active_layer_id)
        canvas.texts.append(cloned)

    polys = payload.get("polylines", ())
    if polys:
        p_group: list[Polyline] = []
        for pl in polys:
            cloned = copy.deepcopy(pl)
            cloned.identifier = canvas.generate_identifier("polyline", canvas.existing_ids)
            canvas.existing_ids.append(cloned.identifier)
            cloned.layer_id = layer_map.get(pl.layer_id, canvas.active_layer_id)
            p_group.append(cloned)
        canvas.polyline_sets.append(p_group)

    for c in payload.get("circles", ()):
        cloned = copy.deepcopy(c)
        cloned.identifier = canvas.generate_identifier("circle", canvas.existing_ids)
        canvas.existing_ids.append(cloned.identifier)
        cloned.layer_id = layer_map.get(c.layer_id, canvas.active_layer_id)
        canvas.circles.append(cloned)

    for a in payload.get("arcs", ()):
        cloned = copy.deepcopy(a)
        cloned.identifier = canvas.generate_identifier("arc", canvas.existing_ids)
        canvas.existing_ids.append(cloned.identifier)
        cloned.layer_id = layer_map.get(a.layer_id, canvas.active_layer_id)
        canvas.arcs.append(cloned)

    for ca in payload.get("custom_assets", ()):
        cloned = copy.deepcopy(ca)
        cloned.identifier = canvas.generate_identifier("asset", canvas.existing_ids)
        canvas.existing_ids.append(cloned.identifier)
        cloned.layer_id = layer_map.get(ca.layer_id, canvas.active_layer_id)
        cloned.level_id = level_map.get(ca.level_id, ca.level_id)
        canvas.custom_assets.append(cloned)

    if payload.get("floor_openings"):
        sync_stair_holes(canvas)


def _generate_roof_for_demo(
    canvas: Any,
    src_roof: Roof,
    wall_map: dict[str, tuple[Wall, bool]],
    room_map: dict[str, Room],
    layer_map: dict[str, str],
) -> Roof | None:
    """Generate a live roof using EstiSketch's native roof solver and events."""
    live_roof: Roof | None = None
    if getattr(src_roof, "edges", None):
        markings = canvas.get_walls_marked_for_roof()
        markings.clear()
        for edge in src_roof.edges:
            entry = wall_map.get(edge.wall_identifier)
            if entry is not None:
                markings[entry[0].identifier] = edge.edge_type
        live_roof = canvas.generate_roof_from_marked_walls(
            pitch_rise=src_roof.pitch_rise,
            pitch_run=src_roof.pitch_run,
            overhang=float(src_roof.overhang),
            material=src_roof.material,
        )
    elif getattr(src_roof, "roof_type", "") == "shed" and getattr(
        src_roof, "source_room_id", ""
    ):
        live_room = room_map.get(src_roof.source_room_id)
        if live_room is not None and hasattr(canvas, "generate_shed_roof_from_room"):
            live_roof = canvas.generate_shed_roof_from_room(
                live_room,
                pitch_rise=float(src_roof.pitch_rise),
                pitch_run=float(src_roof.pitch_run),
                overhang=float(src_roof.overhang),
                material=src_roof.material,
                eave_height=src_roof.eave_height,
                eave_edge_index=int(getattr(src_roof, "shed_eave_edge_index", 0) or 0),
            )

    if live_roof is None:
        cloned = copy.deepcopy(src_roof)
        cloned.identifier = canvas.generate_identifier("roof", canvas.existing_ids)
        canvas.existing_ids.append(cloned.identifier)
        cloned.layer_id = layer_map.get(src_roof.layer_id, canvas.active_layer_id)
        cloned.edges = [
            RoofEdge(
                wall_identifier=(
                    wall_map[e.wall_identifier][0].identifier
                    if e.wall_identifier in wall_map
                    else e.wall_identifier
                ),
                edge_type=e.edge_type,
                pitch_rise=e.pitch_rise,
            )
            for e in getattr(src_roof, "edges", [])
        ]
        if getattr(src_roof, "source_room_id", "") in room_map:
            cloned.source_room_id = room_map[src_roof.source_room_id].identifier
        canvas.roofs.append(cloned)
        if hasattr(canvas, "solve_active_roof"):
            canvas.solve_active_roof(cloned)
        canvas.clear_roof_markings()
        live_roof = cloned

    if live_roof is not None:
        live_roof.material = src_roof.material
        live_roof.custom_name = getattr(src_roof, "custom_name", "") or ""
        live_roof.comment = getattr(src_roof, "comment", "") or ""
        canvas.emit("content-changed")
        canvas.queue_draw()
    return live_roof

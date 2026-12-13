"""Trade-focused YouTube walkthrough scenario registry for EstiSketch Pro."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from .pro_helpers import wait_for_voiceover_beat
from .replay import DemoChoreography, DemoProjectSnapshot, DemoReplayConfig, DemoStep

VALID_STEP_KINDS: frozenset[str] = frozenset(
    {
        # Existing 3-act promo replay step kinds
        "select_tool",
        "switch_level",
        "move_cursor",
        "wall_start",
        "wall_segment",
        "wall_finish_chain",
        "configure_walls",
        "place_opening",
        "configure_opening",
        "place_room",
        "configure_room",
        "place_stair",
        "configure_stair",
        "place_fixture",
        "configure_fixture",
        "place_annotations",
        "mark_roof_edge",
        "generate_roof",
        "finalize_2d",
        "pause",
        "enter_3d",
        "orbit_3d",
        "toggle_roofs_3d",
        "dollhouse_slice_3d",
        "open_file_menu",
        "open_glb_dialog",
        "close_glb_dialog",
        "hero_hold",
        # Pro walkthrough step kinds
        "voiceover_beat",
        "load_plan",
        "set_view_mode",
        "camera_zoom_to",
        "modify_canvas_element",
        "pro_sync_plan_tags",
        "pro_open_dialog",
        "pro_interact_dialog",
        "pro_close_dialog",
        "pro_export_file",
    }
)


@dataclass(frozen=True)
class DemoScenario:
    """Registered automated walkthrough or modular sub-clip preset."""

    scenario_id: str
    title: str
    category: str
    description: str
    plan_rel_path: str
    requires_pro: bool = True
    parent_scenario_id: str | None = None
    clip_label: str = "Full Episode"
    default_target_sec: float = 0.0
    builder: Callable[[DemoProjectSnapshot, DemoReplayConfig], DemoChoreography] | None = None


SCENARIO_REGISTRY: dict[str, DemoScenario] = {}


def register_scenario(scenario: DemoScenario) -> DemoScenario:
    """Register a walkthrough scenario or modular sub-clip in ``SCENARIO_REGISTRY``."""
    if not scenario.scenario_id:
        raise ValueError("scenario_id must not be empty")
    if scenario.builder is None:
        raise ValueError(f"Scenario '{scenario.scenario_id}' must provide a builder")
    SCENARIO_REGISTRY[scenario.scenario_id] = scenario
    return scenario


def get_scenario(scenario_id: str) -> DemoScenario:
    """Return the registered ``DemoScenario`` for ``scenario_id``."""
    if scenario_id not in SCENARIO_REGISTRY:
        raise KeyError(f"Unknown demo scenario: '{scenario_id}'")
    return SCENARIO_REGISTRY[scenario_id]


def list_scenarios(
    *,
    category: str | None = None,
    include_subclips: bool = False,
    pro_available: bool | None = None,
) -> list[DemoScenario]:
    """Return registered scenarios filtered by category, sub-clip flag, and Pro status."""
    items: list[DemoScenario] = []
    for sc in SCENARIO_REGISTRY.values():
        if category is not None and sc.category != category:
            continue
        if not include_subclips and sc.parent_scenario_id is not None:
            continue
        if pro_available is False and sc.requires_pro:
            continue
        items.append(sc)
    return items


def list_pro_walkthrough_scenarios(*, include_subclips: bool = False) -> list[DemoScenario]:
    """Return all registered Pro Walkthrough scenarios (optionally including sub-clips)."""
    return list_scenarios(category="pro_walkthrough", include_subclips=include_subclips)


def validate_scenario_steps(choreography: DemoChoreography) -> list[str]:
    """Validate step kinds, durations, acts, and required payload fields."""
    errors: list[str] = []
    if not choreography.steps:
        return ["Choreography contains no steps"]

    for idx, step in enumerate(choreography.steps):
        if step.act < 1:
            errors.append(f"Step {idx} ({step.kind}) has invalid act={step.act}")
        if step.duration <= 0.0:
            errors.append(f"Step {idx} ({step.kind}) has non-positive duration={step.duration}")
        if step.kind not in VALID_STEP_KINDS:
            errors.append(f"Step {idx} has unknown kind='{step.kind}'")
            continue

        payload = step.payload or {}
        if step.kind == "voiceover_beat" and not str(payload.get("cue_label", "")).strip():
            errors.append(f"Step {idx} (voiceover_beat) missing cue_label")
        elif step.kind in ("pro_open_dialog", "pro_interact_dialog", "pro_close_dialog"):
            if not str(payload.get("dialog", "")).strip():
                errors.append(f"Step {idx} ({step.kind}) missing dialog key")
            if step.kind == "pro_interact_dialog" and not isinstance(payload.get("actions"), list):
                errors.append(f"Step {idx} (pro_interact_dialog) missing actions list")
        elif step.kind == "modify_canvas_element" and not str(payload.get("op", "")).strip():
            errors.append(f"Step {idx} (modify_canvas_element) missing op")
        elif step.kind == "set_view_mode" and str(payload.get("mode", "")).lower() not in (
            "2d",
            "split",
            "3d",
        ):
            errors.append(f"Step {idx} (set_view_mode) invalid mode={payload.get('mode')!r}")
        elif step.kind == "pro_export_file" and not str(payload.get("format", "")).strip():
            errors.append(f"Step {idx} (pro_export_file) missing format")
    return errors


_FIXED_STEP_KINDS: frozenset[str] = frozenset(
    {
        "load_plan",
        "set_view_mode",
        "pro_sync_plan_tags",
        "pro_open_dialog",
        "pro_close_dialog",
        "pro_export_file",
    }
)


def resolve_scenario_target_sec(
    scenario_id: str,
    default_sec: float,
    config: DemoReplayConfig | None,
) -> float:
    """Resolve effective target duration in seconds for ``scenario_id``."""
    target = float(default_sec)
    if config is not None:
        explicit = getattr(config, "scenario_target_sec", None)
        if explicit is not None and float(explicit) > 0.0:
            target = float(explicit)
        else:
            per_ep = getattr(config, "episode_target_durations", None) or {}
            if scenario_id in per_ep and float(per_ep[scenario_id]) > 0.0:
                target = float(per_ep[scenario_id])
    return max(5.0, target)


def rescale_scenario_steps(
    steps: list[DemoStep],
    target_total_sec: float,
    *,
    min_step: float = 0.05,
) -> list[DemoStep]:
    """Scale scenario steps proportionally by phase while keeping open/close steps snappy."""
    if not steps:
        return steps
    target = max(min_step * len(steps), float(target_total_sec))
    raw_total = sum(max(1e-6, float(s.duration)) for s in steps)
    if raw_total <= 0.0:
        return steps

    groups: list[list[DemoStep]] = []
    for step in steps:
        key = (step.act, step.phase)
        if not groups or (groups[-1][0].act, groups[-1][0].phase) != key:
            groups.append([step])
        else:
            groups[-1].append(step)

    for grp in groups:
        grp_raw = sum(max(1e-6, float(s.duration)) for s in grp)
        grp_target = target * (grp_raw / raw_total)
        fixed = [s for s in grp if s.kind in _FIXED_STEP_KINDS]
        flex = [s for s in grp if s.kind not in _FIXED_STEP_KINDS]
        fixed_caps = [min(float(s.duration), 1.2) for s in fixed]
        fixed_sum = sum(fixed_caps)

        if flex and fixed_sum < grp_target - min_step * len(flex):
            for s, cap in zip(fixed, fixed_caps):
                s.duration = max(min_step, cap)
            flex_budget = grp_target - sum(s.duration for s in fixed)
            flex_raw = sum(max(1e-6, float(s.duration)) for s in flex)
            for s in flex:
                s.duration = max(min_step, flex_budget * (float(s.duration) / flex_raw))
        else:
            for s in grp:
                s.duration = max(min_step, grp_target * (float(s.duration) / grp_raw))

    cur_sum = sum(s.duration for s in steps)
    if cur_sum > 0.0:
        renorm = target / cur_sum
        for s in steps:
            s.duration *= renorm
    return steps


def _choreography_from_steps(
    snapshot: DemoProjectSnapshot,
    steps: list[DemoStep],
    *,
    target_total_sec: float | None = None,
) -> DemoChoreography:
    if target_total_sec is not None and target_total_sec > 0.0:
        rescale_scenario_steps(steps, target_total_sec)
    act1 = sum(s.duration for s in steps if s.act == 1)
    act2 = sum(s.duration for s in steps if s.act == 2)
    act3 = sum(s.duration for s in steps if s.act == 3)
    return DemoChoreography(
        snapshot=snapshot,
        steps=steps,
        act1_duration=act1,
        act2_duration=act2,
        act3_duration=act3,
    )


# ---------------------------------------------------------------------------
# Episode 1: Framing & Material Takeoff Walkthrough (default 9:00 = 540s)
# ---------------------------------------------------------------------------

def _ep01_phase1_split_orbit() -> list[DemoStep]:
    phase = "Split 2D/3D Overview & Roof/Garage Orbit"
    return [
        DemoStep(act=1, phase=phase, kind="load_plan", duration=0.8, payload={"fit": True}),
        wait_for_voiceover_beat(
            4.2,
            "0:00 — Open 2-story 3-bed house with attached garage in Split 2D/3D",
            act=1,
            phase=phase,
        ),
        DemoStep(act=1, phase=phase, kind="set_view_mode", duration=0.5, payload={"mode": "split"}),
        DemoStep(
            act=1,
            phase=phase,
            kind="enter_3d",
            duration=0.8,
            payload={"time_of_day": 14.0, "keep_view_mode": True},
        ),
        DemoStep(
            act=1,
            phase=phase,
            kind="orbit_3d",
            duration=18.0,
            payload={
                "orbit_dx": 180.0,
                "orbit_dy": -14.0,
                "zoom_delta": 0.4,
                "sun_start": 14.0,
                "sun_end": 15.0,
                "hud": "Split 2D/3D — Roof Framing & Garage Tie-In",
            },
        ),
        wait_for_voiceover_beat(
            4.0,
            "Inspect roof framing, garage tie-in & second-story plate heights",
            act=1,
            phase=phase,
        ),
        DemoStep(
            act=1,
            phase=phase,
            kind="orbit_3d",
            duration=16.2,
            payload={
                "orbit_dx": 140.0,
                "orbit_dy": 18.0,
                "zoom_delta": -0.2,
                "sun_start": 15.0,
                "sun_end": 14.2,
                "hud": "Second-Story Plate Heights & Real 3D Wall Geometry",
            },
        ),
        DemoStep(act=1, phase=phase, kind="set_view_mode", duration=0.5, payload={"mode": "2d"}),
    ]


def _ep01_phase2_assemblies(*, include_load: bool = False) -> list[DemoStep]:
    phase = "Wall Assemblies — 2x4 to 2x6 16\" O.C."
    steps: list[DemoStep] = []
    if include_load:
        steps.append(
            DemoStep(act=1, phase=phase, kind="load_plan", duration=0.6, payload={"fit": True})
        )
    steps.extend(
        [
            DemoStep(
                act=1,
                phase=phase,
                kind="pro_open_dialog",
                duration=0.8,
                payload={"dialog": "assemblies"},
            ),
            wait_for_voiceover_beat(
                6.0,
                "0:45 — Assign exterior wall assemblies without redrawing",
                act=1,
                phase=phase,
            ),
            DemoStep(
                act=1,
                phase=phase,
                kind="pro_interact_dialog",
                duration=16.0,
                payload={
                    "dialog": "assemblies",
                    "actions": [
                        {"action": "switch_tab", "tab": "Wall Assemblies"},
                        {"action": "select_listbox_row", "text": "2x4"},
                    ],
                },
            ),
            wait_for_voiceover_beat(
                18.0,
                "Keep interior partitions at 2x4; switch exterior shell to 2x6 16\" O.C.",
                act=1,
                phase=phase,
            ),
            DemoStep(
                act=1,
                phase=phase,
                kind="pro_interact_dialog",
                duration=26.0,
                payload={
                    "dialog": "assemblies",
                    "actions": [
                        {"action": "select_listbox_row", "text": "2x6 Exterior R-21"},
                        {"action": "set_spin_button", "label": "Stud Spacing", "value": 16.0},
                        {"action": "click_button", "label": "Apply Exterior"},
                    ],
                },
            ),
            wait_for_voiceover_beat(
                22.7,
                "OSB sheathing & housewrap applied across exterior walls automatically",
                act=1,
                phase=phase,
            ),
            DemoStep(
                act=1,
                phase=phase,
                kind="pro_close_dialog",
                duration=0.5,
                payload={"dialog": "assemblies"},
            ),
        ]
    )
    return steps


def _ep01_phase3_takeoff_trades(*, include_load: bool = False) -> list[DemoStep]:
    phase = "Material Takeoff — Trade Breakdown"
    steps: list[DemoStep] = []
    if include_load:
        steps.append(
            DemoStep(act=2, phase=phase, kind="load_plan", duration=0.6, payload={"fit": True})
        )
    steps.extend(
        [
            DemoStep(
                act=2,
                phase=phase,
                kind="pro_open_dialog",
                duration=0.8,
                payload={"dialog": "takeoff"},
            ),
            wait_for_voiceover_beat(
                8.0,
                "2:15 — Launch Material Takeoff broken down by trade",
                act=2,
                phase=phase,
            ),
            DemoStep(
                act=2,
                phase=phase,
                kind="pro_interact_dialog",
                duration=18.0,
                payload={
                    "dialog": "takeoff",
                    "actions": [
                        {"action": "switch_tab", "tab": "Takeoff Table"},
                        {"action": "set_dropdown", "label": "Trade:", "selection": "Foundation"},
                        {"action": "scroll", "fraction": 0.35},
                    ],
                },
            ),
            DemoStep(
                act=2,
                phase=phase,
                kind="pro_interact_dialog",
                duration=18.0,
                payload={
                    "dialog": "takeoff",
                    "actions": [
                        {"action": "set_dropdown", "label": "Trade:", "selection": "Floor Framing"},
                        {"action": "scroll", "fraction": 0.45},
                    ],
                },
            ),
            DemoStep(
                act=2,
                phase=phase,
                kind="pro_interact_dialog",
                duration=22.0,
                payload={
                    "dialog": "takeoff",
                    "actions": [
                        {"action": "set_dropdown", "label": "Trade:", "selection": "Framing"},
                        {"action": "scroll", "fraction": 0.55},
                    ],
                },
            ),
            DemoStep(
                act=2,
                phase=phase,
                kind="pro_interact_dialog",
                duration=20.0,
                payload={
                    "dialog": "takeoff",
                    "actions": [
                        {"action": "set_dropdown", "label": "Trade:", "selection": "Roof Framing"},
                        {"action": "set_dropdown", "label": "Trade:", "selection": "Exterior"},
                        {"action": "scroll", "fraction": 0.40},
                    ],
                },
            ),
            DemoStep(
                act=2,
                phase=phase,
                kind="pro_interact_dialog",
                duration=20.0,
                payload={
                    "dialog": "takeoff",
                    "actions": [
                        {"action": "set_dropdown", "label": "Trade:", "selection": "Interior"},
                        {"action": "set_dropdown", "label": "Trade:", "selection": "All Trades"},
                        {"action": "scroll", "fraction": 0.25},
                    ],
                },
            ),
            DemoStep(
                act=2,
                phase=phase,
                kind="pro_interact_dialog",
                duration=16.0,
                payload={
                    "dialog": "takeoff",
                    "actions": [
                        {"action": "switch_tab", "tab": "Scope & Exclusions"},
                        {"action": "scroll", "fraction": 0.30},
                        {"action": "switch_tab", "tab": "Takeoff Table"},
                    ],
                },
            ),
            wait_for_voiceover_beat(
                12.2,
                "Auto-deduct rough openings; tally king studs, jack studs & headers",
                act=2,
                phase=phase,
            ),
        ]
    )
    return steps


def _ep01_phase4_assumptions_lumber(*, reopen_takeoff: bool = False) -> list[DemoStep]:
    phase = "Takeoff Assumptions & Lumber Optimization"
    steps: list[DemoStep] = []
    if reopen_takeoff:
        steps.append(
            DemoStep(
                act=2,
                phase=phase,
                kind="pro_open_dialog",
                duration=0.8,
                payload={"dialog": "takeoff"},
            )
        )
    steps.extend(
        [
            wait_for_voiceover_beat(
                8.0,
                "4:30 — Open Takeoff Assumptions & Lumber Optimization",
                act=2,
                phase=phase,
            ),
            DemoStep(
                act=2,
                phase=phase,
                kind="pro_interact_dialog",
                duration=36.0,
                payload={
                    "dialog": "takeoff",
                    "actions": [
                        {"action": "switch_tab", "tab": "Assumptions"},
                        {"action": "set_entry", "label": "plate_stock_ft", "text": "8"},
                        {"action": "set_entry", "label": "plate_stock_ft", "text": "10"},
                        {"action": "set_entry", "label": "plate_stock_ft", "text": "12"},
                        {"action": "set_entry", "label": "lumber_stock_ft", "text": "16"},
                    ],
                },
            ),
            DemoStep(
                act=2,
                phase=phase,
                kind="pro_interact_dialog",
                duration=24.0,
                payload={
                    "dialog": "takeoff",
                    "actions": [
                        {"action": "set_entry", "label": "corner_studs", "text": "3"},
                        {"action": "set_entry", "label": "sheathing_waste_pct", "text": "8"},
                        {"action": "set_entry", "label": "drywall_waste_pct", "text": "10"},
                    ],
                },
            ),
            DemoStep(
                act=2,
                phase=phase,
                kind="pro_interact_dialog",
                duration=30.0,
                payload={
                    "dialog": "takeoff",
                    "actions": [
                        {"action": "switch_tab", "tab": "Cut List & Waste"},
                        {
                            "action": "set_check_button",
                            "label": "Optimize stock lengths",
                            "active": True,
                        },
                        {"action": "click_button", "label": "Recalculate"},
                        {"action": "scroll", "fraction": 0.40},
                    ],
                },
            ),
            wait_for_voiceover_beat(
                21.5,
                "Convert raw plate & header LF into purchasable 8'-16' stick counts",
                act=2,
                phase=phase,
            ),
            DemoStep(
                act=2,
                phase=phase,
                kind="pro_close_dialog",
                duration=0.5,
                payload={"dialog": "takeoff"},
            ),
        ]
    )
    return steps


def _ep01_phase5_window_recalc(*, include_load: bool = False) -> list[DemoStep]:
    phase = "Live 2D Window Resize & Takeoff Refresh"
    steps: list[DemoStep] = []
    if include_load:
        steps.append(
            DemoStep(act=3, phase=phase, kind="load_plan", duration=0.6, payload={"fit": True})
        )
    steps.extend(
        [
            DemoStep(
                act=3,
                phase=phase,
                kind="camera_zoom_to",
                duration=2.5,
                payload={"target": "rear_living_window"},
            ),
            wait_for_voiceover_beat(
                10.0,
                "6:30 — Widen rear living room window from 3-0 to 6-0 slider",
                act=3,
                phase=phase,
            ),
            DemoStep(
                act=3,
                phase=phase,
                kind="modify_canvas_element",
                duration=6.0,
                payload={
                    "op": "widen_window",
                    "delta_width": 24.0,
                    "window_type": "sliding",
                },
            ),
            wait_for_voiceover_beat(
                14.0,
                "Return to Material Takeoff and refresh live calculations",
                act=3,
                phase=phase,
            ),
            DemoStep(
                act=3,
                phase=phase,
                kind="pro_open_dialog",
                duration=0.8,
                payload={"dialog": "takeoff"},
            ),
            DemoStep(
                act=3,
                phase=phase,
                kind="pro_interact_dialog",
                duration=26.0,
                payload={
                    "dialog": "takeoff",
                    "actions": [
                        {"action": "click_button", "label": "Recalculate"},
                        {"action": "set_dropdown", "label": "Trade:", "selection": "Framing"},
                        {"action": "scroll", "fraction": 0.45},
                    ],
                },
            ),
            DemoStep(
                act=3,
                phase=phase,
                kind="pro_interact_dialog",
                duration=26.0,
                payload={
                    "dialog": "takeoff",
                    "actions": [
                        {"action": "set_dropdown", "label": "Trade:", "selection": "Exterior"},
                        {"action": "set_dropdown", "label": "Trade:", "selection": "Fasteners"},
                        {"action": "scroll", "fraction": 0.30},
                    ],
                },
            ),
            wait_for_voiceover_beat(
                19.7,
                "Header size, sheathing deduction & fasteners update automatically",
                act=3,
                phase=phase,
            ),
        ]
    )
    return steps


def _ep01_phase6_export_outro(*, reopen_takeoff: bool = False) -> list[DemoStep]:
    phase = "Export Preview (TXT / CSV) & Episode 2 Outro"
    steps: list[DemoStep] = []
    if reopen_takeoff:
        steps.append(
            DemoStep(
                act=3,
                phase=phase,
                kind="pro_open_dialog",
                duration=0.8,
                payload={"dialog": "takeoff"},
            )
        )
    steps.extend(
        [
            DemoStep(
                act=3,
                phase=phase,
                kind="pro_interact_dialog",
                duration=14.0,
                payload={
                    "dialog": "takeoff",
                    "actions": [
                        {"action": "set_dropdown", "label": "Trade:", "selection": "All Trades"},
                        {"action": "scroll", "fraction": 0.0},
                    ],
                },
            ),
            DemoStep(
                act=3,
                phase=phase,
                kind="pro_export_file",
                duration=1.2,
                payload={"format": "takeoff_txt_csv"},
            ),
            wait_for_voiceover_beat(
                29.3,
                "8:15 — Auditable TXT / CSV material list ready; next: Episode 2 pricing",
                act=3,
                phase=phase,
            ),
            DemoStep(
                act=3,
                phase=phase,
                kind="pro_close_dialog",
                duration=0.5,
                payload={"dialog": "takeoff"},
            ),
        ]
    )
    return steps


def build_ep01_framing_takeoff(
    snapshot: DemoProjectSnapshot,
    config: DemoReplayConfig | None = None,
) -> DemoChoreography:
    """Episode 1: Framing, Assemblies & Material Takeoff walkthrough (default 9:00)."""
    target = resolve_scenario_target_sec("pro_ep01_framing_takeoff", 540.0, config)
    steps = (
        _ep01_phase1_split_orbit()
        + _ep01_phase2_assemblies()
        + _ep01_phase3_takeoff_trades()
        + _ep01_phase4_assumptions_lumber()
        + _ep01_phase5_window_recalc()
        + _ep01_phase6_export_outro()
    )
    return _choreography_from_steps(snapshot, steps, target_total_sec=target)


def build_ep01_clip1_assemblies(
    snapshot: DemoProjectSnapshot, config: DemoReplayConfig | None = None
) -> DemoChoreography:
    target = resolve_scenario_target_sec("pro_ep01_clip1_assemblies", 135.0, config)
    steps = _ep01_phase1_split_orbit() + _ep01_phase2_assemblies()
    return _choreography_from_steps(snapshot, steps, target_total_sec=target)


def build_ep01_clip2_lumber_opt(
    snapshot: DemoProjectSnapshot, config: DemoReplayConfig | None = None
) -> DemoChoreography:
    target = resolve_scenario_target_sec("pro_ep01_clip2_lumber_opt", 255.0, config)
    steps = _ep01_phase3_takeoff_trades(include_load=True) + _ep01_phase4_assumptions_lumber()
    return _choreography_from_steps(snapshot, steps, target_total_sec=target)


def build_ep01_clip3_live_recalc(
    snapshot: DemoProjectSnapshot, config: DemoReplayConfig | None = None
) -> DemoChoreography:
    target = resolve_scenario_target_sec("pro_ep01_clip3_live_recalc", 150.0, config)
    steps = _ep01_phase5_window_recalc(include_load=True) + _ep01_phase6_export_outro()
    return _choreography_from_steps(snapshot, steps, target_total_sec=target)


# ---------------------------------------------------------------------------
# Episode 2: Pricing, Unit Rates & Bid Proposal Walkthrough (default 7:30 = 450s)
# ---------------------------------------------------------------------------

def _ep02_phase1_split_overview() -> list[DemoStep]:
    phase = "Split 2D/3D Bathroom Remodel Overview"
    return [
        DemoStep(
            act=1,
            phase=phase,
            kind="load_plan",
            duration=0.8,
            payload={"fit": True, "show_properties": True},
        ),
        wait_for_voiceover_beat(
            4.2,
            "0:00 — Open Remodel Bathroom in Split 2D/3D view",
            act=1,
            phase=phase,
        ),
        DemoStep(act=1, phase=phase, kind="set_view_mode", duration=0.5, payload={"mode": "split"}),
        DemoStep(
            act=1,
            phase=phase,
            kind="enter_3d",
            duration=0.8,
            payload={"time_of_day": 14.0, "keep_view_mode": True},
        ),
        DemoStep(
            act=1,
            phase=phase,
            kind="orbit_3d",
            duration=18.0,
            payload={
                "orbit_dx": 150.0,
                "orbit_dy": -12.0,
                "zoom_delta": 0.35,
                "sun_start": 13.5,
                "sun_end": 14.5,
                "hud": "Split 2D/3D — Tile Floor, Vanity Run & Tub/Shower",
            },
        ),
        wait_for_voiceover_beat(
            4.0,
            "Inspect tile pattern, vanity cabinet run, shower enclosure & partitions",
            act=1,
            phase=phase,
        ),
        DemoStep(
            act=1,
            phase=phase,
            kind="orbit_3d",
            duration=16.2,
            payload={
                "orbit_dx": 130.0,
                "orbit_dy": 14.0,
                "zoom_delta": -0.15,
                "sun_start": 14.5,
                "sun_end": 13.8,
                "hud": "Real 3D Interior Partitions & Fixture Quantities",
            },
        ),
        DemoStep(act=1, phase=phase, kind="set_view_mode", duration=0.5, payload={"mode": "2d"}),
    ]


def _ep02_phase2_manage_and_unit_rates(*, include_load: bool = False) -> list[DemoStep]:
    phase = "Manage Materials & Catalog Unit Costs"
    steps: list[DemoStep] = []
    if include_load:
        steps.append(
            DemoStep(
                act=1,
                phase=phase,
                kind="load_plan",
                duration=0.6,
                payload={"fit": True, "show_properties": True},
            )
        )
    steps.extend(
        [
            DemoStep(
                act=1,
                phase=phase,
                kind="pro_open_dialog",
                duration=0.8,
                payload={"dialog": "manage_materials"},
            ),
            wait_for_voiceover_beat(
                8.0,
                "0:45 — Configure drywall & tile flooring waste specs in Manage Materials",
                act=1,
                phase=phase,
            ),
            DemoStep(
                act=1,
                phase=phase,
                kind="pro_interact_dialog",
                duration=28.0,
                payload={
                    "dialog": "manage_materials",
                    "actions": [
                        {"action": "switch_tab", "tab": "Interior"},
                        {
                            "action": "set_dropdown",
                            "label": "Drywall Thickness:",
                            "selection": '5/8" Type X',
                        },
                        {
                            "action": "set_spin_button",
                            "label": "Room Ceiling Drywall Waste",
                            "value": 12.0,
                        },
                        {
                            "action": "set_spin_button",
                            "label": "Room Flooring Waste",
                            "value": 15.0,
                        },
                        {"action": "scroll", "fraction": 0.45},
                    ],
                },
            ),
            DemoStep(
                act=1,
                phase=phase,
                kind="pro_close_dialog",
                duration=0.5,
                payload={"dialog": "manage_materials", "response": "ok"},
            ),
            DemoStep(
                act=1,
                phase=phase,
                kind="pro_open_dialog",
                duration=0.8,
                payload={"dialog": "estimate_cost"},
            ),
            wait_for_voiceover_beat(
                12.0,
                "Filter Flooring, Drywall & Fixtures and update local trade unit rates",
                act=1,
                phase=phase,
            ),
            DemoStep(
                act=1,
                phase=phase,
                kind="pro_interact_dialog",
                duration=28.0,
                payload={
                    "dialog": "estimate_cost",
                    "actions": [
                        {
                            "action": "set_cost_overrides",
                            "overrides": {
                                "flooring:tile": {
                                    "material_unit_cost": 8.50,
                                    "waste_pct": 15.0,
                                },
                                "drywall_sheets": {"material_unit_cost": 19.75},
                            },
                        },
                        {"action": "set_dropdown", "label": "Trade:", "selection": "Interior"},
                        {"action": "scroll", "fraction": 0.40},
                    ],
                },
            ),
            DemoStep(
                act=1,
                phase=phase,
                kind="pro_interact_dialog",
                duration=28.0,
                payload={
                    "dialog": "estimate_cost",
                    "actions": [
                        {
                            "action": "set_cost_overrides",
                            "overrides": {
                                "fixtures_schedule:double_bath_vanity": {
                                    "material_unit_cost": 890.00,
                                },
                                "fixtures_schedule:shower_enclosure_36x36": {
                                    "material_unit_cost": 925.00,
                                },
                                "fixtures_schedule:toilet_water_closet": {
                                    "material_unit_cost": 340.00,
                                },
                            },
                        },
                        {
                            "action": "set_dropdown",
                            "label": "Trade:",
                            "selection": "Cabinets & Fixtures",
                        },
                        {"action": "scroll", "fraction": 0.35},
                    ],
                },
            ),
            wait_for_voiceover_beat(
                13.9,
                "Porcelain tile ($8.50/sf), greenboard ($19.75/sht) & vanity ($890) priced",
                act=1,
                phase=phase,
            ),
        ]
    )
    return steps


def _ep02_phase3_estimate_markup(*, reopen_estimate: bool = False) -> list[DemoStep]:
    phase = "Estimate Cost — Grouping, Waste & Markup"
    steps: list[DemoStep] = []
    if reopen_estimate:
        steps.append(
            DemoStep(
                act=2,
                phase=phase,
                kind="pro_open_dialog",
                duration=0.8,
                payload={"dialog": "estimate_cost"},
            )
        )
    steps.extend(
        [
            wait_for_voiceover_beat(
                10.0,
                "2:45 — Inspect trade line-item grouping, waste & markup controls",
                act=2,
                phase=phase,
            ),
            DemoStep(
                act=2,
                phase=phase,
                kind="pro_interact_dialog",
                duration=28.0,
                payload={
                    "dialog": "estimate_cost",
                    "actions": [
                        {"action": "set_dropdown", "label": "Trade:", "selection": "All Trades"},
                        {"action": "scroll", "fraction": 0.25},
                        {"action": "set_dropdown", "label": "Trade:", "selection": "Framing"},
                        {"action": "set_dropdown", "label": "Trade:", "selection": "All Trades"},
                    ],
                },
            ),
            DemoStep(
                act=2,
                phase=phase,
                kind="pro_interact_dialog",
                duration=34.0,
                payload={
                    "dialog": "estimate_cost",
                    "actions": [
                        {"action": "switch_tab", "tab": "Rates, Tax & Markup"},
                        {
                            "action": "set_spin_button",
                            "label": "Default Labor Rate",
                            "value": 78.0,
                        },
                        {
                            "action": "set_spin_button",
                            "label": "Sales Tax Rate",
                            "value": 8.25,
                        },
                        {
                            "action": "set_spin_button",
                            "label": "Global Waste",
                            "value": 15.0,
                        },
                    ],
                },
            ),
            DemoStep(
                act=2,
                phase=phase,
                kind="pro_interact_dialog",
                duration=34.0,
                payload={
                    "dialog": "estimate_cost",
                    "actions": [
                        {"action": "set_spin_button", "label": "Overhead", "value": 12.0},
                        {
                            "action": "set_spin_button",
                            "label": "Profit / Markup",
                            "value": 20.0,
                        },
                        {
                            "action": "set_dropdown",
                            "label": "Profit Calculation Mode:",
                            "selection": "Gross Margin",
                        },
                        {"action": "switch_tab", "tab": "Bid Summary"},
                        {"action": "scroll", "fraction": 0.30},
                    ],
                },
            ),
            wait_for_voiceover_beat(
                28.5,
                "15% waste, labor rate, 12% OH & 20% gross margin roll into Bid Summary",
                act=2,
                phase=phase,
            ),
            DemoStep(
                act=2,
                phase=phase,
                kind="pro_close_dialog",
                duration=0.5,
                payload={"dialog": "estimate_cost"},
            ),
        ]
    )
    return steps


def _ep02_phase4_herringbone_swap_delta(*, include_load: bool = False) -> list[DemoStep]:
    phase = "Herringbone Tile Swap & Live Cost Delta"
    steps: list[DemoStep] = []
    if include_load:
        steps.append(
            DemoStep(
                act=3,
                phase=phase,
                kind="load_plan",
                duration=0.6,
                payload={"fit": True, "show_properties": True},
            )
        )
    steps.extend(
        [
            DemoStep(
                act=3,
                phase=phase,
                kind="camera_zoom_to",
                duration=2.5,
                payload={"target": "bathroom_center"},
            ),
            DemoStep(
                act=3,
                phase=phase,
                kind="set_view_mode",
                duration=0.5,
                payload={"mode": "split"},
            ),
            DemoStep(
                act=3,
                phase=phase,
                kind="enter_3d",
                duration=0.8,
                payload={"time_of_day": 14.0, "keep_view_mode": True},
            ),
            wait_for_voiceover_beat(
                8.0,
                "5:00 — Switch floor tile to Herringbone & upgrade vanity in 2D/3D",
                act=3,
                phase=phase,
            ),
            DemoStep(
                act=3,
                phase=phase,
                kind="modify_canvas_element",
                duration=4.0,
                payload={
                    "op": "swap_bathroom_finish_and_fixture",
                    "floor_pattern": "herringbone",
                },
            ),
            DemoStep(
                act=3,
                phase=phase,
                kind="orbit_3d",
                duration=22.0,
                payload={
                    "orbit_dx": 115.0,
                    "orbit_dy": -8.0,
                    "zoom_delta": 0.2,
                    "hud": "Herringbone Tile & Upgraded Vanity Live in Split 2D/3D",
                },
            ),
            DemoStep(
                act=3,
                phase=phase,
                kind="set_view_mode",
                duration=0.5,
                payload={"mode": "2d"},
            ),
            DemoStep(
                act=3,
                phase=phase,
                kind="pro_open_dialog",
                duration=0.8,
                payload={"dialog": "estimate_cost"},
            ),
            DemoStep(
                act=3,
                phase=phase,
                kind="pro_interact_dialog",
                duration=28.0,
                payload={
                    "dialog": "estimate_cost",
                    "actions": [
                        {"action": "click_button", "label": "Recalculate"},
                        {"action": "set_dropdown", "label": "Trade:", "selection": "Interior"},
                        {"action": "scroll", "fraction": 0.35},
                        {"action": "set_dropdown", "label": "Trade:", "selection": "All Trades"},
                        {"action": "switch_tab", "tab": "Bid Summary"},
                    ],
                },
            ),
            wait_for_voiceover_beat(
                37.9,
                "Reopen Estimate Cost to verify the live bid delta immediately",
                act=3,
                phase=phase,
            ),
        ]
    )
    return steps


def _ep02_phase5_quote_export_preview(*, reopen_estimate: bool = False) -> list[DemoStep]:
    phase = "Export Client Quote (PDF / CSV) & Preview"
    steps: list[DemoStep] = []
    if reopen_estimate:
        steps.append(
            DemoStep(
                act=3,
                phase=phase,
                kind="pro_open_dialog",
                duration=0.8,
                payload={"dialog": "estimate_cost"},
            )
        )
    steps.extend(
        [
            DemoStep(
                act=3,
                phase=phase,
                kind="pro_interact_dialog",
                duration=12.0,
                payload={
                    "dialog": "estimate_cost",
                    "actions": [
                        {
                            "action": "set_dropdown",
                            "label": "View:",
                            "selection": "Client Bid Proposal",
                        },
                        {"action": "switch_tab", "tab": "Line Items"},
                        {"action": "scroll", "fraction": 0.30},
                    ],
                },
            ),
            DemoStep(
                act=3,
                phase=phase,
                kind="pro_export_file",
                duration=1.2,
                payload={"format": "cost_quote_csv_pdf"},
            ),
            DemoStep(
                act=3,
                phase=phase,
                kind="pro_close_dialog",
                duration=0.5,
                payload={"dialog": "estimate_cost"},
            ),
            DemoStep(
                act=3,
                phase=phase,
                kind="pro_open_dialog",
                duration=0.8,
                payload={"dialog": "cost_pdf"},
            ),
            wait_for_voiceover_beat(
                30.0,
                "6:45 — Export Client Quote (PDF / CSV) & show formatted bid output",
                act=3,
                phase=phase,
            ),
            DemoStep(
                act=3,
                phase=phase,
                kind="pro_close_dialog",
                duration=0.5,
                payload={"dialog": "cost_pdf"},
            ),
        ]
    )
    return steps


def build_ep02_pricing_estimate(
    snapshot: DemoProjectSnapshot,
    config: DemoReplayConfig | None = None,
) -> DemoChoreography:
    """Episode 2: Material Pricing, Waste, Markup & Client Quote walkthrough (default 7:30)."""
    target = resolve_scenario_target_sec("pro_ep02_pricing_estimate", 450.0, config)
    steps = (
        _ep02_phase1_split_overview()
        + _ep02_phase2_manage_and_unit_rates()
        + _ep02_phase3_estimate_markup()
        + _ep02_phase4_herringbone_swap_delta()
        + _ep02_phase5_quote_export_preview()
    )
    return _choreography_from_steps(snapshot, steps, target_total_sec=target)


def build_ep02_clip1_unit_rates(
    snapshot: DemoProjectSnapshot, config: DemoReplayConfig | None = None
) -> DemoChoreography:
    target = resolve_scenario_target_sec("pro_ep02_clip1_unit_rates", 300.0, config)
    steps = (
        _ep02_phase1_split_overview()
        + _ep02_phase2_manage_and_unit_rates()
        + _ep02_phase3_estimate_markup()
    )
    return _choreography_from_steps(snapshot, steps, target_total_sec=target)


def build_ep02_clip2_margin_swap(
    snapshot: DemoProjectSnapshot, config: DemoReplayConfig | None = None
) -> DemoChoreography:
    target = resolve_scenario_target_sec("pro_ep02_clip2_margin_swap", 150.0, config)
    steps = (
        _ep02_phase4_herringbone_swap_delta(include_load=True)
        + _ep02_phase5_quote_export_preview()
    )
    return _choreography_from_steps(snapshot, steps, target_total_sec=target)


# ---------------------------------------------------------------------------
# Episode 3: Architectural Schedules & Live 2D Plan Tags (default 6:30 = 390s)
# ---------------------------------------------------------------------------

def _ep03_phase1_pan_and_enable_tags() -> list[DemoStep]:
    phase = "Unnumbered 2D Plan Pan -> Enable Plan Tags"
    return [
        DemoStep(
            act=1,
            phase=phase,
            kind="load_plan",
            duration=0.8,
            payload={"fit": True, "show_properties": True},
        ),
        DemoStep(
            act=1,
            phase=phase,
            kind="pro_sync_plan_tags",
            duration=0.4,
            payload={"enabled": False},
        ),
        wait_for_voiceover_beat(
            4.0,
            "0:00 — Pan across 2D floor plan showing unnumbered doors & windows",
            act=1,
            phase=phase,
        ),
        DemoStep(
            act=1,
            phase=phase,
            kind="camera_zoom_to",
            duration=12.0,
            payload={"target": "plan_left_pan"},
        ),
        DemoStep(
            act=1,
            phase=phase,
            kind="camera_zoom_to",
            duration=12.0,
            payload={"target": "plan_right_pan"},
        ),
        DemoStep(
            act=1,
            phase=phase,
            kind="camera_zoom_to",
            duration=6.0,
            payload={"target": "fit_all"},
        ),
        DemoStep(
            act=1,
            phase=phase,
            kind="pro_sync_plan_tags",
            duration=0.5,
            payload={"enabled": True, "include_room_tags": True},
        ),
        wait_for_voiceover_beat(
            8.5,
            "Toggle Plan Tags ON (D1, D2, W1, W2) and open Schedules dialog",
            act=1,
            phase=phase,
        ),
        DemoStep(
            act=1,
            phase=phase,
            kind="pro_open_dialog",
            duration=0.8,
            payload={"dialog": "schedules"},
        ),
    ]


def _ep03_phase2_schedule_tabs(*, include_load: bool = False) -> list[DemoStep]:
    phase = "Schedules Dialog — Doors, Windows, Rooms & Materials"
    steps: list[DemoStep] = []
    if include_load:
        steps.extend(
            [
                DemoStep(
                    act=2,
                    phase=phase,
                    kind="load_plan",
                    duration=0.6,
                    payload={"fit": True, "show_properties": True},
                ),
                DemoStep(
                    act=2,
                    phase=phase,
                    kind="pro_open_dialog",
                    duration=0.8,
                    payload={"dialog": "schedules"},
                ),
            ]
        )
    steps.extend(
        [
            wait_for_voiceover_beat(
                8.0,
                "0:45 — Click through Door, Window, Fixture & Finish Schedule tabs",
                act=2,
                phase=phase,
            ),
            DemoStep(
                act=2,
                phase=phase,
                kind="pro_interact_dialog",
                duration=22.0,
                payload={
                    "dialog": "schedules",
                    "actions": [
                        {"action": "switch_tab", "tab": "Door Schedule"},
                        {"action": "scroll", "fraction": 0.35},
                        {"action": "scroll", "fraction": 0.70},
                    ],
                },
            ),
            DemoStep(
                act=2,
                phase=phase,
                kind="pro_interact_dialog",
                duration=22.0,
                payload={
                    "dialog": "schedules",
                    "actions": [
                        {"action": "switch_tab", "tab": "Window Schedule"},
                        {"action": "scroll", "fraction": 0.35},
                        {"action": "scroll", "fraction": 0.70},
                    ],
                },
            ),
            DemoStep(
                act=2,
                phase=phase,
                kind="pro_interact_dialog",
                duration=22.0,
                payload={
                    "dialog": "schedules",
                    "actions": [
                        {"action": "switch_tab", "tab": "Room Finish Schedule"},
                        {"action": "scroll", "fraction": 0.40},
                    ],
                },
            ),
            DemoStep(
                act=2,
                phase=phase,
                kind="pro_interact_dialog",
                duration=22.0,
                payload={
                    "dialog": "schedules",
                    "actions": [
                        {"action": "switch_tab", "tab": "Material Schedule"},
                        {"action": "scroll", "fraction": 0.40},
                        {"action": "scroll", "fraction": 0.0},
                    ],
                },
            ),
            wait_for_voiceover_beat(
                9.0,
                "Highlight Mark/Tag, Width, Height, Rough Opening, Swing/Type & Count",
                act=2,
                phase=phase,
            ),
        ]
    )
    return steps


def _ep03_phase3_plan_tags_kitchen_bath(*, reopen_schedules: bool = False) -> list[DemoStep]:
    phase = "Show Plan Tags on Canvas — Kitchen & Bath Zoom"
    steps: list[DemoStep] = []
    if reopen_schedules:
        steps.append(
            DemoStep(
                act=2,
                phase=phase,
                kind="pro_open_dialog",
                duration=0.8,
                payload={"dialog": "schedules"},
            )
        )
    steps.extend(
        [
            DemoStep(
                act=2,
                phase=phase,
                kind="pro_interact_dialog",
                duration=18.0,
                payload={
                    "dialog": "schedules",
                    "actions": [
                        {
                            "action": "set_check_button",
                            "label": "Place Room Tags",
                            "active": True,
                        },
                        {"action": "click_button", "label": "Place / Update 2D Tags"},
                    ],
                },
            ),
            DemoStep(
                act=2,
                phase=phase,
                kind="pro_close_dialog",
                duration=0.5,
                payload={"dialog": "schedules"},
            ),
            DemoStep(
                act=2,
                phase=phase,
                kind="camera_zoom_to",
                duration=12.0,
                payload={"target": "kitchen_zone"},
            ),
            wait_for_voiceover_beat(
                28.5,
                "2:30 — Kitchen zoom: crisp callout tags aligned beside symbols",
                act=2,
                phase=phase,
            ),
            DemoStep(
                act=2,
                phase=phase,
                kind="camera_zoom_to",
                duration=14.0,
                payload={"target": "master_bath_zone"},
            ),
            wait_for_voiceover_beat(
                32.0,
                "Master bath zoom: inspect D1, W1, R1 tags cleanly aligned in 2D",
                act=2,
                phase=phase,
            ),
        ]
    )
    return steps


def _ep03_phase4_duplicate_and_sync(*, include_load: bool = False) -> list[DemoStep]:
    phase = "Duplicate Window & Flip Door -> Live Schedule Sync"
    steps: list[DemoStep] = []
    if include_load:
        steps.append(
            DemoStep(
                act=3,
                phase=phase,
                kind="load_plan",
                duration=0.6,
                payload={"fit": True, "show_properties": True},
            )
        )
    steps.extend(
        [
            DemoStep(
                act=3,
                phase=phase,
                kind="camera_zoom_to",
                duration=8.0,
                payload={"target": "bedroom_zone"},
            ),
            wait_for_voiceover_beat(
                12.0,
                "4:15 — Duplicate bedroom window and flip door swing in 2D editor",
                act=3,
                phase=phase,
            ),
            DemoStep(
                act=3,
                phase=phase,
                kind="modify_canvas_element",
                duration=6.0,
                payload={"op": "duplicate_window_and_flip_door"},
            ),
            DemoStep(
                act=3,
                phase=phase,
                kind="pro_open_dialog",
                duration=0.8,
                payload={"dialog": "schedules"},
            ),
            DemoStep(
                act=3,
                phase=phase,
                kind="pro_interact_dialog",
                duration=32.0,
                payload={
                    "dialog": "schedules",
                    "actions": [
                        {"action": "click_button", "label": "Place / Update 2D Tags"},
                        {"action": "click_button", "label": "Refresh"},
                        {"action": "switch_tab", "tab": "Window Schedule"},
                        {"action": "scroll", "fraction": 0.40},
                        {"action": "switch_tab", "tab": "Door Schedule"},
                    ],
                },
            ),
            wait_for_voiceover_beat(
                31.2,
                "Plan tag & schedule quantity update simultaneously on edit",
                act=3,
                phase=phase,
            ),
        ]
    )
    return steps


def _ep03_phase5_export_and_ep4_preview(*, reopen_schedules: bool = False) -> list[DemoStep]:
    phase = "Export Schedules (CSV / PDF) & Episode 4 Preview"
    steps: list[DemoStep] = []
    if reopen_schedules:
        steps.append(
            DemoStep(
                act=3,
                phase=phase,
                kind="pro_open_dialog",
                duration=0.8,
                payload={"dialog": "schedules"},
            )
        )
    steps.extend(
        [
            DemoStep(
                act=3,
                phase=phase,
                kind="pro_export_file",
                duration=1.2,
                payload={"format": "schedules_csv_pdf"},
            ),
            DemoStep(
                act=3,
                phase=phase,
                kind="pro_close_dialog",
                duration=0.5,
                payload={"dialog": "schedules"},
            ),
            DemoStep(
                act=3,
                phase=phase,
                kind="pro_open_dialog",
                duration=0.8,
                payload={"dialog": "schedules_pdf"},
            ),
            wait_for_voiceover_beat(
                42.0,
                "5:45 — Export Schedules (CSV / PDF sheet) & preview Episode 4",
                act=3,
                phase=phase,
            ),
            DemoStep(
                act=3,
                phase=phase,
                kind="pro_close_dialog",
                duration=0.5,
                payload={"dialog": "schedules_pdf"},
            ),
        ]
    )
    return steps


def build_ep03_plan_tags_schedules(
    snapshot: DemoProjectSnapshot,
    config: DemoReplayConfig | None = None,
) -> DemoChoreography:
    """Episode 3: Architectural Schedules & Live 2D Plan Tags walkthrough (default 6:30)."""
    target = resolve_scenario_target_sec("pro_ep03_plan_tags_schedules", 390.0, config)
    steps = (
        _ep03_phase1_pan_and_enable_tags()
        + _ep03_phase2_schedule_tabs()
        + _ep03_phase3_plan_tags_kitchen_bath()
        + _ep03_phase4_duplicate_and_sync()
        + _ep03_phase5_export_and_ep4_preview()
    )
    return _choreography_from_steps(snapshot, steps, target_total_sec=target)


def build_ep03_clip1_schedule_tabs(
    snapshot: DemoProjectSnapshot, config: DemoReplayConfig | None = None
) -> DemoChoreography:
    target = resolve_scenario_target_sec("pro_ep03_clip1_schedule_tabs", 255.0, config)
    steps = (
        _ep03_phase1_pan_and_enable_tags()
        + _ep03_phase2_schedule_tabs()
        + _ep03_phase3_plan_tags_kitchen_bath()
    )
    return _choreography_from_steps(snapshot, steps, target_total_sec=target)


def build_ep03_clip2_live_sync(
    snapshot: DemoProjectSnapshot, config: DemoReplayConfig | None = None
) -> DemoChoreography:
    target = resolve_scenario_target_sec("pro_ep03_clip2_live_sync", 135.0, config)
    steps = (
        _ep03_phase4_duplicate_and_sync(include_load=True)
        + _ep03_phase5_export_and_ep4_preview()
    )
    return _choreography_from_steps(snapshot, steps, target_total_sec=target)


# ---------------------------------------------------------------------------
# Episode 4: Construction Sheets, DXF CAD & Excel Exports (default 7:30 = 450s)
# ---------------------------------------------------------------------------

def _ep04_phase1_finished_colonial_overview() -> list[DemoStep]:
    phase = "Finished Colonial — Annotated 2D & 3D Split View"
    return [
        DemoStep(
            act=1,
            phase=phase,
            kind="load_plan",
            duration=0.8,
            payload={"fit": True, "show_properties": True},
        ),
        DemoStep(
            act=1,
            phase=phase,
            kind="pro_sync_plan_tags",
            duration=0.5,
            payload={"enabled": True, "include_room_tags": True},
        ),
        DemoStep(act=1, phase=phase, kind="set_view_mode", duration=0.5, payload={"mode": "split"}),
        DemoStep(
            act=1,
            phase=phase,
            kind="enter_3d",
            duration=0.8,
            payload={"time_of_day": 14.0, "keep_view_mode": True},
        ),
        wait_for_voiceover_beat(
            5.0,
            "0:00 — Finished colonial with dimensions, room tags, plan tags & 3D",
            act=1,
            phase=phase,
        ),
        DemoStep(
            act=1,
            phase=phase,
            kind="orbit_3d",
            duration=19.0,
            payload={
                "orbit_dx": 170.0,
                "orbit_dy": -12.0,
                "zoom_delta": 0.3,
                "sun_start": 13.5,
                "sun_end": 15.0,
                "hud": "Two-Story Colonial — Dimensions, Tags & 3D Render Side-by-Side",
            },
        ),
        DemoStep(
            act=1,
            phase=phase,
            kind="orbit_3d",
            duration=17.9,
            payload={
                "orbit_dx": 140.0,
                "orbit_dy": 15.0,
                "zoom_delta": -0.2,
                "sun_start": 15.0,
                "sun_end": 14.2,
                "hud": "Complete Model Ready for Bid & Permit Deliverables",
            },
        ),
        DemoStep(act=1, phase=phase, kind="set_view_mode", duration=0.5, payload={"mode": "2d"}),
    ]


def _ep04_phase2_pdf_and_print(*, include_load: bool = False) -> list[DemoStep]:
    phase = "PDF Export & Scaled Print Preview (ARCH D)"
    steps: list[DemoStep] = []
    if include_load:
        steps.append(
            DemoStep(
                act=1,
                phase=phase,
                kind="load_plan",
                duration=0.6,
                payload={"fit": True, "show_properties": True},
            )
        )
    steps.extend(
        [
            DemoStep(
                act=1,
                phase=phase,
                kind="pro_open_dialog",
                duration=0.8,
                payload={"dialog": "print"},
            ),
            wait_for_voiceover_beat(
                8.0,
                "0:45 — Configure ARCH D / Tabloid sheet size & 1/4\" = 1'-0\" scale",
                act=1,
                phase=phase,
            ),
            DemoStep(
                act=1,
                phase=phase,
                kind="pro_interact_dialog",
                duration=28.0,
                payload={
                    "dialog": "print",
                    "actions": [
                        {"action": "switch_tab", "tab": "Page"},
                        {"action": "set_dropdown", "label": "Paper size", "selection": "Tabloid"},
                        {"action": "set_dropdown", "label": "Paper size", "selection": "Arch D"},
                        {
                            "action": "set_dropdown",
                            "label": "Orientation",
                            "selection": "Landscape",
                        },
                        {"action": "set_dropdown", "label": "Scale", "selection": '1/4" = 1\'-0"'},
                    ],
                },
            ),
            DemoStep(
                act=1,
                phase=phase,
                kind="pro_interact_dialog",
                duration=30.0,
                payload={
                    "dialog": "print",
                    "actions": [
                        {"action": "switch_tab", "tab": "Line Weights"},
                        {"action": "switch_tab", "tab": "Title Block"},
                        {
                            "action": "set_check_button",
                            "label": "Include title block",
                            "active": True,
                        },
                        {
                            "action": "set_entry",
                            "label": "Company",
                            "text": "Summit Ridge Builders",
                        },
                        {"action": "set_entry", "label": "Client", "text": "Colonial Residence"},
                        {"action": "set_entry", "label": "Job number", "text": "2026-042"},
                        {"action": "set_entry", "label": "Drawing title", "text": "Floor Plans"},
                    ],
                },
            ),
            DemoStep(
                act=1,
                phase=phase,
                kind="pro_close_dialog",
                duration=0.5,
                payload={"dialog": "print"},
            ),
            DemoStep(
                act=1,
                phase=phase,
                kind="pro_open_dialog",
                duration=0.8,
                payload={"dialog": "schedules_pdf"},
            ),
            DemoStep(
                act=1,
                phase=phase,
                kind="pro_interact_dialog",
                duration=30.0,
                payload={
                    "dialog": "schedules_pdf",
                    "actions": [
                        {"action": "switch_tab", "tab": "Content"},
                        {
                            "action": "set_check_button",
                            "label": "Door Schedule",
                            "active": True,
                        },
                        {
                            "action": "set_check_button",
                            "label": "Window Schedule",
                            "active": True,
                        },
                        {
                            "action": "set_check_button",
                            "label": "Room Finish Schedule",
                            "active": True,
                        },
                        {
                            "action": "set_check_button",
                            "label": "Material & Assembly",
                            "active": True,
                        },
                        {"action": "switch_tab", "tab": "Layout & Theme"},
                        {"action": "switch_tab", "tab": "Content"},
                    ],
                },
            ),
            wait_for_voiceover_beat(
                21.4,
                "Include Door, Window, Room Finish & Material schedules in PDF set",
                act=1,
                phase=phase,
            ),
            DemoStep(
                act=1,
                phase=phase,
                kind="pro_close_dialog",
                duration=0.5,
                payload={"dialog": "schedules_pdf"},
            ),
        ]
    )
    return steps


def _ep04_phase3_dxf_export_and_viewer(*, include_load: bool = False) -> list[DemoStep]:
    phase = "DXF Export & Built-In CAD Layer Viewer"
    steps: list[DemoStep] = []
    if include_load:
        steps.append(
            DemoStep(
                act=2,
                phase=phase,
                kind="load_plan",
                duration=0.6,
                payload={"fit": True, "show_properties": True},
            )
        )
    steps.extend(
        [
            DemoStep(
                act=2,
                phase=phase,
                kind="pro_export_file",
                duration=1.2,
                payload={"format": "dxf"},
            ),
            DemoStep(
                act=2,
                phase=phase,
                kind="pro_open_dialog",
                duration=0.8,
                payload={"dialog": "dxf_viewer", "use_exported_dxf": True},
            ),
            wait_for_voiceover_beat(
                12.0,
                "2:45 — Export .dxf and open immediately in Pro's built-in DXF Viewer",
                act=2,
                phase=phase,
            ),
            DemoStep(
                act=2,
                phase=phase,
                kind="pro_interact_dialog",
                duration=32.0,
                payload={
                    "dialog": "dxf_viewer",
                    "actions": [
                        {
                            "action": "toggle_dxf_layers",
                            "layers": ["SCHEDULE_TABLES"],
                            "visible": False,
                        },
                        {
                            "action": "toggle_dxf_layers",
                            "layers": ["WINDOWS", "DOORS"],
                            "visible": False,
                        },
                        {
                            "action": "toggle_dxf_layers",
                            "layers": ["SCHEDULE_TAGS"],
                            "visible": False,
                        },
                    ],
                },
            ),
            DemoStep(
                act=2,
                phase=phase,
                kind="pro_interact_dialog",
                duration=32.0,
                payload={
                    "dialog": "dxf_viewer",
                    "actions": [
                        {
                            "action": "toggle_dxf_layers",
                            "layers": ["WALLS"],
                            "visible": False,
                        },
                        {
                            "action": "toggle_dxf_layers",
                            "layers": [
                                "WALLS",
                                "WINDOWS",
                                "DOORS",
                                "SCHEDULE_TAGS",
                                "SCHEDULE_TABLES",
                            ],
                            "visible": True,
                        },
                        {"action": "click_button", "label": "Focus Plan"},
                        {"action": "click_button", "label": "Focus Schedules"},
                        {"action": "click_button", "label": "Fit All"},
                    ],
                },
            ),
            wait_for_voiceover_beat(
                41.5,
                "Inspect CAD layers: Walls, Openings, Dimensions, Tags & Schedule Tables",
                act=2,
                phase=phase,
            ),
            DemoStep(
                act=2,
                phase=phase,
                kind="pro_close_dialog",
                duration=0.5,
                payload={"dialog": "dxf_viewer"},
            ),
        ]
    )
    return steps


def _ep04_phase4_excel_export_and_tour(*, include_load: bool = False) -> list[DemoStep]:
    phase = "Multi-Tab Excel (.xlsx) Export & Workbook Tour"
    steps: list[DemoStep] = []
    if include_load:
        steps.append(
            DemoStep(
                act=2,
                phase=phase,
                kind="load_plan",
                duration=0.6,
                payload={"fit": True, "show_properties": True},
            )
        )
    steps.extend(
        [
            DemoStep(
                act=2,
                phase=phase,
                kind="pro_export_file",
                duration=1.2,
                payload={"format": "xlsx"},
            ),
            DemoStep(
                act=2,
                phase=phase,
                kind="pro_open_dialog",
                duration=0.8,
                payload={"dialog": "xlsx_preview", "use_exported_xlsx": True},
            ),
            wait_for_voiceover_beat(
                12.0,
                "4:45 — Open multi-tab .xlsx workbook: Summary, Materials, Cost & Schedules",
                act=2,
                phase=phase,
            ),
            DemoStep(
                act=2,
                phase=phase,
                kind="pro_interact_dialog",
                duration=34.0,
                payload={
                    "dialog": "xlsx_preview",
                    "actions": [
                        {"action": "switch_tab", "tab": "Executive Summary"},
                        {"action": "scroll", "fraction": 0.35},
                        {"action": "switch_tab", "tab": "Cost Breakdown"},
                        {"action": "scroll", "fraction": 0.40},
                    ],
                },
            ),
            DemoStep(
                act=2,
                phase=phase,
                kind="pro_interact_dialog",
                duration=34.0,
                payload={
                    "dialog": "xlsx_preview",
                    "actions": [
                        {"action": "switch_tab", "tab": "Lumber Cut List"},
                        {"action": "scroll", "fraction": 0.30},
                        {"action": "switch_tab", "tab": "Door Schedule"},
                        {"action": "switch_tab", "tab": "Window Schedule"},
                    ],
                },
            ),
            DemoStep(
                act=2,
                phase=phase,
                kind="pro_interact_dialog",
                duration=24.0,
                payload={
                    "dialog": "xlsx_preview",
                    "actions": [
                        {"action": "switch_tab", "tab": "Room Finish Schedule"},
                        {"action": "switch_tab", "tab": "Material Schedule"},
                        {"action": "scroll", "fraction": 0.25},
                    ],
                },
            ),
            wait_for_voiceover_beat(
                13.5,
                "Auditable Excel tabs for Summary, Framing/BOM, Estimate & Schedules",
                act=2,
                phase=phase,
            ),
            DemoStep(
                act=2,
                phase=phase,
                kind="pro_close_dialog",
                duration=0.5,
                payload={"dialog": "xlsx_preview"},
            ),
        ]
    )
    return steps


def _ep04_phase5_series_recap_montage() -> list[DemoStep]:
    phase = "Series Recap Montage — Takeoff to Deliverables"
    return [
        wait_for_voiceover_beat(
            4.0,
            "6:45 — Recap montage: Takeoff -> Pricing -> Schedules -> Exports",
            act=3,
            phase=phase,
        ),
        DemoStep(
            act=3,
            phase=phase,
            kind="pro_open_dialog",
            duration=0.6,
            payload={"dialog": "takeoff"},
        ),
        DemoStep(act=3, phase=phase, kind="pause", duration=6.0, payload={}),
        DemoStep(
            act=3,
            phase=phase,
            kind="pro_close_dialog",
            duration=0.4,
            payload={"dialog": "takeoff"},
        ),
        DemoStep(
            act=3,
            phase=phase,
            kind="pro_open_dialog",
            duration=0.6,
            payload={"dialog": "estimate_cost"},
        ),
        DemoStep(act=3, phase=phase, kind="pause", duration=6.0, payload={}),
        DemoStep(
            act=3,
            phase=phase,
            kind="pro_close_dialog",
            duration=0.4,
            payload={"dialog": "estimate_cost"},
        ),
        DemoStep(
            act=3,
            phase=phase,
            kind="pro_open_dialog",
            duration=0.6,
            payload={"dialog": "schedules"},
        ),
        DemoStep(act=3, phase=phase, kind="pause", duration=6.0, payload={}),
        DemoStep(
            act=3,
            phase=phase,
            kind="pro_close_dialog",
            duration=0.4,
            payload={"dialog": "schedules"},
        ),
        DemoStep(
            act=3,
            phase=phase,
            kind="pro_open_dialog",
            duration=0.6,
            payload={"dialog": "dxf_viewer", "use_exported_dxf": True},
        ),
        DemoStep(act=3, phase=phase, kind="pause", duration=6.0, payload={}),
        DemoStep(
            act=3,
            phase=phase,
            kind="pro_close_dialog",
            duration=0.4,
            payload={"dialog": "dxf_viewer"},
        ),
        DemoStep(act=3, phase=phase, kind="set_view_mode", duration=0.5, payload={"mode": "split"}),
        DemoStep(
            act=3,
            phase=phase,
            kind="enter_3d",
            duration=0.6,
            payload={"time_of_day": 14.5, "keep_view_mode": True},
        ),
        DemoStep(
            act=3,
            phase=phase,
            kind="orbit_3d",
            duration=11.4,
            payload={
                "orbit_dx": 120.0,
                "orbit_dy": -10.0,
                "zoom_delta": 0.2,
                "hud": "EstiSketch Pro — Integrated CAD + Takeoff + Bid Deliverables",
            },
        ),
        DemoStep(act=3, phase=phase, kind="set_view_mode", duration=0.5, payload={"mode": "2d"}),
    ]


def build_ep04_bid_exports(
    snapshot: DemoProjectSnapshot,
    config: DemoReplayConfig | None = None,
) -> DemoChoreography:
    """Episode 4: Scaled PDFs, DXF CAD Viewer & Multi-Tab Excel Exports (default 7:30)."""
    target = resolve_scenario_target_sec("pro_ep04_bid_exports", 450.0, config)
    steps = (
        _ep04_phase1_finished_colonial_overview()
        + _ep04_phase2_pdf_and_print()
        + _ep04_phase3_dxf_export_and_viewer()
        + _ep04_phase4_excel_export_and_tour()
        + _ep04_phase5_series_recap_montage()
    )
    return _choreography_from_steps(snapshot, steps, target_total_sec=target)


def build_ep04_clip1_pdf_sheets(
    snapshot: DemoProjectSnapshot, config: DemoReplayConfig | None = None
) -> DemoChoreography:
    target = resolve_scenario_target_sec("pro_ep04_clip1_pdf_sheets", 165.0, config)
    steps = _ep04_phase1_finished_colonial_overview() + _ep04_phase2_pdf_and_print()
    return _choreography_from_steps(snapshot, steps, target_total_sec=target)


def build_ep04_clip2_dxf_excel(
    snapshot: DemoProjectSnapshot, config: DemoReplayConfig | None = None
) -> DemoChoreography:
    target = resolve_scenario_target_sec("pro_ep04_clip2_dxf_excel", 285.0, config)
    steps = (
        _ep04_phase3_dxf_export_and_viewer(include_load=True)
        + _ep04_phase4_excel_export_and_tour()
        + _ep04_phase5_series_recap_montage()
    )
    return _choreography_from_steps(snapshot, steps, target_total_sec=target)


def _register_builtin_scenarios() -> None:
    register_scenario(
        DemoScenario(
            scenario_id="pro_ep01_framing_takeoff",
            title="Ep 1: Framing, Assemblies & Lumber Takeoff",
            category="pro_walkthrough",
            description=(
                "Split 2D/3D orbit, 2x6 16\" O.C. wall assemblies, trade takeoff, "
                "lumber optimization, live window-resize recalc, and TXT/CSV preview."
            ),
            plan_rel_path="examples/demo_houses/2 Story 3 Bed 2 Bath with Garage.esk",
            requires_pro=True,
            default_target_sec=540.0,
            builder=build_ep01_framing_takeoff,
        )
    )
    register_scenario(
        DemoScenario(
            scenario_id="pro_ep01_clip1_assemblies",
            title="Ep 1 Clip 1: Split 2D/3D & Wall Assemblies",
            category="pro_walkthrough",
            description="Sub-clip: Split 2D/3D orbit and 2x6 16\" O.C. wall assemblies.",
            plan_rel_path="examples/demo_houses/2 Story 3 Bed 2 Bath with Garage.esk",
            requires_pro=True,
            parent_scenario_id="pro_ep01_framing_takeoff",
            clip_label="Clip 1: Split 2D/3D & Assemblies",
            default_target_sec=135.0,
            builder=build_ep01_clip1_assemblies,
        )
    )
    register_scenario(
        DemoScenario(
            scenario_id="pro_ep01_clip2_lumber_opt",
            title="Ep 1 Clip 2: Trade Takeoff & Lumber Optimization",
            category="pro_walkthrough",
            description="Sub-clip: Trade breakdown, assumptions, and stock-length optimization.",
            plan_rel_path="examples/demo_houses/2 Story 3 Bed 2 Bath with Garage.esk",
            requires_pro=True,
            parent_scenario_id="pro_ep01_framing_takeoff",
            clip_label="Clip 2: Takeoff & Lumber Opt",
            default_target_sec=255.0,
            builder=build_ep01_clip2_lumber_opt,
        )
    )
    register_scenario(
        DemoScenario(
            scenario_id="pro_ep01_clip3_live_recalc",
            title="Ep 1 Clip 3: Window Edit, Recalc & TXT/CSV Export",
            category="pro_walkthrough",
            description="Sub-clip: Widen rear window, refresh takeoff, and export TXT/CSV.",
            plan_rel_path="examples/demo_houses/2 Story 3 Bed 2 Bath with Garage.esk",
            requires_pro=True,
            parent_scenario_id="pro_ep01_framing_takeoff",
            clip_label="Clip 3: Live Recalc & Export",
            default_target_sec=150.0,
            builder=build_ep01_clip3_live_recalc,
        )
    )

    register_scenario(
        DemoScenario(
            scenario_id="pro_ep02_pricing_estimate",
            title="Ep 2: Pricing, Waste, Markup & Client Quote",
            category="pro_walkthrough",
            description=(
                "Split 2D/3D remodel overview, unit costs, trade grouping & markup, "
                "Herringbone tile swap delta, and Client Quote PDF/CSV."
            ),
            plan_rel_path="examples/bathroom_remodel/Remodel Bathroom.esk",
            requires_pro=True,
            default_target_sec=450.0,
            builder=build_ep02_pricing_estimate,
        )
    )
    register_scenario(
        DemoScenario(
            scenario_id="pro_ep02_clip1_unit_rates",
            title="Ep 2 Clip 1: Specs, Unit Rates & Markup",
            category="pro_walkthrough",
            description="Sub-clip: 2D/3D overview, Manage Materials, unit costs, waste & markup.",
            plan_rel_path="examples/bathroom_remodel/Remodel Bathroom.esk",
            requires_pro=True,
            parent_scenario_id="pro_ep02_pricing_estimate",
            clip_label="Clip 1: Rates & Markup",
            default_target_sec=300.0,
            builder=build_ep02_clip1_unit_rates,
        )
    )
    register_scenario(
        DemoScenario(
            scenario_id="pro_ep02_clip2_margin_swap",
            title="Ep 2 Clip 2: Herringbone Swap & Client Quote",
            category="pro_walkthrough",
            description="Sub-clip: Herringbone tile swap, live bid delta & Client Quote PDF/CSV.",
            plan_rel_path="examples/bathroom_remodel/Remodel Bathroom.esk",
            requires_pro=True,
            parent_scenario_id="pro_ep02_pricing_estimate",
            clip_label="Clip 2: Swap & Quote",
            default_target_sec=150.0,
            builder=build_ep02_clip2_margin_swap,
        )
    )

    register_scenario(
        DemoScenario(
            scenario_id="pro_ep03_plan_tags_schedules",
            title="Ep 3: Plan Tags & Live Architectural Schedules",
            category="pro_walkthrough",
            description=(
                "Unnumbered 2D pan to Plan Tags, Door/Window/Room/Material schedules, "
                "kitchen & bath zoom, window/door sync, and CSV/PDF export."
            ),
            plan_rel_path="examples/demo_houses/2 Bed 1.5 Bath 1200 sq ft.esk",
            requires_pro=True,
            default_target_sec=390.0,
            builder=build_ep03_plan_tags_schedules,
        )
    )
    register_scenario(
        DemoScenario(
            scenario_id="pro_ep03_clip1_schedule_tabs",
            title="Ep 3 Clip 1: Plan Pan, Schedules & Tag Zoom",
            category="pro_walkthrough",
            description="Sub-clip: 2D pan, schedule tabs tour & kitchen/bath tag zoom.",
            plan_rel_path="examples/demo_houses/2 Bed 1.5 Bath 1200 sq ft.esk",
            requires_pro=True,
            parent_scenario_id="pro_ep03_plan_tags_schedules",
            clip_label="Clip 1: Tabs & Tag Zoom",
            default_target_sec=255.0,
            builder=build_ep03_clip1_schedule_tabs,
        )
    )
    register_scenario(
        DemoScenario(
            scenario_id="pro_ep03_clip2_live_sync",
            title="Ep 3 Clip 2: Duplicate Opening & CSV/PDF Export",
            category="pro_walkthrough",
            description="Sub-clip: Duplicate window, flip door swing, schedule sync & PDF/CSV.",
            plan_rel_path="examples/demo_houses/2 Bed 1.5 Bath 1200 sq ft.esk",
            requires_pro=True,
            parent_scenario_id="pro_ep03_plan_tags_schedules",
            clip_label="Clip 2: Sync & Export",
            default_target_sec=135.0,
            builder=build_ep03_clip2_live_sync,
        )
    )

    register_scenario(
        DemoScenario(
            scenario_id="pro_ep04_bid_exports",
            title="Ep 4: Scaled PDFs, DXF Viewer & Excel Exports",
            category="pro_walkthrough",
            description=(
                "Annotated Split 2D/3D overview, ARCH D 1/4\"=1'-0\" PDFs, DXF Viewer "
                "layer tour, multi-tab .xlsx workbook tour, and series recap."
            ),
            plan_rel_path="examples/demo_houses/simple_two_story_colonial.esk",
            requires_pro=True,
            default_target_sec=450.0,
            builder=build_ep04_bid_exports,
        )
    )
    register_scenario(
        DemoScenario(
            scenario_id="pro_ep04_clip1_pdf_sheets",
            title="Ep 4 Clip 1: Annotated Overview & ARCH D PDFs",
            category="pro_walkthrough",
            description="Sub-clip: Split 2D/3D colonial overview, ARCH D Print & Schedule PDFs.",
            plan_rel_path="examples/demo_houses/simple_two_story_colonial.esk",
            requires_pro=True,
            parent_scenario_id="pro_ep04_bid_exports",
            clip_label="Clip 1: PDF Sheets",
            default_target_sec=165.0,
            builder=build_ep04_clip1_pdf_sheets,
        )
    )
    register_scenario(
        DemoScenario(
            scenario_id="pro_ep04_clip2_dxf_excel",
            title="Ep 4 Clip 2: DXF Viewer, Excel & Series Recap",
            category="pro_walkthrough",
            description="Sub-clip: DXF Viewer layer toggles, multi-tab .xlsx tour & recap.",
            plan_rel_path="examples/demo_houses/simple_two_story_colonial.esk",
            requires_pro=True,
            parent_scenario_id="pro_ep04_bid_exports",
            clip_label="Clip 2: DXF, Excel & Recap",
            default_target_sec=285.0,
            builder=build_ep04_clip2_dxf_excel,
        )
    )


_register_builtin_scenarios()

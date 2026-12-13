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


def _choreography_from_steps(
    snapshot: DemoProjectSnapshot,
    steps: list[DemoStep],
) -> DemoChoreography:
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
# Episode 1: Framing & Material Takeoff Walkthrough
# ---------------------------------------------------------------------------

def _ep01_act1_split_orbit() -> list[DemoStep]:
    phase = "Act 1 — Project Overview & Split 2D/3D"
    return [
        DemoStep(act=1, phase=phase, kind="load_plan", duration=0.8, payload={"fit": True}),
        wait_for_voiceover_beat(
            2.2,
            "VO: Open 2-story 3-bed home with attached garage",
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
            duration=4.2,
            payload={
                "orbit_dx": 195.0,
                "orbit_dy": -12.0,
                "zoom_delta": 0.4,
                "sun_start": 14.0,
                "sun_end": 15.2,
                "hud": "Split 2D/3D — Two-Story Exterior Framing Model",
            },
        ),
        wait_for_voiceover_beat(
            1.8,
            "VO: Inspect 2D plan alongside live 3D massing before takeoff",
            act=1,
            phase=phase,
        ),
        DemoStep(act=1, phase=phase, kind="set_view_mode", duration=0.5, payload={"mode": "2d"}),
    ]


def _ep01_act2_assemblies_and_takeoff(*, include_load: bool = False) -> list[DemoStep]:
    phase_asm = "Act 2 — 2x6 Exterior Wall Assemblies"
    phase_to = "Act 2 — Trade Takeoff & Lumber Optimization"
    steps: list[DemoStep] = []
    if include_load:
        steps.append(
            DemoStep(act=2, phase=phase_asm, kind="load_plan", duration=0.6, payload={"fit": True})
        )
    steps.extend(
        [
            DemoStep(
                act=2,
                phase=phase_asm,
                kind="pro_open_dialog",
                duration=0.7,
                payload={"dialog": "assemblies"},
            ),
            DemoStep(
                act=2,
                phase=phase_asm,
                kind="pro_interact_dialog",
                duration=2.4,
                payload={
                    "dialog": "assemblies",
                    "actions": [
                        {"action": "switch_tab", "tab": "Wall Assemblies"},
                        {"action": "select_listbox_row", "text": "2x6 Exterior R-21"},
                        {"action": "set_spin_button", "label": "Stud Spacing", "value": 16.0},
                        {"action": "click_button", "label": "Apply Exterior"},
                    ],
                },
            ),
            wait_for_voiceover_beat(
                2.2,
                "VO: Set all exterior walls to 2x6 16-inch O.C. R-21 assembly",
                act=2,
                phase=phase_asm,
            ),
            DemoStep(
                act=2,
                phase=phase_asm,
                kind="pro_close_dialog",
                duration=0.4,
                payload={"dialog": "assemblies"},
            ),
            DemoStep(
                act=2,
                phase=phase_to,
                kind="pro_open_dialog",
                duration=0.8,
                payload={"dialog": "takeoff"},
            ),
            DemoStep(
                act=2,
                phase=phase_to,
                kind="pro_interact_dialog",
                duration=1.6,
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
                phase=phase_to,
                kind="pro_interact_dialog",
                duration=1.6,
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
                phase=phase_to,
                kind="pro_interact_dialog",
                duration=1.8,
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
                phase=phase_to,
                kind="pro_interact_dialog",
                duration=1.8,
                payload={
                    "dialog": "takeoff",
                    "actions": [
                        {"action": "set_dropdown", "label": "Trade:", "selection": "Exterior"},
                        {"action": "set_dropdown", "label": "Trade:", "selection": "Roof Framing"},
                        {"action": "set_dropdown", "label": "Trade:", "selection": "Interior"},
                        {"action": "set_dropdown", "label": "Trade:", "selection": "All Trades"},
                    ],
                },
            ),
            wait_for_voiceover_beat(
                2.0,
                "VO: Review Foundation, Floor, Wall, Roof, Exterior & Interior trades",
                act=2,
                phase=phase_to,
            ),
            DemoStep(
                act=2,
                phase=phase_to,
                kind="pro_interact_dialog",
                duration=2.4,
                payload={
                    "dialog": "takeoff",
                    "actions": [
                        {"action": "switch_tab", "tab": "Assumptions"},
                        {"action": "set_entry", "label": "plate_stock_ft", "text": "10"},
                        {"action": "set_entry", "label": "plate_stock_ft", "text": "12"},
                        {"action": "set_entry", "label": "lumber_stock_ft", "text": "16"},
                        {"action": "set_entry", "label": "sheathing_waste_pct", "text": "8"},
                    ],
                },
            ),
            DemoStep(
                act=2,
                phase=phase_to,
                kind="pro_interact_dialog",
                duration=2.2,
                payload={
                    "dialog": "takeoff",
                    "actions": [
                        {"action": "switch_tab", "tab": "Cut List & Waste"},
                        {
                            "action": "set_check_button",
                            "label": "Optimize stock lengths",
                            "active": True,
                        },
                        {"action": "scroll", "fraction": 0.35},
                    ],
                },
            ),
            wait_for_voiceover_beat(
                2.4,
                "VO: Toggle stock-length optimization across 10', 12', and 16' lumber",
                act=2,
                phase=phase_to,
            ),
            DemoStep(
                act=2,
                phase=phase_to,
                kind="pro_close_dialog",
                duration=0.4,
                payload={"dialog": "takeoff"},
            ),
        ]
    )
    return steps


def _ep01_act3_live_recalc(*, include_load: bool = False) -> list[DemoStep]:
    phase = "Act 3 — Live Window Edit & Takeoff Recalculation"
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
                duration=1.1,
                payload={"target": "rear_living_window"},
            ),
            wait_for_voiceover_beat(
                1.6,
                "VO: Widen rear living room window by 24 inches in 2D",
                act=3,
                phase=phase,
            ),
            DemoStep(
                act=3,
                phase=phase,
                kind="modify_canvas_element",
                duration=1.4,
                payload={"op": "widen_window", "delta_width": 24.0},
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
                duration=2.0,
                payload={
                    "dialog": "takeoff",
                    "actions": [
                        {"action": "click_button", "label": "Recalculate"},
                        {"action": "set_dropdown", "label": "Trade:", "selection": "Framing"},
                        {"action": "set_dropdown", "label": "Trade:", "selection": "Exterior"},
                    ],
                },
            ),
            wait_for_voiceover_beat(
                2.4,
                "VO: Headers and exterior sheathing recalculate immediately",
                act=3,
                phase=phase,
            ),
            DemoStep(
                act=3,
                phase=phase,
                kind="pro_close_dialog",
                duration=0.4,
                payload={"dialog": "takeoff"},
            ),
        ]
    )
    return steps


def build_ep01_framing_takeoff(
    snapshot: DemoProjectSnapshot,
    config: DemoReplayConfig | None = None,
) -> DemoChoreography:
    """Episode 1: Framing, Assemblies & Material Takeoff walkthrough."""
    _ = config
    steps = (
        _ep01_act1_split_orbit()
        + _ep01_act2_assemblies_and_takeoff()
        + _ep01_act3_live_recalc()
    )
    return _choreography_from_steps(snapshot, steps)


def build_ep01_clip1_assemblies(
    snapshot: DemoProjectSnapshot, config: DemoReplayConfig | None = None
) -> DemoChoreography:
    _ = config
    return _choreography_from_steps(snapshot, _ep01_act1_split_orbit())


def build_ep01_clip2_lumber_opt(
    snapshot: DemoProjectSnapshot, config: DemoReplayConfig | None = None
) -> DemoChoreography:
    _ = config
    return _choreography_from_steps(
        snapshot, _ep01_act2_assemblies_and_takeoff(include_load=True)
    )


def build_ep01_clip3_live_recalc(
    snapshot: DemoProjectSnapshot, config: DemoReplayConfig | None = None
) -> DemoChoreography:
    _ = config
    return _choreography_from_steps(snapshot, _ep01_act3_live_recalc(include_load=True))


# ---------------------------------------------------------------------------
# Episode 2: Pricing, Unit Rates & Bid Proposal Walkthrough
# ---------------------------------------------------------------------------

def _ep02_act1_manage_materials() -> list[DemoStep]:
    phase = "Act 1 — Manage Materials & Waste Specs"
    return [
        DemoStep(act=1, phase=phase, kind="load_plan", duration=0.8, payload={"fit": True}),
        wait_for_voiceover_beat(
            2.0,
            "VO: Open bathroom remodel project and configure material specs",
            act=1,
            phase=phase,
        ),
        DemoStep(
            act=1,
            phase=phase,
            kind="pro_open_dialog",
            duration=0.7,
            payload={"dialog": "manage_materials"},
        ),
        DemoStep(
            act=1,
            phase=phase,
            kind="pro_interact_dialog",
            duration=2.4,
            payload={
                "dialog": "manage_materials",
                "actions": [
                    {"action": "switch_tab", "tab": "Interior"},
                    {
                        "action": "set_dropdown",
                        "label": "Drywall Thickness:",
                        "selection": '5/8" Type X',
                    },
                    {"action": "set_spin_button", "label": "Room Flooring Waste", "value": 15.0},
                ],
            },
        ),
        wait_for_voiceover_beat(
            2.0,
            "VO: Set moisture-resistant drywall spec and 15% tile flooring waste",
            act=1,
            phase=phase,
        ),
        DemoStep(
            act=1,
            phase=phase,
            kind="pro_close_dialog",
            duration=0.4,
            payload={"dialog": "manage_materials", "response": "ok"},
        ),
    ]


def _ep02_act2_estimate_cost(*, include_load: bool = False) -> list[DemoStep]:
    phase = "Act 2 — Unit Pricing, Overhead & Profit Margin"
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
                payload={"dialog": "estimate_cost"},
            ),
            DemoStep(
                act=2,
                phase=phase,
                kind="pro_interact_dialog",
                duration=2.6,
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
                                "fixtures_schedule:double_bath_vanity": {
                                    "material_unit_cost": 890.00,
                                },
                            },
                        },
                        {"action": "set_dropdown", "label": "Trade:", "selection": "Interior"},
                        {"action": "scroll", "fraction": 0.45},
                    ],
                },
            ),
            wait_for_voiceover_beat(
                2.2,
                "VO: Update porcelain tile, drywall, and vanity unit rates + 15% tile waste",
                act=2,
                phase=phase,
            ),
            DemoStep(
                act=2,
                phase=phase,
                kind="pro_interact_dialog",
                duration=2.6,
                payload={
                    "dialog": "estimate_cost",
                    "actions": [
                        {"action": "switch_tab", "tab": "Rates, Tax & Markup"},
                        {"action": "set_spin_button", "label": "Global Waste", "value": 15.0},
                        {"action": "set_spin_button", "label": "Overhead", "value": 12.0},
                        {"action": "set_spin_button", "label": "Profit / Markup", "value": 20.0},
                        {
                            "action": "set_dropdown",
                            "label": "Profit Calculation Mode:",
                            "selection": "Gross Margin",
                        },
                        {"action": "switch_tab", "tab": "Bid Summary"},
                    ],
                },
            ),
            wait_for_voiceover_beat(
                2.2,
                "VO: Configure overhead and gross-margin profit targets in Bid Summary",
                act=2,
                phase=phase,
            ),
            DemoStep(
                act=2,
                phase=phase,
                kind="pro_close_dialog",
                duration=0.4,
                payload={"dialog": "estimate_cost"},
            ),
        ]
    )
    return steps


def _ep02_act3_swap_and_quote(*, include_load: bool = False) -> list[DemoStep]:
    phase = "Act 3 — Swap Finish, Updated Bid & Quote PDF/CSV"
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
                duration=1.0,
                payload={"target": "bathroom_center"},
            ),
            DemoStep(
                act=3,
                phase=phase,
                kind="modify_canvas_element",
                duration=1.5,
                payload={"op": "swap_bathroom_finish_and_fixture"},
            ),
            wait_for_voiceover_beat(
                1.8,
                "VO: Swap bathroom floor pattern to hex tile and upgrade vanity fixture",
                act=3,
                phase=phase,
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
                duration=2.0,
                payload={
                    "dialog": "estimate_cost",
                    "actions": [
                        {
                            "action": "set_dropdown",
                            "label": "View:",
                            "selection": "Client Bid Proposal",
                        },
                        {"action": "switch_tab", "tab": "Bid Summary"},
                    ],
                },
            ),
            wait_for_voiceover_beat(
                2.2,
                "VO: Inspect updated Client Bid Proposal total and Export PDF / CSV actions",
                act=3,
                phase=phase,
            ),
            DemoStep(
                act=3,
                phase=phase,
                kind="pro_open_dialog",
                duration=0.8,
                payload={"dialog": "cost_pdf"},
            ),
            wait_for_voiceover_beat(
                1.8,
                "VO: Branded Client Quote PDF ready to send",
                act=3,
                phase=phase,
            ),
            DemoStep(
                act=3,
                phase=phase,
                kind="pro_close_dialog",
                duration=0.4,
                payload={"dialog": "cost_pdf"},
            ),
            DemoStep(
                act=3,
                phase=phase,
                kind="pro_close_dialog",
                duration=0.4,
                payload={"dialog": "estimate_cost"},
            ),
        ]
    )
    return steps


def build_ep02_pricing_estimate(
    snapshot: DemoProjectSnapshot,
    config: DemoReplayConfig | None = None,
) -> DemoChoreography:
    """Episode 2: Material Pricing, Waste, Markup & Client Quote walkthrough."""
    _ = config
    steps = (
        _ep02_act1_manage_materials()
        + _ep02_act2_estimate_cost()
        + _ep02_act3_swap_and_quote()
    )
    return _choreography_from_steps(snapshot, steps)


def build_ep02_clip1_unit_rates(
    snapshot: DemoProjectSnapshot, config: DemoReplayConfig | None = None
) -> DemoChoreography:
    _ = config
    return _choreography_from_steps(
        snapshot, _ep02_act1_manage_materials() + _ep02_act2_estimate_cost()
    )


def build_ep02_clip2_margin_swap(
    snapshot: DemoProjectSnapshot, config: DemoReplayConfig | None = None
) -> DemoChoreography:
    _ = config
    return _choreography_from_steps(snapshot, _ep02_act3_swap_and_quote(include_load=True))


# ---------------------------------------------------------------------------
# Episode 3: Architectural Schedules & Live 2D Plan Tags Walkthrough
# ---------------------------------------------------------------------------

def _ep03_act1_schedule_tabs() -> list[DemoStep]:
    phase = "Act 1 — Door, Window, Room & Material Schedules"
    return [
        DemoStep(act=1, phase=phase, kind="load_plan", duration=0.8, payload={"fit": True}),
        wait_for_voiceover_beat(
            1.8,
            "VO: Open 2-bed 1.5-bath 1,200 sq ft plan and launch Schedules",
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
        DemoStep(
            act=1,
            phase=phase,
            kind="pro_interact_dialog",
            duration=1.6,
            payload={
                "dialog": "schedules",
                "actions": [
                    {"action": "switch_tab", "tab": "Door Schedule"},
                    {"action": "scroll", "fraction": 0.3},
                ],
            },
        ),
        DemoStep(
            act=1,
            phase=phase,
            kind="pro_interact_dialog",
            duration=1.6,
            payload={
                "dialog": "schedules",
                "actions": [
                    {"action": "switch_tab", "tab": "Window Schedule"},
                    {"action": "scroll", "fraction": 0.3},
                ],
            },
        ),
        DemoStep(
            act=1,
            phase=phase,
            kind="pro_interact_dialog",
            duration=1.6,
            payload={
                "dialog": "schedules",
                "actions": [
                    {"action": "switch_tab", "tab": "Room Finish Schedule"},
                    {"action": "switch_tab", "tab": "Material Schedule"},
                    {"action": "scroll", "fraction": 0.4},
                ],
            },
        ),
        wait_for_voiceover_beat(
            2.2,
            "VO: Step through Door, Window, Room Finish, and Cabinet/Material schedules",
            act=1,
            phase=phase,
        ),
    ]


def _ep03_act2_plan_tags(*, include_load: bool = False) -> list[DemoStep]:
    phase = "Act 2 — Place 2D Plan Tags & Zoom Openings"
    steps: list[DemoStep] = []
    if include_load:
        steps.extend(
            [
                DemoStep(
                    act=2, phase=phase, kind="load_plan", duration=0.6, payload={"fit": True}
                ),
                DemoStep(
                    act=2,
                    phase=phase,
                    kind="pro_open_dialog",
                    duration=0.7,
                    payload={"dialog": "schedules"},
                ),
            ]
        )
    steps.extend(
        [
            DemoStep(
                act=2,
                phase=phase,
                kind="pro_interact_dialog",
                duration=1.6,
                payload={
                    "dialog": "schedules",
                    "actions": [
                        {"action": "set_check_button", "label": "Place Room Tags", "active": True},
                        {"action": "click_button", "label": "Place / Update 2D Tags"},
                    ],
                },
            ),
            wait_for_voiceover_beat(
                1.8,
                "VO: Toggle D1, W1, R1 plan tags directly onto the 2D drawing canvas",
                act=2,
                phase=phase,
            ),
            DemoStep(
                act=2,
                phase=phase,
                kind="pro_close_dialog",
                duration=0.4,
                payload={"dialog": "schedules"},
            ),
            DemoStep(
                act=2,
                phase=phase,
                kind="camera_zoom_to",
                duration=1.2,
                payload={"target": "labeled_opening"},
            ),
            wait_for_voiceover_beat(
                2.0,
                "VO: Zoom into tagged bedroom window and door callouts",
                act=2,
                phase=phase,
            ),
        ]
    )
    return steps


def _ep03_act3_duplicate_and_sync(*, include_load: bool = False) -> list[DemoStep]:
    phase = "Act 3 — Duplicate Window, Flip Door & Live Schedule Sync"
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
                kind="modify_canvas_element",
                duration=1.5,
                payload={"op": "duplicate_window_and_flip_door"},
            ),
            wait_for_voiceover_beat(
                2.0,
                "VO: Duplicate bedroom window and flip door swing on canvas",
                act=3,
                phase=phase,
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
                duration=2.0,
                payload={
                    "dialog": "schedules",
                    "actions": [
                        {"action": "click_button", "label": "Place / Update 2D Tags"},
                        {"action": "click_button", "label": "Refresh"},
                        {"action": "switch_tab", "tab": "Window Schedule"},
                        {"action": "switch_tab", "tab": "Door Schedule"},
                    ],
                },
            ),
            wait_for_voiceover_beat(
                2.2,
                "VO: Schedule counts and door swing direction update automatically",
                act=3,
                phase=phase,
            ),
            DemoStep(
                act=3,
                phase=phase,
                kind="pro_close_dialog",
                duration=0.4,
                payload={"dialog": "schedules"},
            ),
        ]
    )
    return steps


def build_ep03_plan_tags_schedules(
    snapshot: DemoProjectSnapshot,
    config: DemoReplayConfig | None = None,
) -> DemoChoreography:
    """Episode 3: Architectural Schedules & Live 2D Plan Tags walkthrough."""
    _ = config
    steps = (
        _ep03_act1_schedule_tabs()
        + _ep03_act2_plan_tags()
        + _ep03_act3_duplicate_and_sync()
    )
    return _choreography_from_steps(snapshot, steps)


def build_ep03_clip1_schedule_tabs(
    snapshot: DemoProjectSnapshot, config: DemoReplayConfig | None = None
) -> DemoChoreography:
    _ = config
    return _choreography_from_steps(
        snapshot, _ep03_act1_schedule_tabs() + _ep03_act2_plan_tags()
    )


def build_ep03_clip2_live_sync(
    snapshot: DemoProjectSnapshot, config: DemoReplayConfig | None = None
) -> DemoChoreography:
    _ = config
    return _choreography_from_steps(snapshot, _ep03_act3_duplicate_and_sync(include_load=True))


# ---------------------------------------------------------------------------
# Episode 4: Construction Sheets, DXF CAD & Excel Bid Exports
# ---------------------------------------------------------------------------

def _ep04_act1_pdf_and_print() -> list[DemoStep]:
    phase_pr = "Act 1 — Scaled Print Preview & Title Block"
    phase_sched = "Act 1 — Appended PDF Schedules"
    return [
        DemoStep(act=1, phase=phase_pr, kind="load_plan", duration=0.8, payload={"fit": True}),
        wait_for_voiceover_beat(
            1.8,
            "VO: Open two-story colonial construction set for permit & bid exports",
            act=1,
            phase=phase_pr,
        ),
        DemoStep(
            act=1,
            phase=phase_pr,
            kind="pro_open_dialog",
            duration=0.8,
            payload={"dialog": "print"},
        ),
        DemoStep(
            act=1,
            phase=phase_pr,
            kind="pro_interact_dialog",
            duration=2.4,
            payload={
                "dialog": "print",
                "actions": [
                    {"action": "switch_tab", "tab": "Page"},
                    {"action": "set_dropdown", "label": "Paper size", "selection": "Tabloid"},
                    {"action": "set_dropdown", "label": "Paper size", "selection": "Arch D"},
                    {"action": "set_dropdown", "label": "Orientation", "selection": "Landscape"},
                    {"action": "set_dropdown", "label": "Scale", "selection": '1/4" = 1\'-0"'},
                ],
            },
        ),
        wait_for_voiceover_beat(
            2.0,
            "VO: Configure ARCH D / Tabloid sheet size at 1/4 inch = 1 foot scale",
            act=1,
            phase=phase_pr,
        ),
        DemoStep(
            act=1,
            phase=phase_pr,
            kind="pro_interact_dialog",
            duration=2.4,
            payload={
                "dialog": "print",
                "actions": [
                    {"action": "switch_tab", "tab": "Title Block"},
                    {"action": "set_check_button", "label": "Include title block", "active": True},
                    {"action": "set_entry", "label": "Company", "text": "Summit Ridge Builders"},
                    {"action": "set_entry", "label": "Client", "text": "Colonial Residence"},
                    {"action": "set_entry", "label": "Job number", "text": "2026-042"},
                    {"action": "set_entry", "label": "Drawing title", "text": "Floor Plans"},
                ],
            },
        ),
        wait_for_voiceover_beat(
            1.8,
            "VO: Fill out architectural title block metadata on multi-page preview",
            act=1,
            phase=phase_pr,
        ),
        DemoStep(
            act=1,
            phase=phase_pr,
            kind="pro_close_dialog",
            duration=0.4,
            payload={"dialog": "print"},
        ),
        DemoStep(
            act=1,
            phase=phase_sched,
            kind="pro_open_dialog",
            duration=0.8,
            payload={"dialog": "schedules_pdf"},
        ),
        DemoStep(
            act=1,
            phase=phase_sched,
            kind="pro_interact_dialog",
            duration=1.8,
            payload={
                "dialog": "schedules_pdf",
                "actions": [
                    {"action": "switch_tab", "tab": "Content"},
                    {"action": "set_check_button", "label": "Door Schedule", "active": True},
                    {"action": "set_check_button", "label": "Window Schedule", "active": True},
                    {"action": "set_check_button", "label": "Room Finish Schedule", "active": True},
                    {"action": "set_check_button", "label": "Material & Assembly", "active": True},
                ],
            },
        ),
        wait_for_voiceover_beat(
            1.8,
            "VO: Append formatted Door, Window, Room & Material schedules to PDF set",
            act=1,
            phase=phase_sched,
        ),
        DemoStep(
            act=1,
            phase=phase_sched,
            kind="pro_close_dialog",
            duration=0.4,
            payload={"dialog": "schedules_pdf"},
        ),
    ]


def _ep04_act2_dxf_export_and_viewer(*, include_load: bool = False) -> list[DemoStep]:
    phase = "Act 2 — DXF CAD Export & Built-in Layer Viewer"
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
                kind="pro_export_file",
                duration=0.9,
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
                1.8,
                "VO: Open exported .dxf directly in Pro's built-in CAD Viewer",
                act=2,
                phase=phase,
            ),
            DemoStep(
                act=2,
                phase=phase,
                kind="pro_interact_dialog",
                duration=2.6,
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
                            "layers": ["WINDOWS", "DOORS", "SCHEDULE_TABLES"],
                            "visible": True,
                        },
                        {"action": "click_button", "label": "Fit All"},
                    ],
                },
            ),
            wait_for_voiceover_beat(
                2.0,
                "VO: Toggle CAD layers for walls, openings, tags, and schedule tables",
                act=2,
                phase=phase,
            ),
            DemoStep(
                act=2,
                phase=phase,
                kind="pro_close_dialog",
                duration=0.4,
                payload={"dialog": "dxf_viewer"},
            ),
        ]
    )
    return steps


def _ep04_act3_excel_export(*, include_load: bool = False) -> list[DemoStep]:
    phase = "Act 3 — Multi-Tab Excel (.xlsx) Bid & Schedule Export"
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
                kind="pro_export_file",
                duration=1.2,
                payload={"format": "xlsx"},
            ),
            wait_for_voiceover_beat(
                2.4,
                "VO: Multi-tab Excel .xlsx workbooks generated for Executive Bid, BOM & Schedules",
                act=3,
                phase=phase,
            ),
        ]
    )
    return steps


def build_ep04_bid_exports(
    snapshot: DemoProjectSnapshot,
    config: DemoReplayConfig | None = None,
) -> DemoChoreography:
    """Episode 4: Permit PDFs, DXF CAD Viewer & Multi-Tab Excel Bid Exports."""
    _ = config
    steps = (
        _ep04_act1_pdf_and_print()
        + _ep04_act2_dxf_export_and_viewer()
        + _ep04_act3_excel_export()
    )
    return _choreography_from_steps(snapshot, steps)


def build_ep04_clip1_pdf_sheets(
    snapshot: DemoProjectSnapshot, config: DemoReplayConfig | None = None
) -> DemoChoreography:
    _ = config
    return _choreography_from_steps(snapshot, _ep04_act1_pdf_and_print())


def build_ep04_clip2_dxf_excel(
    snapshot: DemoProjectSnapshot, config: DemoReplayConfig | None = None
) -> DemoChoreography:
    _ = config
    return _choreography_from_steps(
        snapshot,
        _ep04_act2_dxf_export_and_viewer(include_load=True) + _ep04_act3_excel_export(),
    )


def _register_builtin_scenarios() -> None:
    register_scenario(
        DemoScenario(
            scenario_id="pro_ep01_framing_takeoff",
            title="Ep 1: Framing, Assemblies & Lumber Takeoff",
            category="pro_walkthrough",
            description=(
                "Split 2D/3D orbit, 2x6 16\" O.C. wall assemblies, trade takeoff, "
                "lumber optimization, and live window-resize recalculation."
            ),
            plan_rel_path="examples/demo_houses/2 Story 3 Bed 2 Bath with Garage.esk",
            requires_pro=True,
            builder=build_ep01_framing_takeoff,
        )
    )
    register_scenario(
        DemoScenario(
            scenario_id="pro_ep01_clip1_assemblies",
            title="Ep 1 Clip 1: Split 2D/3D & Wall Assemblies",
            category="pro_walkthrough",
            description="Sub-clip: Split 2D/3D view and exterior orbit overview.",
            plan_rel_path="examples/demo_houses/2 Story 3 Bed 2 Bath with Garage.esk",
            requires_pro=True,
            parent_scenario_id="pro_ep01_framing_takeoff",
            clip_label="Clip 1: Split 2D/3D",
            builder=build_ep01_clip1_assemblies,
        )
    )
    register_scenario(
        DemoScenario(
            scenario_id="pro_ep01_clip2_lumber_opt",
            title="Ep 1 Clip 2: Assemblies & Lumber Optimization",
            category="pro_walkthrough",
            description=(
                "Sub-clip: 2x6 16\" O.C. assembly, trade takeoff, and cut-list optimization."
            ),
            plan_rel_path="examples/demo_houses/2 Story 3 Bed 2 Bath with Garage.esk",
            requires_pro=True,
            parent_scenario_id="pro_ep01_framing_takeoff",
            clip_label="Clip 2: Lumber Opt",
            builder=build_ep01_clip2_lumber_opt,
        )
    )
    register_scenario(
        DemoScenario(
            scenario_id="pro_ep01_clip3_live_recalc",
            title="Ep 1 Clip 3: Window Edit & Live Recalculation",
            category="pro_walkthrough",
            description="Sub-clip: Widen rear living room window and refresh header/sheathing.",
            plan_rel_path="examples/demo_houses/2 Story 3 Bed 2 Bath with Garage.esk",
            requires_pro=True,
            parent_scenario_id="pro_ep01_framing_takeoff",
            clip_label="Clip 3: Live Recalc",
            builder=build_ep01_clip3_live_recalc,
        )
    )

    register_scenario(
        DemoScenario(
            scenario_id="pro_ep02_pricing_estimate",
            title="Ep 2: Pricing, Waste, Markup & Client Quote",
            category="pro_walkthrough",
            description=(
                "Bathroom remodel unit rates, 15% tile waste, overhead & profit margin, "
                "finish/fixture swap, and Client Proposal PDF/CSV."
            ),
            plan_rel_path="examples/bathroom_remodel/Remodel Bathroom.esk",
            requires_pro=True,
            builder=build_ep02_pricing_estimate,
        )
    )
    register_scenario(
        DemoScenario(
            scenario_id="pro_ep02_clip1_unit_rates",
            title="Ep 2 Clip 1: Material Specs & Unit Rates",
            category="pro_walkthrough",
            description="Sub-clip: Manage Materials waste + unit rate overrides & margin.",
            plan_rel_path="examples/bathroom_remodel/Remodel Bathroom.esk",
            requires_pro=True,
            parent_scenario_id="pro_ep02_pricing_estimate",
            clip_label="Clip 1: Unit Rates",
            builder=build_ep02_clip1_unit_rates,
        )
    )
    register_scenario(
        DemoScenario(
            scenario_id="pro_ep02_clip2_margin_swap",
            title="Ep 2 Clip 2: Finish Swap & Bid Proposal",
            category="pro_walkthrough",
            description="Sub-clip: Swap floor pattern/fixture and present updated Quote PDF.",
            plan_rel_path="examples/bathroom_remodel/Remodel Bathroom.esk",
            requires_pro=True,
            parent_scenario_id="pro_ep02_pricing_estimate",
            clip_label="Clip 2: Quote & Swap",
            builder=build_ep02_clip2_margin_swap,
        )
    )

    register_scenario(
        DemoScenario(
            scenario_id="pro_ep03_plan_tags_schedules",
            title="Ep 3: Plan Tags & Live Architectural Schedules",
            category="pro_walkthrough",
            description=(
                "Step through Door, Window, Room, and Material schedules, place D1/W1/R1 "
                "plan tags, duplicate a window & flip door swing for live count sync."
            ),
            plan_rel_path="examples/demo_houses/2 Bed 1.5 Bath 1200 sq ft.esk",
            requires_pro=True,
            builder=build_ep03_plan_tags_schedules,
        )
    )
    register_scenario(
        DemoScenario(
            scenario_id="pro_ep03_clip1_schedule_tabs",
            title="Ep 3 Clip 1: Schedule Tabs & 2D Plan Tags",
            category="pro_walkthrough",
            description="Sub-clip: Browse all 4 schedule tabs and toggle D1/W1/R1 tags on canvas.",
            plan_rel_path="examples/demo_houses/2 Bed 1.5 Bath 1200 sq ft.esk",
            requires_pro=True,
            parent_scenario_id="pro_ep03_plan_tags_schedules",
            clip_label="Clip 1: Tags & Tabs",
            builder=build_ep03_clip1_schedule_tabs,
        )
    )
    register_scenario(
        DemoScenario(
            scenario_id="pro_ep03_clip2_live_sync",
            title="Ep 3 Clip 2: Duplicate Opening & Schedule Sync",
            category="pro_walkthrough",
            description="Sub-clip: Duplicate window, flip door swing, and watch schedule update.",
            plan_rel_path="examples/demo_houses/2 Bed 1.5 Bath 1200 sq ft.esk",
            requires_pro=True,
            parent_scenario_id="pro_ep03_plan_tags_schedules",
            clip_label="Clip 2: Live Sync",
            builder=build_ep03_clip2_live_sync,
        )
    )

    register_scenario(
        DemoScenario(
            scenario_id="pro_ep04_bid_exports",
            title="Ep 4: Scaled PDFs, DXF Viewer & Excel Exports",
            category="pro_walkthrough",
            description=(
                "ARCH D / Tabloid 1/4\"=1'-0\" PDF sheets with title block and schedules, "
                "DXF export in CAD Viewer with layer toggles, and multi-tab Excel workbooks."
            ),
            plan_rel_path="examples/demo_houses/simple_two_story_colonial.esk",
            requires_pro=True,
            builder=build_ep04_bid_exports,
        )
    )
    register_scenario(
        DemoScenario(
            scenario_id="pro_ep04_clip1_pdf_sheets",
            title="Ep 4 Clip 1: ARCH D Print & Schedule PDFs",
            category="pro_walkthrough",
            description="Sub-clip: Scaled Print Dialog, title block, and Schedules PDF preview.",
            plan_rel_path="examples/demo_houses/simple_two_story_colonial.esk",
            requires_pro=True,
            parent_scenario_id="pro_ep04_bid_exports",
            clip_label="Clip 1: PDF Sheets",
            builder=build_ep04_clip1_pdf_sheets,
        )
    )
    register_scenario(
        DemoScenario(
            scenario_id="pro_ep04_clip2_dxf_excel",
            title="Ep 4 Clip 2: DXF Viewer & Excel Workbooks",
            category="pro_walkthrough",
            description="Sub-clip: Export DXF, toggle CAD layers, and export multi-tab .xlsx.",
            plan_rel_path="examples/demo_houses/simple_two_story_colonial.esk",
            requires_pro=True,
            parent_scenario_id="pro_ep04_bid_exports",
            clip_label="Clip 2: DXF & Excel",
            builder=build_ep04_clip2_dxf_excel,
        )
    )


_register_builtin_scenarios()

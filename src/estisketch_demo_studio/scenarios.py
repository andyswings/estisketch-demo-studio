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
        # Human-like UIActor core tutorial step kinds
        "reset_blank_plan",
        "ui_click_widget",
        "ui_open_menu",
        "ui_select_dropdown",
        "ui_hover_widget",
        "ui_type_into_dialog",
        "ui_click_canvas",
        "ui_drag_canvas",
        "ui_trigger_wall_length",
        "ui_finish_wall_chain",
        "ui_edit_selected_property",
        "ui_set_spin",
        "ui_fit_bounds",
        "ui_open_dialog_action",
        "ui_load_dialog_file",
        "ui_dialog_type",
        "ui_dialog_select_combo",
        "ui_dialog_toggle_switch",
        "ui_fixture_browser_pick",
        "ui_set_fixture_tool",
        # Episode 4: Blueprint tracing, live 3D walkthrough, summary & native raytracer
        "walk_3d",
        "ui_import_blueprint",
        "ui_blueprint_straighten_drag",
        "ui_blueprint_apply_straighten",
        "ui_blueprint_click_px",
        "ui_3d_set_camera_state",
        "ui_3d_click_hud",
        "ui_3d_set_sun_time",
        "ui_open_summary_panel",
        "ui_photo_render_configure_and_run",
        "ui_photo_render_save",
        # Episode 5: Exports, Blender (.glb), MCP automation, diagnostics & add-ons
        "ui_image_export_configure_and_save",
        "ui_export_glb_direct",
        "ui_mcp_dialog_demo",
        "ui_crash_dialog_inspect",
        "ui_addon_manager_browse",
        "ui_run_mcp_broll_client",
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


def scenario_ep1_getting_started_2d(
    snapshot: DemoProjectSnapshot,
    config: DemoReplayConfig | None = None,
) -> DemoChoreography:
    """Core Tutorial Ep 1: Getting Started — Your First Floor Plan in 2D.

    Strictly covers open-source EstiSketch core (no EstiSketch Pro features)
    using human-like ``UIActor`` interactions across menus, dialogs, dropdowns,
    typing, snapping, cleanup, dimensions, annotations, and live 3D preview.
    """
    _ = config
    plan_bounds = (-64.0, -76.0, 448.0, 384.0)
    steps: list[DemoStep] = []

    # ── Phase 1: Hook Clip — Load completed 2D plan, flip to 3D, smooth orbit (~16s) ──
    p1 = "Hook: 2D Floor Plan to Live 3D Showcase"
    steps.extend(
        [
            DemoStep(act=1, phase=p1, kind="load_plan", duration=0.8, payload={"fit": True, "show_properties": False}),
            DemoStep(act=1, phase=p1, kind="pause", duration=3.5, payload={}),
            DemoStep(act=1, phase=p1, kind="ui_click_widget", duration=0.8, payload={"target": "view:3d", "move_duration": 0.44}),
            DemoStep(
                act=1,
                phase=p1,
                kind="enter_3d",
                duration=0.9,
                payload={
                    "time_of_day": 14.0,
                    "keep_view_mode": True,
                    "hide_ceilings": False,
                    "initial_orbit_dy": -60.0,
                    "initial_zoom_delta": 0.8,
                },
            ),
            DemoStep(
                act=1,
                phase=p1,
                kind="orbit_3d",
                duration=6.5,
                payload={
                    "orbit_dx": 210.0,
                    "orbit_dy": -4.0,
                    "zoom_delta": 0.5,
                    "sun_start": 14.0,
                    "sun_end": 15.5,
                },
            ),
            DemoStep(act=1, phase=p1, kind="ui_click_widget", duration=0.8, payload={"target": "view:2d", "move_duration": 0.40}),
            DemoStep(act=1, phase=p1, kind="pause", duration=1.2, payload={}),
        ]
    )

    # ── Phase 2: Welcome Panel & Units Setup (~42s) ──
    p2 = "Welcome Panel & Building Units Setup"
    steps.extend(
        [
            DemoStep(act=1, phase=p2, kind="reset_blank_plan", duration=0.6, payload={"bounds": plan_bounds, "show_properties": True}),
            DemoStep(act=1, phase=p2, kind="pause", duration=1.2, payload={}),
            DemoStep(
                act=1,
                phase=p2,
                kind="ui_open_menu",
                duration=2.0,
                payload={"menu": "header:app", "item": "Welcome Panel", "hold_open_ms": 580},
            ),
            DemoStep(act=1, phase=p2, kind="pause", duration=2.4, payload={}),
            DemoStep(
                act=1,
                phase=p2,
                kind="ui_hover_widget",
                duration=6.2,
                payload={
                    "targets": ["welcome:sample_0", "welcome:sample_1", "welcome:sample_2"],
                    "dwell_ms": 1400,
                    "move_duration": 0.46,
                },
            ),
            DemoStep(act=1, phase=p2, kind="pause", duration=1.8, payload={}),
            DemoStep(act=1, phase=p2, kind="ui_click_widget", duration=1.0, payload={"target": "welcome:new_blank", "move_duration": 0.45}),
            DemoStep(act=1, phase=p2, kind="pause", duration=1.8, payload={}),
            DemoStep(act=1, phase=p2, kind="ui_click_widget", duration=1.0, payload={"target": "extra:settings", "move_duration": 0.46}),
            DemoStep(act=1, phase=p2, kind="pause", duration=2.2, payload={}),
            DemoStep(
                act=1,
                phase=p2,
                kind="ui_select_dropdown",
                duration=2.2,
                payload={"target": "settings:UNITS", "selection": "Metric (meters)", "hold_open_ms": 580},
            ),
            DemoStep(act=1, phase=p2, kind="pause", duration=3.8, payload={}),
            DemoStep(
                act=1,
                phase=p2,
                kind="ui_select_dropdown",
                duration=2.2,
                payload={"target": "settings:UNITS", "selection": "Imperial (feet & inches)", "hold_open_ms": 560},
            ),
            DemoStep(act=1, phase=p2, kind="pause", duration=2.2, payload={}),
            DemoStep(act=1, phase=p2, kind="ui_click_widget", duration=0.9, payload={"target": "dialog_btn:Settings|OK", "move_duration": 0.40}),
            DemoStep(act=1, phase=p2, kind="pause", duration=1.4, payload={}),
            DemoStep(
                act=1,
                phase=p2,
                kind="ui_hover_widget",
                duration=2.8,
                payload={"targets": ["status:units"], "dwell_ms": 1800, "move_duration": 0.50},
            ),
            DemoStep(act=1, phase=p2, kind="pause", duration=1.2, payload={}),
        ]
    )

    # ── Phase 3: Drawing Walls & Rooms (~92s) ──
    p3 = "Drawing Exterior Walls, Partitions & Rooms"
    steps.extend(
        [
            DemoStep(act=2, phase=p3, kind="reset_blank_plan", duration=0.5, payload={"bounds": plan_bounds, "show_properties": True}),
            DemoStep(act=2, phase=p3, kind="pause", duration=1.4, payload={}),
            DemoStep(act=2, phase=p3, kind="ui_click_widget", duration=0.9, payload={"target": "tool:draw_walls", "move_duration": 0.44}),
            DemoStep(act=2, phase=p3, kind="pause", duration=1.2, payload={}),
            # Start at top-left corner (0, 0) and drag direction right to trigger exact length input
            DemoStep(act=2, phase=p3, kind="ui_click_canvas", duration=1.0, payload={"point": (0.0, 0.0), "move_duration": 0.48}),
            DemoStep(act=2, phase=p3, kind="pause", duration=0.8, payload={}),
            DemoStep(act=2, phase=p3, kind="ui_trigger_wall_length", duration=1.1, payload={"direction_point": (160.0, 0.0)}),
            # North 32', East 24', South 32', West 24' (auto-prompted chain)
            DemoStep(act=2, phase=p3, kind="ui_type_into_dialog", duration=2.0, payload={"dialog_title": "Enter Wall Length", "text": "32'", "button": "OK", "ms_per_char": 62}),
            DemoStep(act=2, phase=p3, kind="pause", duration=1.6, payload={}),
            DemoStep(act=2, phase=p3, kind="ui_type_into_dialog", duration=2.0, payload={"dialog_title": "Enter Wall Length", "text": "24'", "button": "OK", "ms_per_char": 62}),
            DemoStep(act=2, phase=p3, kind="pause", duration=1.6, payload={}),
            DemoStep(act=2, phase=p3, kind="ui_type_into_dialog", duration=2.0, payload={"dialog_title": "Enter Wall Length", "text": "32'", "button": "OK", "ms_per_char": 62}),
            DemoStep(act=2, phase=p3, kind="pause", duration=1.6, payload={}),
            DemoStep(act=2, phase=p3, kind="ui_type_into_dialog", duration=2.0, payload={"dialog_title": "Enter Wall Length", "text": "24'", "button": "OK", "ms_per_char": 62}),
            DemoStep(act=2, phase=p3, kind="pause", duration=1.8, payload={}),
            # Cancel 5th auto-prompt & close wall chain
            DemoStep(act=2, phase=p3, kind="ui_click_widget", duration=0.9, payload={"target": "dialog_btn:Enter Wall Length|Cancel", "move_duration": 0.36}),
            DemoStep(act=2, phase=p3, kind="ui_finish_wall_chain", duration=0.4, payload={}),
            DemoStep(act=2, phase=p3, kind="pause", duration=2.4, payload={}),
            # Interior partition 1: center spine (192, 0) -> (192, 288)
            DemoStep(act=2, phase=p3, kind="ui_click_canvas", duration=1.1, payload={"point": (192.0, 0.0), "move_duration": 0.48}),
            DemoStep(act=2, phase=p3, kind="ui_click_canvas", duration=1.3, payload={"point": (192.0, 288.0), "move_duration": 0.65}),
            DemoStep(act=2, phase=p3, kind="ui_finish_wall_chain", duration=0.35, payload={}),
            DemoStep(act=2, phase=p3, kind="pause", duration=1.1, payload={}),
            # Interior partition 2: left divider (0, 144) -> (192, 144)
            DemoStep(act=2, phase=p3, kind="ui_click_canvas", duration=1.1, payload={"point": (0.0, 144.0), "move_duration": 0.50}),
            DemoStep(act=2, phase=p3, kind="ui_click_canvas", duration=1.3, payload={"point": (192.0, 144.0), "move_duration": 0.62}),
            DemoStep(act=2, phase=p3, kind="ui_finish_wall_chain", duration=0.35, payload={}),
            DemoStep(act=2, phase=p3, kind="pause", duration=1.1, payload={}),
            # Interior partition 3: right divider (192, 168) -> (384, 168)
            DemoStep(act=2, phase=p3, kind="ui_click_canvas", duration=1.1, payload={"point": (192.0, 168.0), "move_duration": 0.45}),
            DemoStep(act=2, phase=p3, kind="ui_click_canvas", duration=1.3, payload={"point": (384.0, 168.0), "move_duration": 0.62}),
            DemoStep(act=2, phase=p3, kind="ui_finish_wall_chain", duration=0.35, payload={}),
            DemoStep(act=2, phase=p3, kind="pause", duration=1.1, payload={}),
            # Interior partition 4 with intentional ~1.2" near-miss gap for Wall Cleanup demo
            DemoStep(act=2, phase=p3, kind="ui_click_canvas", duration=1.1, payload={"point": (288.0, 168.0), "move_duration": 0.45}),
            DemoStep(act=2, phase=p3, kind="ui_click_canvas", duration=1.2, payload={"point": (288.0, 286.8), "move_duration": 0.58}),
            DemoStep(act=2, phase=p3, kind="ui_finish_wall_chain", duration=0.35, payload={}),
            DemoStep(act=2, phase=p3, kind="pause", duration=2.2, payload={}),
            # Switch to Draw Rooms & double-click inside each closed region
            DemoStep(act=2, phase=p3, kind="ui_click_widget", duration=0.9, payload={"target": "tool:draw_rooms", "move_duration": 0.44}),
            DemoStep(act=2, phase=p3, kind="pause", duration=1.2, payload={}),
            DemoStep(act=2, phase=p3, kind="ui_click_canvas", duration=1.0, payload={"point": (96.0, 72.0), "n_press": 2, "move_duration": 0.48}),
            DemoStep(act=2, phase=p3, kind="pause", duration=1.5, payload={}),
            DemoStep(act=2, phase=p3, kind="ui_click_canvas", duration=1.0, payload={"point": (96.0, 216.0), "n_press": 2, "move_duration": 0.46}),
            DemoStep(act=2, phase=p3, kind="pause", duration=1.5, payload={}),
            DemoStep(act=2, phase=p3, kind="ui_click_canvas", duration=1.0, payload={"point": (288.0, 84.0), "n_press": 2, "move_duration": 0.48}),
            DemoStep(act=2, phase=p3, kind="pause", duration=1.5, payload={}),
            DemoStep(act=2, phase=p3, kind="ui_click_canvas", duration=1.0, payload={"point": (240.0, 228.0), "n_press": 2, "move_duration": 0.46}),
            DemoStep(act=2, phase=p3, kind="pause", duration=1.5, payload={}),
            DemoStep(act=2, phase=p3, kind="ui_click_canvas", duration=1.0, payload={"point": (336.0, 228.0), "n_press": 2, "move_duration": 0.46}),
            DemoStep(act=2, phase=p3, kind="pause", duration=1.6, payload={}),
            # Label each room via Properties Dock so labels & sq ft read clearly
            DemoStep(act=2, phase=p3, kind="ui_click_widget", duration=0.8, payload={"target": "tool:pointer", "move_duration": 0.38}),
            DemoStep(act=2, phase=p3, kind="ui_edit_selected_property", duration=1.9, payload={"object_type": "room", "index": 0, "text": "Kitchen", "ms_per_char": 58}),
            DemoStep(act=2, phase=p3, kind="pause", duration=0.8, payload={}),
            DemoStep(act=2, phase=p3, kind="ui_edit_selected_property", duration=2.2, payload={"object_type": "room", "index": 1, "text": "Living Room", "ms_per_char": 58}),
            DemoStep(act=2, phase=p3, kind="pause", duration=0.8, payload={}),
            DemoStep(act=2, phase=p3, kind="ui_edit_selected_property", duration=1.9, payload={"object_type": "room", "index": 2, "text": "Bedroom", "ms_per_char": 58}),
            DemoStep(act=2, phase=p3, kind="pause", duration=0.8, payload={}),
            DemoStep(act=2, phase=p3, kind="ui_edit_selected_property", duration=1.7, payload={"object_type": "room", "index": 3, "text": "Bath", "ms_per_char": 58}),
            DemoStep(act=2, phase=p3, kind="pause", duration=0.8, payload={}),
            DemoStep(act=2, phase=p3, kind="ui_edit_selected_property", duration=1.8, payload={"object_type": "room", "index": 4, "text": "Office", "ms_per_char": 58}),
            DemoStep(act=2, phase=p3, kind="pause", duration=2.4, payload={}),
        ]
    )

    # ── Phase 4: Doors, Windows, Wall Cleanup & Layout Checks (~78s) ──
    p4 = "Doors, Windows, Wall Cleanup & Layout Checks"
    steps.extend(
        [
            DemoStep(act=2, phase=p4, kind="ui_click_widget", duration=0.9, payload={"target": "tool:add_doors", "move_duration": 0.42}),
            DemoStep(act=2, phase=p4, kind="pause", duration=1.0, payload={}),
            # Front exterior door on South wall
            DemoStep(act=2, phase=p4, kind="ui_click_canvas", duration=1.0, payload={"point": (96.0, 288.0), "move_duration": 0.50}),
            DemoStep(act=2, phase=p4, kind="pause", duration=1.2, payload={}),
            # Select door & open preset sizes dropdown (window_door_sizes.json)
            DemoStep(
                act=2,
                phase=p4,
                kind="ui_edit_selected_property",
                duration=2.4,
                payload={"object_type": "door", "point": (96.0, 288.0), "dropdown_field": "width", "dropdown_selection": '36"', "hold_open_ms": 600},
            ),
            DemoStep(act=2, phase=p4, kind="pause", duration=1.5, payload={}),
            # Place 3 interior doors
            DemoStep(act=2, phase=p4, kind="ui_click_widget", duration=0.8, payload={"target": "tool:add_doors", "move_duration": 0.38}),
            DemoStep(act=2, phase=p4, kind="ui_click_canvas", duration=1.1, payload={"point": (108.0, 144.0), "move_duration": 0.50}),
            DemoStep(act=2, phase=p4, kind="pause", duration=0.6, payload={}),
            DemoStep(act=2, phase=p4, kind="ui_click_canvas", duration=1.1, payload={"point": (192.0, 84.0), "move_duration": 0.46}),
            DemoStep(act=2, phase=p4, kind="pause", duration=0.6, payload={}),
            DemoStep(act=2, phase=p4, kind="ui_click_canvas", duration=1.1, payload={"point": (192.0, 228.0), "move_duration": 0.46}),
            DemoStep(act=2, phase=p4, kind="pause", duration=0.6, payload={}),
            DemoStep(act=2, phase=p4, kind="ui_click_canvas", duration=1.1, payload={"point": (336.0, 168.0), "move_duration": 0.48}),
            DemoStep(act=2, phase=p4, kind="pause", duration=0.8, payload={}),
            DemoStep(
                act=2,
                phase=p4,
                kind="ui_edit_selected_property",
                duration=2.2,
                payload={"object_type": "door", "point": (192.0, 228.0), "dropdown_field": "width", "dropdown_selection": '30"', "hold_open_ms": 560},
            ),
            DemoStep(act=2, phase=p4, kind="pause", duration=1.2, payload={}),
            # Place 5 exterior windows
            DemoStep(act=2, phase=p4, kind="ui_click_widget", duration=0.9, payload={"target": "tool:add_windows", "move_duration": 0.40}),
            DemoStep(act=2, phase=p4, kind="pause", duration=0.8, payload={}),
            DemoStep(act=2, phase=p4, kind="ui_click_canvas", duration=1.0, payload={"point": (96.0, 0.0), "move_duration": 0.48}),
            DemoStep(act=2, phase=p4, kind="pause", duration=0.5, payload={}),
            DemoStep(act=2, phase=p4, kind="ui_click_canvas", duration=1.0, payload={"point": (288.0, 0.0), "move_duration": 0.46}),
            DemoStep(act=2, phase=p4, kind="pause", duration=0.5, payload={}),
            DemoStep(act=2, phase=p4, kind="ui_click_canvas", duration=1.0, payload={"point": (384.0, 84.0), "move_duration": 0.46}),
            DemoStep(act=2, phase=p4, kind="pause", duration=0.5, payload={}),
            DemoStep(act=2, phase=p4, kind="ui_click_canvas", duration=1.0, payload={"point": (384.0, 228.0), "move_duration": 0.44}),
            DemoStep(act=2, phase=p4, kind="pause", duration=0.5, payload={}),
            DemoStep(act=2, phase=p4, kind="ui_click_canvas", duration=1.0, payload={"point": (0.0, 216.0), "move_duration": 0.54}),
            DemoStep(act=2, phase=p4, kind="pause", duration=0.8, payload={}),
            DemoStep(
                act=2,
                phase=p4,
                kind="ui_edit_selected_property",
                duration=2.3,
                payload={"object_type": "window", "point": (288.0, 0.0), "dropdown_field": "width", "dropdown_selection": '48"', "hold_open_ms": 560},
            ),
            DemoStep(act=2, phase=p4, kind="pause", duration=1.4, payload={}),
            # Tools -> Clean Up & Heal Walls...
            DemoStep(
                act=2,
                phase=p4,
                kind="ui_open_menu",
                duration=2.1,
                payload={"menu": "header:tools", "item": "Clean Up & Heal Walls...", "hold_open_ms": 560},
            ),
            DemoStep(act=2, phase=p4, kind="pause", duration=4.2, payload={}),
            DemoStep(act=2, phase=p4, kind="ui_click_widget", duration=1.0, payload={"target": "dialog_btn:Clean Up & Heal Walls|Clean & Heal Walls", "move_duration": 0.44}),
            DemoStep(act=2, phase=p4, kind="pause", duration=4.2, payload={}),
            DemoStep(act=2, phase=p4, kind="ui_click_widget", duration=0.9, payload={"target": "dialog_btn:Clean Up & Heal Walls|Close", "move_duration": 0.38}),
            DemoStep(act=2, phase=p4, kind="pause", duration=1.2, payload={}),
            # Tools -> Check Architectural Layout...
            DemoStep(
                act=2,
                phase=p4,
                kind="ui_open_menu",
                duration=2.1,
                payload={"menu": "header:tools", "item": "Check Architectural Layout...", "hold_open_ms": 560},
            ),
            DemoStep(act=2, phase=p4, kind="pause", duration=5.2, payload={}),
            DemoStep(act=2, phase=p4, kind="ui_click_widget", duration=0.9, payload={"target": "dialog_btn:Architectural Layout Checks|Close", "move_duration": 0.38}),
            DemoStep(act=2, phase=p4, kind="pause", duration=1.2, payload={}),
        ]
    )

    # ── Phase 5: Dimensions & Annotations (~52s) ──
    p5 = "Dimensions, Notes & Leader Callouts"
    steps.extend(
        [
            # Flyout -> Dimension Chain along North exterior wall
            DemoStep(
                act=3,
                phase=p5,
                kind="ui_open_menu",
                duration=2.1,
                payload={"menu": "flyout:annotate", "item": "Dimension Chain", "hold_open_ms": 580},
            ),
            DemoStep(act=3, phase=p5, kind="pause", duration=0.8, payload={}),
            DemoStep(act=3, phase=p5, kind="ui_click_canvas", duration=0.95, payload={"point": (0.0, 0.0), "move_duration": 0.48}),
            DemoStep(act=3, phase=p5, kind="ui_click_canvas", duration=0.95, payload={"point": (192.0, 0.0), "move_duration": 0.48}),
            DemoStep(act=3, phase=p5, kind="ui_click_canvas", duration=0.95, payload={"point": (384.0, 0.0), "move_duration": 0.48}),
            DemoStep(act=3, phase=p5, kind="ui_click_canvas", duration=1.0, payload={"point": (192.0, -34.0), "move_duration": 0.46}),
            DemoStep(act=3, phase=p5, kind="pause", duration=2.4, payload={}),
            # Flyout -> Add Dimension Lines inside Bedroom
            DemoStep(
                act=3,
                phase=p5,
                kind="ui_open_menu",
                duration=2.1,
                payload={"menu": "flyout:annotate", "item": "Add Dimension Lines", "hold_open_ms": 560},
            ),
            DemoStep(act=3, phase=p5, kind="pause", duration=0.8, payload={}),
            DemoStep(act=3, phase=p5, kind="ui_click_canvas", duration=0.95, payload={"point": (192.0, 0.0), "move_duration": 0.46}),
            DemoStep(act=3, phase=p5, kind="ui_click_canvas", duration=0.95, payload={"point": (192.0, 168.0), "move_duration": 0.48}),
            DemoStep(act=3, phase=p5, kind="ui_click_canvas", duration=1.0, payload={"point": (220.0, 84.0), "move_duration": 0.44}),
            DemoStep(act=3, phase=p5, kind="pause", duration=2.2, payload={}),
            # Flyout -> Add Text note below plan
            DemoStep(
                act=3,
                phase=p5,
                kind="ui_open_menu",
                duration=2.1,
                payload={"menu": "flyout:annotate", "item": "Add Text", "hold_open_ms": 560},
            ),
            DemoStep(act=3, phase=p5, kind="ui_click_canvas", duration=1.0, payload={"point": (20.0, 326.0), "move_duration": 0.50}),
            DemoStep(
                act=3,
                phase=p5,
                kind="ui_edit_selected_property",
                duration=2.8,
                payload={"object_type": "text", "text": "FIRST FLOOR PLAN - 768 SQ FT", "ms_per_char": 56},
            ),
            DemoStep(act=3, phase=p5, kind="pause", duration=2.0, payload={}),
            # Flyout -> Leader Callout pointing to Front Entry Door
            DemoStep(
                act=3,
                phase=p5,
                kind="ui_open_menu",
                duration=2.1,
                payload={"menu": "flyout:annotate", "item": "Leader Callout", "hold_open_ms": 560},
            ),
            DemoStep(act=3, phase=p5, kind="ui_click_canvas", duration=0.95, payload={"point": (96.0, 288.0), "move_duration": 0.48}),
            DemoStep(act=3, phase=p5, kind="ui_click_canvas", duration=0.95, payload={"point": (132.0, 324.0), "move_duration": 0.44}),
            DemoStep(act=3, phase=p5, kind="ui_click_canvas", duration=0.95, payload={"point": (184.0, 324.0), "move_duration": 0.44}),
            DemoStep(
                act=3,
                phase=p5,
                kind="ui_edit_selected_property",
                duration=2.5,
                payload={"object_type": "leader_callout", "text": "3'-0\" Entry Door", "ms_per_char": 58},
            ),
            DemoStep(act=3, phase=p5, kind="pause", duration=2.8, payload={}),
        ]
    )

    # ── Phase 6: Outro Pan & 3D Flash (~22s) ──
    p6 = "Outro: Annotated 2D Pan & 3D Flash"
    steps.extend(
        [
            DemoStep(act=3, phase=p6, kind="ui_click_widget", duration=0.8, payload={"target": "tool:pointer", "move_duration": 0.38}),
            DemoStep(act=3, phase=p6, kind="finalize_2d", duration=0.35, payload={}),
            DemoStep(act=3, phase=p6, kind="ui_drag_canvas", duration=2.8, payload={"start": (192.0, 144.0), "end": (250.0, 144.0), "mode": "pan"}),
            DemoStep(act=3, phase=p6, kind="ui_drag_canvas", duration=3.4, payload={"start": (250.0, 144.0), "end": (132.0, 144.0), "mode": "pan"}),
            DemoStep(act=3, phase=p6, kind="ui_drag_canvas", duration=2.4, payload={"start": (132.0, 144.0), "end": (192.0, 144.0), "mode": "pan"}),
            DemoStep(act=3, phase=p6, kind="pause", duration=1.5, payload={}),
            DemoStep(act=3, phase=p6, kind="ui_click_widget", duration=0.8, payload={"target": "view:3d", "move_duration": 0.42}),
            DemoStep(act=3, phase=p6, kind="enter_3d", duration=0.9, payload={"time_of_day": 14.8, "keep_view_mode": True, "hide_ceilings": True}),
            DemoStep(
                act=3,
                phase=p6,
                kind="orbit_3d",
                duration=7.0,
                payload={
                    "orbit_dx": 200.0,
                    "orbit_dy": 32.0,
                    "zoom_delta": 0.35,
                    "sun_start": 14.8,
                    "sun_end": 16.0,
                },
            ),
            DemoStep(act=3, phase=p6, kind="pause", duration=1.5, payload={}),
        ]
    )

    return _choreography_from_steps(snapshot, steps, target_total_sec=None)


def scenario_ep2_multistory_framing(
    snapshot: DemoProjectSnapshot,
    config: DemoReplayConfig | None = None,
) -> DemoChoreography:
    """Core Tutorial Ep 2: Multi-Story Homes, Stairs, Roofs & Structural Elements.

    Strictly covers open-source EstiSketch core (no EstiSketch Pro features).
    Follows Global 3D Camera & Scene Quality Rules:
    - Low exterior 3D pitch (20°–30°) so walls, doors, windows & porch framing lead.
    - Roofs & ceilings hidden ONLY on interior cutaway views (Floor Opening / Stairs).
    - Code-compliant stair & landing placement (>= 48" from doors on both levels,
      flush against solid doorless south wall y=336).
    """
    _ = config
    foyer_bounds = (-60.0, -56.0, 540.0, 468.0)
    steps: list[DemoStep] = []

    # ── Phase 1: Hook Clip — 2-Story Home in Split 2D/3D (~16s) ──
    p1 = "Hook: Two-Story Home in Split 2D/3D"
    steps.extend(
        [
            DemoStep(
                act=1,
                phase=p1,
                kind="load_plan",
                duration=0.8,
                payload={
                    "plan_rel_path": "examples/demo_houses/2 Story 3 Bed 2 Bath with Garage.esk",
                    "show_properties": False,
                },
            ),
            DemoStep(act=1, phase=p1, kind="pause", duration=2.2, payload={}),
            DemoStep(act=1, phase=p1, kind="ui_click_widget", duration=0.8, payload={"target": "view:split", "move_duration": 0.42}),
            DemoStep(
                act=1,
                phase=p1,
                kind="enter_3d",
                duration=0.9,
                payload={
                    "time_of_day": 14.2,
                    "keep_view_mode": True,
                    "hide_ceilings": False,
                    "initial_orbit_dy": -20.0,
                    "initial_zoom_delta": -1.2,
                },
            ),
            DemoStep(
                act=1,
                phase=p1,
                kind="orbit_3d",
                duration=6.5,
                payload={
                    "orbit_dx": 190.0,
                    "orbit_dy": -6.0,
                    "zoom_delta": 0.3,
                    "sun_start": 14.2,
                    "sun_end": 15.4,
                },
            ),
            DemoStep(act=1, phase=p1, kind="ui_click_widget", duration=0.8, payload={"target": "view:2d", "move_duration": 0.40}),
            DemoStep(act=1, phase=p1, kind="pause", duration=1.2, payload={}),
        ]
    )

    # ── Phase 2: Layers & Levels Organization (~32s) ──
    p2 = "Layers & Levels Organization"
    steps.extend(
        [
            DemoStep(
                act=1,
                phase=p2,
                kind="load_plan",
                duration=0.7,
                payload={
                    "plan_rel_path": "examples/demo_houses/2 Story 3 Bed 2 Bath with Garage.esk",
                    "show_properties": True,
                },
            ),
            DemoStep(act=1, phase=p2, kind="pause", duration=1.6, payload={}),
            DemoStep(
                act=1,
                phase=p2,
                kind="ui_open_menu",
                duration=2.1,
                payload={"menu": "layers:level_btn", "item": "Level 2", "hold_open_ms": 580},
            ),
            DemoStep(act=1, phase=p2, kind="pause", duration=2.8, payload={}),
            DemoStep(act=1, phase=p2, kind="ui_click_widget", duration=0.9, payload={"target": "layers:show_all", "move_duration": 0.42}),
            DemoStep(act=1, phase=p2, kind="pause", duration=2.2, payload={}),
            DemoStep(act=1, phase=p2, kind="ui_click_widget", duration=0.9, payload={"target": "layers:eye_0", "move_duration": 0.40}),
            DemoStep(act=1, phase=p2, kind="pause", duration=2.8, payload={}),
            DemoStep(act=1, phase=p2, kind="ui_click_widget", duration=0.9, payload={"target": "layers:eye_0", "move_duration": 0.40}),
            DemoStep(act=1, phase=p2, kind="pause", duration=2.0, payload={}),
            DemoStep(act=1, phase=p2, kind="ui_click_widget", duration=0.9, payload={"target": "layers:show_all", "move_duration": 0.40}),
            DemoStep(act=1, phase=p2, kind="pause", duration=1.2, payload={}),
            DemoStep(
                act=1,
                phase=p2,
                kind="ui_select_dropdown",
                duration=2.2,
                payload={"target": "layers:ghost", "selection": "Below (N-1)", "hold_open_ms": 580},
            ),
            DemoStep(act=1, phase=p2, kind="pause", duration=2.8, payload={}),
            DemoStep(
                act=1,
                phase=p2,
                kind="ui_select_dropdown",
                duration=2.1,
                payload={"target": "layers:ghost", "selection": "Off", "hold_open_ms": 520},
            ),
            DemoStep(act=1, phase=p2, kind="pause", duration=1.2, payload={}),
            DemoStep(
                act=1,
                phase=p2,
                kind="ui_open_menu",
                duration=2.1,
                payload={"menu": "layers:level_btn", "item": "Level 1", "hold_open_ms": 520},
            ),
            DemoStep(act=1, phase=p2, kind="pause", duration=1.6, payload={}),
        ]
    )

    # ── Phase 3: Floor Openings & Open-to-Below Cutout (~32s) ──
    p3 = "Floor Openings & Open-to-Below Cutout"
    steps.extend(
        [
            DemoStep(
                act=2,
                phase=p3,
                kind="load_plan",
                duration=0.8,
                payload={
                    "plan_rel_path": "examples/demo_houses/two_story_open_foyer.esk",
                    "clear_for_demo": ["floor_openings", "stairs"],
                    "show_properties": True,
                    "fit_bounds": foyer_bounds,
                },
            ),
            DemoStep(act=2, phase=p3, kind="pause", duration=1.6, payload={}),
            DemoStep(
                act=2,
                phase=p3,
                kind="ui_open_menu",
                duration=2.1,
                payload={"menu": "layers:level_btn", "item": "Level 2", "hold_open_ms": 560},
            ),
            DemoStep(act=2, phase=p3, kind="pause", duration=1.4, payload={}),
            DemoStep(act=2, phase=p3, kind="ui_click_widget", duration=0.9, payload={"target": "tool:add_floor_opening", "move_duration": 0.44}),
            DemoStep(act=2, phase=p3, kind="pause", duration=1.0, payload={}),
            DemoStep(act=2, phase=p3, kind="ui_click_canvas", duration=1.0, payload={"point": (24.0, 192.0), "move_duration": 0.48}),
            DemoStep(act=2, phase=p3, kind="ui_click_canvas", duration=1.0, payload={"point": (144.0, 192.0), "move_duration": 0.48}),
            DemoStep(act=2, phase=p3, kind="ui_click_canvas", duration=1.0, payload={"point": (144.0, 312.0), "move_duration": 0.48}),
            DemoStep(act=2, phase=p3, kind="ui_click_canvas", duration=1.0, payload={"point": (24.0, 312.0), "move_duration": 0.48}),
            DemoStep(act=2, phase=p3, kind="ui_click_canvas", duration=1.0, payload={"point": (24.0, 192.0), "move_duration": 0.46}),
            DemoStep(act=2, phase=p3, kind="pause", duration=2.0, payload={}),
            DemoStep(act=2, phase=p3, kind="ui_click_widget", duration=0.8, payload={"target": "view:split", "move_duration": 0.42}),
            DemoStep(
                act=2,
                phase=p3,
                kind="enter_3d",
                duration=0.9,
                payload={
                    "time_of_day": 14.5,
                    "keep_view_mode": True,
                    "hide_roofs_and_ceilings": True,
                    "initial_orbit_dx": -325.0,
                    "initial_orbit_dy": 96.0,
                    "initial_zoom_delta": 1.8,
                },
            ),
            DemoStep(
                act=2,
                phase=p3,
                kind="orbit_3d",
                duration=5.5,
                payload={"orbit_dx": -110.0, "orbit_dy": 6.0, "zoom_delta": 0.35},
            ),
            DemoStep(act=2, phase=p3, kind="ui_click_widget", duration=0.8, payload={"target": "view:2d", "move_duration": 0.40}),
            DemoStep(act=2, phase=p3, kind="pause", duration=1.2, payload={}),
        ]
    )

    # ── Phase 4: Code-Compliant Stairs, Winders & Loft Railings (~58s) ──
    p4 = "Code-Compliant Stairs, Winders & Loft Railings"
    steps.extend(
        [
            DemoStep(
                act=2,
                phase=p4,
                kind="ui_open_menu",
                duration=2.1,
                payload={"menu": "layers:level_btn", "item": "Level 1", "hold_open_ms": 540},
            ),
            DemoStep(act=2, phase=p4, kind="pause", duration=1.2, payload={}),
            DemoStep(act=2, phase=p4, kind="ui_click_widget", duration=0.9, payload={"target": "tool:add_stair", "move_duration": 0.44}),
            DemoStep(act=2, phase=p4, kind="pause", duration=1.0, payload={}),
            # Code-compliant L-shaped stair along solid doorless south wall y=336
            # (>= 49.6" clearance from every door on both levels, >= 36"x36" landings)
            DemoStep(act=2, phase=p4, kind="ui_click_canvas", duration=1.0, payload={"point": (262.0, 315.0), "move_duration": 0.48}),
            DemoStep(act=2, phase=p4, kind="ui_click_canvas", duration=1.0, payload={"point": (190.0, 315.0), "move_duration": 0.50}),
            DemoStep(act=2, phase=p4, kind="pause", duration=1.6, payload={}),
            # Configure L-shaped winder stair in properties_stair
            DemoStep(
                act=2,
                phase=p4,
                kind="ui_edit_selected_property",
                duration=2.2,
                payload={"object_type": "stair", "dropdown_field": "dropdown_type", "dropdown_selection": "L-shaped", "hold_open_ms": 560},
            ),
            DemoStep(act=2, phase=p4, kind="pause", duration=1.2, payload={}),
            DemoStep(
                act=2,
                phase=p4,
                kind="ui_edit_selected_property",
                duration=2.1,
                payload={"object_type": "stair", "dropdown_field": "dropdown_turn", "dropdown_selection": "Right", "hold_open_ms": 540},
            ),
            DemoStep(act=2, phase=p4, kind="pause", duration=1.2, payload={}),
            DemoStep(
                act=2,
                phase=p4,
                kind="ui_edit_selected_property",
                duration=1.4,
                payload={"object_type": "stair", "spin_field": "spin_steps", "spin_value": 14},
            ),
            DemoStep(act=2, phase=p4, kind="pause", duration=0.8, payload={}),
            DemoStep(
                act=2,
                phase=p4,
                kind="ui_edit_selected_property",
                duration=1.4,
                payload={"object_type": "stair", "spin_field": "spin_tread", "spin_value": 10.5},
            ),
            DemoStep(act=2, phase=p4, kind="pause", duration=0.8, payload={}),
            DemoStep(
                act=2,
                phase=p4,
                kind="ui_edit_selected_property",
                duration=1.4,
                payload={"object_type": "stair", "spin_field": "spin_steps_before", "spin_value": 5},
            ),
            DemoStep(act=2, phase=p4, kind="pause", duration=0.8, payload={}),
            DemoStep(
                act=2,
                phase=p4,
                kind="ui_edit_selected_property",
                duration=1.5,
                payload={"object_type": "stair", "spin_field": "spin_winders", "spin_value": 3},
            ),
            DemoStep(act=2, phase=p4, kind="pause", duration=2.2, payload={}),
            # Switch to Level 2 and draw loft guardrail along open foyer edges
            DemoStep(
                act=2,
                phase=p4,
                kind="ui_open_menu",
                duration=2.1,
                payload={"menu": "layers:level_btn", "item": "Level 2", "hold_open_ms": 540},
            ),
            DemoStep(act=2, phase=p4, kind="pause", duration=1.2, payload={}),
            DemoStep(
                act=2,
                phase=p4,
                kind="ui_open_menu",
                duration=2.2,
                payload={"menu": "flyout:structural", "item": "Railing (Shift+G)", "hold_open_ms": 580},
            ),
            DemoStep(act=2, phase=p4, kind="pause", duration=0.9, payload={}),
            DemoStep(act=2, phase=p4, kind="ui_click_canvas", duration=1.0, payload={"point": (144.0, 312.0), "move_duration": 0.46}),
            DemoStep(act=2, phase=p4, kind="ui_click_canvas", duration=1.0, payload={"point": (144.0, 192.0), "move_duration": 0.48}),
            DemoStep(act=2, phase=p4, kind="ui_click_canvas", duration=1.0, payload={"point": (24.0, 192.0), "move_duration": 0.48}),
            DemoStep(act=2, phase=p4, kind="ui_click_canvas", duration=0.9, payload={"point": (24.0, 192.0), "n_press": 2, "move_duration": 0.30}),
            DemoStep(act=2, phase=p4, kind="pause", duration=1.2, payload={}),
            # Tweak railing style & height in properties_railing
            DemoStep(
                act=2,
                phase=p4,
                kind="ui_edit_selected_property",
                duration=2.2,
                payload={"object_type": "railing", "dropdown_field": "style_combo", "dropdown_selection": "Horizontal Cable", "hold_open_ms": 560},
            ),
            DemoStep(act=2, phase=p4, kind="pause", duration=1.2, payload={}),
            DemoStep(
                act=2,
                phase=p4,
                kind="ui_edit_selected_property",
                duration=1.4,
                payload={"object_type": "railing", "spin_field": "height_spin", "spin_value": 42.0},
            ),
            DemoStep(act=2, phase=p4, kind="pause", duration=1.6, payload={}),
            # Interior 3D cutaway showing L-shaped winder stairs + Horizontal Cable guardrail
            DemoStep(act=2, phase=p4, kind="ui_click_widget", duration=0.8, payload={"target": "view:3d", "move_duration": 0.42}),
            DemoStep(
                act=2,
                phase=p4,
                kind="enter_3d",
                duration=0.9,
                payload={
                    "time_of_day": 14.5,
                    "keep_view_mode": True,
                    "hide_roofs_and_ceilings": True,
                    "initial_orbit_dx": -310.0,
                    "initial_orbit_dy": 92.0,
                    "initial_zoom_delta": 2.5,
                },
            ),
            DemoStep(
                act=2,
                phase=p4,
                kind="orbit_3d",
                duration=5.5,
                payload={"orbit_dx": -140.0, "orbit_dy": 8.0, "zoom_delta": 0.35},
            ),
            DemoStep(act=2, phase=p4, kind="ui_click_widget", duration=0.8, payload={"target": "view:2d", "move_duration": 0.40}),
            DemoStep(act=2, phase=p4, kind="pause", duration=1.2, payload={}),
        ]
    )

    # ── Phase 5: Structural Columns, Column Arrays & Beams (~66s) ──
    p5 = "Structural Columns, Column Arrays & Beams"
    steps.extend(
        [
            DemoStep(
                act=3,
                phase=p5,
                kind="ui_open_menu",
                duration=2.1,
                payload={"menu": "layers:level_btn", "item": "Level 1", "hold_open_ms": 540},
            ),
            DemoStep(act=3, phase=p5, kind="pause", duration=1.1, payload={}),
            # Add front concrete porch slab so column array attaches cleanly along porch edge
            DemoStep(act=3, phase=p5, kind="ui_click_widget", duration=0.9, payload={"target": "tool:draw_rooms", "move_duration": 0.42}),
            DemoStep(act=3, phase=p5, kind="ui_click_canvas", duration=0.9, payload={"point": (0.0, 336.0), "move_duration": 0.44}),
            DemoStep(act=3, phase=p5, kind="ui_click_canvas", duration=0.9, payload={"point": (480.0, 336.0), "move_duration": 0.48}),
            DemoStep(act=3, phase=p5, kind="ui_click_canvas", duration=0.9, payload={"point": (480.0, 420.0), "move_duration": 0.42}),
            DemoStep(act=3, phase=p5, kind="ui_click_canvas", duration=0.9, payload={"point": (0.0, 420.0), "move_duration": 0.48}),
            DemoStep(act=3, phase=p5, kind="ui_click_canvas", duration=0.9, payload={"point": (0.0, 336.0), "n_press": 2, "move_duration": 0.34}),
            DemoStep(act=3, phase=p5, kind="pause", duration=1.0, payload={}),
            DemoStep(
                act=3,
                phase=p5,
                kind="ui_edit_selected_property",
                duration=2.1,
                payload={"object_type": "room", "index": -1, "text": "Front Porch", "ms_per_char": 56},
            ),
            DemoStep(
                act=3,
                phase=p5,
                kind="ui_edit_selected_property",
                duration=2.1,
                payload={"object_type": "room", "index": -1, "dropdown_field": "ceiling_type_combo", "dropdown_selection": "None (Open / Porch)", "hold_open_ms": 540},
            ),
            DemoStep(act=3, phase=p5, kind="pause", duration=1.0, payload={}),
            # Single Column / Post + properties_column
            DemoStep(
                act=3,
                phase=p5,
                kind="ui_open_menu",
                duration=2.1,
                payload={"menu": "flyout:structural", "item": "Column / Post (Shift+P)", "hold_open_ms": 560},
            ),
            DemoStep(act=3, phase=p5, kind="pause", duration=0.8, payload={}),
            DemoStep(act=3, phase=p5, kind="ui_click_canvas", duration=1.0, payload={"point": (312.0, 168.0), "move_duration": 0.48}),
            DemoStep(act=3, phase=p5, kind="pause", duration=1.1, payload={}),
            DemoStep(
                act=3,
                phase=p5,
                kind="ui_edit_selected_property",
                duration=1.4,
                payload={"object_type": "column", "spin_field": "width_spin", "spin_value": 8.0},
            ),
            DemoStep(
                act=3,
                phase=p5,
                kind="ui_edit_selected_property",
                duration=2.0,
                payload={"object_type": "column", "dropdown_field": "material_combo", "dropdown_selection": "Wood / Timber", "hold_open_ms": 520},
            ),
            DemoStep(
                act=3,
                phase=p5,
                kind="ui_edit_selected_property",
                duration=1.1,
                payload={"object_type": "column", "check_field": "base_trim_check", "check_active": True},
            ),
            DemoStep(
                act=3,
                phase=p5,
                kind="ui_edit_selected_property",
                duration=1.1,
                payload={"object_type": "column", "check_field": "capital_check", "check_active": True},
            ),
            DemoStep(act=3, phase=p5, kind="pause", duration=1.2, payload={}),
            # Column Array Dialog along front porch outer edge
            DemoStep(
                act=3,
                phase=p5,
                kind="ui_open_menu",
                duration=2.1,
                payload={"menu": "flyout:structural", "item": "Columns Along Edge (Shift+E)", "hold_open_ms": 580},
            ),
            DemoStep(act=3, phase=p5, kind="pause", duration=0.8, payload={}),
            DemoStep(act=3, phase=p5, kind="ui_click_canvas", duration=1.0, payload={"point": (240.0, 420.0), "move_duration": 0.48}),
            DemoStep(act=3, phase=p5, kind="pause", duration=1.8, payload={}),
            DemoStep(
                act=3,
                phase=p5,
                kind="ui_select_dropdown",
                duration=2.1,
                payload={"target": "dialog_widget:Place Columns Along Edge|mode_combo", "selection": "Number of Posts", "hold_open_ms": 560},
            ),
            DemoStep(act=3, phase=p5, kind="pause", duration=1.0, payload={}),
            DemoStep(
                act=3,
                phase=p5,
                kind="ui_set_spin",
                duration=1.3,
                payload={"target": "dialog_widget:Place Columns Along Edge|count_spin", "value": 5.0},
            ),
            DemoStep(act=3, phase=p5, kind="pause", duration=1.0, payload={}),
            DemoStep(
                act=3,
                phase=p5,
                kind="ui_click_widget",
                duration=1.0,
                payload={"target": "dialog_widget:Place Columns Along Edge|base_trim_check", "move_duration": 0.36},
            ),
            DemoStep(act=3, phase=p5, kind="pause", duration=1.1, payload={}),
            DemoStep(
                act=3,
                phase=p5,
                kind="ui_click_widget",
                duration=1.0,
                payload={"target": "dialog_btn:Place Columns Along Edge|Place Columns", "move_duration": 0.40},
            ),
            DemoStep(act=3, phase=p5, kind="pause", duration=2.0, payload={}),
            # Structural Header Beam spanning porch posts + properties_beam
            DemoStep(
                act=3,
                phase=p5,
                kind="ui_open_menu",
                duration=2.1,
                payload={"menu": "flyout:structural", "item": "Beam (Shift+B)", "hold_open_ms": 560},
            ),
            DemoStep(act=3, phase=p5, kind="pause", duration=0.8, payload={}),
            DemoStep(act=3, phase=p5, kind="ui_click_canvas", duration=1.0, payload={"point": (2.75, 417.25), "move_duration": 0.48}),
            DemoStep(act=3, phase=p5, kind="ui_click_canvas", duration=1.0, payload={"point": (477.25, 417.25), "move_duration": 0.56}),
            DemoStep(act=3, phase=p5, kind="pause", duration=1.4, payload={}),
            DemoStep(
                act=3,
                phase=p5,
                kind="ui_edit_selected_property",
                duration=2.1,
                payload={"object_type": "beam", "dropdown_field": "type_combo", "dropdown_selection": "Header / Girder", "hold_open_ms": 560},
            ),
            DemoStep(
                act=3,
                phase=p5,
                kind="ui_edit_selected_property",
                duration=2.1,
                payload={"object_type": "beam", "dropdown_field": "material_combo", "dropdown_selection": "Glulam", "hold_open_ms": 560},
            ),
            DemoStep(
                act=3,
                phase=p5,
                kind="ui_edit_selected_property",
                duration=1.4,
                payload={"object_type": "beam", "spin_field": "depth_spin", "spin_value": 11.25},
            ),
            DemoStep(act=3, phase=p5, kind="pause", duration=1.4, payload={}),
            # Low exterior 3D reveal of porch columns & Glulam beam (roof ON)
            DemoStep(act=3, phase=p5, kind="ui_click_widget", duration=0.8, payload={"target": "view:3d", "move_duration": 0.42}),
            DemoStep(
                act=3,
                phase=p5,
                kind="enter_3d",
                duration=0.9,
                payload={
                    "time_of_day": 14.5,
                    "keep_view_mode": True,
                    "hide_ceilings": False,
                    "initial_orbit_dy": -18.0,
                    "initial_zoom_delta": 0.4,
                },
            ),
            DemoStep(
                act=3,
                phase=p5,
                kind="orbit_3d",
                duration=5.5,
                payload={"orbit_dx": 135.0, "orbit_dy": -4.0, "zoom_delta": 0.3},
            ),
            DemoStep(act=3, phase=p5, kind="ui_click_widget", duration=0.8, payload={"target": "view:2d", "move_duration": 0.40}),
            DemoStep(act=3, phase=p5, kind="pause", duration=1.2, payload={}),
        ]
    )

    # ── Phase 6: Roof Lines & Cathedral Chalet B-Roll (~44s) ──
    p6 = "Roof Lines & Cathedral Chalet Showcase"
    steps.extend(
        [
            DemoStep(
                act=3,
                phase=p6,
                kind="ui_open_menu",
                duration=2.1,
                payload={"menu": "layers:level_btn", "item": "Level 2", "hold_open_ms": 540},
            ),
            DemoStep(act=3, phase=p6, kind="pause", duration=1.0, payload={}),
            DemoStep(
                act=3,
                phase=p6,
                kind="ui_open_menu",
                duration=2.2,
                payload={"menu": "flyout:roof", "item": "Design Roof (Shift+R)", "hold_open_ms": 580},
            ),
            DemoStep(act=3, phase=p6, kind="pause", duration=0.9, payload={}),
            DemoStep(
                act=3,
                phase=p6,
                kind="ui_edit_selected_property",
                duration=1.4,
                payload={"object_type": "roof", "index": 0, "spin_field": "pitch_rise_spin", "spin_value": 8.0},
            ),
            DemoStep(
                act=3,
                phase=p6,
                kind="ui_edit_selected_property",
                duration=1.4,
                payload={"object_type": "roof", "index": 0, "spin_field": "overhang_spin", "spin_value": 24.0},
            ),
            DemoStep(
                act=3,
                phase=p6,
                kind="ui_edit_selected_property",
                duration=2.1,
                payload={"object_type": "roof", "index": 0, "dropdown_field": "material_combo", "dropdown_selection": "metal", "hold_open_ms": 560},
            ),
            DemoStep(act=3, phase=p6, kind="pause", duration=1.2, payload={}),
            DemoStep(
                act=3,
                phase=p6,
                kind="ui_open_menu",
                duration=2.2,
                payload={"menu": "flyout:roof", "item": "Draw Roof Line (Shift+L)", "hold_open_ms": 580},
            ),
            DemoStep(act=3, phase=p6, kind="pause", duration=0.8, payload={}),
            DemoStep(act=3, phase=p6, kind="ui_click_canvas", duration=1.0, payload={"point": (144.0, 168.0), "move_duration": 0.48}),
            DemoStep(act=3, phase=p6, kind="ui_click_canvas", duration=1.0, payload={"point": (336.0, 168.0), "move_duration": 0.50}),
            DemoStep(act=3, phase=p6, kind="pause", duration=2.0, payload={}),
            DemoStep(act=3, phase=p6, kind="ui_click_widget", duration=0.8, payload={"target": "view:3d", "move_duration": 0.42}),
            DemoStep(
                act=3,
                phase=p6,
                kind="enter_3d",
                duration=0.9,
                payload={
                    "time_of_day": 14.4,
                    "keep_view_mode": True,
                    "hide_ceilings": False,
                    "initial_orbit_dy": -16.0,
                    "initial_zoom_delta": 0.4,
                },
            ),
            DemoStep(
                act=3,
                phase=p6,
                kind="orbit_3d",
                duration=4.5,
                payload={"orbit_dx": 120.0, "orbit_dy": -4.0, "zoom_delta": 0.2},
            ),
            # Cathedral Chalet B-Roll
            DemoStep(act=3, phase=p6, kind="ui_click_widget", duration=0.7, payload={"target": "view:2d", "move_duration": 0.36}),
            DemoStep(
                act=3,
                phase=p6,
                kind="load_plan",
                duration=0.8,
                payload={
                    "plan_rel_path": "examples/demo_houses/cathedral_sloped_chalet.esk",
                    "show_properties": False,
                },
            ),
            DemoStep(act=3, phase=p6, kind="pause", duration=2.2, payload={}),
            DemoStep(act=3, phase=p6, kind="ui_click_widget", duration=0.8, payload={"target": "view:3d", "move_duration": 0.42}),
            DemoStep(
                act=3,
                phase=p6,
                kind="enter_3d",
                duration=0.9,
                payload={
                    "time_of_day": 14.8,
                    "keep_view_mode": True,
                    "hide_ceilings": False,
                    "initial_orbit_dx": -60.0,
                    "initial_orbit_dy": -18.0,
                    "initial_zoom_delta": -0.4,
                },
            ),
            DemoStep(
                act=3,
                phase=p6,
                kind="orbit_3d",
                duration=7.0,
                payload={
                    "orbit_dx": 130.0,
                    "orbit_dy": -4.0,
                    "zoom_delta": 0.35,
                    "sun_start": 14.8,
                    "sun_end": 16.2,
                },
            ),
            DemoStep(act=3, phase=p6, kind="pause", duration=1.5, payload={}),
        ]
    )

    return _choreography_from_steps(snapshot, steps, target_total_sec=None)


# ---------------------------------------------------------------------------
# Episode 3: Interiors, Kitchens, Fixtures & 3D Asset Library (Core Tutorial)
# ---------------------------------------------------------------------------

def scenario_ep3_interiors_assets(
    snapshot: DemoProjectSnapshot,
    config: DemoReplayConfig | None = None,
) -> DemoChoreography:
    """Core EstiSketch tutorial Ep 3: Interiors, Kitchens & 3D Asset Library.

    Strictly covers open-source EstiSketch core features with human-like
    ``UIActor`` automation:
    1. Hook: Before-and-after Bathroom Remodel comparison (2D & 3D, ceilings OFF)
    2. Kitchens & Cabinets: ``KitchenLayoutDialog`` island + ``draw_cabinet_run``
    3. 3D Asset Library: ``FixtureBrowserDialog`` category browsing, search & placement
    4. Electrical & HVAC (MEP): outlets, GFCIs, switches, panel, fan, vents, mini-split
    5. Custom Materials, Floor Patterns & Custom ``.glb`` Asset + Properties Dock
    6. 3D Interior Cutaway Reveal: pan across furnished kitchen, living & baths
    """
    from pathlib import Path

    sample_dir = (
        Path(__file__).resolve().parents[2]
        / "tutorials"
        / "ep03_interiors_assets"
        / "sample_imports"
    )
    oak_tex_path = str(sample_dir / "custom_white_oak_plank.png")
    bench_glb_path = str(sample_dir / "custom_bench_prop.glb")

    steps: list[DemoStep] = []

    # ── Phase 1: Hook — Bathroom Remodel Before & After (2D & 3D) ──────────
    p1 = "Hook: Bathroom Remodel Before & After"
    steps.extend(
        [
            DemoStep(
                act=1,
                phase=p1,
                kind="load_plan",
                duration=0.7,
                payload={
                    "plan_rel_path": "examples/bathroom_remodel/Existing Bathroom.esk",
                    "show_properties": False,
                    "fit_bounds": (-18.0, -18.0, 186.0, 126.0),
                },
            ),
            DemoStep(act=1, phase=p1, kind="pause", duration=3.0, payload={}),
            DemoStep(
                act=1,
                phase=p1,
                kind="ui_click_widget",
                duration=0.7,
                payload={"target": "view:3d", "move_duration": 0.36},
            ),
            DemoStep(
                act=1,
                phase=p1,
                kind="enter_3d",
                duration=0.8,
                payload={
                    "time_of_day": 13.5,
                    "keep_view_mode": True,
                    # 0 roofs -> ceilings MUST be OFF for clear interior view
                    "hide_ceilings": True,
                    "initial_orbit_dx": -40.0,
                    "initial_orbit_dy": 58.0,
                    "initial_zoom_delta": 1.6,
                },
            ),
            DemoStep(
                act=1,
                phase=p1,
                kind="orbit_3d",
                duration=5.5,
                payload={
                    "orbit_dx": 65.0,
                    "orbit_dy": 4.0,
                    "zoom_delta": 0.15,
                    "sun_start": 13.5,
                    "sun_end": 14.0,
                },
            ),
            DemoStep(
                act=1,
                phase=p1,
                kind="ui_click_widget",
                duration=0.6,
                payload={"target": "view:2d", "move_duration": 0.32},
            ),
            DemoStep(
                act=1,
                phase=p1,
                kind="load_plan",
                duration=0.7,
                payload={
                    "plan_rel_path": "examples/bathroom_remodel/Remodel Bathroom.esk",
                    "show_properties": False,
                    "fit_bounds": (-18.0, -18.0, 186.0, 126.0),
                },
            ),
            DemoStep(act=1, phase=p1, kind="pause", duration=3.0, payload={}),
            DemoStep(
                act=1,
                phase=p1,
                kind="ui_click_widget",
                duration=0.7,
                payload={"target": "view:3d", "move_duration": 0.36},
            ),
            DemoStep(
                act=1,
                phase=p1,
                kind="enter_3d",
                duration=0.8,
                payload={
                    "time_of_day": 13.8,
                    "keep_view_mode": True,
                    "hide_ceilings": True,
                    "initial_orbit_dx": -40.0,
                    "initial_orbit_dy": 58.0,
                    "initial_zoom_delta": 1.6,
                },
            ),
            DemoStep(
                act=1,
                phase=p1,
                kind="orbit_3d",
                duration=6.5,
                payload={
                    "orbit_dx": 75.0,
                    "orbit_dy": -4.0,
                    "zoom_delta": 0.20,
                    "sun_start": 13.8,
                    "sun_end": 14.4,
                },
            ),
            DemoStep(
                act=1,
                phase=p1,
                kind="ui_click_widget",
                duration=0.6,
                payload={"target": "view:2d", "move_duration": 0.32},
            ),
        ]
    )

    # ── Phase 2: Kitchens & Cabinets (KitchenLayoutDialog + draw_cabinet_run)
    p2 = "Kitchens & Cabinets"
    steps.extend(
        [
            DemoStep(
                act=1,
                phase=p2,
                kind="load_plan",
                duration=0.8,
                payload={
                    "plan_rel_path": "examples/demo_houses/2 Bed 1.5 Bath 1200 sq ft.esk",
                    # Clear old kitchen work zone + living room sofa slot so we place them live
                    "clear_fixtures_in_rects": [
                        (0.0, 0.0, 158.0, 162.0),
                        (75.0, 185.0, 155.0, 225.0),
                    ],
                    "show_properties": True,
                    "fit_bounds": (-22.0, -22.0, 254.0, 186.0),
                },
            ),
            DemoStep(act=1, phase=p2, kind="pause", duration=1.0, payload={}),
            # Open Kitchen & Bath Layout Generator via toolbar flyout
            DemoStep(
                act=1,
                phase=p2,
                kind="ui_open_menu",
                duration=1.1,
                payload={
                    "menu": "flyout:interior",
                    "item": "Kitchen & Bath Layout (K)",
                    "hold_open_ms": 540,
                },
            ),
            DemoStep(act=1, phase=p2, kind="pause", duration=0.8, payload={}),
            DemoStep(
                act=1,
                phase=p2,
                kind="ui_dialog_select_combo",
                duration=1.0,
                payload={
                    "dialog_title": "Kitchen & Vanity Layout",
                    "widget_attr": "preset_combo",
                    "selection": "island",
                    "hold_open_ms": 520,
                },
            ),
            DemoStep(
                act=1,
                phase=p2,
                kind="ui_dialog_toggle_switch",
                duration=0.6,
                payload={
                    "dialog_title": "Kitchen & Vanity Layout",
                    "widget_attr": "uppers_switch",
                    "active": True,
                },
            ),
            DemoStep(
                act=1,
                phase=p2,
                kind="ui_dialog_toggle_switch",
                duration=0.6,
                payload={
                    "dialog_title": "Kitchen & Vanity Layout",
                    "widget_attr": "appliances_switch",
                    "active": False,
                },
            ),
            DemoStep(
                act=1,
                phase=p2,
                kind="ui_dialog_select_combo",
                duration=0.9,
                payload={
                    "dialog_title": "Kitchen & Vanity Layout",
                    "widget_attr": "material_combo",
                    "selection": "quartz",
                    "hold_open_ms": 460,
                },
            ),
            DemoStep(
                act=1,
                phase=p2,
                kind="ui_click_widget",
                duration=0.7,
                payload={
                    "target": "dialog_widget:Kitchen & Vanity Layout|run_a_spin",
                    "move_duration": 0.25,
                    "hold_ms": 60,
                },
            ),
            DemoStep(
                act=1,
                phase=p2,
                kind="ui_set_spin",
                duration=0.7,
                payload={
                    "target": "dialog_widget:Kitchen & Vanity Layout|run_a_spin",
                    "value": 96.0,
                    "hold_ms": 180,
                },
            ),
            DemoStep(
                act=1,
                phase=p2,
                kind="ui_set_spin",
                duration=0.7,
                payload={
                    "target": "dialog_widget:Kitchen & Vanity Layout|run_b_spin",
                    "value": 108.0,
                    "hold_ms": 220,
                },
            ),
            DemoStep(act=1, phase=p2, kind="pause", duration=1.8, payload={}),
            DemoStep(
                act=1,
                phase=p2,
                kind="ui_click_widget",
                duration=0.7,
                payload={
                    "target": "dialog_btn:Kitchen & Vanity Layout|Place Layout",
                    "move_duration": 0.34,
                },
            ),
            # Anchor North island kitchen at (45, 3) -> island sits cleanly at x=[62,124], y=[69,105]
            DemoStep(
                act=1,
                phase=p2,
                kind="ui_click_canvas",
                duration=0.9,
                payload={"point": (45.0, 3.0), "move_duration": 0.55},
            ),
            DemoStep(act=1, phase=p2, kind="pause", duration=1.4, payload={}),
            # Now draw a custom West wall base+upper cabinet run via draw_cabinet_run
            DemoStep(
                act=1,
                phase=p2,
                kind="ui_open_menu",
                duration=1.1,
                payload={
                    "menu": "flyout:interior",
                    "item": "Cabinet Run (Shift+K)",
                    "hold_open_ms": 500,
                },
            ),
            DemoStep(
                act=1,
                phase=p2,
                kind="ui_click_canvas",
                duration=0.8,
                payload={"point": (3.0, 12.0), "move_duration": 0.45},
            ),
            DemoStep(
                act=1,
                phase=p2,
                kind="ui_click_canvas",
                duration=1.0,
                payload={"point": (3.0, 96.0), "move_duration": 0.65},
            ),
            DemoStep(act=1, phase=p2, kind="pause", duration=2.2, payload={}),
            DemoStep(
                act=1,
                phase=p2,
                kind="ui_click_widget",
                duration=0.5,
                payload={"target": "tool:select", "move_duration": 0.28},
            ),
        ]
    )

    # ── Phase 3: 3D Asset Library (fixture_browser) ────────────────────────
    p3 = "3D Asset Library & Placement"
    steps.extend(
        [
            DemoStep(
                act=2,
                phase=p3,
                kind="ui_fit_bounds",
                duration=0.5,
                payload={"bounds": (-24.0, -24.0, 266.0, 386.0)},
            ),
            DemoStep(
                act=2,
                phase=p3,
                kind="ui_open_menu",
                duration=1.1,
                payload={
                    "menu": "flyout:interior",
                    "item": "Fixture / Electrical / HVAC (F)",
                    "hold_open_ms": 520,
                },
            ),
            DemoStep(act=2, phase=p3, kind="pause", duration=0.8, payload={}),
            # Visibly browse library categories so viewers see 3D thumbnails
            DemoStep(
                act=2,
                phase=p3,
                kind="ui_dialog_select_combo",
                duration=1.0,
                payload={
                    "dialog_title": "Cabinet, Fixture",
                    "widget_attr": "cat_combo",
                    "selection": "kitchen_appliance",
                    "hold_open_ms": 560,
                },
            ),
            DemoStep(
                act=2,
                phase=p3,
                kind="ui_dialog_select_combo",
                duration=1.0,
                payload={
                    "dialog_title": "Cabinet, Fixture",
                    "widget_attr": "cat_combo",
                    "selection": "bathroom_fixture",
                    "hold_open_ms": 560,
                },
            ),
            DemoStep(
                act=2,
                phase=p3,
                kind="ui_dialog_select_combo",
                duration=1.0,
                payload={
                    "dialog_title": "Cabinet, Fixture",
                    "widget_attr": "cat_combo",
                    "selection": "living_furniture",
                    "hold_open_ms": 560,
                },
            ),
            DemoStep(
                act=2,
                phase=p3,
                kind="ui_dialog_select_combo",
                duration=1.0,
                payload={
                    "dialog_title": "Cabinet, Fixture",
                    "widget_attr": "cat_combo",
                    "selection": "lighting_ventilation",
                    "hold_open_ms": 520,
                },
            ),
            DemoStep(
                act=2,
                phase=p3,
                kind="ui_dialog_select_combo",
                duration=1.0,
                payload={
                    "dialog_title": "Cabinet, Fixture",
                    "widget_attr": "cat_combo",
                    "selection": "decor_plants",
                    "hold_open_ms": 520,
                },
            ),
            DemoStep(
                act=2,
                phase=p3,
                kind="ui_dialog_select_combo",
                duration=1.0,
                payload={
                    "dialog_title": "Cabinet, Fixture",
                    "widget_attr": "cat_combo",
                    "selection": "outdoor_site",
                    "hold_open_ms": 520,
                },
            ),
            DemoStep(
                act=2,
                phase=p3,
                kind="ui_dialog_select_combo",
                duration=0.8,
                payload={
                    "dialog_title": "Cabinet, Fixture",
                    "widget_attr": "cat_combo",
                    "selection": "all",
                    "hold_open_ms": 380,
                },
            ),
            # 1) Search & place French-door refrigerator
            DemoStep(
                act=2,
                phase=p3,
                kind="ui_dialog_type",
                duration=1.1,
                payload={
                    "dialog_title": "Cabinet, Fixture",
                    "widget_attr": "search_entry",
                    "text": "French",
                    "ms_per_char": 62,
                },
            ),
            DemoStep(act=2, phase=p3, kind="pause", duration=0.6, payload={}),
            DemoStep(
                act=2,
                phase=p3,
                kind="ui_fixture_browser_pick",
                duration=1.0,
                payload={
                    "dialog_title": "Cabinet, Fixture",
                    "symbol": "refrigerator_french_door",
                    "rotation_deg": 270.0,
                    "close_after": True,
                },
            ),
            DemoStep(
                act=2,
                phase=p3,
                kind="ui_click_canvas",
                duration=0.9,
                payload={"point": (19.0, 128.0), "move_duration": 0.52},
            ),
            # 2) Search & place Farmhouse Apron Sink under North window
            DemoStep(
                act=2,
                phase=p3,
                kind="ui_open_dialog_action",
                duration=0.6,
                payload={"action": "fixture_browser", "settle_ms": 280},
            ),
            DemoStep(
                act=2,
                phase=p3,
                kind="ui_dialog_type",
                duration=1.2,
                payload={
                    "dialog_title": "Cabinet, Fixture",
                    "widget_attr": "search_entry",
                    "text": "Farmhouse",
                    "ms_per_char": 60,
                },
            ),
            DemoStep(act=2, phase=p3, kind="pause", duration=0.6, payload={}),
            DemoStep(
                act=2,
                phase=p3,
                kind="ui_fixture_browser_pick",
                duration=1.0,
                payload={
                    "dialog_title": "Cabinet, Fixture",
                    "symbol": "farmhouse_apron_sink",
                    "rotation_deg": 0.0,
                    "close_after": True,
                },
            ),
            DemoStep(
                act=2,
                phase=p3,
                kind="ui_click_canvas",
                duration=0.9,
                payload={"point": (63.0, 15.0), "move_duration": 0.50},
            ),
            # 3) Search & place Sofa in Living Room
            DemoStep(
                act=2,
                phase=p3,
                kind="ui_open_dialog_action",
                duration=0.6,
                payload={"action": "fixture_browser", "settle_ms": 280},
            ),
            DemoStep(
                act=2,
                phase=p3,
                kind="ui_dialog_type",
                duration=0.9,
                payload={
                    "dialog_title": "Cabinet, Fixture",
                    "widget_attr": "search_entry",
                    "text": "Sofa",
                    "ms_per_char": 62,
                },
            ),
            DemoStep(act=2, phase=p3, kind="pause", duration=0.6, payload={}),
            DemoStep(
                act=2,
                phase=p3,
                kind="ui_fixture_browser_pick",
                duration=1.0,
                payload={
                    "dialog_title": "Cabinet, Fixture",
                    "symbol": "sofa",
                    "rotation_deg": 0.0,
                    "close_after": True,
                },
            ),
            DemoStep(
                act=2,
                phase=p3,
                kind="ui_click_canvas",
                duration=0.9,
                payload={"point": (114.0, 204.0), "move_duration": 0.50},
            ),
            # 4) Search & place 2 Pendant Lights over the kitchen island
            DemoStep(
                act=2,
                phase=p3,
                kind="ui_open_dialog_action",
                duration=0.6,
                payload={"action": "fixture_browser", "settle_ms": 280},
            ),
            DemoStep(
                act=2,
                phase=p3,
                kind="ui_dialog_type",
                duration=1.1,
                payload={
                    "dialog_title": "Cabinet, Fixture",
                    "widget_attr": "search_entry",
                    "text": "Pendant",
                    "ms_per_char": 60,
                },
            ),
            DemoStep(act=2, phase=p3, kind="pause", duration=0.6, payload={}),
            DemoStep(
                act=2,
                phase=p3,
                kind="ui_fixture_browser_pick",
                duration=1.0,
                payload={
                    "dialog_title": "Cabinet, Fixture",
                    "symbol": "pendant_light",
                    "rotation_deg": 0.0,
                    "close_after": True,
                },
            ),
            DemoStep(
                act=2,
                phase=p3,
                kind="ui_click_canvas",
                duration=0.8,
                payload={"point": (76.0, 87.0), "move_duration": 0.45},
            ),
            DemoStep(
                act=2,
                phase=p3,
                kind="ui_click_canvas",
                duration=0.8,
                payload={"point": (110.0, 87.0), "move_duration": 0.42},
            ),
            DemoStep(act=2, phase=p3, kind="pause", duration=1.0, payload={}),
        ]
    )

    # ── Phase 4: Electrical & HVAC (MEP Coordination) ──────────────────────
    p4 = "Electrical & HVAC (MEP)"
    steps.extend(
        [
            # Show Electrical category in Fixture Browser
            DemoStep(
                act=2,
                phase=p4,
                kind="ui_open_dialog_action",
                duration=0.6,
                payload={"action": "fixture_browser", "settle_ms": 280},
            ),
            DemoStep(
                act=2,
                phase=p4,
                kind="ui_dialog_type",
                duration=0.5,
                payload={
                    "dialog_title": "Cabinet, Fixture",
                    "widget_attr": "search_entry",
                    "text": "",
                    "ms_per_char": 20,
                },
            ),
            DemoStep(
                act=2,
                phase=p4,
                kind="ui_dialog_select_combo",
                duration=1.0,
                payload={
                    "dialog_title": "Cabinet, Fixture",
                    "widget_attr": "cat_combo",
                    "selection": "electrical",
                    "hold_open_ms": 580,
                },
            ),
            DemoStep(
                act=2,
                phase=p4,
                kind="ui_fixture_browser_pick",
                duration=0.9,
                payload={
                    "dialog_title": "Cabinet, Fixture",
                    "symbol": "outlet_duplex",
                    "rotation_deg": 270.0,
                    "close_after": True,
                },
            ),
            # Duplex outlets
            DemoStep(act=2, phase=p4, kind="ui_click_canvas", duration=0.7, payload={"point": (8.0, 224.0), "move_duration": 0.36}),
            DemoStep(act=2, phase=p4, kind="ui_click_canvas", duration=0.7, payload={"point": (8.0, 316.0), "move_duration": 0.36}),
            DemoStep(act=2, phase=p4, kind="ui_set_fixture_tool", duration=0.15, payload={"symbol": "outlet_duplex", "rotation_deg": 180.0}),
            DemoStep(act=2, phase=p4, kind="ui_click_canvas", duration=0.7, payload={"point": (182.0, 353.0), "move_duration": 0.36}),
            # GFCI kitchen outlets
            DemoStep(act=2, phase=p4, kind="ui_set_fixture_tool", duration=0.15, payload={"symbol": "outlet_gfci", "rotation_deg": 0.0}),
            DemoStep(act=2, phase=p4, kind="ui_click_canvas", duration=0.7, payload={"point": (94.0, 6.0), "move_duration": 0.36}),
            DemoStep(act=2, phase=p4, kind="ui_click_canvas", duration=0.7, payload={"point": (136.0, 6.0), "move_duration": 0.34}),
            # Wall switches
            DemoStep(act=2, phase=p4, kind="ui_set_fixture_tool", duration=0.15, payload={"symbol": "switch_single", "rotation_deg": 180.0}),
            DemoStep(act=2, phase=p4, kind="ui_click_canvas", duration=0.7, payload={"point": (166.0, 353.0), "move_duration": 0.36}),
            DemoStep(act=2, phase=p4, kind="ui_set_fixture_tool", duration=0.15, payload={"symbol": "switch_single", "rotation_deg": 90.0}),
            DemoStep(act=2, phase=p4, kind="ui_click_canvas", duration=0.7, payload={"point": (234.0, 152.0), "move_duration": 0.36}),
            # Electrical panel on utility partition wall
            DemoStep(act=2, phase=p4, kind="ui_set_fixture_tool", duration=0.15, payload={"symbol": "electrical_panel", "rotation_deg": 90.0}),
            DemoStep(act=2, phase=p4, kind="ui_click_canvas", duration=0.8, payload={"point": (234.0, 26.0), "move_duration": 0.42}),
            # Ceiling fan centered in Living Room
            DemoStep(act=2, phase=p4, kind="ui_set_fixture_tool", duration=0.15, payload={"symbol": "ceiling_fan", "rotation_deg": 0.0}),
            DemoStep(act=2, phase=p4, kind="ui_click_canvas", duration=0.8, payload={"point": (118.0, 276.0), "move_duration": 0.42}),
            # HVAC category in Fixture Browser
            DemoStep(
                act=2,
                phase=p4,
                kind="ui_open_dialog_action",
                duration=0.6,
                payload={"action": "fixture_browser", "settle_ms": 280},
            ),
            DemoStep(
                act=2,
                phase=p4,
                kind="ui_dialog_select_combo",
                duration=1.0,
                payload={
                    "dialog_title": "Cabinet, Fixture",
                    "widget_attr": "cat_combo",
                    "selection": "mechanical_utility",
                    "hold_open_ms": 580,
                },
            ),
            DemoStep(
                act=2,
                phase=p4,
                kind="ui_fixture_browser_pick",
                duration=0.9,
                payload={
                    "dialog_title": "Cabinet, Fixture",
                    "symbol": "hvac_supply_floor",
                    "rotation_deg": 0.0,
                    "close_after": True,
                },
            ),
            # Floor supply vents
            DemoStep(act=2, phase=p4, kind="ui_click_canvas", duration=0.7, payload={"point": (54.0, 348.0), "move_duration": 0.36}),
            DemoStep(act=2, phase=p4, kind="ui_click_canvas", duration=0.7, payload={"point": (152.0, 28.0), "move_duration": 0.36}),
            # Wall return vent
            DemoStep(act=2, phase=p4, kind="ui_set_fixture_tool", duration=0.15, payload={"symbol": "hvac_return_wall", "rotation_deg": 90.0}),
            DemoStep(act=2, phase=p4, kind="ui_click_canvas", duration=0.7, payload={"point": (234.0, 248.0), "move_duration": 0.38}),
            # Mini-split indoor head unit on West Living Room wall
            DemoStep(act=2, phase=p4, kind="ui_set_fixture_tool", duration=0.15, payload={"symbol": "mini_split_indoor", "rotation_deg": 270.0}),
            DemoStep(act=2, phase=p4, kind="ui_click_canvas", duration=0.8, payload={"point": (10.0, 196.0), "move_duration": 0.42}),
            DemoStep(
                act=2,
                phase=p4,
                kind="ui_click_widget",
                duration=0.5,
                payload={"target": "tool:select", "move_duration": 0.28},
            ),
            DemoStep(act=2, phase=p4, kind="pause", duration=1.0, payload={}),
        ]
    )

    # ── Phase 5: Custom Materials, Floor Patterns & Custom .GLB Asset ──────
    p5 = "Custom Materials & .GLB Imports"
    steps.extend(
        [
            # Floor patterns via PropertiesDock
            DemoStep(
                act=3,
                phase=p5,
                kind="ui_edit_selected_property",
                duration=1.2,
                payload={
                    "object_type": "room",
                    "room_name": "Living Room",
                    "dropdown_field": "pattern_combo",
                    "dropdown_selection": "herringbone",
                    "hold_open_ms": 540,
                },
            ),
            DemoStep(act=3, phase=p5, kind="pause", duration=1.8, payload={}),
            DemoStep(
                act=3,
                phase=p5,
                kind="ui_edit_selected_property",
                duration=0.8,
                payload={
                    "object_type": "room",
                    "room_name": "Living Room",
                    "spin_field": "pattern_scale_spin",
                    "spin_value": 1.25,
                    "hold_ms": 260,
                },
            ),
            DemoStep(
                act=3,
                phase=p5,
                kind="ui_edit_selected_property",
                duration=1.2,
                payload={
                    "object_type": "room",
                    "room_name": "Kitchen & Dining",
                    "dropdown_field": "pattern_combo",
                    "dropdown_selection": "tile_offset_half",
                    "hold_open_ms": 540,
                },
            ),
            DemoStep(act=3, phase=p5, kind="pause", duration=2.0, payload={}),
            # Select kitchen island & launch MaterialImporterDialog right from PropertiesDock
            DemoStep(
                act=3,
                phase=p5,
                kind="ui_edit_selected_property",
                duration=0.9,
                payload={
                    "object_type": "fixture",
                    "symbol": "island_cabinet",
                    "point": (93.0, 87.0),
                    "button_label": "Import Material",
                },
            ),
            DemoStep(act=3, phase=p5, kind="pause", duration=0.6, payload={}),
            DemoStep(
                act=3,
                phase=p5,
                kind="ui_load_dialog_file",
                duration=1.1,
                payload={
                    "dialog_title": "Import PBR Material",
                    "path": oak_tex_path,
                    "settle_ms": 480,
                },
            ),
            DemoStep(
                act=3,
                phase=p5,
                kind="ui_dialog_type",
                duration=1.4,
                payload={
                    "dialog_title": "Import PBR Material",
                    "widget_attr": "name_entry",
                    "text": "Custom White Oak Plank",
                    "ms_per_char": 50,
                },
            ),
            DemoStep(
                act=3,
                phase=p5,
                kind="ui_dialog_select_combo",
                duration=0.9,
                payload={
                    "dialog_title": "Import PBR Material",
                    "widget_attr": "category_combo",
                    "selection": "Wood",
                    "hold_open_ms": 460,
                },
            ),
            DemoStep(
                act=3,
                phase=p5,
                kind="ui_dialog_select_combo",
                duration=0.9,
                payload={
                    "dialog_title": "Import PBR Material",
                    "widget_attr": "style_combo",
                    "selection": "wood_fine",
                    "hold_open_ms": 480,
                },
            ),
            DemoStep(
                act=3,
                phase=p5,
                kind="ui_click_widget",
                duration=0.8,
                payload={
                    "target": "dialog_widget:Import PBR Material|import_btn",
                    "move_duration": 0.34,
                },
            ),
            DemoStep(act=3, phase=p5, kind="pause", duration=2.2, payload={}),
            DemoStep(
                act=3,
                phase=p5,
                kind="ui_click_widget",
                duration=0.6,
                payload={
                    "target": "dialog_btn:Import PBR Material|Close",
                    "move_duration": 0.30,
                },
            ),
            # Import custom .GLB 3D prop directly via AssetImportDialog (clean, unobstructed)
            DemoStep(
                act=3,
                phase=p5,
                kind="ui_open_dialog_action",
                duration=0.7,
                payload={"action": "import_3d_asset", "settle_ms": 380},
            ),
            DemoStep(act=3, phase=p5, kind="pause", duration=0.8, payload={}),
            DemoStep(
                act=3,
                phase=p5,
                kind="ui_load_dialog_file",
                duration=1.3,
                payload={
                    "dialog_title": "Import Editable 3D Fixture",
                    "path": bench_glb_path,
                    "settle_ms": 620,
                },
            ),
            DemoStep(
                act=3,
                phase=p5,
                kind="ui_dialog_type",
                duration=1.3,
                payload={
                    "dialog_title": "Import Editable 3D Fixture",
                    "widget_attr": "label_entry",
                    "text": "White Oak Entry Bench",
                    "ms_per_char": 50,
                },
            ),
            DemoStep(
                act=3,
                phase=p5,
                kind="ui_dialog_select_combo",
                duration=0.9,
                payload={
                    "dialog_title": "Import Editable 3D Fixture",
                    "widget_attr": "cat_combo",
                    "selection": "living_furniture",
                    "hold_open_ms": 500,
                },
            ),
            DemoStep(act=3, phase=p5, kind="pause", duration=2.5, payload={}),
            DemoStep(
                act=3,
                phase=p5,
                kind="ui_click_widget",
                duration=0.8,
                payload={
                    "target": "dialog_widget:Import Editable 3D Fixture|import_btn",
                    "move_duration": 0.34,
                },
            ),
            # Place the imported White Oak Entry Bench in an open spot inside Living Room
            DemoStep(
                act=3,
                phase=p5,
                kind="ui_click_canvas",
                duration=0.9,
                payload={"point": (64.0, 326.0), "move_duration": 0.50},
            ),
            DemoStep(act=3, phase=p5, kind="pause", duration=2.0, payload={}),
            DemoStep(
                act=3,
                phase=p5,
                kind="ui_click_widget",
                duration=0.5,
                payload={"target": "tool:select", "move_duration": 0.28},
            ),
        ]
    )

    # ── Phase 6: 3D Reveal — Furnished Interior Cutaway Pan ────────────────
    p6 = "3D Reveal: Furnished Interior Cutaway"
    steps.extend(
        [
            DemoStep(
                act=3,
                phase=p6,
                kind="ui_click_widget",
                duration=0.7,
                payload={"target": "view:3d", "move_duration": 0.38},
            ),
            DemoStep(
                act=3,
                phase=p6,
                kind="enter_3d",
                duration=0.9,
                payload={
                    "time_of_day": 14.2,
                    "keep_view_mode": True,
                    # Interior cutaway -> roofs AND ceilings OFF
                    "hide_roofs_and_ceilings": True,
                    # High dollhouse angle framing Kitchen, Island, Dining & Living cleanly
                    "initial_orbit_dx": -135.0,
                    "initial_orbit_dy": 78.0,
                    "initial_zoom_delta": 1.0,
                    "initial_pan_dx": 85.0,
                    "initial_pan_dy": -45.0,
                },
            ),
            # Sweep 1: Furnished Kitchen (island, cabinets, fridge, sink, pendants, dining)
            DemoStep(
                act=3,
                phase=p6,
                kind="orbit_3d",
                duration=8.5,
                payload={
                    "orbit_dx": 80.0,
                    "orbit_dy": 4.0,
                    "pan_dx": -30.0,
                    "pan_dy": 15.0,
                    "zoom_delta": 0.25,
                    "sun_start": 14.2,
                    "sun_end": 14.8,
                },
            ),
            # Sweep 2: Living Room (herringbone floor, sofa, ceiling fan, mini-split, .glb bench)
            DemoStep(
                act=3,
                phase=p6,
                kind="orbit_3d",
                duration=8.5,
                payload={
                    "orbit_dx": 90.0,
                    "orbit_dy": -6.0,
                    "pan_dx": -65.0,
                    "pan_dy": 35.0,
                    "zoom_delta": -0.15,
                    "sun_start": 14.8,
                    "sun_end": 15.4,
                },
            ),
            # Sweep 3: Pull out revealing Half Bath, Full Bath, Kitchen & Living together
            DemoStep(
                act=3,
                phase=p6,
                kind="orbit_3d",
                duration=7.5,
                payload={
                    "orbit_dx": 75.0,
                    "orbit_dy": 6.0,
                    "pan_dx": 20.0,
                    "pan_dy": -10.0,
                    "zoom_delta": -0.55,
                    "sun_start": 15.4,
                    "sun_end": 15.9,
                },
            ),
            DemoStep(act=3, phase=p6, kind="pause", duration=2.0, payload={}),
        ]
    )

    return _choreography_from_steps(snapshot, steps, target_total_sec=None)


# ---------------------------------------------------------------------------
# Episode 4: Blueprint Tracing, Live 3D & Native Raytracing (Core Tutorial)
# ---------------------------------------------------------------------------

def scenario_ep4_blueprint_3d_raytrace(
    snapshot: DemoProjectSnapshot,
    config: DemoReplayConfig | None = None,
) -> DemoChoreography:
    """Core EstiSketch tutorial Ep 4: Blueprint Tracing, Live 3D & Native Raytracing.

    1. Hook: 2D curved sunroom plan -> exact live 3D cutaway pose matching hero raytrace
    2. Blueprint import (+3.5° tilted scan), Straighten 4 corner handles, Calibrate 24'-0", trace 3 walls
    3. Split 2D/3D mode: Dollhouse orbit -> First-Person Walkthrough -> live 2D edit synced in 3D
    4. Summary Panel: live net area, wall LF & room breakdown totals
    5. Native Rust Raytracer (`PhotoRenderDialog`): live sun/sky adjust, configure, render & save
    """
    import json
    from pathlib import Path

    ep4_dir = Path(__file__).resolve().parents[2] / "tutorials" / "ep04_blueprint_3d_raytrace"
    assets_dir = ep4_dir / "assets"
    bp_path = str(assets_dir / "sample_tilted_blueprint.png")
    bp_meta = json.loads((assets_dir / "sample_tilted_blueprint_meta.json").read_text(encoding="utf-8"))
    rt_presets = json.loads((assets_dir / "raytrace_camera_presets.json").read_text(encoding="utf-8"))
    save_preview_path = str(ep4_dir / "raw" / "live_preview_save.png")

    rot_corners = bp_meta["rotated_sheet_corners_px"]
    w_corners = bp_meta["wall_corners_after_straighten_px"]
    int_preset = rt_presets["interior"]
    walk_cfg = rt_presets["walk_path"]

    steps: list[DemoStep] = []

    # ── Phase 1: Hook — 2D Plan -> Live 3D Cutaway (feeds raytrace cross-fade) ─
    p1 = "Hook: 2D to Live 3D & Raytrace"
    steps.extend(
        [
            DemoStep(
                act=1,
                phase=p1,
                kind="load_plan",
                duration=0.7,
                payload={
                    "plan_rel_path": "examples/demo_houses/curved_sunroom_bay_window.esk",
                    "show_properties": False,
                },
            ),
            DemoStep(act=1, phase=p1, kind="pause", duration=3.2, payload={}),
            DemoStep(
                act=1,
                phase=p1,
                kind="ui_click_widget",
                duration=0.7,
                payload={"target": "view:3d", "move_duration": 0.36},
            ),
            DemoStep(
                act=1,
                phase=p1,
                kind="ui_3d_set_camera_state",
                duration=0.9,
                payload={
                    "camera_state": int_preset["camera_state"],
                    "time_of_day": int_preset["time_of_day"],
                    "hide_roofs_and_ceilings": True,
                },
            ),
            DemoStep(act=1, phase=p1, kind="pause", duration=5.0, payload={}),
            DemoStep(
                act=1,
                phase=p1,
                kind="ui_click_widget",
                duration=0.6,
                payload={"target": "view:2d", "move_duration": 0.32},
            ),
        ]
    )

    # ── Phase 2: Blueprint Import, Straighten, Calibrate & Trace Walls ──────
    p2 = "Blueprint Import, Straighten & Tracing"
    steps.extend(
        [
            DemoStep(
                act=1,
                phase=p2,
                kind="reset_blank_plan",
                duration=0.6,
                payload={"show_properties": True, "bounds": (-80.0, -80.0, 680.0, 520.0)},
            ),
            DemoStep(
                act=1,
                phase=p2,
                kind="ui_import_blueprint",
                duration=0.9,
                payload={"path": bp_path, "opacity": 0.78, "pad_in": 48.0},
            ),
            DemoStep(act=1, phase=p2, kind="pause", duration=2.4, payload={}),
            # Start Straighten tool from LayersPanel Blueprints section
            DemoStep(
                act=1,
                phase=p2,
                kind="ui_click_widget",
                duration=0.7,
                payload={"target": "layers:bp_straighten", "move_duration": 0.42},
            ),
            DemoStep(act=1, phase=p2, kind="pause", duration=0.8, payload={}),
            # Drag all 4 corner handles visibly onto the tilted sheet border crosshairs
            *[
                DemoStep(
                    act=1,
                    phase=p2,
                    kind="ui_blueprint_straighten_drag",
                    duration=1.1,
                    payload={
                        "corner_index": i,
                        "target_px": rot_corners[i],
                        "duration_sec": 0.65,
                    },
                )
                for i in range(4)
            ],
            DemoStep(act=1, phase=p2, kind="pause", duration=1.4, payload={}),
            # Click Apply -> blueprint snaps level!
            DemoStep(
                act=1,
                phase=p2,
                kind="ui_blueprint_apply_straighten",
                duration=1.0,
                payload={"refit": True, "pad_in": 48.0},
            ),
            DemoStep(act=1, phase=p2, kind="pause", duration=2.2, payload={}),
            # Calibrate using known 24'-0" North exterior wall span
            DemoStep(
                act=1,
                phase=p2,
                kind="ui_click_widget",
                duration=0.7,
                payload={"target": "layers:bp_calibrate", "move_duration": 0.38},
            ),
            DemoStep(
                act=1,
                phase=p2,
                kind="ui_blueprint_click_px",
                duration=0.8,
                payload={"px": w_corners["top_left"][0], "py": w_corners["top_left"][1], "move_duration": 0.48},
            ),
            DemoStep(
                act=1,
                phase=p2,
                kind="ui_blueprint_click_px",
                duration=0.8,
                payload={"px": w_corners["top_right"][0], "py": w_corners["top_right"][1], "move_duration": 0.50},
            ),
            DemoStep(
                act=1,
                phase=p2,
                kind="ui_type_into_dialog",
                duration=1.6,
                payload={
                    "dialog_title": "Calibrate Blueprint",
                    "text": bp_meta["calibration_distance_text"],
                    "button": "Calibrate",
                    "ms_per_char": 65,
                },
            ),
            DemoStep(act=1, phase=p2, kind="pause", duration=1.6, payload={}),
            # Trace 3 exterior walls cleanly directly over the straightened & calibrated blueprint
            DemoStep(
                act=1,
                phase=p2,
                kind="ui_click_widget",
                duration=0.6,
                payload={"target": "tool:draw_walls", "move_duration": 0.32},
            ),
            DemoStep(
                act=1,
                phase=p2,
                kind="ui_blueprint_click_px",
                duration=0.8,
                payload={"px": w_corners["top_left"][0], "py": w_corners["top_left"][1], "move_duration": 0.42},
            ),
            DemoStep(
                act=1,
                phase=p2,
                kind="ui_blueprint_click_px",
                duration=0.9,
                payload={"px": w_corners["top_right"][0], "py": w_corners["top_right"][1], "move_duration": 0.52},
            ),
            DemoStep(
                act=1,
                phase=p2,
                kind="ui_blueprint_click_px",
                duration=0.9,
                payload={"px": w_corners["bottom_right"][0], "py": w_corners["bottom_right"][1], "move_duration": 0.52},
            ),
            DemoStep(
                act=1,
                phase=p2,
                kind="ui_blueprint_click_px",
                duration=0.9,
                payload={"px": w_corners["bottom_left"][0], "py": w_corners["bottom_left"][1], "move_duration": 0.52},
            ),
            DemoStep(act=1, phase=p2, kind="ui_finish_wall_chain", duration=0.3, payload={}),
            DemoStep(
                act=1,
                phase=p2,
                kind="ui_click_widget",
                duration=0.5,
                payload={"target": "tool:select", "move_duration": 0.28},
            ),
            DemoStep(act=1, phase=p2, kind="pause", duration=2.0, payload={}),
        ]
    )

    # ── Phase 3: Split 2D/3D, Dollhouse Orbit, Walkthrough & Live 2D Sync ───
    p3 = "Split 2D/3D & First-Person Walkthrough"
    steps.extend(
        [
            DemoStep(
                act=2,
                phase=p3,
                kind="load_plan",
                duration=0.7,
                payload={
                    "plan_rel_path": "examples/demo_houses/curved_sunroom_bay_window.esk",
                    "show_properties": True,
                },
            ),
            DemoStep(
                act=2,
                phase=p3,
                kind="ui_click_widget",
                duration=0.7,
                payload={"target": "view:split", "move_duration": 0.36},
            ),
            # Dollhouse orbit mode (cutaway with roofs & ceilings OFF)
            DemoStep(
                act=2,
                phase=p3,
                kind="ui_3d_set_camera_state",
                duration=0.8,
                payload={
                    "camera_state": int_preset["camera_state"],
                    "time_of_day": int_preset["time_of_day"],
                    "hide_roofs_and_ceilings": True,
                },
            ),
            DemoStep(
                act=2,
                phase=p3,
                kind="orbit_3d",
                duration=7.5,
                payload={
                    "orbit_dx": 145.0,
                    "orbit_dy": -6.0,
                    "zoom_delta": -0.25,
                    "sun_start": 10.5,
                    "sun_end": 12.2,
                },
            ),
            # Switch to First-Person Walkthrough mode (restore roofs & ceilings!)
            DemoStep(
                act=2,
                phase=p3,
                kind="ui_3d_click_hud",
                duration=0.7,
                payload={"button": "Walk", "move_duration": 0.38},
            ),
            DemoStep(
                act=2,
                phase=p3,
                kind="ui_3d_set_camera_state",
                duration=0.7,
                payload={
                    "camera_state": {
                        "mode": "walkthrough",
                        "target": [2.0, 0.0, 1.4],
                        "yaw_rad": -0.72,
                        "pitch_rad": 0.78,
                        "distance_m": 13.6,
                        "walk_eye": walk_cfg["start_eye"],
                        "walk_yaw_rad": walk_cfg["start_yaw"],
                        "walk_pitch_rad": walk_cfg["start_pitch"],
                        "fov_deg": walk_cfg["fov_deg"],
                    },
                    "time_of_day": 11.2,
                    "roofs_visible": True,
                },
            ),
            DemoStep(
                act=2,
                phase=p3,
                kind="walk_3d",
                duration=6.5,
                payload={
                    "start_eye": walk_cfg["start_eye"],
                    "end_eye": walk_cfg["mid_eye"],
                    "start_yaw": walk_cfg["start_yaw"],
                    "end_yaw": walk_cfg["mid_yaw"],
                    "start_pitch": walk_cfg["start_pitch"],
                    "end_pitch": walk_cfg["mid_pitch"],
                    "fov_deg": walk_cfg["fov_deg"],
                },
            ),
            DemoStep(
                act=2,
                phase=p3,
                kind="walk_3d",
                duration=6.5,
                payload={
                    "start_eye": walk_cfg["mid_eye"],
                    "end_eye": walk_cfg["end_eye"],
                    "start_yaw": walk_cfg["mid_yaw"],
                    "end_yaw": walk_cfg["end_yaw"],
                    "start_pitch": walk_cfg["mid_pitch"],
                    "end_pitch": walk_cfg["end_pitch"],
                    "fov_deg": walk_cfg["fov_deg"],
                },
            ),
            # Live 2D Edit -> Instant 3D Sync (switch back to dollhouse cutaway + change Great Room floor pattern!)
            DemoStep(
                act=2,
                phase=p3,
                kind="ui_3d_set_camera_state",
                duration=0.7,
                payload={
                    "camera_state": int_preset["camera_state"],
                    "time_of_day": int_preset["time_of_day"],
                    "hide_roofs_and_ceilings": True,
                },
            ),
            DemoStep(act=2, phase=p3, kind="pause", duration=0.8, payload={}),
            DemoStep(
                act=2,
                phase=p3,
                kind="ui_edit_selected_property",
                duration=1.4,
                payload={
                    "object_type": "room",
                    "room_name": "Great Room",
                    "dropdown_field": "pattern_combo",
                    "dropdown_selection": "herringbone",
                    "hold_open_ms": 580,
                },
            ),
            DemoStep(act=2, phase=p3, kind="pause", duration=2.4, payload={}),
        ]
    )

    # ── Phase 4: Summary Panel ──────────────────────────────────────────────
    p4 = "Live Project Summary Panel"
    steps.extend(
        [
            DemoStep(
                act=2,
                phase=p4,
                kind="ui_open_summary_panel",
                duration=0.9,
                payload={"settle_ms": 420},
            ),
            DemoStep(act=2, phase=p4, kind="pause", duration=4.2, payload={}),
            DemoStep(
                act=2,
                phase=p4,
                kind="ui_click_widget",
                duration=0.6,
                payload={"target": "dialog_btn:Project Summary|Close", "move_duration": 0.34},
            ),
        ]
    )

    # ── Phase 5: Native Rust Raytracer (PhotoRenderDialog) ──────────────────
    p5 = "Native Rust Raytracer"
    steps.extend(
        [
            DemoStep(
                act=3,
                phase=p5,
                kind="ui_click_widget",
                duration=0.7,
                payload={"target": "view:3d", "move_duration": 0.36},
            ),
            # Restore clean original wood_plank floor (reload cleanly) & apply exact raytrace hero camera
            DemoStep(
                act=3,
                phase=p5,
                kind="load_plan",
                duration=0.7,
                payload={
                    "plan_rel_path": "examples/demo_houses/curved_sunroom_bay_window.esk",
                    "show_properties": False,
                },
            ),
            DemoStep(
                act=3,
                phase=p5,
                kind="ui_3d_set_camera_state",
                duration=0.9,
                payload={
                    "camera_state": int_preset["camera_state"],
                    "time_of_day": 8.4,
                    "hide_roofs_and_ceilings": True,
                },
            ),
            # Smoothly sweep daylight sun angle across the cutaway interior!
            DemoStep(
                act=3,
                phase=p5,
                kind="ui_3d_set_sun_time",
                duration=2.4,
                payload={"target_hour": int_preset["time_of_day"], "duration_sec": 2.1},
            ),
            DemoStep(act=3, phase=p5, kind="pause", duration=1.0, payload={}),
            # Open Photo Render Dialog right from the 3D HUD toolbar
            DemoStep(
                act=3,
                phase=p5,
                kind="ui_3d_click_hud",
                duration=0.8,
                payload={"button": "Render", "move_duration": 0.38},
            ),
            DemoStep(act=3, phase=p5, kind="pause", duration=0.8, payload={}),
            # Configure 1280x720, Standard (128 spp), toggle AgX->ACES Filmic, +0.15 EV, click Render
            DemoStep(
                act=3,
                phase=p5,
                kind="ui_photo_render_configure_and_run",
                duration=4.5,
                payload={
                    "resolution_index": 2,
                    "samples_index": 1,
                    "mapper_index": 0,
                    "exposure_ev": int_preset["exposure_ev"],
                },
            ),
            # Let the native Rust path tracer visibly refine progressive tiles live!
            DemoStep(act=3, phase=p5, kind="pause", duration=8.5, payload={}),
            # Save image cleanly without blocking on an OS FileDialog
            DemoStep(
                act=3,
                phase=p5,
                kind="ui_photo_render_save",
                duration=1.2,
                payload={"path": save_preview_path},
            ),
            DemoStep(act=3, phase=p5, kind="pause", duration=2.0, payload={}),
        ]
    )

    return _choreography_from_steps(snapshot, steps, target_total_sec=None)


def scenario_ep5_export_mcp_addons(
    snapshot: PlanSnapshot,
    target_total_sec: float | None = None,
) -> DemoChoreography:
    """Episode 5 (Core Series Finale): Exports, Blender (.glb), MCP, Diagnostics & Add-ons."""
    from pathlib import Path

    ep5_assets_dir = (
        Path(__file__).resolve().parents[2]
        / "tutorials"
        / "ep05_export_mcp_addons"
        / "assets"
    )
    exported_png = str(ep5_assets_dir / "exported_loft_2d.png")
    exported_glb = str(ep5_assets_dir / "modern_flat_roof_loft.glb")

    ext_cam_start = {
        "mode": "orbit",
        "target": [0.0, 0.0, 1.45],
        "yaw_rad": -0.78,
        "pitch_rad": 0.36,
        "distance_m": 16.5,
        "walk_eye": [0.0, -9.0, 1.7],
        "walk_yaw_rad": 1.57,
        "walk_pitch_rad": -0.05,
        "fov_deg": 45.0,
    }
    ext_cam_end = {
        "mode": "orbit",
        "target": [0.0, 0.0, 1.45],
        "yaw_rad": 0.85,
        "pitch_rad": 0.40,
        "distance_m": 16.0,
        "walk_eye": [0.0, -9.0, 1.7],
        "walk_yaw_rad": 1.57,
        "walk_pitch_rad": -0.05,
        "fov_deg": 45.0,
    }

    steps: list[DemoStep] = []

    # ── Phase 1: Hook Montage (2D -> 3D Exterior -> File Menu) ──────────────
    p1 = "Hook: 2D to 3D & Export Menu"
    steps.extend(
        [
            DemoStep(
                act=1,
                phase=p1,
                kind="load_plan",
                duration=0.7,
                payload={
                    "plan_rel_path": "examples/demo_houses/modern_flat_roof_loft.esk",
                    "show_properties": False,
                },
            ),
            DemoStep(act=1, phase=p1, kind="pause", duration=2.2, payload={}),
            DemoStep(
                act=1,
                phase=p1,
                kind="enter_3d",
                duration=0.8,
                payload={
                    "camera_state": ext_cam_start,
                    "hide_roofs_and_ceilings": False,
                    "hide_ceilings": False,
                },
            ),
            DemoStep(
                act=1,
                phase=p1,
                kind="ui_3d_set_camera_state",
                duration=4.2,
                payload={
                    "camera_state": ext_cam_end,
                    "time_of_day": 14.5,
                    "hide_roofs_and_ceilings": False,
                    "duration_sec": 3.8,
                },
            ),
            DemoStep(act=1, phase=p1, kind="pause", duration=0.8, payload={}),
        ]
    )

    # ── Phase 2: High-Res Image Export ──────────────────────────────────────
    p2 = "High-Res Image Export"
    steps.extend(
        [
            DemoStep(
                act=1,
                phase=p2,
                kind="ui_click_widget",
                duration=0.7,
                payload={"target": "view:2d", "move_duration": 0.34},
            ),
            DemoStep(act=1, phase=p2, kind="pause", duration=1.0, payload={}),
            DemoStep(
                act=1,
                phase=p2,
                kind="ui_open_dialog_action",
                duration=0.8,
                payload={
                    "action": "image_export",
                    "move_to_target": "menu:file",
                    "move_duration": 0.38,
                    "settle_ms": 480,
                },
            ),
            DemoStep(act=1, phase=p2, kind="pause", duration=1.1, payload={}),
            DemoStep(
                act=1,
                phase=p2,
                kind="ui_image_export_configure_and_save",
                duration=4.0,
                payload={
                    "path": exported_png,
                    "width": 2400,
                    "height": 1600,
                },
            ),
            DemoStep(act=1, phase=p2, kind="pause", duration=1.2, payload={}),
        ]
    )

    # ── Phase 3: 3D .glb Export & Blender Sync Review ───────────────────────
    p3 = "Blender (.glb) Export"
    steps.extend(
        [
            DemoStep(
                act=2,
                phase=p3,
                kind="ui_click_widget",
                duration=0.7,
                payload={"target": "view:3d", "move_duration": 0.34},
            ),
            DemoStep(
                act=2,
                phase=p3,
                kind="ui_3d_set_camera_state",
                duration=0.8,
                payload={
                    "camera_state": ext_cam_start,
                    "time_of_day": 15.0,
                    "hide_roofs_and_ceilings": False,
                },
            ),
            DemoStep(act=2, phase=p3, kind="pause", duration=1.0, payload={}),
            DemoStep(
                act=2,
                phase=p3,
                kind="ui_export_glb_direct",
                duration=3.2,
                payload={"path": exported_glb},
            ),
            DemoStep(act=2, phase=p3, kind="pause", duration=1.2, payload={}),
            DemoStep(
                act=2,
                phase=p3,
                kind="ui_open_dialog_action",
                duration=0.8,
                payload={
                    "action": "demo_blender_import_review",
                    "settle_ms": 480,
                },
            ),
            DemoStep(act=2, phase=p3, kind="pause", duration=3.0, payload={}),
            DemoStep(
                act=2,
                phase=p3,
                kind="ui_click_widget",
                duration=0.6,
                payload={"target": "dialog_btn:Review Blender Sync Delta|Cancel", "move_duration": 0.34},
            ),
        ]
    )

    # ── Phase 4: Local MCP Server Automation ────────────────────────────────
    p4 = "MCP Automation"
    steps.extend(
        [
            DemoStep(
                act=2,
                phase=p4,
                kind="ui_open_dialog_action",
                duration=0.8,
                payload={
                    "action": "mcp_server",
                    "move_to_target": "menu:tools",
                    "move_duration": 0.38,
                    "settle_ms": 500,
                },
            ),
            DemoStep(act=2, phase=p4, kind="pause", duration=1.0, payload={}),
            DemoStep(
                act=2,
                phase=p4,
                kind="ui_mcp_dialog_demo",
                duration=6.8,
                payload={"port": 18765},
            ),
            DemoStep(act=2, phase=p4, kind="pause", duration=0.8, payload={}),
        ]
    )

    # ── Phase 5: Safety Nets & Diagnostics ──────────────────────────────────
    p5 = "Recovery & Diagnostics"
    steps.extend(
        [
            DemoStep(
                act=3,
                phase=p5,
                kind="ui_open_dialog_action",
                duration=0.8,
                payload={"action": "demo_recovery_dialog", "settle_ms": 480},
            ),
            DemoStep(act=3, phase=p5, kind="pause", duration=2.8, payload={}),
            DemoStep(
                act=3,
                phase=p5,
                kind="ui_click_widget",
                duration=0.6,
                payload={"target": "dialog_btn:Recover Unsaved Work|Decide Later", "move_duration": 0.34},
            ),
            DemoStep(
                act=3,
                phase=p5,
                kind="ui_open_dialog_action",
                duration=0.8,
                payload={"action": "demo_crash_dialog", "settle_ms": 480},
            ),
            DemoStep(act=3, phase=p5, kind="pause", duration=1.0, payload={}),
            DemoStep(
                act=3,
                phase=p5,
                kind="ui_crash_dialog_inspect",
                duration=3.2,
                payload={},
            ),
            DemoStep(
                act=3,
                phase=p5,
                kind="ui_open_dialog_action",
                duration=0.8,
                payload={
                    "action": "report_bug",
                    "move_to_target": "menu:app",
                    "move_duration": 0.38,
                    "settle_ms": 620,
                },
            ),
            DemoStep(act=3, phase=p5, kind="pause", duration=3.0, payload={}),
            DemoStep(
                act=3,
                phase=p5,
                kind="ui_click_widget",
                duration=0.6,
                payload={"target": "dialog_btn:Report a Bug|Close", "move_duration": 0.34},
            ),
        ]
    )

    # ── Phase 6: Add-on Manager & Series Wrap-up ────────────────────────────
    p6 = "Add-on Manager & Wrap-up"
    steps.extend(
        [
            DemoStep(
                act=3,
                phase=p6,
                kind="ui_open_dialog_action",
                duration=0.8,
                payload={
                    "action": "addon_manager",
                    "move_to_target": "menu:app",
                    "move_duration": 0.38,
                    "settle_ms": 520,
                },
            ),
            DemoStep(
                act=3,
                phase=p6,
                kind="ui_addon_manager_browse",
                duration=7.4,
                payload={},
            ),
            DemoStep(
                act=3,
                phase=p6,
                kind="ui_3d_set_camera_state",
                duration=4.5,
                payload={
                    "camera_state": ext_cam_end,
                    "time_of_day": 15.8,
                    "hide_roofs_and_ceilings": False,
                    "duration_sec": 4.0,
                },
            ),
            DemoStep(act=3, phase=p6, kind="pause", duration=1.5, payload={}),
        ]
    )

    return _choreography_from_steps(snapshot, steps, target_total_sec=None)


def scenario_ep5_mcp_broll(
    snapshot: PlanSnapshot,
    target_total_sec: float | None = None,
) -> DemoChoreography:
    """Dedicated live MCP client B-roll recording on modern_flat_roof_loft.esk."""
    from pathlib import Path

    log_path = str(
        Path(__file__).resolve().parents[2]
        / "tutorials"
        / "ep05_export_mcp_addons"
        / "raw"
        / "mcp_live_log.json"
    )
    cutaway_cam = {
        "mode": "orbit",
        "target": [0.0, 0.0, 1.0],
        "yaw_rad": -0.62,
        "pitch_rad": 0.78,
        "distance_m": 15.8,
        "walk_eye": [0.0, -7.0, 1.6],
        "walk_yaw_rad": 1.57,
        "walk_pitch_rad": -0.05,
        "fov_deg": 48.0,
    }
    p1 = "MCP Live Demo"
    steps: list[DemoStep] = [
        DemoStep(
            act=1,
            phase=p1,
            kind="load_plan",
            duration=0.7,
            payload={
                "plan_rel_path": "examples/demo_houses/modern_flat_roof_loft.esk",
                "show_properties": False,
            },
        ),
        DemoStep(
            act=1,
            phase=p1,
            kind="ui_click_widget",
            duration=0.7,
            payload={"target": "view:split", "move_duration": 0.25},
        ),
        DemoStep(
            act=1,
            phase=p1,
            kind="ui_3d_set_camera_state",
            duration=0.8,
            payload={
                "camera_state": cutaway_cam,
                "time_of_day": 11.2,
                "hide_roofs_and_ceilings": True,
            },
        ),
        DemoStep(act=1, phase=p1, kind="pause", duration=0.6, payload={}),
        DemoStep(
            act=1,
            phase=p1,
            kind="ui_run_mcp_broll_client",
            duration=11.0,
            payload={"log_path": log_path, "port": 18765},
        ),
        DemoStep(act=1, phase=p1, kind="pause", duration=1.5, payload={}),
    ]
    return _choreography_from_steps(snapshot, steps, target_total_sec=None)


def _register_builtin_scenarios() -> None:
    register_scenario(
        DemoScenario(
            scenario_id="scenario_ep1_getting_started_2d",
            title="Ep 1: Getting Started — Your First Floor Plan in 2D",
            category="core_tutorial",
            description=(
                "EstiSketch core tutorial: 2D-to-3D hook, Welcome Panel & units setup, "
                "exterior walls with exact lengths, rooms, doors/windows presets, wall "
                "cleanup, layout checks, dimensions, annotations & 3D flash."
            ),
            plan_rel_path="examples/demo_houses/2 Bed 1.5 Bath 1200 sq ft.esk",
            requires_pro=False,
            default_target_sec=300.0,
            builder=scenario_ep1_getting_started_2d,
        )
    )
    register_scenario(
        DemoScenario(
            scenario_id="scenario_ep2_multistory_framing",
            title="Ep 2: Multi-Story Homes, Stairs, Roofs & Structural Elements",
            category="core_tutorial",
            description=(
                "EstiSketch core tutorial: 2-story split 2D/3D hook, Layers & Levels, "
                "open-to-below floor openings, code-compliant L-shaped winder stairs, "
                "guardrails, columns/column arrays, structural beams, roof lines & chalet B-roll."
            ),
            plan_rel_path="examples/demo_houses/2 Story 3 Bed 2 Bath with Garage.esk",
            requires_pro=False,
            default_target_sec=300.0,
            builder=scenario_ep2_multistory_framing,
        )
    )
    register_scenario(
        DemoScenario(
            scenario_id="scenario_ep3_interiors_assets",
            title="Ep 3: Interiors, Kitchens & the 3D Asset Library",
            category="core_tutorial",
            description=(
                "EstiSketch core tutorial: bathroom remodel before/after hook, "
                "kitchen layouts & cabinet runs, 3D asset library search/placement, "
                "electrical & HVAC MEP symbols, floor patterns, custom PBR material "
                "& .glb 3D asset import, and furnished 3D interior cutaway pan."
            ),
            plan_rel_path="examples/demo_houses/2 Bed 1.5 Bath 1200 sq ft.esk",
            requires_pro=False,
            default_target_sec=300.0,
            builder=scenario_ep3_interiors_assets,
        )
    )
    register_scenario(
        DemoScenario(
            scenario_id="scenario_ep4_blueprint_3d_raytrace",
            title="Ep 4: Blueprint Tracing, Live 3D & Native Raytracing",
            category="core_tutorial",
            description=(
                "EstiSketch core tutorial: 2D-to-3D-to-raytrace hook, blueprint import & "
                "perspective straightening, calibration & wall tracing, split 2D/3D dollhouse "
                "orbit & first-person walkthrough, live 2D-to-3D edit sync, Project Summary, "
                "and native Rust path-tracing preview."
            ),
            plan_rel_path="examples/demo_houses/curved_sunroom_bay_window.esk",
            requires_pro=False,
            default_target_sec=300.0,
            builder=scenario_ep4_blueprint_3d_raytrace,
        )
    )
    register_scenario(
        DemoScenario(
            scenario_id="scenario_ep5_export_mcp_addons",
            title="Ep 5: Exporting, Blender, MCP & Add-ons",
            category="core_tutorial",
            description=(
                "EstiSketch core series finale: high-res 2D image export, 3D .glb export "
                "& Blender sync review, local MCP server setup, recovery/crash/bug report "
                "diagnostics, Add-on Manager & subtle EstiSketch Pro teaser."
            ),
            plan_rel_path="examples/demo_houses/modern_flat_roof_loft.esk",
            requires_pro=False,
            default_target_sec=280.0,
            builder=scenario_ep5_export_mcp_addons,
        )
    )
    register_scenario(
        DemoScenario(
            scenario_id="scenario_ep5_mcp_broll",
            title="Ep 5 B-Roll: Live MCP Client Demo",
            category="broll",
            description="Dedicated live HTTP MCP client demo against modern_flat_roof_loft.esk.",
            plan_rel_path="examples/demo_houses/modern_flat_roof_loft.esk",
            requires_pro=False,
            default_target_sec=16.0,
            builder=scenario_ep5_mcp_broll,
        )
    )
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

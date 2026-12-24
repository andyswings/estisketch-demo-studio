"""Unit tests for UIActor, Episode 1 core tutorial scenario, and auto_record CLI."""

from __future__ import annotations

from pathlib import Path
import time

import cairo
import pytest

from estisketch_demo_studio import auto_record, replay
from estisketch_demo_studio.scenarios import (
    get_scenario,
    list_scenarios,
    scenario_ep1_getting_started_2d,
    validate_scenario_steps,
)
from estisketch_demo_studio.ui_actor import (
    ActorOverlayState,
    ClickRipple,
    compute_popover_rect,
    compute_transient_rect,
    cubic_ease_in_out,
    draw_actor_overlay,
)


ESTISKETCH_ROOT = Path(__file__).resolve().parents[2] / "EstiSketch"
EP1_HOOK_ESK = ESTISKETCH_ROOT / "examples" / "demo_houses" / "2 Bed 1.5 Bath 1200 sq ft.esk"


def test_ui_actor_pure_geometry_and_easing() -> None:
    """Verify cubic ease-in-out, transient dialog centering, and popover clamping."""
    assert cubic_ease_in_out(-0.5) == pytest.approx(0.0)
    assert cubic_ease_in_out(0.0) == pytest.approx(0.0)
    assert cubic_ease_in_out(0.5) == pytest.approx(0.5)
    assert cubic_ease_in_out(1.0) == pytest.approx(1.0)
    assert cubic_ease_in_out(1.5) == pytest.approx(1.0)
    assert cubic_ease_in_out(0.25) < 0.25
    assert cubic_ease_in_out(0.75) > 0.75

    dx, dy, dw, dh = compute_transient_rect(1920, 1080, 780, 560)
    assert (dw, dh) == pytest.approx((780.0, 560.0))
    assert dx == pytest.approx((1920 - 780) / 2.0)
    assert dy == pytest.approx((1080 - 560) / 2.0)

    # Normal popover below anchor
    px, py, pw, ph = compute_popover_rect(1920, 1080, 100, 40, 80, 30, 220, 180)
    assert (px, py, pw, ph) == pytest.approx((100.0, 72.0, 220.0, 180.0))

    # Bottom overflow flips popover above anchor
    px2, py2, _, _ = compute_popover_rect(1920, 1080, 100, 1020, 80, 30, 220, 180)
    assert py2 < 1020.0

    # Right overflow clamps inside window
    px3, _, _, _ = compute_popover_rect(1920, 1080, 1850, 40, 60, 30, 220, 180)
    assert px3 + 220.0 <= 1912.0


def test_ui_actor_ripple_and_cairo_overlay() -> None:
    """Verify ClickRipple lifecycle and Cairo overlay path hygiene."""
    t0 = time.monotonic()
    r = ClickRipple(x=240.0, y=180.0, started_at=t0, duration=0.35)
    assert r.is_alive(t0 + 0.1) is True
    assert r.is_alive(t0 + 0.5) is False
    assert 0.25 < r.progress(t0 + 0.1) < 0.35

    surface = cairo.ImageSurface(cairo.Format.ARGB32, 640, 480)
    cr = cairo.Context(surface)
    cr.set_source_rgb(1.0, 1.0, 1.0)
    cr.paint()

    state = ActorOverlayState(
        cursor_x=240.0,
        cursor_y=180.0,
        cursor_visible=True,
        clicking=True,
        hover_active=True,
        ripples=[r],
    )
    draw_actor_overlay(cr, state, now=t0 + 0.12)
    assert cr.has_current_point() is False

    surface.flush()
    data = bytes(surface.get_data())
    # Ensure overlay actually painted non-white pixels near the click point
    stride = surface.get_stride()
    non_white = 0
    for yy in range(165, 205):
        for xx in range(230, 260):
            off = yy * stride + xx * 4
            if data[off] < 245 or data[off + 1] < 245 or data[off + 2] < 245:
                non_white += 1
    assert non_white > 25


def test_ep1_core_tutorial_registered_and_valid() -> None:
    """Episode 1 core tutorial is registered, non-Pro, and passes step validation."""
    sc = get_scenario("scenario_ep1_getting_started_2d")
    assert sc.requires_pro is False
    assert sc.category == "core_tutorial"

    core_list = list_scenarios(category="core_tutorial", pro_available=False)
    assert any(s.scenario_id == "scenario_ep1_getting_started_2d" for s in core_list)

    if not EP1_HOOK_ESK.is_file():
        pytest.skip("Hook demo plan missing")

    snap = replay.load_demo_snapshot(EP1_HOOK_ESK)
    choreo = scenario_ep1_getting_started_2d(snap)
    errors = validate_scenario_steps(choreo)
    assert errors == []

    kinds = {s.kind for s in choreo.steps}
    assert "ui_open_menu" in kinds
    assert "ui_type_into_dialog" in kinds
    assert "ui_select_dropdown" in kinds
    assert "ui_edit_selected_property" in kinds
    assert "ui_click_canvas" in kinds
    assert "orbit_3d" in kinds

    phases = {s.phase for s in choreo.steps}
    assert len(phases) == 6

    room_double_clicks = [
        s for s in choreo.steps if s.kind == "ui_click_canvas" and s.payload.get("n_press") == 2
    ]
    assert len(room_double_clicks) == 5

    room_labels = {
        s.payload.get("text")
        for s in choreo.steps
        if s.kind == "ui_edit_selected_property" and s.payload.get("object_type") == "room"
    }
    assert room_labels == {"Kitchen", "Living Room", "Bedroom", "Bath", "Office"}

    enter_3d_steps = [s for s in choreo.steps if s.kind == "enter_3d"]
    assert len(enter_3d_steps) == 2
    assert enter_3d_steps[0].payload.get("hide_ceilings") is False
    assert float(enter_3d_steps[0].payload.get("initial_orbit_dy", 0.0)) < 0.0
    assert enter_3d_steps[1].payload.get("hide_ceilings") is True


def test_auto_record_cli_parser_and_list_scenarios(capsys: pytest.CaptureFixture[str]) -> None:
    """auto_record parser accepts expected flags and --list-scenarios lists Episode 1."""
    parser = auto_record.build_arg_parser()
    args = parser.parse_args(
        [
            "--scenario",
            "scenario_ep1_getting_started_2d",
            "--output",
            "/tmp/test_ep01.mp4",
            "--fps",
            "60",
        ]
    )
    assert args.width == 1920
    assert args.height == 1080
    assert args.fps == 60
    assert args.scenario == "scenario_ep1_getting_started_2d"

    list_args = parser.parse_args(["--list-scenarios"])
    rc = auto_record.run_auto_record(list_args)
    assert rc == 0
    out = capsys.readouterr().out
    assert "scenario_ep1_getting_started_2d" in out
    assert "scenario_ep2_multistory_framing" in out
    assert "[CORE]" in out


def test_ep2_multistory_framing_registered_and_valid() -> None:
    """Episode 2 core tutorial is registered, non-Pro, and covers required beats."""
    from estisketch_demo_studio.scenarios import scenario_ep2_multistory_framing

    sc = get_scenario("scenario_ep2_multistory_framing")
    assert sc.requires_pro is False
    assert sc.category == "core_tutorial"

    ep2_plan = ESTISKETCH_ROOT / sc.plan_rel_path
    if not ep2_plan.is_file():
        pytest.skip("Ep 2 demo plan missing")

    snap = replay.load_demo_snapshot(ep2_plan)
    choreo = scenario_ep2_multistory_framing(snap)
    errors = validate_scenario_steps(choreo)
    assert errors == []

    phases = {s.phase for s in choreo.steps}
    assert len(phases) == 6

    targets = {str(s.payload.get("target", "")) for s in choreo.steps}
    menus = {str(s.payload.get("menu", "")) for s in choreo.steps}
    items = {str(s.payload.get("item", "")) for s in choreo.steps}
    plans = {str(s.payload.get("plan_rel_path", "")) for s in choreo.steps if s.kind == "load_plan"}

    assert "layers:level_btn" in menus
    assert "tool:add_floor_opening" in targets
    assert "tool:add_stair" in targets
    assert "Railing (Shift+G)" in items
    assert "Column / Post (Shift+P)" in items
    assert "Columns Along Edge (Shift+E)" in items
    assert "Beam (Shift+B)" in items
    assert "Draw Roof Line (Shift+L)" in items
    assert "examples/demo_houses/two_story_open_foyer.esk" in plans
    assert "examples/demo_houses/cathedral_sloped_chalet.esk" in plans

    enter_3d_steps = [s for s in choreo.steps if s.kind == "enter_3d"]
    assert len(enter_3d_steps) == 6
    # Exterior 3D views keep roof ON with lowered camera pitch
    for ext_idx in (0, 3, 4, 5):
        assert enter_3d_steps[ext_idx].payload.get("hide_ceilings") is False
        assert float(enter_3d_steps[ext_idx].payload.get("initial_orbit_dy", 0.0)) < 0.0
    # Interior cutaway 3D views hide roofs AND ceilings
    for int_idx in (1, 2):
        assert enter_3d_steps[int_idx].payload.get("hide_roofs_and_ceilings") is True


def test_ep3_interiors_assets_registered_and_valid() -> None:
    """Episode 3 core tutorial is registered, non-Pro, and covers required beats."""
    from pathlib import Path
    from estisketch_demo_studio.scenarios import scenario_ep3_interiors_assets

    sc = get_scenario("scenario_ep3_interiors_assets")
    assert sc.requires_pro is False
    assert sc.category == "core_tutorial"

    ep3_plan = ESTISKETCH_ROOT / sc.plan_rel_path
    if not ep3_plan.is_file():
        pytest.skip("Ep 3 demo plan missing")

    snap = replay.load_demo_snapshot(ep3_plan)
    choreo = scenario_ep3_interiors_assets(snap)
    errors = validate_scenario_steps(choreo)
    assert errors == []

    phases = {s.phase for s in choreo.steps}
    assert len(phases) == 6

    load_steps = [s for s in choreo.steps if s.kind == "load_plan"]
    plans = {str(s.payload.get("plan_rel_path", "")) for s in load_steps}
    assert "examples/bathroom_remodel/Existing Bathroom.esk" in plans
    assert "examples/bathroom_remodel/Remodel Bathroom.esk" in plans
    assert "examples/demo_houses/2 Bed 1.5 Bath 1200 sq ft.esk" in plans

    loaded_files = [str(s.payload.get("path", "")) for s in choreo.steps if s.kind == "ui_load_dialog_file"]
    assert any(p.endswith("custom_white_oak_plank.png") and Path(p).is_file() for p in loaded_files)
    assert any(p.endswith("custom_bench_prop.glb") and Path(p).is_file() for p in loaded_files)

    enter_3d_steps = [s for s in choreo.steps if s.kind == "enter_3d"]
    assert len(enter_3d_steps) == 3
    # Roofless bathroom hook hides ceilings; furnished house interior hides roofs & ceilings
    assert enter_3d_steps[0].payload.get("hide_ceilings") is True
    assert enter_3d_steps[1].payload.get("hide_ceilings") is True
    assert enter_3d_steps[2].payload.get("hide_roofs_and_ceilings") is True


def test_ep4_blueprint_3d_raytrace_registered_and_valid() -> None:
    """Episode 4 core tutorial is registered, non-Pro, and covers required beats."""
    from pathlib import Path
    from estisketch_demo_studio.scenarios import scenario_ep4_blueprint_3d_raytrace

    sc = get_scenario("scenario_ep4_blueprint_3d_raytrace")
    assert sc.requires_pro is False
    assert sc.category == "core_tutorial"

    ep4_plan = ESTISKETCH_ROOT / sc.plan_rel_path
    if not ep4_plan.is_file():
        pytest.skip("Ep 4 demo plan missing")

    snap = replay.load_demo_snapshot(ep4_plan)
    choreo = scenario_ep4_blueprint_3d_raytrace(snap)
    errors = validate_scenario_steps(choreo)
    assert errors == []

    phases = {s.phase for s in choreo.steps}
    assert len(phases) == 5

    kinds = {s.kind for s in choreo.steps}
    assert "ui_import_blueprint" in kinds
    assert "ui_blueprint_straighten_drag" in kinds
    assert "ui_blueprint_apply_straighten" in kinds
    assert "walk_3d" in kinds
    assert "ui_open_summary_panel" in kinds
    assert "ui_photo_render_configure_and_run" in kinds
    assert "ui_photo_render_save" in kinds

    bp_steps = [s for s in choreo.steps if s.kind == "ui_import_blueprint"]
    assert len(bp_steps) == 1
    assert Path(str(bp_steps[0].payload["path"])).is_file()


def test_ep5_export_mcp_addons_registered_and_valid() -> None:
    """Episode 5 finale and MCP B-roll are registered, non-Pro, and valid."""
    from estisketch_demo_studio.scenarios import (
        scenario_ep5_export_mcp_addons,
        scenario_ep5_mcp_broll,
    )

    sc = get_scenario("scenario_ep5_export_mcp_addons")
    assert sc.requires_pro is False
    assert sc.category == "core_tutorial"

    ep5_plan = ESTISKETCH_ROOT / sc.plan_rel_path
    if not ep5_plan.is_file():
        pytest.skip("Ep 5 demo plan missing")

    snap = replay.load_demo_snapshot(ep5_plan)
    choreo = scenario_ep5_export_mcp_addons(snap)
    assert validate_scenario_steps(choreo) == []
    assert len({s.phase for s in choreo.steps}) == 6

    kinds = {s.kind for s in choreo.steps}
    assert "ui_image_export_configure_and_save" in kinds
    assert "ui_export_glb_direct" in kinds
    assert "ui_mcp_dialog_demo" in kinds
    assert "ui_crash_dialog_inspect" in kinds
    assert "ui_addon_manager_browse" in kinds

    sc_broll = get_scenario("scenario_ep5_mcp_broll")
    assert sc_broll.requires_pro is False
    broll = scenario_ep5_mcp_broll(snap)
    assert validate_scenario_steps(broll) == []
    assert any(s.kind == "ui_run_mcp_broll_client" for s in broll.steps)




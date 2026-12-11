"""Headless unit and integration tests for EstiSketch Demo Studio."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import cairo
import pytest

from EstiSketch.Canvas.compass import draw_north_arrow
from EstiSketch.Canvas.project_reset import reset_canvas_content
from EstiSketch.Canvas.utils import generate_identifier
from EstiSketch.components import Door, Fixture, Layer, Level, Room, Wall, Window
from EstiSketch.plugins.api import PluginContext
from EstiSketch.plugins.manager import PluginManager

from estisketch_demo_studio import replay


ESTISKETCH_ROOT = Path(__file__).resolve().parents[2] / "EstiSketch"
FARMHOUSE_ESK = ESTISKETCH_ROOT / "qa_test_plans" / "15_t_shaped_farmhouse_porch.esk"
COLONIAL_ESK = ESTISKETCH_ROOT / "examples" / "demo_houses" / "simple_two_story_colonial.esk"


def test_discover_and_load_demo_plans() -> None:
    """Out-of-repo plan discovery and loading resolve sibling EstiSketch plans."""
    plans = replay.discover_demo_plans()
    assert len(plans) >= 2
    names = {path.name for _, path in plans}
    assert "simple_two_story_colonial.esk" in names
    assert "15_t_shaped_farmhouse_porch.esk" in names

    for esk_path, exp_walls, exp_rooms, exp_roofs in (
        (FARMHOUSE_ESK, 12, 6, 1),
        (COLONIAL_ESK, 24, 9, 2),
    ):
        snap = replay.load_demo_snapshot(esk_path)
        assert sum(len(ws) for ws in snap.wall_sets) == exp_walls
        assert len(snap.rooms) == exp_rooms
        assert len(snap.roofs) == exp_roofs

        cfg = replay.DemoReplayConfig(
            act1_target_sec=35.5,
            act2_target_sec=21.0,
            act3_target_sec=9.0,
        )
        choreo = replay.build_demo_choreography(snap, cfg)
        assert choreo.act1_duration == pytest.approx(35.5, abs=0.05)
        assert choreo.act2_duration == pytest.approx(21.0, abs=0.05)
        assert choreo.act3_duration == pytest.approx(9.0, abs=0.05)


def test_order_walls_into_chains_stitches_and_tracks_reversal() -> None:
    """Disconnected/reversed segments stitch into continuous head-to-tail loops."""
    w0 = Wall((0.0, 0.0), (120.0, 0.0), 5.5, 96.0, exterior_wall=True, identifier="w0")
    w1 = Wall((120.0, 96.0), (120.0, 0.0), 5.5, 96.0, exterior_wall=True, identifier="w1")
    w2 = Wall((120.0, 96.0), (0.0, 96.0), 5.5, 96.0, exterior_wall=True, identifier="w2")
    w3 = Wall((0.0, 96.0), (0.0, 0.0), 5.5, 96.0, exterior_wall=True, identifier="w3")

    chains = replay.order_walls_into_chains([w2, w0, w3, w1])
    assert len(chains) == 1
    chain = chains[0]
    assert len(chain) == 4
    for idx in range(len(chain) - 1):
        assert chain[idx].end == pytest.approx(chain[idx + 1].start)
    assert chain[-1].end == pytest.approx(chain[0].start)
    rev_flags = {seg.source_wall.identifier: seg.reversed_from_source for seg in chain}
    assert rev_flags["w1"] is True
    assert rev_flags["w0"] is False


class _HeadlessCanvasStub:
    """Minimal headless canvas supporting Act 1 and jump-to-Act execution."""

    def __init__(self) -> None:
        self.config = SimpleNamespace(
            PIXELS_PER_INCH=2.0,
            WINDOW_WIDTH=1200,
            WINDOW_HEIGHT=800,
            DEFAULT_WALL_WIDTH=5.5,
            DEFAULT_WALL_HEIGHT=96.0,
            WALL_NEAR_FOOT_BEHAVIOR="prompt",
            WALL_AUTO_SNAP_NEAR_FOOT=True,
            WALL_QUANTIZE_INCH=0.25,
        )
        self.Wall = Wall
        self.Room = Room
        self.FloorOpening = object
        self.Fixture = Fixture
        self.Text = object
        self.Dimension = object
        self.DimensionChain = object
        self.LeaderCallout = object
        self.Circle = object
        self.Arc = object

        self.zoom = 1.0
        self.offset_x = 80.0
        self.offset_y = 80.0
        self.existing_ids: list[str] = []
        self.levels: list[Level] = [Level(id="level_0", name="Level 1", elevation=0.0)]
        self.layers: list[Layer] = [
            Layer(id="layer_0", name="Layer 0", visible=True, locked=False, level_id="level_0")
        ]
        self.active_level_id = "level_0"
        self.active_layer_id = "layer_0"
        self.show_all_levels = False
        self.ghost_level_id: str | None = None
        self.cut_lower_ceiling_under_stairs = False
        self.north_angle = 0.0
        self.tool_mode: str | None = "pointer"
        self.snap_type = "none"
        self.alignment_candidate = None
        self.raw_current_end = None

        self.wall_sets: list[list[Wall]] = []
        self.walls: list[Wall] = []
        self.current_wall: Wall | None = None
        self.drawing_wall = False
        self.rooms: list[Room] = []
        self.current_room_points: list[tuple[float, float]] = []
        self.floor_openings: list[object] = []
        self.fixtures: list[Fixture] = []
        self.doors: list[tuple[Wall, Door, float]] = []
        self.windows: list[tuple[Wall, Window, float]] = []
        self.texts: list[object] = []
        self.dimensions: list[object] = []
        self.dimension_chains: list[object] = []
        self.leader_callouts: list[object] = []
        self.polyline_sets: list[list[object]] = []
        self.circles: list[object] = []
        self.arcs: list[object] = []
        self.stairs: list[object] = []
        self.roofs: list[object] = []
        self.groups: list[object] = []
        self.custom_assets: list[object] = []
        self.blueprints: list[object] = []
        self.selected_items: list[dict[str, object]] = []
        self.clipboard: list[object] = []
        self.undo_stack: list[object] = []
        self.redo_stack: list[object] = []
        self._roof_edge_markings: dict[str, str] = {}
        self.active_fixture_type = "base_cabinet"
        self.active_fixture_rotation = 0.0
        self.events_emitted: list[str] = []

    def generate_identifier(self, prefix: str, existing: list[str]) -> str:
        return generate_identifier(prefix, existing)

    def get_width(self) -> int:
        return 1200

    def get_height(self) -> int:
        return 800

    def model_to_device(self, x: float, y: float, ppi: float) -> tuple[float, float]:
        t = self.zoom * ppi
        return (x * t + self.offset_x, y * t + self.offset_y)

    def device_to_model(self, dx: float, dy: float, ppi: float) -> tuple[float, float]:
        t = self.zoom * ppi
        return ((dx - self.offset_x) / t, (dy - self.offset_y) / t)

    def set_active_level(self, level_id: str) -> None:
        self.active_level_id = level_id

    def set_ghost_level(self, gid: str | None) -> None:
        self.ghost_level_id = gid

    def get_walls_marked_for_roof(self) -> dict[str, str]:
        return self._roof_edge_markings

    def clear_roof_markings(self) -> None:
        self._roof_edge_markings.clear()

    def on_motion(self, _ctrl: object, _x: float, _y: float) -> None:
        pass

    def on_click(self, _ctrl: object, n_press: int, x: float, y: float) -> None:
        mx, my = self.device_to_model(x, y, 2.0)
        if self.tool_mode == "draw_walls":
            if n_press == 1:
                if not self.drawing_wall:
                    self.drawing_wall = True
                    wid = self.generate_identifier("wall", self.existing_ids)
                    self.current_wall = Wall((mx, my), (mx, my), 5.5, 96.0, identifier=wid)
                else:
                    assert self.current_wall is not None
                    wid = self.generate_identifier("wall", self.existing_ids)
                    self.existing_ids.append(wid)
                    w = Wall(self.current_wall.start, (mx, my), 5.5, 96.0, identifier=wid)
                    self.walls.append(w)
                    self.current_wall.start = (mx, my)
            elif n_press == 2:
                self.wall_sets.append(self.walls.copy())
                self.walls = []
                self.current_wall = None
                self.drawing_wall = False
        elif self.tool_mode == "draw_rooms":
            if n_press == 1:
                self.current_room_points.append((mx, my))
            elif n_press == 2:
                self.finalize_room()
        elif self.tool_mode == "add_fixture" and n_press == 1:
            fid = self.generate_identifier("fixture", self.existing_ids)
            self.existing_ids.append(fid)
            self.fixtures.append(
                Fixture(symbol_type=self.active_fixture_type, x=mx, y=my, identifier=fid)
            )

    def finalize_room(self) -> None:
        if len(self.current_room_points) >= 3:
            rid = self.generate_identifier("room", self.existing_ids)
            self.existing_ids.append(rid)
            self.rooms.append(
                Room(list(self.current_room_points), identifier=rid, layer_id=self.active_layer_id)
            )
        self.current_room_points = []

    def generate_roof_from_marked_walls(
        self,
        pitch_rise: int = 6,
        pitch_run: int = 12,
        overhang: float = 12.0,
        material: str = "asphalt_shingle",
    ) -> object:
        return None

    def solve_active_roof(self, _roof: object) -> None:
        pass

    def save_state(self) -> None:
        pass

    def emit(self, name: str, *_args: object) -> None:
        self.events_emitted.append(name)

    def queue_draw(self) -> None:
        pass

    def update_hint(self, _msg: str) -> None:
        pass


class _HeadlessAppStub:
    def __init__(self, canvas: _HeadlessCanvasStub) -> None:
        self.canvas = canvas
        self.viewport_3d = SimpleNamespace(
            is_ready_for_camera=lambda: True,
            mark_dirty=lambda: None,
            sync_from_canvas=lambda: None,
            demo_reset_camera_preset=lambda _p="iso": True,
            demo_set_render_style=lambda _s="textured": None,
            demo_set_auto_hide_roofs=lambda _v: None,
            demo_set_time_of_day=lambda _h: None,
            demo_step_camera=lambda **_kw: True,
            demo_set_dollhouse_level=lambda _l: None,
            demo_set_roofs_visible=lambda _v: None,
            demo_set_hud_message=lambda _m: None,
        )
        self.current_filepath: str | None = None
        self._project_display_name: str | None = None
        self._demo_mode_active: bool = False
        self.properties_dock = None
        self.view_mode = "2d"

    def clear_canvas_and_reset(self) -> None:
        reset_canvas_content(self.canvas)

    def set_view_mode(self, mode: str) -> None:
        self.view_mode = mode

    def _update_window_title(self) -> None:
        pass

    def select_tool_for_demo(self, tool_name: str) -> None:
        self.canvas.tool_mode = tool_name

    def quit(self) -> None:
        pass


def test_headless_act1_and_jump_to_act() -> None:
    """Act 1 execution and jump_to_act(2/3) build full geometry cleanly."""
    canvas = _HeadlessCanvasStub()
    app = _HeadlessAppStub(canvas)
    seen_states: list[replay.DemoProgressState] = []
    ctrl = replay.DemoReplayController(
        app,
        FARMHOUSE_ESK,
        speed=1.0,
        on_state_changed=seen_states.append,
    )
    ctrl._prepare_workspace()
    assert app._demo_mode_active is True
    assert canvas.config.WALL_NEAR_FOOT_BEHAVIOR == "auto"

    for step in ctrl.choreography.steps:
        if step.act != 1:
            continue
        ctrl._begin_step(step)
        ctrl._update_step(step, 0.5, 0.016)
        ctrl._update_step(step, 1.0, 0.016)
        ctrl._end_step(step)

    assert sum(len(ws) for ws in canvas.wall_sets) == 12
    assert len(canvas.doors) == 5
    assert len(canvas.windows) == 3
    assert len(canvas.rooms) == 6
    assert len(canvas.fixtures) == 21
    assert len(canvas.roofs) == 1

    ctrl._cleanup_ui_hooks()
    assert app._demo_mode_active is False
    assert canvas.config.WALL_NEAR_FOOT_BEHAVIOR == "prompt"

    # Also test jump_to_act(3) fast-building Act 1 and switching to 3D cleanly
    ctrl2 = replay.DemoReplayController(app, FARMHOUSE_ESK, speed=1.5)
    ctrl2.jump_to_act(3)
    try:
        st = ctrl2.get_progress_state()
        assert st.running is True
        assert st.act == 3
        assert app.view_mode == "3d"
        assert sum(len(ws) for ws in canvas.wall_sets) == 12
        assert len(canvas.roofs) == 1
    finally:
        ctrl2.abort()
    assert app._demo_mode_active is False


def test_speed_pause_and_cairo_overlay_path_hygiene() -> None:
    """Verify set_speed, adjust_speed, pause/resume, and zero stray line from compass."""
    canvas = _HeadlessCanvasStub()
    app = _HeadlessAppStub(canvas)
    ctrl = replay.DemoReplayController(app, FARMHOUSE_ESK, speed=1.0)

    assert ctrl.set_speed(2.25) == pytest.approx(2.25)
    assert ctrl.set_speed(10.0) == pytest.approx(4.0)
    assert ctrl.set_speed(0.05) == pytest.approx(0.1)
    assert ctrl.set_speed(1.0) == pytest.approx(1.0)

    assert ctrl.toggle_pause() is True
    assert ctrl.toggle_pause() is False
    assert ctrl.adjust_speed(+1) == pytest.approx(1.25)
    assert ctrl.adjust_speed(-1) == pytest.approx(1.0)

    surface = cairo.ImageSurface(cairo.Format.ARGB32, 1000, 600)
    cr = cairo.Context(surface)
    cr.set_source_rgb(1.0, 1.0, 1.0)
    cr.paint()

    draw_north_arrow(cr, 952.0, 64.0, 28.0, 0.0, show_degree_label=True)
    assert cr.has_current_point() is False

    ctrl._cursor_visible = True
    ctrl._cursor_model = canvas.device_to_model(300.0, 300.0, 2.0)
    ctrl._click_pulse_age = 0.05
    canvas.snap_type = "endpoint"

    cr.move_to(950.0, 60.0)
    ctrl._draw_canvas_overlay(cr, 1000, 600)
    surface.flush()

    stride = surface.get_stride()
    data = surface.get_data()
    off = 180 * stride + 625 * 4
    b, g, r = data[off], data[off + 1], data[off + 2]
    assert (r, g, b) == (255, 255, 255)


def test_plugin_manager_loads_symlinked_demo_studio() -> None:
    """PluginManager discovers and registers estisketch_demo_studio from user plugins dir."""
    user_plugins = Path.home() / ".config" / "estisketch" / "plugins"
    if not (user_plugins / "estisketch_demo_studio").exists():
        pytest.skip("Symlinked estisketch_demo_studio not present in user plugins dir")

    canvas = _HeadlessCanvasStub()
    app = _HeadlessAppStub(canvas)
    ctx = PluginContext(app=app, window=None, canvas=canvas, config=canvas.config)
    mgr = PluginManager()
    discovered = mgr.discover_user_plugins(user_plugins)
    target_id = "estisketch_demo_studio.demo_studio"
    demo_plugins = [
        (src, plg)
        for src, plg in discovered
        if getattr(getattr(plg, "metadata", None), "plugin_id", "") == target_id
    ]
    assert len(demo_plugins) == 1
    src, plg = demo_plugins[0]
    assert mgr.register_plugin(plg, ctx, source=src) is True
    assert any(item.action_name == "demo_studio_open" for item in ctx.menu_items)
    assert callable(getattr(app, "_demo_studio_launcher", None))
    mgr.unload_all()
    assert not hasattr(app, "_demo_studio_launcher")


def test_realistic_default_then_configure_placement() -> None:
    """Objects are placed with defaults first, then selected and configured in stages."""
    import json as _json

    canvas = _HeadlessCanvasStub()
    app = _HeadlessAppStub(canvas)
    refreshed_types: list[list[str]] = []

    class _MockDock:
        def refresh_tabs(self, selected: list[dict[str, object]]) -> None:
            refreshed_types.append([str(it.get("type", "")) for it in selected])

    app.properties_dock = _MockDock()

    cfg = replay.DemoReplayConfig(realistic_object_placement=True)
    ctrl = replay.DemoReplayController(app, FARMHOUSE_ESK, speed=1.0, config=cfg)
    ctrl._prepare_workspace()

    checked_wall_default = False
    checked_wall_configured = False
    checked_door_default = False
    checked_door_configured = False
    checked_win_default = False
    checked_win_configured = False
    checked_room_default = False
    checked_room_configured = False
    checked_fixture_default = False
    checked_fixture_configured = False

    for step in ctrl.choreography.steps:
        if step.act != 1:
            continue
        ctrl._begin_step(step)
        ctrl._update_step(step, 0.5, 0.016)
        ctrl._update_step(step, 1.0, 0.016)
        ctrl._end_step(step)

        if (
            step.kind == "wall_segment"
            and not checked_wall_default
            and step.payload.get("will_configure")
        ):
            live_wall = canvas.walls[-1]
            assert live_wall.exterior_wall is False
            assert live_wall.footer is False
            assert live_wall.width == pytest.approx(5.5)
            checked_wall_default = True
        elif step.kind == "configure_walls" and not checked_wall_configured:
            first_seg = step.payload["segments"][0]
            live_wall, _ = ctrl._wall_map[first_seg.source_wall.identifier]
            assert live_wall.exterior_wall == first_seg.source_wall.exterior_wall
            assert live_wall.footer == first_seg.source_wall.footer
            assert live_wall.width == pytest.approx(first_seg.source_wall.width)
            checked_wall_configured = True
        elif (
            step.kind == "place_opening"
            and step.payload.get("kind") == "door"
            and step.payload.get("will_configure")
            and step.payload["opening"].door_type == "double"
            and not checked_door_default
        ):
            _, live_door, _ = canvas.doors[-1]
            assert live_door.door_type == "single"
            assert live_door.width == pytest.approx(36.0)
            checked_door_default = True
        elif (
            step.kind == "configure_opening"
            and step.payload.get("kind") == "door"
            and step.payload["opening"].door_type == "double"
            and not checked_door_configured
        ):
            _, live_door, _ = ctrl._opening_map[step.payload["step_key"]]
            assert live_door.door_type == "double"
            assert live_door.width == pytest.approx(60.0)
            checked_door_configured = True
        elif (
            step.kind == "place_opening"
            and step.payload.get("kind") == "window"
            and step.payload.get("will_configure")
            and step.payload["opening"].window_type == "casement"
            and not checked_win_default
        ):
            _, live_win, _ = canvas.windows[-1]
            assert live_win.window_type == "sliding"
            assert live_win.width == pytest.approx(48.0)
            checked_win_default = True
        elif (
            step.kind == "configure_opening"
            and step.payload.get("kind") == "window"
            and step.payload["opening"].window_type == "casement"
            and not checked_win_configured
        ):
            _, live_win, _ = ctrl._opening_map[step.payload["step_key"]]
            assert live_win.window_type == "casement"
            assert live_win.width == pytest.approx(36.0)
            checked_win_configured = True
        elif (
            step.kind == "place_room"
            and step.payload.get("will_configure")
            and not checked_room_default
        ):
            live_rm = canvas.rooms[-1]
            assert live_rm.name == ""
            assert live_rm.floor_pattern == "none"
            checked_room_default = True
        elif step.kind == "configure_room" and not checked_room_configured:
            live_rm = ctrl._room_step_map[step.payload["step_key"]]
            assert live_rm.name == step.payload["room"].name
            assert live_rm.floor_pattern == step.payload["room"].floor_pattern
            checked_room_configured = True
        elif (
            step.kind == "place_fixture"
            and step.payload.get("will_configure")
            and abs(step.payload["fixture"].rotation % 360.0) > 1.0
            and not checked_fixture_default
        ):
            live_fx = canvas.fixtures[-1]
            assert live_fx.rotation == pytest.approx(0.0)
            checked_fixture_default = True
        elif (
            step.kind == "configure_fixture"
            and abs(step.payload["fixture"].rotation % 360.0) > 1.0
            and not checked_fixture_configured
        ):
            live_fx = ctrl._fixture_map[step.payload["step_key"]]
            assert live_fx.rotation == pytest.approx(step.payload["fixture"].rotation % 360.0)
            checked_fixture_configured = True

    assert all(
        (
            checked_wall_default,
            checked_wall_configured,
            checked_door_default,
            checked_door_configured,
            checked_win_default,
            checked_win_configured,
            checked_room_default,
            checked_room_configured,
            checked_fixture_default,
            checked_fixture_configured,
        )
    )
    assert sum(len(ws) for ws in canvas.wall_sets) == 12
    assert len(canvas.doors) == 5
    assert len(canvas.windows) == 3
    assert len(canvas.rooms) == 6
    assert len(canvas.fixtures) == 21
    assert len(canvas.roofs) == 1

    flat_refreshed = {t for group in refreshed_types for t in group}
    assert {"wall", "door", "window", "room", "fixture"}.issubset(flat_refreshed)

    # Disabling realistic placement skips all configure_* steps
    direct_cfg = replay.DemoReplayConfig(realistic_object_placement=False)
    direct_choreo = replay.build_demo_choreography(ctrl.snapshot, direct_cfg)
    assert not any(st.kind.startswith("configure_") for st in direct_choreo.steps)
    assert _json.dumps(len(direct_choreo.steps))  # sanity check


def test_timing_export_formats_and_wall_clock_scaling(tmp_path: Path) -> None:
    """Planned and recorded timing exports support JSON, CSV, TXT, and SRT."""
    import csv as _csv
    import json as _json

    snap = replay.load_demo_snapshot(FARMHOUSE_ESK)
    cfg = replay.DemoReplayConfig(
        act1_target_sec=30.0,
        act2_target_sec=15.0,
        act3_target_sec=5.0,
    )
    choreo = replay.build_demo_choreography(snap, cfg)

    half_speed_recs = replay.compute_planned_timing_records(choreo, speed=0.5)
    assert half_speed_recs
    assert half_speed_recs[-1].end_sec == pytest.approx(100.0, abs=0.2)
    assert half_speed_recs[-1].demo_end_sec == pytest.approx(50.0, abs=0.1)

    json_path = replay.export_timing_records(
        half_speed_recs, tmp_path / "timings.json", metadata={"plan": "farmhouse"}
    )
    data = _json.loads(json_path.read_text(encoding="utf-8"))
    assert data["metadata"]["plan"] == "farmhouse"
    assert data["total_runtime_sec"] == pytest.approx(100.0, abs=0.2)
    assert len(data["phases"]) == len(half_speed_recs)
    assert set(data["act_totals"].keys()) == {"1", "2", "3"}

    csv_path = replay.export_timing_records(half_speed_recs, tmp_path / "timings.csv")
    with csv_path.open("r", encoding="utf-8") as fh:
        rows = list(_csv.DictReader(fh))
    assert len(rows) == len(half_speed_recs)
    assert float(rows[-1]["end_sec"]) == pytest.approx(100.0, abs=0.2)

    txt_path = replay.export_timing_records(half_speed_recs, tmp_path / "timings.txt")
    txt = txt_path.read_text(encoding="utf-8")
    assert "Timestamp Breakdown" in txt
    assert "=== Chapters ===" in txt
    assert "00:00 Act 1 —" in txt

    srt_path = replay.export_timing_records(half_speed_recs, tmp_path / "timings.srt")
    srt = srt_path.read_text(encoding="utf-8")
    assert "1\n00:00:00,000 --> " in srt
    assert "Act 1:" in srt

    # Auto-export on controller finish
    auto_out = tmp_path / "auto_timings.json"
    canvas = _HeadlessCanvasStub()
    app = _HeadlessAppStub(canvas)
    ctrl = replay.DemoReplayController(
        app,
        FARMHOUSE_ESK,
        speed=0.5,
        config=replay.DemoReplayConfig(
            act1_target_sec=30.0,
            act2_target_sec=15.0,
            act3_target_sec=5.0,
            timing_export_path=auto_out,
        ),
    )
    ctrl._wall_elapsed = 42.0
    ctrl._demo_elapsed = 21.0
    ctrl._active_phase_key = (1, "2D Drafting — Exterior Walls")
    ctrl._active_phase_wall_start = 0.0
    ctrl._active_phase_start = 0.0
    ctrl._finish_replay()
    assert auto_out.is_file()
    auto_data = _json.loads(auto_out.read_text(encoding="utf-8"))
    assert auto_data["metadata"]["recorded"] is True
    assert auto_data["total_runtime_sec"] == pytest.approx(42.0, abs=0.05)


def test_start_countdown_delay_skip_and_cancel() -> None:
    """StartCountdown delays playback, supports Start Now, and cancels cleanly."""
    assert replay.DEFAULT_START_DELAY_SEC == pytest.approx(3.0)
    assert replay.DemoReplayConfig().start_delay_sec == pytest.approx(3.0)

    countdown = replay.StartCountdown()
    fired: list[str] = []

    # 0s delay fires immediately without becoming active
    assert countdown.begin(0.0, lambda: fired.append("immediate"), now=10.0) is False
    assert countdown.active is False
    assert fired == ["immediate"]

    # 3s delay counts down until deadline
    fired.clear()
    assert countdown.begin(3.0, lambda: fired.append("delayed"), now=100.0) is True
    assert countdown.active is True
    assert countdown.tick(101.5) == pytest.approx((False, 1.5))
    assert fired == []
    assert countdown.tick(103.0) == pytest.approx((True, 0.0))
    assert countdown.active is False
    assert fired == ["delayed"]

    # trigger_now fires immediately and clears active state
    fired.clear()
    assert countdown.begin(3.0, lambda: fired.append("now"), now=200.0) is True
    assert countdown.trigger_now() is True
    assert countdown.active is False
    assert fired == ["now"]
    assert countdown.trigger_now() is False

    # cancel clears active state without firing callback
    fired.clear()
    assert countdown.begin(3.0, lambda: fired.append("cancelled"), now=300.0) is True
    assert countdown.cancel() is True
    assert countdown.active is False
    assert fired == []
    assert countdown.cancel() is False


def test_demo_studio_window_no_plan_guards_and_idle_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    """Studio window disables playback without a plan and refreshes idle clock safely."""
    from estisketch_demo_studio import studio_window

    monkeypatch.setattr(studio_window, "discover_demo_plans", lambda: [])

    def _raise_missing(_raw: str | None) -> Path:
        raise FileNotFoundError("no plan")

    monkeypatch.setattr(studio_window, "resolve_demo_plan_path", _raise_missing)

    app = _HeadlessAppStub(_HeadlessCanvasStub())
    win = studio_window.DemoStudioWindow(app)
    try:
        assert win._selected_plan_path is None
        assert win._play_pause_btn.get_sensitive() is False
        assert win._restart_btn.get_sensitive() is False
        assert all(not btn.get_sensitive() for btn in win._jump_buttons)

        win._on_play_pause_clicked(win._play_pause_btn)
        assert win._countdown.active is False
        assert win._countdown_timer_id is None
        assert win._play_pause_btn.get_label() == "Play"
        assert win._stop_btn.get_sensitive() is False

        win._on_restart_clicked(win._restart_btn)
        assert win._countdown.active is False
        assert win._countdown_timer_id is None

        win._on_jump_to_act(2)
        assert win._countdown.active is False
        assert win._countdown_timer_id is None

        win._refresh_idle_clock()
        win._set_speed_value(1.5)
        assert "00:00.0 /" in win._clock_label.get_text()

        win._set_selected_plan(FARMHOUSE_ESK)
        assert win._play_pause_btn.get_sensitive() is True
        assert win._restart_btn.get_sensitive() is True
        assert all(btn.get_sensitive() for btn in win._jump_buttons)
    finally:
        win.destroy()


def test_demo_studio_countdown_cancel_and_launch_failure_recovery(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Countdown cancel and launch errors reset the Studio UI instead of freezing."""
    import time
    from estisketch_demo_studio import studio_window

    monkeypatch.setattr(
        studio_window,
        "discover_demo_plans",
        lambda: [("[QA] Farmhouse", FARMHOUSE_ESK)],
    )

    app = _HeadlessAppStub(_HeadlessCanvasStub())
    win = studio_window.DemoStudioWindow(app)
    try:
        win._start_delay_spin.set_value(3.0)
        win._schedule_playback(lambda: None)
        assert win._countdown.active is True
        assert win._play_pause_btn.get_label() == "Start Now"
        assert win._stop_btn.get_sensitive() is True

        win._on_stop_clicked(win._stop_btn)
        assert win._countdown.active is False
        assert win._countdown_timer_id is None
        assert win._phase_label.get_text() == "Ready"
        assert win._play_pause_btn.get_label() == "Play"
        assert win._stop_btn.get_sensitive() is False

        def _failing_action() -> None:
            raise RuntimeError("boom")

        win._schedule_playback(_failing_action)
        assert win._countdown.active is True
        win._countdown._deadline = time.monotonic() - 1.0
        assert win._on_countdown_tick() is False
        assert win._countdown.active is False
        assert win._countdown_timer_id is None
        assert win._play_pause_btn.get_label() == "Play"
        assert win._stop_btn.get_sensitive() is False
        assert "Start failed: boom" in win._phase_label.get_text()

        # Action that does not start a running controller also resets cleanly
        win._schedule_playback(lambda: None)
        win._countdown._deadline = time.monotonic() - 1.0
        assert win._on_countdown_tick() is False
        assert win._play_pause_btn.get_label() == "Play"
        assert win._stop_btn.get_sensitive() is False
        assert win._phase_label.get_text() == "Ready"
    finally:
        win.destroy()


def test_replay_controller_on_tick_exception_aborts_cleanly(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Unhandled errors inside _on_tick abort playback and restore canvas config."""
    canvas = _HeadlessCanvasStub()
    app = _HeadlessAppStub(canvas)
    ctrl = replay.DemoReplayController(app, FARMHOUSE_ESK, speed=1.0)
    ctrl._prepare_workspace()
    assert app._demo_mode_active is True
    assert canvas.config.WALL_NEAR_FOOT_BEHAVIOR == "auto"

    ctrl._running = True
    ctrl._step_index = 0
    ctrl._last_wall_clock = 0.0

    def _boom(_step: object) -> None:
        raise RuntimeError("boom")

    monkeypatch.setattr(ctrl, "_begin_step", _boom)
    assert ctrl._on_tick() is False
    assert ctrl._aborted is True
    assert ctrl._running is False
    assert app._demo_mode_active is False
    assert canvas.config.WALL_NEAR_FOOT_BEHAVIOR == "prompt"

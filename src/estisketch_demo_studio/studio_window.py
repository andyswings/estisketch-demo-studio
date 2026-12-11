"""Floating GTK4 Demo Studio control window for hands-free promo recording."""

from __future__ import annotations

from pathlib import Path
import time
from typing import Any, Callable

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
from gi.repository import Gdk, Gio, GLib, Gtk  # noqa: E402

from EstiSketch.Dialogs.file_dialogs import open_file_dialog  # noqa: E402

from .replay import (  # noqa: E402
    ActTimingRecord,
    DEFAULT_DEMO_REPLAY_PATH,
    DEFAULT_START_DELAY_SEC,
    DemoProgressState,
    DemoReplayConfig,
    DemoReplayController,
    MAX_SPEED,
    MIN_SPEED,
    StartCountdown,
    TARGET_ACT1_SEC,
    TARGET_ACT2_SEC,
    TARGET_ACT3_SEC,
    build_demo_choreography,
    compute_planned_timing_records,
    discover_demo_plans,
    export_timing_records,
    format_timestamp,
    format_timestamp_report,
    load_demo_snapshot,
    resolve_demo_plan_path,
)

_SPEED_PRESETS: tuple[float, ...] = (0.3, 0.5, 0.75, 1.0, 1.5, 2.0, 4.0)


def summarize_plan_file(plan_path: str | Path) -> str:
    """Return a concise one-line summary of walls, rooms, fixtures, and roofs."""
    try:
        snap = load_demo_snapshot(plan_path)
    except (OSError, ValueError) as exc:
        return f"Unable to inspect plan: {exc}"
    n_walls = sum(len(ws) for ws in snap.wall_sets)
    n_lvls = max(1, len(snap.levels))
    lvl_txt = f"{n_lvls} level{'s' if n_lvls != 1 else ''}"
    return (
        f"{lvl_txt} · {n_walls} walls · {len(snap.rooms)} rooms · "
        f"{len(snap.doors)}D/{len(snap.windows)}W · "
        f"{len(snap.fixtures)} fixtures · {len(snap.roofs)} roof"
        f"{'s' if len(snap.roofs) != 1 else ''}"
    )


class DemoStudioWindow(Gtk.Window):
    """Independent floating controller window for EstiSketch Demo Studio."""

    def __init__(
        self,
        app: Any,
        *,
        initial_controller: DemoReplayController | None = None,
        on_closed: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(title="EstiSketch Demo Studio")
        self.set_default_size(430, 600)
        self.set_resizable(True)

        self._app = app
        self._on_closed = on_closed
        self._controller: DemoReplayController | None = None
        self._preset_entries: list[tuple[str, Path]] = discover_demo_plans()
        self._selected_plan_path: Path | None = None
        self._syncing_controls: bool = False
        self._last_ui_sync: float = 0.0
        self._last_timing_records: list[ActTimingRecord] = []
        self._last_timing_is_recorded: bool = False
        self._countdown = StartCountdown()
        self._countdown_timer_id: int | None = None
        self._was_auto_minimized: bool = False

        self._build_ui()
        self._attach_shortcuts()
        self.connect("close-request", self._on_close_request)

        if initial_controller is not None:
            self._bind_existing_controller(initial_controller)
        elif self._preset_entries:
            self._set_selected_plan(self._preset_entries[0][1])
        else:
            try:
                self._set_selected_plan(resolve_demo_plan_path(DEFAULT_DEMO_REPLAY_PATH))
            except FileNotFoundError:
                self._plan_info_label.set_text("Choose an .esk or .xml floor plan to begin.")
        self._update_transport_sensitivity()

    def _build_ui(self) -> None:
        scroller = Gtk.ScrolledWindow()
        scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.set_child(scroller)

        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        root.set_margin_start(14)
        root.set_margin_end(14)
        root.set_margin_top(12)
        root.set_margin_bottom(14)
        scroller.set_child(root)

        header = Gtk.Label()
        header.set_markup(
            "<span size='large'><b>EstiSketch Demo Studio</b></span>"
        )
        header.set_xalign(0.0)
        root.append(header)

        subtitle = Gtk.Label(
            label="Drag this window outside your screen-recorder crop for clean capture."
        )
        subtitle.set_xalign(0.0)
        subtitle.set_wrap(True)
        subtitle.add_css_class("dim-label")
        root.append(subtitle)

        root.append(self._build_plan_section())
        root.append(self._build_transport_section())
        root.append(self._build_speed_timing_section())
        root.append(self._build_options_section())
        root.append(self._build_timestamps_section())

    def _build_plan_section(self) -> Gtk.Frame:
        frame = Gtk.Frame(label="Floor Plan")
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        box.set_margin_start(10)
        box.set_margin_end(10)
        box.set_margin_top(8)
        box.set_margin_bottom(8)
        frame.set_child(box)

        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        labels = [lbl for lbl, _ in self._preset_entries] or ["No bundled plans found"]
        self._preset_dropdown = Gtk.DropDown(model=Gtk.StringList.new(labels))
        self._preset_dropdown.set_hexpand(True)
        self._preset_dropdown.set_sensitive(bool(self._preset_entries))
        self._preset_dropdown.connect("notify::selected", self._on_preset_selected)
        row.append(self._preset_dropdown)

        browse_btn = Gtk.Button(label="Browse...")
        browse_btn.set_tooltip_text("Pick any custom .esk or .xml floor plan")
        browse_btn.connect("clicked", self._on_browse_clicked)
        row.append(browse_btn)
        box.append(row)

        self._plan_path_label = Gtk.Label(label="")
        self._plan_path_label.set_xalign(0.0)
        self._plan_path_label.set_ellipsize(3)
        box.append(self._plan_path_label)

        self._plan_info_label = Gtk.Label(label="")
        self._plan_info_label.set_xalign(0.0)
        self._plan_info_label.set_wrap(True)
        self._plan_info_label.add_css_class("dim-label")
        box.append(self._plan_info_label)

        return frame

    def _build_transport_section(self) -> Gtk.Frame:
        frame = Gtk.Frame(label="Playback & Progress")
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.set_margin_start(10)
        box.set_margin_end(10)
        box.set_margin_top(8)
        box.set_margin_bottom(8)
        frame.set_child(box)

        btn_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        btn_row.set_homogeneous(True)

        self._play_pause_btn = Gtk.Button(label="Play")
        self._play_pause_btn.add_css_class("suggested-action")
        self._play_pause_btn.set_tooltip_text("Start or pause/resume playback (Space)")
        self._play_pause_btn.connect("clicked", self._on_play_pause_clicked)
        btn_row.append(self._play_pause_btn)

        self._restart_btn = Gtk.Button(label="Restart")
        self._restart_btn.set_tooltip_text("Restart demo from Act 1 with current settings")
        self._restart_btn.connect("clicked", self._on_restart_clicked)
        btn_row.append(self._restart_btn)

        self._stop_btn = Gtk.Button(label="Stop")
        self._stop_btn.add_css_class("destructive-action")
        self._stop_btn.set_tooltip_text("Abort demo and restore interactive mode (Esc)")
        self._stop_btn.connect("clicked", self._on_stop_clicked)
        self._stop_btn.set_sensitive(False)
        btn_row.append(self._stop_btn)
        box.append(btn_row)

        delay_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        delay_row.append(Gtk.Label(label="Start delay (s):"))
        self._start_delay_spin = Gtk.SpinButton.new_with_range(0.0, 15.0, 0.5)
        self._start_delay_spin.set_digits(1)
        self._start_delay_spin.set_value(DEFAULT_START_DELAY_SEC)
        self._start_delay_spin.set_tooltip_text(
            "Countdown before playback starts so you can move or minimize Demo Studio (0 = immediate)"
        )
        delay_row.append(self._start_delay_spin)

        self._auto_minimize_check = Gtk.CheckButton(label="Auto-minimize Studio")
        self._auto_minimize_check.set_active(False)
        self._auto_minimize_check.set_hexpand(True)
        self._auto_minimize_check.set_tooltip_text(
            "Minimize this window when playback starts and restore it when finished"
        )
        delay_row.append(self._auto_minimize_check)
        box.append(delay_row)

        status_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self._phase_label = Gtk.Label(label="Ready")
        self._phase_label.set_xalign(0.0)
        self._phase_label.set_hexpand(True)
        status_row.append(self._phase_label)

        default_total = TARGET_ACT1_SEC + TARGET_ACT2_SEC + TARGET_ACT3_SEC
        self._clock_label = Gtk.Label(label=f"00:00.0 / {format_timestamp(default_total)}")
        self._clock_label.add_css_class("monospace")
        status_row.append(self._clock_label)
        box.append(status_row)

        self._progress_bar = Gtk.ProgressBar()
        self._progress_bar.set_fraction(0.0)
        box.append(self._progress_bar)

        jump_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        jump_row.set_homogeneous(True)
        self._jump_buttons: list[Gtk.Button] = []
        for act_num, lbl in (
            (1, "Jump: Act 1 (2D)"),
            (2, "Jump: Act 2 (3D)"),
            (3, "Jump: Act 3 (.glb)"),
        ):
            jbtn = Gtk.Button(label=lbl)
            jbtn.connect("clicked", lambda _b, a=act_num: self._on_jump_to_act(a))
            self._jump_buttons.append(jbtn)
            jump_row.append(jbtn)
        box.append(jump_row)

        return frame

    def _build_speed_timing_section(self) -> Gtk.Frame:
        frame = Gtk.Frame(label="Speed & Act Timings")
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.set_margin_start(10)
        box.set_margin_end(10)
        box.set_margin_top(8)
        box.set_margin_bottom(8)
        frame.set_child(box)

        speed_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        speed_row.append(Gtk.Label(label="Speed:"))
        self._speed_scale = Gtk.Scale.new_with_range(
            Gtk.Orientation.HORIZONTAL, MIN_SPEED, MAX_SPEED, 0.05
        )
        self._speed_scale.set_value(1.0)
        self._speed_scale.set_draw_value(False)
        self._speed_scale.set_hexpand(True)
        self._speed_scale.set_tooltip_text("Adjust playback speed live (Up / Down arrows)")
        self._speed_scale.connect("value-changed", self._on_speed_scale_changed)
        speed_row.append(self._speed_scale)

        self._speed_label = Gtk.Label(label="1.00×")
        self._speed_label.set_width_chars(6)
        self._speed_label.set_xalign(1.0)
        speed_row.append(self._speed_label)
        box.append(speed_row)

        presets_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        presets_row.set_homogeneous(True)
        for preset in _SPEED_PRESETS:
            pbtn = Gtk.Button(label=f"{preset:g}×")
            pbtn.connect("clicked", lambda _b, sp=preset: self._set_speed_value(sp))
            presets_row.append(pbtn)
        box.append(presets_row)

        act_grid = Gtk.Grid(column_spacing=8, row_spacing=4)
        self._act1_spin = self._add_act_spin(
            act_grid, 0, "Act 1 (2D s):", TARGET_ACT1_SEC, 5.0, 600.0
        )
        self._act2_spin = self._add_act_spin(
            act_grid, 1, "Act 2 (3D s):", TARGET_ACT2_SEC, 5.0, 300.0
        )
        self._act3_spin = self._add_act_spin(
            act_grid, 2, "Act 3 (.glb s):", TARGET_ACT3_SEC, 3.0, 120.0
        )
        for spin in (self._act1_spin, self._act2_spin, self._act3_spin):
            spin.connect("value-changed", self._on_timing_config_changed)
        box.append(act_grid)

        return frame

    @staticmethod
    def _add_act_spin(
        grid: Gtk.Grid,
        col: int,
        title: str,
        default: float,
        low: float,
        high: float,
    ) -> Gtk.SpinButton:
        vbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        vbox.set_hexpand(True)
        lbl = Gtk.Label(label=title)
        lbl.set_xalign(0.0)
        lbl.add_css_class("dim-label")
        vbox.append(lbl)
        spin = Gtk.SpinButton.new_with_range(low, high, 0.5)
        spin.set_digits(1)
        spin.set_value(default)
        vbox.append(spin)
        grid.attach(vbox, col, 0, 1, 1)
        return spin

    def _build_options_section(self) -> Gtk.Frame:
        frame = Gtk.Frame(label="Recording Display Options")
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        box.set_margin_start(10)
        box.set_margin_end(10)
        box.set_margin_top(6)
        box.set_margin_bottom(6)
        frame.set_child(box)

        self._cursor_check = Gtk.CheckButton(label="Show Virtual Cursor & Click Ripples")
        self._cursor_check.set_active(True)
        self._cursor_check.connect("toggled", self._on_display_option_toggled)
        box.append(self._cursor_check)

        self._snap_check = Gtk.CheckButton(label="Show Snap Ring & Badges")
        self._snap_check.set_active(True)
        self._snap_check.connect("toggled", self._on_display_option_toggled)
        box.append(self._snap_check)

        self._clean_capture_check = Gtk.CheckButton(
            label="Clean Capture Mode (hide speed/pause pill on canvas)"
        )
        self._clean_capture_check.set_active(True)
        self._clean_capture_check.connect("toggled", self._on_display_option_toggled)
        box.append(self._clean_capture_check)

        self._realistic_placement_check = Gtk.CheckButton(
            label="Place Default Objects First, Then Configure Properties"
        )
        self._realistic_placement_check.set_active(True)
        self._realistic_placement_check.connect("toggled", self._on_display_option_toggled)
        box.append(self._realistic_placement_check)

        return frame

    def _build_timestamps_section(self) -> Gtk.Expander:
        expander = Gtk.Expander(label="Timestamp Breakdown")
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        box.set_margin_top(6)
        expander.set_child(box)

        scroll = Gtk.ScrolledWindow()
        scroll.set_min_content_height(110)
        scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)

        self._timestamp_view = Gtk.TextView()
        self._timestamp_view.set_editable(False)
        self._timestamp_view.set_monospace(True)
        self._timestamp_view.get_buffer().set_text(
            "Run a demo to capture exact act timestamps here (or export planned timings anytime)."
        )
        scroll.set_child(self._timestamp_view)
        box.append(scroll)

        btn_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self._export_status_label = Gtk.Label(label="")
        self._export_status_label.set_xalign(0.0)
        self._export_status_label.set_hexpand(True)
        self._export_status_label.set_ellipsize(3)
        self._export_status_label.add_css_class("dim-label")
        btn_row.append(self._export_status_label)

        copy_btn = Gtk.Button(label="Copy Timestamps")
        copy_btn.connect("clicked", self._on_copy_timestamps)
        btn_row.append(copy_btn)

        export_btn = Gtk.Button(label="Export Timestamps...")
        export_btn.set_tooltip_text("Save timing breakdown as .json, .csv, .txt, or .srt")
        export_btn.connect("clicked", self._on_export_timestamps)
        btn_row.append(export_btn)
        box.append(btn_row)

        self._timestamps_expander = expander
        return expander

    def _attach_shortcuts(self) -> None:
        key_ctrl = Gtk.EventControllerKey.new()
        key_ctrl.connect("key-pressed", self._on_window_key_pressed)
        self.add_controller(key_ctrl)

    def _on_window_key_pressed(
        self, _ctrl: object, keyval: int, _keycode: int, _state: object
    ) -> bool:
        if keyval == Gdk.KEY_space:
            self._on_play_pause_clicked(self._play_pause_btn)
            return True
        if keyval == Gdk.KEY_Up:
            if self._controller is not None:
                self._controller.adjust_speed(+1)
            else:
                self._set_speed_value(min(MAX_SPEED, self._speed_scale.get_value() + 0.25))
            return True
        if keyval == Gdk.KEY_Down:
            if self._controller is not None:
                self._controller.adjust_speed(-1)
            else:
                self._set_speed_value(max(MIN_SPEED, self._speed_scale.get_value() - 0.25))
            return True
        if keyval == Gdk.KEY_Escape:
            self._on_stop_clicked(self._stop_btn)
            return True
        return False

    def _current_config(self) -> DemoReplayConfig:
        return DemoReplayConfig(
            act1_target_sec=float(self._act1_spin.get_value()),
            act2_target_sec=float(self._act2_spin.get_value()),
            act3_target_sec=float(self._act3_spin.get_value()),
            start_delay_sec=float(self._start_delay_spin.get_value()),
            show_virtual_cursor=bool(self._cursor_check.get_active()),
            show_snap_badges=bool(self._snap_check.get_active()),
            show_canvas_status_pill=not bool(self._clean_capture_check.get_active()),
            realistic_object_placement=bool(self._realistic_placement_check.get_active()),
        )

    def _has_valid_plan(self) -> bool:
        return self._selected_plan_path is not None and self._selected_plan_path.is_file()

    def _update_transport_sensitivity(self) -> None:
        has_plan = self._has_valid_plan()
        is_active = self._countdown.active or (
            self._controller is not None and self._controller.get_progress_state().running
        )
        self._play_pause_btn.set_sensitive(has_plan or is_active)
        self._restart_btn.set_sensitive(has_plan)
        for jbtn in self._jump_buttons:
            jbtn.set_sensitive(has_plan)

    def _set_selected_plan(self, path: Path) -> None:
        resolved = path.resolve()
        if self._selected_plan_path != resolved:
            self._last_timing_records = []
            self._last_timing_is_recorded = False
        self._selected_plan_path = resolved
        self._plan_path_label.set_text(self._selected_plan_path.name)
        self._plan_path_label.set_tooltip_text(str(self._selected_plan_path))
        self._plan_info_label.set_text(summarize_plan_file(self._selected_plan_path))
        self._update_transport_sensitivity()

    def _on_preset_selected(self, dropdown: Gtk.DropDown, _pspec: object) -> None:
        idx = int(dropdown.get_selected())
        if 0 <= idx < len(self._preset_entries):
            self._set_selected_plan(self._preset_entries[idx][1])

    def _on_browse_clicked(self, _btn: Gtk.Button) -> None:
        self._cancel_countdown(reset_ui=True)
        flt = Gtk.FileFilter()
        flt.set_name("EstiSketch Projects (*.esk, *.xml)")
        flt.add_pattern("*.esk")
        flt.add_pattern("*.xml")
        initial_dir = (
            str(self._selected_plan_path.parent)
            if self._selected_plan_path is not None
            else None
        )
        open_file_dialog(
            self,
            "Choose Floor Plan for Demo Replay",
            [flt],
            lambda chosen: self._set_selected_plan(Path(chosen)),
            default_filter=flt,
            initial_folder=initial_dir,
        )

    def _bind_existing_controller(self, ctrl: DemoReplayController) -> None:
        self._controller = ctrl
        self._set_selected_plan(ctrl.plan_path)
        ctrl._on_state_changed = self._on_controller_state_changed
        ctrl._on_finished = self._on_controller_finished
        self._syncing_controls = True
        try:
            self._speed_scale.set_value(ctrl.speed)
            self._speed_label.set_text(f"{ctrl.speed:.2f}×")
            self._start_delay_spin.set_value(ctrl.config.start_delay_sec)
            self._cursor_check.set_active(ctrl.config.show_virtual_cursor)
            self._snap_check.set_active(ctrl.config.show_snap_badges)
            self._clean_capture_check.set_active(not ctrl.config.show_canvas_status_pill)
            self._realistic_placement_check.set_active(ctrl.config.realistic_object_placement)
        finally:
            self._syncing_controls = False
        self._apply_state_to_ui(ctrl.get_progress_state())

    def _ensure_controller(self) -> DemoReplayController | None:
        if self._selected_plan_path is None:
            return None
        cfg = self._current_config()
        speed = float(self._speed_scale.get_value())
        ctrl = DemoReplayController(
            self._app,
            self._selected_plan_path,
            speed=speed,
            exit_on_finish=False,
            config=cfg,
            on_finished=self._on_controller_finished,
            on_state_changed=self._on_controller_state_changed,
        )
        self._controller = ctrl
        setattr(self._app, "_demo_controller", ctrl)
        return ctrl

    def _stop_countdown_timer(self) -> None:
        if self._countdown_timer_id is not None:
            try:
                GLib.source_remove(self._countdown_timer_id)
            except Exception:
                pass
            self._countdown_timer_id = None

    def _reset_idle_ui(
        self, phase_text: str = "Ready", *, hint: str | None = None
    ) -> None:
        self._play_pause_btn.set_label("Play")
        self._stop_btn.set_sensitive(False)
        self._phase_label.set_text(phase_text)
        self._progress_bar.set_fraction(0.0)
        self._refresh_idle_clock()
        if self._was_auto_minimized:
            self._was_auto_minimized = False
            self.present()
        self._update_transport_sensitivity()
        if hint:
            canvas = getattr(self._app, "canvas", None)
            if canvas is not None and hasattr(canvas, "update_hint"):
                canvas.update_hint(hint)

    def _cancel_countdown(self, *, reset_ui: bool = True) -> bool:
        self._stop_countdown_timer()
        was_active = self._countdown.cancel()
        if was_active and reset_ui:
            self._reset_idle_ui("Ready", hint="Demo start cancelled")
        return was_active

    def _launch_playback_action(self, action: Callable[[], None]) -> None:
        if not self._has_valid_plan():
            self._reset_idle_ui(
                "Select a floor plan first (click Browse...)",
                hint="Demo Studio: choose a floor plan first",
            )
            return
        if self._auto_minimize_check.get_active():
            self.minimize()
            self._was_auto_minimized = True
            main_win = getattr(self._app, "window", None)
            if main_win is not None and hasattr(main_win, "present"):
                main_win.present()
        try:
            action()
        except Exception as exc:
            self._reset_idle_ui(
                f"Start failed: {exc}",
                hint=f"Demo failed to start: {exc}",
            )
            return
        if self._controller is None or not self._controller.get_progress_state().running:
            self._reset_idle_ui("Ready")

    def _schedule_playback(self, action: Callable[[], None]) -> None:
        self._cancel_countdown(reset_ui=False)
        if not self._has_valid_plan():
            self._reset_idle_ui(
                "Select a floor plan first (click Browse...)",
                hint="Demo Studio: choose a floor plan first",
            )
            return
        delay = float(self._start_delay_spin.get_value())
        try:
            started = self._countdown.begin(
                delay, lambda: self._launch_playback_action(action)
            )
        except Exception as exc:
            self._reset_idle_ui(
                f"Start failed: {exc}",
                hint=f"Demo failed to start: {exc}",
            )
            return
        if not started:
            return
        self._play_pause_btn.set_label("Start Now")
        self._stop_btn.set_sensitive(True)
        self._phase_label.set_text(
            f"Starting in {delay:.1f}s — move Studio window out of frame..."
        )
        self._progress_bar.set_fraction(0.0)
        self._update_transport_sensitivity()
        canvas = getattr(self._app, "canvas", None)
        if canvas is not None and hasattr(canvas, "update_hint"):
            canvas.update_hint(f"Demo starting in {delay:.0f}s...")
        self._countdown_timer_id = int(GLib.timeout_add(100, self._on_countdown_tick))

    def _on_countdown_tick(self) -> bool:
        if not self._countdown.active:
            self._countdown_timer_id = None
            return False
        rem = self._countdown.remaining()
        if rem <= 1e-6:
            self._countdown_timer_id = None
            try:
                self._countdown.tick()
            except Exception as exc:
                self._reset_idle_ui(
                    f"Start failed: {exc}",
                    hint=f"Demo failed to start: {exc}",
                )
            return False
        total = max(0.001, self._countdown.duration_sec)
        self._phase_label.set_text(
            f"Starting in {rem:.1f}s — move Studio window out of frame..."
        )
        self._progress_bar.set_fraction(max(0.0, min(1.0, 1.0 - rem / total)))
        return True

    def _on_play_pause_clicked(self, _btn: Gtk.Button) -> None:
        if self._countdown.active:
            self._stop_countdown_timer()
            try:
                self._countdown.trigger_now()
            except Exception as exc:
                self._reset_idle_ui(
                    f"Start failed: {exc}",
                    hint=f"Demo failed to start: {exc}",
                )
            return
        ctrl = self._controller
        if ctrl is not None and ctrl.get_progress_state().running:
            ctrl.toggle_pause()
            return
        if not self._has_valid_plan():
            self._reset_idle_ui(
                "Select a floor plan first (click Browse...)",
                hint="Demo Studio: choose a floor plan first",
            )
            return
        if ctrl is not None:
            ctrl.abort()

        def _start_new() -> None:
            new_ctrl = self._ensure_controller()
            if new_ctrl is not None:
                new_ctrl.start()

        self._schedule_playback(_start_new)

    def _on_restart_clicked(self, _btn: Gtk.Button) -> None:
        self._cancel_countdown(reset_ui=False)
        if self._controller is not None:
            self._controller.abort()
        if not self._has_valid_plan():
            self._reset_idle_ui(
                "Select a floor plan first (click Browse...)",
                hint="Demo Studio: choose a floor plan first",
            )
            return

        def _start_new() -> None:
            new_ctrl = self._ensure_controller()
            if new_ctrl is not None:
                new_ctrl.start()

        self._schedule_playback(_start_new)

    def _on_stop_clicked(self, _btn: Gtk.Button) -> None:
        if self._cancel_countdown(reset_ui=True):
            return
        if self._controller is not None:
            self._controller.abort()
        else:
            self._reset_idle_ui("Ready")

    def _on_jump_to_act(self, act_number: int) -> None:
        def _do_jump() -> None:
            ctrl = self._controller
            if ctrl is None or ctrl.plan_path != self._selected_plan_path:
                if ctrl is not None:
                    ctrl.abort()
                ctrl = self._ensure_controller()
            if ctrl is not None:
                ctrl.update_config(self._current_config())
                ctrl.jump_to_act(act_number)

        if self._controller is not None and self._controller.get_progress_state().running:
            self._cancel_countdown(reset_ui=False)
            try:
                _do_jump()
            except Exception as exc:
                self._reset_idle_ui(
                    f"Start failed: {exc}",
                    hint=f"Demo failed to start: {exc}",
                )
        elif not self._has_valid_plan():
            self._reset_idle_ui(
                "Select a floor plan first (click Browse...)",
                hint="Demo Studio: choose a floor plan first",
            )
        else:
            self._schedule_playback(_do_jump)

    def _set_speed_value(self, speed: float) -> None:
        clamped = max(MIN_SPEED, min(MAX_SPEED, float(speed)))
        self._syncing_controls = True
        try:
            self._speed_scale.set_value(clamped)
            self._speed_label.set_text(f"{clamped:.2f}×")
        finally:
            self._syncing_controls = False
        if self._controller is not None:
            self._controller.set_speed(clamped)
        else:
            self._refresh_idle_clock()

    def _on_speed_scale_changed(self, scale: Gtk.Scale) -> None:
        val = float(scale.get_value())
        self._speed_label.set_text(f"{val:.2f}×")
        if self._syncing_controls:
            return
        if self._controller is not None:
            self._controller.set_speed(val)
        else:
            self._refresh_idle_clock()

    def _on_timing_config_changed(self, _spin: Gtk.SpinButton) -> None:
        if self._syncing_controls:
            return
        if self._controller is None or not self._controller.get_progress_state().running:
            self._refresh_idle_clock()

    def _refresh_idle_clock(self) -> None:
        speed = max(MIN_SPEED, float(self._speed_scale.get_value()))
        total_demo = (
            float(self._act1_spin.get_value())
            + float(self._act2_spin.get_value())
            + float(self._act3_spin.get_value())
        )
        self._clock_label.set_text(f"00:00.0 / {format_timestamp(total_demo / speed)}")

    def _on_display_option_toggled(self, _chk: Gtk.CheckButton) -> None:
        if self._syncing_controls:
            return
        if self._controller is not None:
            self._controller.update_config(self._current_config())

    def _on_controller_state_changed(self, state: DemoProgressState) -> None:
        now = time.monotonic()
        if state.running and not state.paused and (now - self._last_ui_sync) < 0.08:
            return
        self._last_ui_sync = now
        self._apply_state_to_ui(state)

    def _apply_state_to_ui(self, state: DemoProgressState) -> None:
        if state.running:
            self._play_pause_btn.set_label("Resume" if state.paused else "Pause")
            self._stop_btn.set_sensitive(True)
            prefix = "Paused — " if state.paused else ""
            self._phase_label.set_text(f"{prefix}Act {state.act}: {state.phase}")
        elif state.finished:
            self._play_pause_btn.set_label("Play Again")
            self._stop_btn.set_sensitive(False)
            self._phase_label.set_text("Finished")
        else:
            self._play_pause_btn.set_label("Play")
            self._stop_btn.set_sensitive(False)
            self._phase_label.set_text("Stopped" if state.aborted else "Ready")
            if state.aborted and self._controller is not None:
                recs = self._controller.get_timing_records()
                if recs:
                    self._last_timing_records = recs
                    self._last_timing_is_recorded = True
                    self._timestamp_view.get_buffer().set_text(
                        format_timestamp_report(recs)
                    )
                    self._timestamps_expander.set_expanded(True)

        if (state.finished or state.aborted) and self._was_auto_minimized:
            self._was_auto_minimized = False
            self.present()

        self._clock_label.set_text(
            f"{format_timestamp(state.elapsed_sec)} / {format_timestamp(state.total_sec)}"
        )
        self._progress_bar.set_fraction(state.fraction)

        if abs(self._speed_scale.get_value() - state.speed) > 1e-3:
            self._syncing_controls = True
            try:
                self._speed_scale.set_value(state.speed)
                self._speed_label.set_text(f"{state.speed:.2f}×")
            finally:
                self._syncing_controls = False
        self._update_transport_sensitivity()

    def _on_controller_finished(self, records: list[ActTimingRecord]) -> None:
        self._last_timing_records = list(records)
        self._last_timing_is_recorded = True
        report = format_timestamp_report(records)
        self._timestamp_view.get_buffer().set_text(report)
        self._timestamps_expander.set_expanded(True)

    def _on_copy_timestamps(self, _btn: Gtk.Button) -> None:
        buf = self._timestamp_view.get_buffer()
        text = buf.get_text(buf.get_start_iter(), buf.get_end_iter(), False)
        if not self._last_timing_records and self._selected_plan_path is not None:
            recs, _ = self._get_exportable_timings()
            if recs:
                text = format_timestamp_report(recs)
        display = Gdk.Display.get_default()
        if display is not None:
            display.get_clipboard().set(text)
            self._export_status_label.set_text("Copied timestamps to clipboard")

    def _get_exportable_timings(self) -> tuple[list[ActTimingRecord], bool]:
        if (
            self._controller is not None
            and self._controller.plan_path == self._selected_plan_path
        ):
            recs = self._controller.get_timing_records()
            if recs:
                return recs, True
        if self._last_timing_records:
            return list(self._last_timing_records), self._last_timing_is_recorded
        if self._selected_plan_path is None:
            return [], False
        snap = load_demo_snapshot(self._selected_plan_path)
        cfg = self._current_config()
        choreo = build_demo_choreography(snap, cfg)
        speed = float(self._speed_scale.get_value())
        return compute_planned_timing_records(choreo, speed=speed), False

    def _on_export_timestamps(self, _btn: Gtk.Button) -> None:
        self._cancel_countdown(reset_ui=True)
        records, is_recorded = self._get_exportable_timings()
        if not records:
            self._export_status_label.set_text("Select a floor plan first")
            return

        plan_stem = (
            self._selected_plan_path.stem
            if self._selected_plan_path is not None
            else "demo"
        )
        dlg = Gtk.FileDialog.new()
        dlg.set_title("Export Demo Timings")
        dlg.set_modal(True)
        dlg.set_initial_name(f"{plan_stem}_timings.json")

        store = Gio.ListStore.new(Gtk.FileFilter)
        for name, pattern in (
            ("JSON Timing Data (*.json)", "*.json"),
            ("CSV Spreadsheet (*.csv)", "*.csv"),
            ("SubRip Subtitles (*.srt)", "*.srt"),
            ("Text Report & Chapters (*.txt)", "*.txt"),
        ):
            flt = Gtk.FileFilter()
            flt.set_name(name)
            flt.add_pattern(pattern)
            store.append(flt)
        dlg.set_filters(store)

        cfg = self._current_config()
        speed = (
            self._controller.speed
            if self._controller is not None
            else float(self._speed_scale.get_value())
        )
        metadata = {
            "plan": self._selected_plan_path.name if self._selected_plan_path else "",
            "plan_path": str(self._selected_plan_path or ""),
            "speed": round(speed, 3),
            "recorded": is_recorded,
            "realistic_object_placement": cfg.realistic_object_placement,
            "act_targets": {
                "act1_sec": cfg.act1_target_sec,
                "act2_sec": cfg.act2_target_sec,
                "act3_sec": cfg.act3_target_sec,
            },
        }

        def _on_done(obj: Gtk.FileDialog, result: Gio.AsyncResult, _data: object) -> None:
            try:
                gfile = obj.save_finish(result)
            except Exception:
                return
            out_path = gfile.get_path() if gfile is not None else None
            if not out_path:
                return
            try:
                saved = export_timing_records(records, out_path, metadata=metadata)
                self._export_status_label.set_text(f"Exported {saved.name}")
            except OSError as exc:
                self._export_status_label.set_text(f"Export failed: {exc}")

        dlg.save(self, None, _on_done, None)

    def _on_close_request(self, _win: Gtk.Window) -> bool:
        self._cancel_countdown(reset_ui=False)
        if self._controller is not None:
            self._controller.abort()
            self._controller = None
        if self._on_closed is not None:
            self._on_closed()
        return False

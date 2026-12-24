"""Floating GTK4 Demo Studio control window for hands-free promo recording."""

from __future__ import annotations

from pathlib import Path
import sys
import time
from typing import Any, Callable
import warnings

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
from gi.repository import Gdk, Gio, GLib, Gtk  # noqa: E402

from EstiSketch.Dialogs.file_dialogs import open_file_dialog  # noqa: E402

from .keyframes import (  # noqa: E402
    EASING_MODES,
    Keyframe,
    KeyframeTimeline,
    TRANSITION_MODES,
)
from .keyframe_player import (  # noqa: E402
    KeyframePlaybackState,
    KeyframePlayer,
    capture_keyframe_from_app,
)
from .portal_recorder import (  # noqa: E402
    PortalScreenCastRecorder,
    clear_restore_token,
    is_portal_screencast_available,
    load_restore_token,
)
from .pro_helpers import ProAvailability, detect_pro_availability  # noqa: E402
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
from .scenarios import (  # noqa: E402
    DemoScenario,
    get_scenario,
    list_pro_walkthrough_scenarios,
    list_scenarios,
)
from .screen_recorder import (  # noqa: E402
    FORMAT_PRESETS,
    FPS_PRESETS,
    GtkWindowFrameCapture,
    QUALITY_PRESETS,
    RESOLUTION_PRESETS,
    RecorderState,
    RecordingConfig,
    ScreenRecorderController,
    default_recording_path,
    normalize_output_extension,
)
from .video_encoder import FFmpegEncodeError, find_ffmpeg  # noqa: E402

_SPEED_PRESETS: tuple[float, ...] = (0.3, 0.5, 0.75, 1.0, 1.5, 2.0, 4.0)
_EASING_LABELS: tuple[tuple[str, str], ...] = (
    ("Ease In/Out", "ease_in_out"),
    ("Linear", "linear"),
    ("Ease In", "ease_in"),
    ("Ease Out", "ease_out"),
)
_TRANSITION_LABELS: tuple[tuple[str, str], ...] = (
    ("Animate New", "animate"),
    ("Cut", "cut"),
)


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
        self._active_scenario_id: str | None = None
        self._pro_availability: ProAvailability = detect_pro_availability(app=self._app)
        self._pro_scenarios: list[DemoScenario] = []
        self._episode_target_durations: dict[str, float] = {
            sc.scenario_id: float(sc.default_target_sec)
            for sc in list_pro_walkthrough_scenarios(include_subclips=True)
            if float(getattr(sc, "default_target_sec", 0.0) or 0.0) > 0.0
        }
        self._syncing_controls: bool = False
        self._last_ui_sync: float = 0.0
        self._last_timing_records: list[ActTimingRecord] = []
        self._last_timing_is_recorded: bool = False
        self._countdown = StartCountdown()
        self._countdown_timer_id: int | None = None
        self._was_auto_minimized: bool = False
        self._recorder_capture = GtkWindowFrameCapture(self._app)
        self._inapp_recorder = ScreenRecorderController(
            self._recorder_capture,
            on_state_changed=self._on_recorder_state_changed,
        )
        self._portal_available: bool = is_portal_screencast_available()
        self._portal_recorder: PortalScreenCastRecorder | None = (
            PortalScreenCastRecorder(on_state_changed=self._on_recorder_state_changed)
            if self._portal_available
            else None
        )
        self._recorder: ScreenRecorderController | PortalScreenCastRecorder = (
            self._portal_recorder
            if self._portal_recorder is not None
            else self._inapp_recorder
        )
        self._rec_output_dir: Path | None = None
        self._rec_output_path: Path | None = None
        self._rec_started_by_playback: bool = False
        self._active_file_dialog: Any = None
        self._timeline = KeyframeTimeline()
        self._keyframe_player = KeyframePlayer(
            self._app,
            self._timeline,
            frame_capture=self._recorder_capture,
            on_state_changed=self._on_kf_playback_state_changed,
        )
        self._selected_kf_index: int | None = None
        self._syncing_kf_editor: bool = False

        self._build_ui()
        self._attach_shortcuts()
        self.connect("close-request", self._on_close_request)
        self._refresh_recorder_path_label()
        self._refresh_recorder_availability()
        self._refresh_keyframes_ui()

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
            label=(
                "Record the EstiSketch window directly or drag Studio aside for external capture."
            )
        )
        subtitle.set_xalign(0.0)
        subtitle.set_wrap(True)
        subtitle.add_css_class("dim-label")
        root.append(subtitle)

        self._mode_stack = Gtk.Stack()
        self._mode_stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        self._mode_stack.set_vhomogeneous(False)

        switcher = Gtk.StackSwitcher()
        switcher.set_stack(self._mode_stack)
        switcher.set_halign(Gtk.Align.CENTER)
        root.append(switcher)
        root.append(self._mode_stack)

        replay_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        replay_box.append(self._build_plan_section())
        replay_box.append(self._build_core_tutorials_section())
        replay_box.append(self._build_pro_walkthroughs_section())
        replay_box.append(self._build_transport_section())
        replay_box.append(self._build_speed_timing_section())
        replay_box.append(self._build_options_section())
        replay_box.append(self._build_timestamps_section())
        self._mode_stack.add_titled(replay_box, "replay", "Demo Replay")

        keyframes_box = self._build_keyframes_section()
        self._mode_stack.add_titled(keyframes_box, "keyframes", "Keyframes")

        root.append(self._build_recorder_section())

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

    def _build_core_tutorials_section(self) -> Gtk.Frame:
        frame = Gtk.Frame(label="Core Tutorials")
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        box.set_margin_start(10)
        box.set_margin_end(10)
        box.set_margin_top(8)
        box.set_margin_bottom(8)
        frame.set_child(box)

        self._core_scenarios = list_scenarios(category="core_tutorial", pro_available=True)
        labels = [sc.title for sc in self._core_scenarios] or ["No core tutorials"]
        self._core_scenario_dropdown = Gtk.DropDown(model=Gtk.StringList.new(labels))
        self._core_scenario_dropdown.set_hexpand(True)
        self._core_scenario_dropdown.set_sensitive(bool(self._core_scenarios))
        self._core_scenario_dropdown.connect(
            "notify::selected", lambda _d, _p: self._refresh_core_scenario_info()
        )
        box.append(self._core_scenario_dropdown)

        self._core_scenario_info_label = Gtk.Label(label="")
        self._core_scenario_info_label.set_xalign(0.0)
        self._core_scenario_info_label.set_wrap(True)
        self._core_scenario_info_label.add_css_class("dim-label")
        box.append(self._core_scenario_info_label)

        btn_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        btn_row.set_homogeneous(True)
        load_btn = Gtk.Button(label="Load Tutorial")
        load_btn.set_sensitive(bool(self._core_scenarios))
        load_btn.connect("clicked", self._on_load_core_tutorial_clicked)
        play_btn = Gtk.Button(label="Play Tutorial")
        play_btn.add_css_class("suggested-action")
        play_btn.set_sensitive(bool(self._core_scenarios))
        play_btn.connect("clicked", self._on_play_core_tutorial_clicked)
        btn_row.append(load_btn)
        btn_row.append(play_btn)
        box.append(btn_row)

        self._refresh_core_scenario_info()
        return frame

    def _selected_core_scenario(self) -> DemoScenario | None:
        idx = int(self._core_scenario_dropdown.get_selected())
        if 0 <= idx < len(self._core_scenarios):
            return self._core_scenarios[idx]
        return None

    def _refresh_core_scenario_info(self) -> None:
        sc = self._selected_core_scenario()
        self._core_scenario_info_label.set_text(sc.description if sc is not None else "")

    def _activate_core_scenario(self, scenario: DemoScenario) -> bool:
        try:
            resolved = resolve_demo_plan_path(scenario.plan_rel_path)
        except FileNotFoundError as exc:
            self._reset_idle_ui(f"Missing plan: {exc}")
            return False
        self._active_scenario_id = scenario.scenario_id
        self._set_selected_plan(resolved)
        self._phase_label.set_text(f"Tutorial Ready: {scenario.title}")
        self._refresh_idle_clock()
        return True

    def _on_load_core_tutorial_clicked(self, _btn: Gtk.Button) -> None:
        sc = self._selected_core_scenario()
        if sc is not None:
            self._activate_core_scenario(sc)

    def _on_play_core_tutorial_clicked(self, _btn: Gtk.Button) -> None:
        sc = self._selected_core_scenario()
        if sc is None or not self._activate_core_scenario(sc):
            return
        self._on_play_pause_clicked(self._play_pause_btn)

    def _build_pro_walkthroughs_section(self) -> Gtk.Frame:
        frame = Gtk.Frame(label="Pro Walkthroughs")
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        box.set_margin_start(10)
        box.set_margin_end(10)
        box.set_margin_top(8)
        box.set_margin_bottom(8)
        frame.set_child(box)

        self._pro_status_label = Gtk.Label(label=self._pro_availability.reason)
        self._pro_status_label.set_xalign(0.0)
        self._pro_status_label.set_wrap(True)
        self._pro_status_label.add_css_class("dim-label")
        box.append(self._pro_status_label)

        self._pro_scenario_dropdown = Gtk.DropDown(model=Gtk.StringList.new([]))
        self._pro_scenario_dropdown.set_hexpand(True)
        self._pro_scenario_dropdown.connect(
            "notify::selected", self._on_pro_scenario_selected
        )
        box.append(self._pro_scenario_dropdown)

        self._pro_subclips_check = Gtk.CheckButton(label="Show modular sub-clips")
        self._pro_subclips_check.set_active(False)
        self._pro_subclips_check.connect(
            "toggled", lambda _b: self._populate_pro_scenarios()
        )
        box.append(self._pro_subclips_check)

        len_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        len_row.append(Gtk.Label(label="Target length:"))
        self._pro_target_min_spin = Gtk.SpinButton.new_with_range(0, 60, 1)
        self._pro_target_min_spin.set_digits(0)
        self._pro_target_min_spin.set_tooltip_text("Target episode minutes")
        self._pro_target_min_spin.connect("value-changed", self._on_pro_target_length_changed)
        len_row.append(self._pro_target_min_spin)
        len_row.append(Gtk.Label(label="m"))

        self._pro_target_sec_spin = Gtk.SpinButton.new_with_range(0, 59, 5)
        self._pro_target_sec_spin.set_digits(0)
        self._pro_target_sec_spin.set_tooltip_text("Target episode seconds")
        self._pro_target_sec_spin.connect("value-changed", self._on_pro_target_length_changed)
        len_row.append(self._pro_target_sec_spin)
        len_row.append(Gtk.Label(label="s"))

        self._pro_target_reset_btn = Gtk.Button(label="Reset")
        self._pro_target_reset_btn.set_tooltip_text(
            "Reset selected episode to its default script target length"
        )
        self._pro_target_reset_btn.connect("clicked", self._on_pro_target_reset_clicked)
        len_row.append(self._pro_target_reset_btn)
        box.append(len_row)

        self._pro_scenario_info_label = Gtk.Label(label="")
        self._pro_scenario_info_label.set_xalign(0.0)
        self._pro_scenario_info_label.set_wrap(True)
        self._pro_scenario_info_label.add_css_class("dim-label")
        box.append(self._pro_scenario_info_label)

        btn_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        btn_row.set_homogeneous(True)
        self._pro_select_btn = Gtk.Button(label="Load Walkthrough")
        self._pro_select_btn.connect("clicked", self._on_load_pro_walkthrough_clicked)
        self._pro_play_btn = Gtk.Button(label="Play Walkthrough")
        self._pro_play_btn.add_css_class("suggested-action")
        self._pro_play_btn.connect("clicked", self._on_play_pro_walkthrough_clicked)
        btn_row.append(self._pro_select_btn)
        btn_row.append(self._pro_play_btn)
        box.append(btn_row)

        self._pro_walkthroughs_frame = frame
        self._populate_pro_scenarios()
        self._apply_pro_availability_ui()
        return frame

    def _populate_pro_scenarios(self) -> None:
        include_sub = bool(self._pro_subclips_check.get_active())
        self._pro_scenarios = list_pro_walkthrough_scenarios(include_subclips=include_sub)
        labels = [sc.title for sc in self._pro_scenarios] or ["No Pro walkthroughs"]
        self._syncing_controls = True
        try:
            self._pro_scenario_dropdown.set_model(Gtk.StringList.new(labels))
            self._pro_scenario_dropdown.set_selected(0)
        finally:
            self._syncing_controls = False
        self._sync_pro_target_spins()
        self._refresh_pro_scenario_info()

    def _apply_pro_availability_ui(self) -> None:
        avail = self._pro_availability
        self._pro_walkthroughs_frame.set_visible(avail.installed)
        controls_enabled = avail.available and bool(self._pro_scenarios)
        for widget in (
            self._pro_scenario_dropdown,
            self._pro_subclips_check,
            self._pro_target_min_spin,
            self._pro_target_sec_spin,
            self._pro_target_reset_btn,
            self._pro_select_btn,
            self._pro_play_btn,
        ):
            widget.set_sensitive(controls_enabled)
        if not avail.installed:
            self._pro_status_label.set_text("EstiSketch Pro add-on is not installed.")
        elif not avail.licensed:
            self._pro_status_label.set_text(
                "Pro license required to run Pro Walkthroughs."
            )
        else:
            self._pro_status_label.set_text(
                f"{len(self._pro_scenarios)} Pro walkthrough preset(s) ready."
            )

    def _selected_pro_scenario(self) -> DemoScenario | None:
        idx = int(self._pro_scenario_dropdown.get_selected())
        if 0 <= idx < len(self._pro_scenarios):
            return self._pro_scenarios[idx]
        return None

    def _refresh_pro_scenario_info(self) -> None:
        sc = self._selected_pro_scenario()
        if sc is None:
            self._pro_scenario_info_label.set_text("")
            return
        self._pro_scenario_info_label.set_text(sc.description)

    def get_episode_target_seconds(self, scenario_id: str | None = None) -> float:
        """Return configured target duration in seconds for ``scenario_id``."""
        sid = scenario_id
        if sid is None:
            sc = self._selected_pro_scenario()
            sid = sc.scenario_id if sc is not None else None
        if sid is None:
            return 0.0
        if sid in self._episode_target_durations:
            return float(self._episode_target_durations[sid])
        try:
            sc_obj = get_scenario(sid)
            if float(sc_obj.default_target_sec) > 0.0:
                return float(sc_obj.default_target_sec)
        except KeyError:
            pass
        return 480.0

    def set_episode_target_seconds(self, scenario_id: str, seconds: float) -> float:
        """Set target duration in seconds for ``scenario_id`` and sync UI controls."""
        clamped = max(5.0, min(3659.0, float(seconds)))
        self._episode_target_durations[scenario_id] = clamped
        selected = self._selected_pro_scenario()
        if selected is not None and selected.scenario_id == scenario_id:
            self._sync_pro_target_spins()
        if self._controller is None or not self._controller.get_progress_state().running:
            self._refresh_idle_clock()
        return clamped

    def _sync_pro_target_spins(self) -> None:
        sc = self._selected_pro_scenario()
        total = self.get_episode_target_seconds(sc.scenario_id if sc is not None else None)
        whole = max(5, int(round(total)))
        mins = min(60, whole // 60)
        secs = min(59, whole % 60)
        self._syncing_controls = True
        try:
            self._pro_target_min_spin.set_value(mins)
            self._pro_target_sec_spin.set_value(secs)
        finally:
            self._syncing_controls = False

    def _on_pro_target_length_changed(self, _spin: Gtk.SpinButton) -> None:
        if self._syncing_controls:
            return
        sc = self._selected_pro_scenario()
        if sc is None:
            return
        mins = int(self._pro_target_min_spin.get_value())
        secs = int(self._pro_target_sec_spin.get_value())
        total = max(5.0, float(mins * 60 + secs))
        self._episode_target_durations[sc.scenario_id] = total
        if self._controller is None or not self._controller.get_progress_state().running:
            self._refresh_idle_clock()

    def _on_pro_target_reset_clicked(self, _btn: Gtk.Button) -> None:
        sc = self._selected_pro_scenario()
        if sc is None:
            return
        default_sec = float(sc.default_target_sec) if sc.default_target_sec > 0.0 else 480.0
        self.set_episode_target_seconds(sc.scenario_id, default_sec)

    def _on_pro_scenario_selected(self, _dd: Gtk.DropDown, _pspec: object) -> None:
        self._sync_pro_target_spins()
        self._refresh_pro_scenario_info()

    def _activate_pro_scenario(self, scenario: DemoScenario) -> bool:
        if not self._pro_availability.available:
            self._reset_idle_ui(self._pro_availability.reason)
            return False
        try:
            resolved = resolve_demo_plan_path(scenario.plan_rel_path)
        except FileNotFoundError as exc:
            self._reset_idle_ui(f"Missing plan: {exc}")
            return False
        self._active_scenario_id = scenario.scenario_id
        self._set_selected_plan(resolved)
        self._phase_label.set_text(f"Walkthrough Ready: {scenario.title}")
        self._refresh_idle_clock()
        return True

    def _on_load_pro_walkthrough_clicked(self, _btn: Gtk.Button) -> None:
        sc = self._selected_pro_scenario()
        if sc is not None:
            self._activate_pro_scenario(sc)

    def _on_play_pro_walkthrough_clicked(self, _btn: Gtk.Button) -> None:
        sc = self._selected_pro_scenario()
        if sc is None or not self._activate_pro_scenario(sc):
            return
        self._on_play_pause_clicked(self._play_pause_btn)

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
            "Countdown before playback starts so you can move or minimize Demo Studio "
            "(0 = immediate)"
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

        self._cue_label = Gtk.Label(label="Cue: —")
        self._cue_label.set_xalign(0.0)
        self._cue_label.set_wrap(True)
        self._cue_label.add_css_class("dim-label")
        box.append(self._cue_label)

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

    def _build_recorder_section(self) -> Gtk.Frame:
        frame = Gtk.Frame(label="Screen Recorder")
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        box.set_margin_start(10)
        box.set_margin_end(10)
        box.set_margin_top(8)
        box.set_margin_bottom(8)
        frame.set_child(box)

        btn_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        btn_row.set_homogeneous(True)

        self._rec_toggle_btn = Gtk.Button(label="Record")
        self._rec_toggle_btn.add_css_class("suggested-action")
        self._rec_toggle_btn.set_tooltip_text(
            "Record the full EstiSketch window (menus, docks, 2D/3D view) via FFmpeg"
        )
        self._rec_toggle_btn.connect("clicked", self._on_rec_toggle_clicked)
        btn_row.append(self._rec_toggle_btn)

        self._rec_pause_btn = Gtk.Button(label="Pause Rec")
        self._rec_pause_btn.set_sensitive(False)
        self._rec_pause_btn.set_tooltip_text("Pause or resume active screen recording")
        self._rec_pause_btn.connect("clicked", self._on_rec_pause_clicked)
        btn_row.append(self._rec_pause_btn)
        box.append(btn_row)

        grid = Gtk.Grid(row_spacing=6, column_spacing=8)

        cap_lbl = Gtk.Label(label="Capture:")
        cap_lbl.set_xalign(0.0)
        grid.attach(cap_lbl, 0, 0, 1, 1)
        backend_labels = (
            ["Native (Portal / PipeWire)", "In-App (GTK4 / FFmpeg)"]
            if self._portal_available
            else ["In-App (GTK4 / FFmpeg)"]
        )
        self._rec_backend_dropdown = Gtk.DropDown(model=Gtk.StringList.new(backend_labels))
        self._rec_backend_dropdown.set_selected(0)
        self._rec_backend_dropdown.set_hexpand(True)
        self._rec_backend_dropdown.connect("notify::selected", self._on_rec_backend_selected)
        grid.attach(self._rec_backend_dropdown, 1, 0, 2, 1)

        self._rec_reset_token_btn = Gtk.Button(label="Pick Window")
        self._rec_reset_token_btn.set_tooltip_text(
            "Clear saved window selection so the next recording asks which window to capture"
        )
        self._rec_reset_token_btn.connect("clicked", self._on_rec_reset_token_clicked)
        grid.attach(self._rec_reset_token_btn, 3, 0, 1, 1)

        res_lbl = Gtk.Label(label="Resolution:")
        res_lbl.set_xalign(0.0)
        grid.attach(res_lbl, 0, 1, 1, 1)
        self._rec_res_dropdown = Gtk.DropDown(
            model=Gtk.StringList.new([lbl for lbl, _ in RESOLUTION_PRESETS])
        )
        self._rec_res_dropdown.set_selected(0)
        self._rec_res_dropdown.set_hexpand(True)
        grid.attach(self._rec_res_dropdown, 1, 1, 1, 1)

        fps_lbl = Gtk.Label(label="FPS:")
        fps_lbl.set_xalign(0.0)
        grid.attach(fps_lbl, 2, 1, 1, 1)
        self._rec_fps_dropdown = Gtk.DropDown(
            model=Gtk.StringList.new([f"{fps} fps" for fps in FPS_PRESETS])
        )
        self._rec_fps_dropdown.set_selected(1)
        grid.attach(self._rec_fps_dropdown, 3, 1, 1, 1)

        fmt_lbl = Gtk.Label(label="Format:")
        fmt_lbl.set_xalign(0.0)
        grid.attach(fmt_lbl, 0, 2, 1, 1)
        self._rec_format_dropdown = Gtk.DropDown(
            model=Gtk.StringList.new([lbl for lbl, _, _ in FORMAT_PRESETS])
        )
        self._rec_format_dropdown.set_selected(0)
        self._rec_format_dropdown.set_hexpand(True)
        self._rec_format_dropdown.connect("notify::selected", self._on_rec_format_selected)
        grid.attach(self._rec_format_dropdown, 1, 2, 1, 1)

        qual_lbl = Gtk.Label(label="Quality:")
        qual_lbl.set_xalign(0.0)
        grid.attach(qual_lbl, 2, 2, 1, 1)
        self._rec_quality_dropdown = Gtk.DropDown(
            model=Gtk.StringList.new([lbl for lbl, _ in QUALITY_PRESETS])
        )
        self._rec_quality_dropdown.set_selected(0)
        grid.attach(self._rec_quality_dropdown, 3, 2, 1, 1)
        box.append(grid)

        path_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self._rec_path_label = Gtk.Label(label="")
        self._rec_path_label.set_xalign(0.0)
        self._rec_path_label.set_hexpand(True)
        self._rec_path_label.set_ellipsize(1)
        self._rec_path_label.add_css_class("dim-label")
        path_row.append(self._rec_path_label)

        self._rec_folder_btn = Gtk.Button(label="Folder...")
        self._rec_folder_btn.set_tooltip_text("Choose folder for auto-named recordings")
        self._rec_folder_btn.connect("clicked", self._on_rec_folder_clicked)
        path_row.append(self._rec_folder_btn)

        self._rec_browse_btn = Gtk.Button(label="Save As...")
        self._rec_browse_btn.set_tooltip_text("Choose an exact output video filename")
        self._rec_browse_btn.connect("clicked", self._on_rec_browse_clicked)
        path_row.append(self._rec_browse_btn)
        box.append(path_row)

        self._rec_auto_with_playback_check = Gtk.CheckButton(
            label="Record automatically during demo playback"
        )
        self._rec_auto_with_playback_check.set_active(False)
        box.append(self._rec_auto_with_playback_check)

        status_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self._rec_status_label = Gtk.Label(label="")
        self._rec_status_label.set_xalign(0.0)
        self._rec_status_label.set_hexpand(True)
        self._rec_status_label.set_wrap(True)
        self._rec_status_label.add_css_class("dim-label")
        status_row.append(self._rec_status_label)

        self._rec_clock_label = Gtk.Label(label="00:00.0")
        self._rec_clock_label.add_css_class("monospace")
        status_row.append(self._rec_clock_label)
        box.append(status_row)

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

    def _build_keyframes_section(self) -> Gtk.Box:
        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)

        seq_frame = Gtk.Frame(label="Keyframe Sequence")
        seq_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        seq_box.set_margin_start(10)
        seq_box.set_margin_end(10)
        seq_box.set_margin_top(8)
        seq_box.set_margin_bottom(8)
        seq_frame.set_child(seq_box)

        top_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        top_row.set_homogeneous(True)
        self._kf_add_btn = Gtk.Button(label="Add Keyframe")
        self._kf_add_btn.add_css_class("suggested-action")
        self._kf_add_btn.set_tooltip_text(
            "Capture current 2D/3D camera, view settings, and model state (Ctrl+Alt+K)"
        )
        self._kf_add_btn.connect("clicked", lambda _b: self.add_keyframe_from_current_view())
        top_row.append(self._kf_add_btn)

        self._kf_update_btn = Gtk.Button(label="Update")
        self._kf_update_btn.set_tooltip_text(
            "Overwrite selected keyframe camera and model state with current view"
        )
        self._kf_update_btn.connect("clicked", self._on_kf_update_clicked)
        top_row.append(self._kf_update_btn)

        self._kf_delete_btn = Gtk.Button(label="Delete")
        self._kf_delete_btn.add_css_class("destructive-action")
        self._kf_delete_btn.connect("clicked", self._on_kf_delete_clicked)
        top_row.append(self._kf_delete_btn)
        seq_box.append(top_row)

        self._kf_include_model_check = Gtk.CheckButton(
            label="Include model snapshot (animates new elements between keyframes)"
        )
        self._kf_include_model_check.set_active(True)
        seq_box.append(self._kf_include_model_check)

        scroll = Gtk.ScrolledWindow()
        scroll.set_min_content_height(150)
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self._kf_list_box = Gtk.ListBox()
        self._kf_list_box.set_selection_mode(Gtk.SelectionMode.SINGLE)
        self._kf_list_box.connect("row-selected", self._on_kf_row_selected)
        self._kf_list_box.connect("row-activated", self._on_kf_row_activated)
        scroll.set_child(self._kf_list_box)
        seq_box.append(scroll)

        order_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        order_row.set_homogeneous(True)
        self._kf_jump_btn = Gtk.Button(label="Jump To")
        self._kf_jump_btn.connect("clicked", self._on_kf_jump_clicked)
        order_row.append(self._kf_jump_btn)

        self._kf_up_btn = Gtk.Button(label="Move Up")
        self._kf_up_btn.connect("clicked", lambda _b: self._on_kf_move(-1))
        order_row.append(self._kf_up_btn)

        self._kf_down_btn = Gtk.Button(label="Move Down")
        self._kf_down_btn.connect("clicked", lambda _b: self._on_kf_move(1))
        order_row.append(self._kf_down_btn)
        seq_box.append(order_row)
        outer.append(seq_frame)

        edit_frame = Gtk.Frame(label="Selected Keyframe Properties")
        edit_grid = Gtk.Grid(row_spacing=6, column_spacing=8)
        edit_grid.set_margin_start(10)
        edit_grid.set_margin_end(10)
        edit_grid.set_margin_top(8)
        edit_grid.set_margin_bottom(8)
        edit_frame.set_child(edit_grid)

        lbl_name = Gtk.Label(label="Label:")
        lbl_name.set_xalign(0.0)
        edit_grid.attach(lbl_name, 0, 0, 1, 1)
        self._kf_label_entry = Gtk.Entry()
        self._kf_label_entry.set_hexpand(True)
        self._kf_label_entry.connect("changed", self._on_kf_editor_changed)
        edit_grid.attach(self._kf_label_entry, 1, 0, 3, 1)

        lbl_dur = Gtk.Label(label="Transition (s):")
        lbl_dur.set_xalign(0.0)
        edit_grid.attach(lbl_dur, 0, 1, 1, 1)
        self._kf_duration_spin = Gtk.SpinButton.new_with_range(0.0, 60.0, 0.25)
        self._kf_duration_spin.set_digits(2)
        self._kf_duration_spin.connect("value-changed", self._on_kf_editor_changed)
        edit_grid.attach(self._kf_duration_spin, 1, 1, 1, 1)

        lbl_hold = Gtk.Label(label="Hold (s):")
        lbl_hold.set_xalign(0.0)
        edit_grid.attach(lbl_hold, 2, 1, 1, 1)
        self._kf_hold_spin = Gtk.SpinButton.new_with_range(0.0, 60.0, 0.25)
        self._kf_hold_spin.set_digits(2)
        self._kf_hold_spin.connect("value-changed", self._on_kf_editor_changed)
        edit_grid.attach(self._kf_hold_spin, 3, 1, 1, 1)

        lbl_ease = Gtk.Label(label="Easing:")
        lbl_ease.set_xalign(0.0)
        edit_grid.attach(lbl_ease, 0, 2, 1, 1)
        self._kf_easing_dropdown = Gtk.DropDown(
            model=Gtk.StringList.new([lbl for lbl, _ in _EASING_LABELS])
        )
        self._kf_easing_dropdown.set_hexpand(True)
        self._kf_easing_dropdown.connect("notify::selected", self._on_kf_editor_changed)
        edit_grid.attach(self._kf_easing_dropdown, 1, 2, 1, 1)

        lbl_trans = Gtk.Label(label="Model:")
        lbl_trans.set_xalign(0.0)
        edit_grid.attach(lbl_trans, 2, 2, 1, 1)
        self._kf_transition_dropdown = Gtk.DropDown(
            model=Gtk.StringList.new([lbl for lbl, _ in _TRANSITION_LABELS])
        )
        self._kf_transition_dropdown.set_hexpand(True)
        self._kf_transition_dropdown.connect("notify::selected", self._on_kf_editor_changed)
        edit_grid.attach(self._kf_transition_dropdown, 3, 2, 1, 1)

        self._kf_editor_grid = edit_grid
        outer.append(edit_frame)

        play_frame = Gtk.Frame(label="Preview & Render Video")
        play_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        play_box.set_margin_start(10)
        play_box.set_margin_end(10)
        play_box.set_margin_top(8)
        play_box.set_margin_bottom(8)
        play_frame.set_child(play_box)

        action_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        action_row.set_homogeneous(True)
        self._kf_preview_btn = Gtk.Button(label="Preview")
        self._kf_preview_btn.connect("clicked", self._on_kf_preview_clicked)
        action_row.append(self._kf_preview_btn)

        self._kf_render_btn = Gtk.Button(label="Render Video...")
        self._kf_render_btn.add_css_class("suggested-action")
        self._kf_render_btn.set_tooltip_text(
            "Render sequence deterministically using Resolution/FPS/Format below"
        )
        self._kf_render_btn.connect("clicked", self._on_kf_render_clicked)
        action_row.append(self._kf_render_btn)
        play_box.append(action_row)

        self._kf_progress_bar = Gtk.ProgressBar()
        self._kf_progress_bar.set_fraction(0.0)
        play_box.append(self._kf_progress_bar)

        stat_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self._kf_status_label = Gtk.Label(label="Ready")
        self._kf_status_label.set_xalign(0.0)
        self._kf_status_label.set_hexpand(True)
        self._kf_status_label.set_wrap(True)
        self._kf_status_label.add_css_class("dim-label")
        stat_row.append(self._kf_status_label)

        self._kf_total_label = Gtk.Label(label="0 keyframes · 00:00.0")
        self._kf_total_label.add_css_class("monospace")
        stat_row.append(self._kf_total_label)
        play_box.append(stat_row)

        file_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        file_row.set_homogeneous(True)
        self._kf_load_btn = Gtk.Button(label="Load...")
        self._kf_load_btn.connect("clicked", self._on_kf_load_clicked)
        file_row.append(self._kf_load_btn)

        self._kf_save_btn = Gtk.Button(label="Save...")
        self._kf_save_btn.connect("clicked", self._on_kf_save_clicked)
        file_row.append(self._kf_save_btn)

        self._kf_clear_btn = Gtk.Button(label="Clear")
        self._kf_clear_btn.connect("clicked", self._on_kf_clear_clicked)
        file_row.append(self._kf_clear_btn)
        play_box.append(file_row)

        outer.append(play_frame)
        return outer

    def _attach_shortcuts(self) -> None:
        key_ctrl = Gtk.EventControllerKey.new()
        key_ctrl.connect("key-pressed", self._on_window_key_pressed)
        self.add_controller(key_ctrl)

    def _on_window_key_pressed(
        self, _ctrl: object, keyval: int, _keycode: int, state: object
    ) -> bool:
        mods = int(state) if isinstance(state, int) else int(state)
        ctrl_alt = (
            Gdk.ModifierType.CONTROL_MASK | Gdk.ModifierType.ALT_MASK
        )
        if keyval in (Gdk.KEY_k, Gdk.KEY_K) and (mods & ctrl_alt) == ctrl_alt:
            self.add_keyframe_from_current_view()
            return True

        focus = self.get_focus()
        if isinstance(focus, (Gtk.Editable, Gtk.Text)):
            return False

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
        sc_target = (
            self.get_episode_target_seconds(self._active_scenario_id)
            if self._active_scenario_id is not None
            else None
        )
        return DemoReplayConfig(
            act1_target_sec=float(self._act1_spin.get_value()),
            act2_target_sec=float(self._act2_spin.get_value()),
            act3_target_sec=float(self._act3_spin.get_value()),
            start_delay_sec=float(self._start_delay_spin.get_value()),
            show_virtual_cursor=bool(self._cursor_check.get_active()),
            show_snap_badges=bool(self._snap_check.get_active()),
            show_canvas_status_pill=not bool(self._clean_capture_check.get_active()),
            realistic_object_placement=bool(self._realistic_placement_check.get_active()),
            scenario_target_sec=sc_target,
            episode_target_durations=dict(self._episode_target_durations),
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

    def set_voiceover_cue(self, cue_label: str) -> None:
        """Update the live voiceover cue label shown during screen capture."""
        clean = str(cue_label or "").strip()
        self._cue_label.set_text(f"Cue: {clean}" if clean else "Cue: —")

    def _on_preset_selected(self, dropdown: Gtk.DropDown, _pspec: object) -> None:
        if self._syncing_controls:
            return
        idx = int(dropdown.get_selected())
        if 0 <= idx < len(self._preset_entries):
            self._active_scenario_id = None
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

        def _on_chosen(chosen: str) -> None:
            self._active_scenario_id = None
            self._set_selected_plan(Path(chosen))

        open_file_dialog(
            self,
            "Choose Floor Plan for Demo Replay",
            [flt],
            _on_chosen,
            default_filter=flt,
            initial_folder=initial_dir,
        )

    def _bind_existing_controller(self, ctrl: DemoReplayController) -> None:
        self._controller = ctrl
        self._active_scenario_id = getattr(ctrl, "_scenario_id", None)
        self._set_selected_plan(ctrl.plan_path)
        ctrl._on_state_changed = self._on_controller_state_changed
        ctrl._on_finished = self._on_controller_finished
        ctrl._on_cue_changed = self.set_voiceover_cue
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
            scenario_id=self._active_scenario_id,
            on_cue_changed=self.set_voiceover_cue,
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
        self.set_voiceover_cue("")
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

        auto_rec = (
            self._rec_auto_with_playback_check.get_active()
            and not self._recorder.is_recording
            and not getattr(self._recorder, "is_starting", False)
        )
        if auto_rec and self._is_portal_backend_selected():
            def _after_portal(ok: bool, err: str | None) -> None:
                if not ok:
                    if err:
                        self._reset_idle_ui(
                            f"Record failed: {err}",
                            hint=f"Recording failed: {err}",
                        )
                    else:
                        self._reset_idle_ui("Ready", hint="Demo recording cancelled")
                    return
                self._rec_started_by_playback = True
                if not self._execute_playback_action(action):
                    self._stop_recording()

            self._start_recording(on_ready=_after_portal)
            return

        if self._execute_playback_action(action) and auto_rec and not self._recorder.is_recording:
            if self._start_recording():
                self._rec_started_by_playback = True

    def _execute_playback_action(self, action: Callable[[], None]) -> bool:
        try:
            action()
        except Exception as exc:
            self._reset_idle_ui(
                f"Start failed: {exc}",
                hint=f"Demo failed to start: {exc}",
            )
            return False
        if self._controller is None or not self._controller.get_progress_state().running:
            self._reset_idle_ui("Ready")
            return False
        return True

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
        if getattr(self._recorder, "is_starting", False):
            self._stop_recording()
        if self._controller is not None:
            self._controller.abort()
        else:
            if self._rec_started_by_playback and self._recorder.is_recording:
                self._stop_recording()
            self._reset_idle_ui("Ready")

    def _on_jump_to_act(self, act_number: int) -> None:
        def _do_jump() -> None:
            ctrl = self._controller
            if (
                ctrl is None
                or ctrl.plan_path != self._selected_plan_path
                or getattr(ctrl, "_scenario_id", None) != self._active_scenario_id
            ):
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
        if self._active_scenario_id is not None and self._selected_plan_path is not None:
            try:
                snap = load_demo_snapshot(self._selected_plan_path)
                sc = get_scenario(self._active_scenario_id)
                if sc.builder is not None:
                    choreo = sc.builder(snap, self._current_config())
                    total_demo = choreo.total_duration
                    self._clock_label.set_text(
                        f"00:00.0 / {format_timestamp(total_demo / speed)}"
                    )
                    return
            except Exception:
                pass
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

        if (state.finished or state.aborted) and self._rec_started_by_playback:
            self._rec_started_by_playback = False
            if self._recorder.is_recording:
                self._recorder.stop()

        if (state.finished or state.aborted) and self._was_auto_minimized:
            self._was_auto_minimized = False
            self.present()

        self._clock_label.set_text(
            f"{format_timestamp(state.elapsed_sec)} / {format_timestamp(state.total_sec)}"
        )
        self._progress_bar.set_fraction(state.fraction)
        if state.running:
            self.set_voiceover_cue(state.cue_label)
        elif not state.running:
            self.set_voiceover_cue("")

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
            and getattr(self._controller, "_scenario_id", None) == self._active_scenario_id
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
        if self._active_scenario_id is not None:
            sc = get_scenario(self._active_scenario_id)
            assert sc.builder is not None
            choreo = sc.builder(snap, cfg)
        else:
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
            "scenario_id": self._active_scenario_id,
            "scenario_target_sec": (
                self.get_episode_target_seconds(self._active_scenario_id)
                if self._active_scenario_id is not None
                else None
            ),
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

    def _selected_rec_resolution(self) -> tuple[int, int] | None:
        idx = int(self._rec_res_dropdown.get_selected())
        if 0 <= idx < len(RESOLUTION_PRESETS):
            return RESOLUTION_PRESETS[idx][1]
        return None

    def _selected_rec_fps(self) -> int:
        idx = int(self._rec_fps_dropdown.get_selected())
        if 0 <= idx < len(FPS_PRESETS):
            return int(FPS_PRESETS[idx])
        return 30

    def _selected_rec_codec_and_ext(self) -> tuple[str, str]:
        idx = int(self._rec_format_dropdown.get_selected())
        if 0 <= idx < len(FORMAT_PRESETS):
            _, codec, ext = FORMAT_PRESETS[idx]
            return codec, ext
        return "h264", ".mp4"

    def _selected_rec_quality(self) -> str:
        idx = int(self._rec_quality_dropdown.get_selected())
        if 0 <= idx < len(QUALITY_PRESETS):
            return QUALITY_PRESETS[idx][1]
        return "high"

    def _is_portal_backend_selected(self) -> bool:
        return (
            self._portal_available
            and self._portal_recorder is not None
            and int(self._rec_backend_dropdown.get_selected()) == 0
        )

    def _format_short_path(self, path: Path) -> str:
        home_str = str(Path.home())
        full_str = str(path)
        if full_str == home_str:
            return "~"
        if full_str.startswith(home_str + "/"):
            return "~" + full_str[len(home_str):]
        return full_str

    def _refresh_recorder_path_label(self) -> None:
        _codec, ext = self._selected_rec_codec_and_ext()
        if self._rec_output_path is not None:
            self._rec_path_label.set_text(self._format_short_path(self._rec_output_path))
            self._rec_path_label.set_tooltip_text(str(self._rec_output_path))
        else:
            target_dir = self._rec_output_dir or default_recording_path(extension=ext).parent
            short_dir = self._format_short_path(target_dir)
            self._rec_path_label.set_text(f"{short_dir}/estisketch_demo_\u2026{ext}")
            self._rec_path_label.set_tooltip_text(
                f"Saves timestamped recordings in {target_dir}"
            )

    def _refresh_recorder_availability(self) -> None:
        is_portal = self._is_portal_backend_selected()
        self._rec_reset_token_btn.set_visible(
            is_portal and load_restore_token() is not None
        )
        if is_portal:
            self._rec_toggle_btn.set_sensitive(True)
            self._rec_auto_with_playback_check.set_sensitive(True)
            if not self._recorder.is_recording and not getattr(
                self._recorder, "is_starting", False
            ):
                self._rec_status_label.set_text("PipeWire ready (zero-lag native capture)")
            return

        has_ffmpeg = find_ffmpeg() is not None
        if not has_ffmpeg:
            self._rec_toggle_btn.set_sensitive(False)
            self._rec_auto_with_playback_check.set_sensitive(False)
            self._rec_status_label.set_text(
                "FFmpeg not found \u2014 install ffmpeg to enable recording"
            )
            return
        self._rec_toggle_btn.set_sensitive(True)
        self._rec_auto_with_playback_check.set_sensitive(True)
        if not self._recorder.is_recording:
            self._rec_status_label.set_text("FFmpeg ready")

    def _on_rec_backend_selected(self, _dd: Gtk.DropDown, _pspec: object) -> None:
        if self._recorder.is_recording or getattr(self._recorder, "is_starting", False):
            return
        self._recorder = (
            self._portal_recorder
            if self._is_portal_backend_selected() and self._portal_recorder is not None
            else self._inapp_recorder
        )
        self._refresh_recorder_availability()

    def _on_rec_reset_token_clicked(self, _btn: Gtk.Button) -> None:
        clear_restore_token()
        self._rec_reset_token_btn.set_visible(False)
        self._rec_status_label.set_text("Window selection cleared \u2014 next record will prompt")

    def _current_recording_config(self) -> RecordingConfig:
        codec, ext = self._selected_rec_codec_and_ext()
        out_path = (
            normalize_output_extension(self._rec_output_path, codec)
            if self._rec_output_path is not None
            else default_recording_path(directory=self._rec_output_dir, extension=ext)
        )
        return RecordingConfig(
            output_path=out_path,
            resolution=self._selected_rec_resolution(),
            fps=self._selected_rec_fps(),
            codec=codec,
            quality=self._selected_rec_quality(),
        )

    def _start_recording(
        self,
        *,
        on_ready: Callable[[bool, str | None], None] | None = None,
    ) -> bool:
        try:
            self._recorder.start(self._current_recording_config(), on_ready=on_ready)
            return True
        except (FFmpegEncodeError, RuntimeError, ValueError, OSError) as exc:
            self._rec_status_label.set_text(f"Recording failed: {exc}")
            if on_ready is not None:
                on_ready(False, str(exc))
            return False

    def _stop_recording(self) -> None:
        self._rec_started_by_playback = False
        self._recorder.stop()

    def _on_rec_toggle_clicked(self, _btn: Gtk.Button) -> None:
        if self._recorder.is_recording or getattr(self._recorder, "is_starting", False):
            self._stop_recording()
        else:
            self._start_recording()

    def _on_rec_pause_clicked(self, _btn: Gtk.Button) -> None:
        if self._recorder.is_recording:
            self._recorder.toggle_pause()

    def _on_rec_format_selected(self, _dd: Gtk.DropDown, _pspec: object) -> None:
        if self._rec_output_path is not None:
            codec, _ext = self._selected_rec_codec_and_ext()
            self._rec_output_path = normalize_output_extension(self._rec_output_path, codec)
        self._refresh_recorder_path_label()

    def _show_save_file_dialog(
        self,
        title: str,
        initial_folder: Path,
        initial_name: str,
        filters: list[tuple[str, str]],
        on_selected: Callable[[Path], None],
    ) -> None:
        if sys.platform not in ("win32", "darwin"):
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", DeprecationWarning)
                dialog = Gtk.FileChooserDialog(
                    title=title,
                    transient_for=self,
                    modal=True,
                    action=Gtk.FileChooserAction.SAVE,
                )
                dialog.add_button("Cancel", Gtk.ResponseType.CANCEL)
                dialog.add_button("Save", Gtk.ResponseType.ACCEPT)
                dialog.set_default_response(Gtk.ResponseType.ACCEPT)
                if initial_folder.is_dir():
                    dialog.set_current_folder(Gio.File.new_for_path(str(initial_folder)))
                dialog.set_current_name(initial_name)
                for name, pattern in filters:
                    flt = Gtk.FileFilter()
                    flt.set_name(name)
                    flt.add_pattern(pattern)
                    dialog.add_filter(flt)

                def _on_resp(dlg: Gtk.FileChooserDialog, resp_id: int) -> None:
                    chosen_path: str | None = None
                    if resp_id == Gtk.ResponseType.ACCEPT:
                        gf = dlg.get_file()
                        chosen_path = gf.get_path() if gf is not None else None
                    dlg.destroy()
                    self._active_file_dialog = None
                    if chosen_path:
                        on_selected(Path(chosen_path))

                dialog.connect("response", _on_resp)
                self._active_file_dialog = dialog
                dialog.present()
            return

        dlg = Gtk.FileDialog.new()
        dlg.set_title(title)
        dlg.set_modal(True)
        if initial_folder.is_dir():
            dlg.set_initial_folder(Gio.File.new_for_path(str(initial_folder)))
        dlg.set_initial_name(initial_name)
        store = Gio.ListStore.new(Gtk.FileFilter)
        for name, pattern in filters:
            flt = Gtk.FileFilter()
            flt.set_name(name)
            flt.add_pattern(pattern)
            store.append(flt)
        dlg.set_filters(store)

        def _on_done(obj: Gtk.FileDialog, result: Gio.AsyncResult, _data: object) -> None:
            self._active_file_dialog = None
            try:
                gfile = obj.save_finish(result)
            except Exception:
                return
            chosen = gfile.get_path() if gfile is not None else None
            if chosen:
                on_selected(Path(chosen))

        self._active_file_dialog = dlg
        dlg.save(self, None, _on_done, None)

    def _show_select_folder_dialog(
        self,
        title: str,
        initial_folder: Path,
        on_selected: Callable[[Path], None],
    ) -> None:
        if sys.platform not in ("win32", "darwin"):
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", DeprecationWarning)
                dialog = Gtk.FileChooserDialog(
                    title=title,
                    transient_for=self,
                    modal=True,
                    action=Gtk.FileChooserAction.SELECT_FOLDER,
                )
                dialog.add_button("Cancel", Gtk.ResponseType.CANCEL)
                dialog.add_button("Select", Gtk.ResponseType.ACCEPT)
                dialog.set_default_response(Gtk.ResponseType.ACCEPT)
                if initial_folder.is_dir():
                    dialog.set_current_folder(Gio.File.new_for_path(str(initial_folder)))

                def _on_resp(dlg: Gtk.FileChooserDialog, resp_id: int) -> None:
                    chosen_path: str | None = None
                    if resp_id == Gtk.ResponseType.ACCEPT:
                        gf = dlg.get_file()
                        chosen_path = gf.get_path() if gf is not None else None
                    dlg.destroy()
                    self._active_file_dialog = None
                    if chosen_path:
                        on_selected(Path(chosen_path))

                dialog.connect("response", _on_resp)
                self._active_file_dialog = dialog
                dialog.present()
            return

        dlg = Gtk.FileDialog.new()
        dlg.set_title(title)
        dlg.set_modal(True)
        if initial_folder.is_dir():
            dlg.set_initial_folder(Gio.File.new_for_path(str(initial_folder)))

        def _on_done(obj: Gtk.FileDialog, result: Gio.AsyncResult, _data: object) -> None:
            self._active_file_dialog = None
            try:
                gfile = obj.select_folder_finish(result)
            except Exception:
                return
            chosen = gfile.get_path() if gfile is not None else None
            if chosen:
                on_selected(Path(chosen))

        self._active_file_dialog = dlg
        dlg.select_folder(self, None, _on_done, None)

    def _on_rec_folder_clicked(self, _btn: Gtk.Button) -> None:
        initial_dir = (
            self._rec_output_dir
            or (self._rec_output_path.parent if self._rec_output_path is not None else None)
            or default_recording_path().parent
        )

        def _apply(folder: Path) -> None:
            self._rec_output_dir = folder
            self._rec_output_path = None
            self._refresh_recorder_path_label()

        self._show_select_folder_dialog("Select Recording Folder", initial_dir, _apply)

    def _on_rec_browse_clicked(self, _btn: Gtk.Button) -> None:
        codec, ext = self._selected_rec_codec_and_ext()
        initial_dir = (
            self._rec_output_path.parent
            if self._rec_output_path is not None
            else (self._rec_output_dir or default_recording_path(extension=ext).parent)
        )
        initial_name = (
            self._rec_output_path.name
            if self._rec_output_path is not None
            else default_recording_path(directory=initial_dir, extension=ext).name
        )

        def _apply(chosen: Path) -> None:
            self._rec_output_path = normalize_output_extension(chosen, codec)
            self._rec_output_dir = self._rec_output_path.parent
            self._refresh_recorder_path_label()

        self._show_save_file_dialog(
            "Save Screen Recording",
            initial_dir,
            initial_name,
            [("MP4 Video (*.mp4)", "*.mp4"), ("WebM Video (*.webm)", "*.webm")],
            _apply,
        )

    def _on_recorder_state_changed(self, state: RecorderState) -> None:
        starting = getattr(self._recorder, "is_starting", False)
        active = state.recording or starting
        supports_pause = getattr(self._recorder, "supports_pause", True)

        if state.recording:
            self._rec_toggle_btn.set_label("Stop Recording")
            self._rec_toggle_btn.remove_css_class("suggested-action")
            self._rec_toggle_btn.add_css_class("destructive-action")
            self._rec_pause_btn.set_sensitive(supports_pause)
            self._rec_pause_btn.set_label("Resume Rec" if state.paused else "Pause Rec")
        elif starting:
            self._rec_toggle_btn.set_label("Cancel Picker")
            self._rec_toggle_btn.remove_css_class("suggested-action")
            self._rec_toggle_btn.add_css_class("destructive-action")
            self._rec_pause_btn.set_sensitive(False)
            self._rec_pause_btn.set_label("Pause Rec")
        else:
            self._rec_started_by_playback = False
            self._rec_toggle_btn.set_label("Record")
            self._rec_toggle_btn.remove_css_class("destructive-action")
            self._rec_toggle_btn.add_css_class("suggested-action")
            self._rec_pause_btn.set_sensitive(False)
            self._rec_pause_btn.set_label("Pause Rec")

        for widget in (
            self._rec_backend_dropdown,
            self._rec_reset_token_btn,
            self._rec_res_dropdown,
            self._rec_fps_dropdown,
            self._rec_format_dropdown,
            self._rec_quality_dropdown,
            self._rec_folder_btn,
            self._rec_browse_btn,
        ):
            widget.set_sensitive(not active)

        self._rec_clock_label.set_text(format_timestamp(state.elapsed_sec))
        self._rec_status_label.set_text(state.status_message)
        if not active:
            self._rec_reset_token_btn.set_visible(
                self._is_portal_backend_selected() and load_restore_token() is not None
            )
            if not self._is_portal_backend_selected() and find_ffmpeg() is None:
                self._rec_toggle_btn.set_sensitive(False)
                self._rec_auto_with_playback_check.set_sensitive(False)

    def add_keyframe_from_current_view(self, *, switch_to_tab: bool = True) -> Keyframe:
        """Capture current EstiSketch view/model state and append/insert a keyframe."""
        kf = capture_keyframe_from_app(
            self._app,
            self._timeline,
            include_model=bool(self._kf_include_model_check.get_active()),
        )
        insert_idx = (
            self._selected_kf_index + 1
            if self._selected_kf_index is not None
            and 0 <= self._selected_kf_index < len(self._timeline.keyframes)
            else None
        )
        new_idx = self._timeline.add_keyframe(kf, index=insert_idx)
        self._keyframe_player.invalidate_cache()
        self._selected_kf_index = new_idx
        self._refresh_keyframes_ui()
        if switch_to_tab:
            self._mode_stack.set_visible_child_name("keyframes")
        return kf

    def _rebuild_kf_list(self) -> None:
        self._syncing_kf_editor = True
        try:
            while True:
                child = self._kf_list_box.get_first_child()
                if child is None:
                    break
                self._kf_list_box.remove(child)
        finally:
            self._syncing_kf_editor = False

        prev_sid: str | None = None
        for idx, kf in enumerate(self._timeline.keyframes):
            row_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            row_box.set_margin_start(6)
            row_box.set_margin_end(6)
            row_box.set_margin_top(4)
            row_box.set_margin_bottom(4)

            has_diff = kf.snapshot_id is not None and kf.snapshot_id != prev_sid
            prev_sid = kf.snapshot_id
            dot = "\u25cf " if has_diff else ""
            title = Gtk.Label(label=f"{idx + 1}. {dot}{kf.label}")
            title.set_xalign(0.0)
            title.set_hexpand(True)
            title.set_ellipsize(3)
            row_box.append(title)

            badge = Gtk.Label(label=kf.view_mode.upper())
            badge.add_css_class("dim-label")
            row_box.append(badge)

            timing = Gtk.Label(label=f"{kf.duration_sec:.1f}s \u2192 {kf.hold_sec:.1f}s")
            timing.add_css_class("monospace")
            timing.add_css_class("dim-label")
            row_box.append(timing)

            row = Gtk.ListBoxRow()
            row.set_child(row_box)
            self._kf_list_box.append(row)

        if self._selected_kf_index is not None and (
            0 <= self._selected_kf_index < len(self._timeline.keyframes)
        ):
            target_row = self._kf_list_box.get_row_at_index(self._selected_kf_index)
            if target_row is not None:
                self._syncing_kf_editor = True
                try:
                    self._kf_list_box.select_row(target_row)
                finally:
                    self._syncing_kf_editor = False
        else:
            self._selected_kf_index = None

    def _sync_kf_editor(self) -> None:
        idx = self._selected_kf_index
        valid = idx is not None and 0 <= idx < len(self._timeline.keyframes)
        self._kf_editor_grid.set_sensitive(valid and not self._keyframe_player.is_active)
        if not valid:
            self._syncing_kf_editor = True
            try:
                self._kf_label_entry.set_text("")
                self._kf_duration_spin.set_value(2.0)
                self._kf_hold_spin.set_value(0.5)
                self._kf_easing_dropdown.set_selected(0)
                self._kf_transition_dropdown.set_selected(0)
            finally:
                self._syncing_kf_editor = False
            return

        assert idx is not None
        kf = self._timeline.keyframes[idx]
        self._syncing_kf_editor = True
        try:
            self._kf_label_entry.set_text(kf.label)
            self._kf_duration_spin.set_value(kf.duration_sec)
            self._kf_hold_spin.set_value(kf.hold_sec)
            ease_idx = EASING_MODES.index(kf.easing) if kf.easing in EASING_MODES else 0
            self._kf_easing_dropdown.set_selected(ease_idx)
            trans_idx = (
                TRANSITION_MODES.index(kf.model_transition)
                if kf.model_transition in TRANSITION_MODES
                else 0
            )
            self._kf_transition_dropdown.set_selected(trans_idx)
        finally:
            self._syncing_kf_editor = False

    def _refresh_keyframes_ui(self) -> None:
        self._rebuild_kf_list()
        self._sync_kf_editor()
        self._update_kf_sensitivity()
        count = len(self._timeline.keyframes)
        total = self._timeline.total_duration()
        noun = "keyframe" if count == 1 else "keyframes"
        self._kf_total_label.set_text(f"{count} {noun} \u00b7 {format_timestamp(total)}")

    def _update_kf_sensitivity(self) -> None:
        count = len(self._timeline.keyframes)
        idx = self._selected_kf_index
        has_sel = idx is not None and 0 <= idx < count
        active = self._keyframe_player.is_active
        has_ffmpeg = find_ffmpeg() is not None

        self._kf_add_btn.set_sensitive(not active)
        self._kf_update_btn.set_sensitive(has_sel and not active)
        self._kf_delete_btn.set_sensitive(has_sel and not active)
        self._kf_jump_btn.set_sensitive(has_sel and not active)
        self._kf_up_btn.set_sensitive(has_sel and idx > 0 and not active)  # type: ignore[operator]
        self._kf_down_btn.set_sensitive(
            has_sel and idx < count - 1 and not active  # type: ignore[operator]
        )
        self._kf_preview_btn.set_sensitive(
            (count > 0 and not self._keyframe_player.is_rendering)
            or self._keyframe_player.is_playing
        )
        self._kf_render_btn.set_sensitive(
            (count > 0 and has_ffmpeg and not self._keyframe_player.is_playing)
            or self._keyframe_player.is_rendering
        )
        self._kf_load_btn.set_sensitive(not active)
        self._kf_save_btn.set_sensitive(count > 0 and not active)
        self._kf_clear_btn.set_sensitive(count > 0 and not active)
        self._kf_editor_grid.set_sensitive(has_sel and not active)

    def _on_kf_row_selected(self, _box: Gtk.ListBox, row: Gtk.ListBoxRow | None) -> None:
        if self._syncing_kf_editor:
            return
        self._selected_kf_index = row.get_index() if row is not None else None
        self._sync_kf_editor()
        self._update_kf_sensitivity()

    def _on_kf_row_activated(self, _box: Gtk.ListBox, row: Gtk.ListBoxRow) -> None:
        if self._keyframe_player.is_active:
            return
        idx = row.get_index()
        self._selected_kf_index = idx
        self._keyframe_player.jump_to_keyframe(idx)

    def _on_kf_update_clicked(self, _btn: Gtk.Button) -> None:
        idx = self._selected_kf_index
        if idx is None or not (0 <= idx < len(self._timeline.keyframes)):
            return
        old_kf = self._timeline.keyframes[idx]
        captured = capture_keyframe_from_app(
            self._app,
            self._timeline,
            label=old_kf.label,
            include_model=bool(self._kf_include_model_check.get_active()),
            duration_sec=old_kf.duration_sec,
            hold_sec=old_kf.hold_sec,
            easing=old_kf.easing,
            model_transition=old_kf.model_transition,
        )
        captured.id = old_kf.id
        self._timeline.keyframes[idx] = captured
        self._timeline.prune_unused_snapshots()
        self._keyframe_player.invalidate_cache()
        self._refresh_keyframes_ui()
        self._kf_status_label.set_text(f"Updated {captured.label}")

    def _on_kf_delete_clicked(self, _btn: Gtk.Button) -> None:
        idx = self._selected_kf_index
        if idx is None or not (0 <= idx < len(self._timeline.keyframes)):
            return
        self._timeline.remove_keyframe(idx)
        self._keyframe_player.invalidate_cache()
        if not self._timeline.keyframes:
            self._selected_kf_index = None
        else:
            self._selected_kf_index = min(idx, len(self._timeline.keyframes) - 1)
        self._refresh_keyframes_ui()

    def _on_kf_move(self, delta: int) -> None:
        idx = self._selected_kf_index
        if idx is None or not (0 <= idx < len(self._timeline.keyframes)):
            return
        new_idx = self._timeline.move_keyframe(idx, idx + delta)
        self._selected_kf_index = new_idx
        self._keyframe_player.invalidate_cache()
        self._refresh_keyframes_ui()

    def _on_kf_jump_clicked(self, _btn: Gtk.Button) -> None:
        idx = self._selected_kf_index
        if idx is None or not (0 <= idx < len(self._timeline.keyframes)):
            return
        self._keyframe_player.jump_to_keyframe(idx)

    def _on_kf_editor_changed(self, *_args: object) -> None:
        if self._syncing_kf_editor:
            return
        idx = self._selected_kf_index
        if idx is None or not (0 <= idx < len(self._timeline.keyframes)):
            return
        kf = self._timeline.keyframes[idx]
        lbl = self._kf_label_entry.get_text().strip()
        if lbl:
            kf.label = lbl
        kf.duration_sec = float(self._kf_duration_spin.get_value())
        kf.hold_sec = float(self._kf_hold_spin.get_value())
        e_idx = int(self._kf_easing_dropdown.get_selected())
        if 0 <= e_idx < len(_EASING_LABELS):
            kf.easing = _EASING_LABELS[e_idx][1]
        t_idx = int(self._kf_transition_dropdown.get_selected())
        if 0 <= t_idx < len(_TRANSITION_LABELS):
            kf.model_transition = _TRANSITION_LABELS[t_idx][1]
        self._rebuild_kf_list()
        total = self._timeline.total_duration()
        count = len(self._timeline.keyframes)
        noun = "keyframe" if count == 1 else "keyframes"
        self._kf_total_label.set_text(f"{count} {noun} \u00b7 {format_timestamp(total)}")

    def _on_kf_preview_clicked(self, _btn: Gtk.Button) -> None:
        if self._keyframe_player.is_playing:
            self._keyframe_player.stop()
            return
        try:
            self._keyframe_player.play_preview(fps=self._selected_rec_fps())
        except (RuntimeError, ValueError) as exc:
            self._kf_status_label.set_text(f"Preview failed: {exc}")

    def _on_kf_render_clicked(self, _btn: Gtk.Button) -> None:
        if self._keyframe_player.is_rendering:
            self._keyframe_player.stop()
            return
        codec, ext = self._selected_rec_codec_and_ext()
        initial_dir = self._rec_output_dir or default_recording_path(extension=ext).parent
        initial_name = default_recording_path(
            directory=initial_dir, prefix="estisketch_keyframes", extension=ext
        ).name

        def _apply(chosen: Path) -> None:
            cfg = RecordingConfig(
                output_path=normalize_output_extension(chosen, codec),
                resolution=self._selected_rec_resolution(),
                fps=self._selected_rec_fps(),
                codec=codec,
                quality=self._selected_rec_quality(),
            )
            try:
                self._keyframe_player.start_render(cfg)
            except (FFmpegEncodeError, RuntimeError, ValueError, OSError) as exc:
                self._kf_status_label.set_text(f"Render failed: {exc}")

        self._show_save_file_dialog(
            "Render Keyframe Video",
            initial_dir,
            initial_name,
            [("MP4 Video (*.mp4)", "*.mp4"), ("WebM Video (*.webm)", "*.webm")],
            _apply,
        )

    def _on_kf_load_clicked(self, _btn: Gtk.Button) -> None:
        flt = Gtk.FileFilter()
        flt.set_name("Demo Studio Keyframes (*.eskdemo.json, *.json)")
        flt.add_pattern("*.eskdemo.json")
        flt.add_pattern("*.json")

        def _on_chosen(chosen: str) -> None:
            try:
                loaded = KeyframeTimeline.load(chosen)
            except (OSError, ValueError) as exc:
                self._kf_status_label.set_text(f"Load failed: {exc}")
                return
            self._timeline = loaded
            self._keyframe_player.set_timeline(loaded)
            self._selected_kf_index = 0 if loaded.keyframes else None
            self._refresh_keyframes_ui()
            self._kf_status_label.set_text(f"Loaded {Path(chosen).name}")

        initial_dir = self._rec_output_dir or default_recording_path().parent
        open_file_dialog(
            self,
            "Load Keyframe Sequence",
            [flt],
            _on_chosen,
            default_filter=flt,
            initial_folder=initial_dir,
        )

    def _on_kf_save_clicked(self, _btn: Gtk.Button) -> None:
        initial_dir = self._rec_output_dir or default_recording_path().parent

        def _apply(target: Path) -> None:
            if not target.name.endswith(".json"):
                target = Path(f"{target}.eskdemo.json")
            try:
                self._timeline.save(target)
                self._kf_status_label.set_text(f"Saved {target.name}")
            except OSError as exc:
                self._kf_status_label.set_text(f"Save failed: {exc}")

        self._show_save_file_dialog(
            "Save Keyframe Sequence",
            initial_dir,
            "walkthrough.eskdemo.json",
            [("Demo Studio Keyframes (*.eskdemo.json, *.json)", "*.eskdemo.json")],
            _apply,
        )

    def _on_kf_clear_clicked(self, _btn: Gtk.Button) -> None:
        self._timeline = KeyframeTimeline()
        self._keyframe_player.set_timeline(self._timeline)
        self._selected_kf_index = None
        self._refresh_keyframes_ui()
        self._kf_status_label.set_text("Cleared keyframes")

    def _on_kf_playback_state_changed(self, state: KeyframePlaybackState) -> None:
        if state.playing:
            self._kf_preview_btn.set_label("Stop Preview")
            self._kf_render_btn.set_label("Render Video...")
            self._kf_render_btn.remove_css_class("destructive-action")
            self._kf_render_btn.add_css_class("suggested-action")
        elif state.rendering:
            self._kf_preview_btn.set_label("Preview")
            self._kf_render_btn.set_label("Cancel Render")
            self._kf_render_btn.remove_css_class("suggested-action")
            self._kf_render_btn.add_css_class("destructive-action")
        else:
            self._kf_preview_btn.set_label("Preview")
            self._kf_render_btn.set_label("Render Video...")
            self._kf_render_btn.remove_css_class("destructive-action")
            self._kf_render_btn.add_css_class("suggested-action")

        if state.rendering and state.total_frames > 0:
            self._kf_progress_bar.set_fraction(
                min(1.0, float(state.current_frame) / float(state.total_frames))
            )
        elif state.playing and state.total_time > 0.0:
            self._kf_progress_bar.set_fraction(
                min(1.0, float(state.current_time) / float(state.total_time))
            )
        elif not state.playing and not state.rendering:
            self._kf_progress_bar.set_fraction(0.0)

        self._kf_status_label.set_text(state.status_message)
        self._update_kf_sensitivity()

    def _on_close_request(self, _win: Gtk.Window) -> bool:
        self._cancel_countdown(reset_ui=False)
        self._keyframe_player.stop()
        self._inapp_recorder.dispose()
        if self._portal_recorder is not None:
            self._portal_recorder.dispose()
        if self._controller is not None:
            self._controller.abort()
            self._controller = None
        if self._on_closed is not None:
            self._on_closed()
        return False

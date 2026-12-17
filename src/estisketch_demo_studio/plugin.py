"""EstiSketch plugin registration for Demo Studio."""

from __future__ import annotations

from typing import Any

from EstiSketch.plugins.api import (
    MenuItemSpec,
    PluginContext,
    PluginMetadata,
    ShortcutSpec,
)

from .replay import DemoReplayConfig, DemoReplayController


class DemoStudioPlugin:
    """EstiSketch plugin exposing the floating Demo Studio & CLI replay launcher."""

    metadata = PluginMetadata(
        plugin_id="estisketch_demo_studio.demo_studio",
        name="EstiSketch Demo Studio",
        version="1.0.0",
        description=(
            "Hands-free 3-act promo demo choreography and floating recorder studio "
            "with live speed, act-jump, and clean-capture controls."
        ),
    )

    def __init__(self) -> None:
        self._context: PluginContext | None = None
        self._studio_window: Any = None
        self._cli_controller: DemoReplayController | None = None

    def register(self, context: PluginContext) -> None:
        """Register Tools/Plugins menu item, shortcut, and CLI launcher hook."""
        self._context = context

        context.register_menu_item(
            MenuItemSpec(
                action_name="demo_studio_open",
                label="Demo Studio...",
                callback=lambda _a, _p: self.open_studio_window(),
                section="plugins",
                order=200,
            )
        )
        context.register_shortcut(
            ShortcutSpec(
                key="d",
                ctrl=True,
                alt=True,
                callback=self.open_studio_window,
                label="Open Demo Studio",
                category="Plugins",
                context="2D",
            )
        )
        context.register_shortcut(
            ShortcutSpec(
                key="k",
                ctrl=True,
                alt=True,
                callback=self.add_keyframe_from_shortcut,
                label="Add Keyframe",
                category="Plugins",
                context="2D",
            )
        )
        if context.app is not None:
            setattr(context.app, "_demo_studio_launcher", self.launch_cli_demo)

    def open_studio_window(self) -> None:
        """Present or focus the floating Demo Studio controller window."""
        if self._context is None or self._context.app is None:
            return
        if self._studio_window is not None:
            self._studio_window.present()
            return

        from .studio_window import DemoStudioWindow

        def _on_closed() -> None:
            self._studio_window = None

        win = DemoStudioWindow(
            self._context.app,
            initial_controller=self._cli_controller,
            on_closed=_on_closed,
        )
        self._studio_window = win
        win.present()

    def add_keyframe_from_shortcut(self) -> None:
        """Open Demo Studio if needed and capture a keyframe from the current view."""
        self.open_studio_window()
        if self._studio_window is not None and hasattr(
            self._studio_window, "add_keyframe_from_current_view"
        ):
            self._studio_window.add_keyframe_from_current_view(switch_to_tab=False)

    def launch_cli_demo(
        self,
        plan_path: str | None,
        *,
        speed: float = 1.0,
        exit_on_finish: bool = False,
    ) -> DemoReplayController | None:
        """Launch automated demo playback requested via ``--demo-replay``."""
        if self._context is None or self._context.app is None:
            return None

        cfg = DemoReplayConfig(
            show_virtual_cursor=True,
            show_snap_badges=True,
            show_canvas_status_pill=True,
        )
        ctrl = DemoReplayController(
            self._context.app,
            plan_path,
            speed=speed,
            exit_on_finish=exit_on_finish,
            config=cfg,
        )
        self._cli_controller = ctrl
        ctrl.start()

        if not exit_on_finish:
            self.open_studio_window()
        return ctrl

    def unregister(self) -> None:
        """Cleanly abort active playback and close the floating Studio window."""
        if self._cli_controller is not None:
            self._cli_controller.abort()
            self._cli_controller = None
        if self._studio_window is not None:
            try:
                self._studio_window.close()
            except Exception:
                pass
            self._studio_window = None
        if self._context is not None and self._context.app is not None:
            if getattr(self._context.app, "_demo_studio_launcher", None) == self.launch_cli_demo:
                delattr(self._context.app, "_demo_studio_launcher")
        self._context = None


def create_plugin() -> DemoStudioPlugin:
    """Factory entry point used by ``estisketch.plugins`` discovery."""
    return DemoStudioPlugin()

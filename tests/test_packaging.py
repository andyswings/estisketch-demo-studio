"""Tests for building and installing the EstiSketch Demo Studio GUI add-on archive."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace
import zipfile

from EstiSketch.plugins.api import PluginContext
from EstiSketch.plugins.installer import (
    ADDON_MANIFEST_NAME,
    discover_installed_manifests,
    install_from_local_path,
    uninstall_addon,
)
from EstiSketch.plugins.manager import PluginManager

REPO_ROOT = Path(__file__).resolve().parents[1]
BUILD_SCRIPT_PATH = REPO_ROOT / "scripts" / "build_addon.py"


def _load_build_addon_archive():
    spec = importlib.util.spec_from_file_location("build_addon", BUILD_SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.build_addon_archive


def test_build_addon_archive_contents(tmp_path: Path) -> None:
    """Built archive matches EstiSketch Add-on Manager layout with no junk or symlinks."""
    build_addon_archive = _load_build_addon_archive()
    zip_path = build_addon_archive(REPO_ROOT, output_dir=tmp_path)

    assert zip_path.name == "estisketch-demo-studio-1.0.0-addon.zip"
    assert zip_path.is_file()

    expected_entries = {
        "pyproject.toml",
        "README.md",
        "src/estisketch_demo_studio/__init__.py",
        "src/estisketch_demo_studio/keyframe_player.py",
        "src/estisketch_demo_studio/keyframes.py",
        "src/estisketch_demo_studio/plugin.py",
        "src/estisketch_demo_studio/portal_recorder.py",
        "src/estisketch_demo_studio/pro_helpers.py",
        "src/estisketch_demo_studio/replay.py",
        "src/estisketch_demo_studio/scenarios.py",
        "src/estisketch_demo_studio/screen_recorder.py",
        "src/estisketch_demo_studio/studio_window.py",
        "src/estisketch_demo_studio/video_encoder.py",
    }

    with zipfile.ZipFile(zip_path, "r") as zf:
        infos = zf.infolist()
        names = {info.filename for info in infos}
        assert expected_entries.issubset(names)
        for info in infos:
            fname = info.filename
            assert not fname.startswith("/")
            assert ".." not in Path(fname).parts
            assert "__pycache__" not in Path(fname).parts
            assert not fname.endswith((".pyc", ".pyo"))
            assert ".egg-info" not in fname
            assert (info.external_attr >> 16) & 0o170000 != 0o120000


def test_addon_archive_installs_and_loads_via_estisketch_installer(tmp_path: Path) -> None:
    """Archive installs cleanly via EstiSketch's installer, loads, unloads, and uninstalls."""
    build_addon_archive = _load_build_addon_archive()
    zip_path = build_addon_archive(REPO_ROOT, output_dir=tmp_path / "dist")
    plugins_dir = tmp_path / "plugins"

    res = install_from_local_path(zip_path, plugins_dir=plugins_dir)
    assert res.success is True
    assert res.addon_id == "estisketch-demo-studio"
    assert res.install_path == plugins_dir / "estisketch-demo-studio"

    manifest_path = res.install_path / ADDON_MANIFEST_NAME
    assert manifest_path.is_file()
    manifest_data = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest_data["entry_points"] == {
        "demo_studio": "estisketch_demo_studio.plugin:create_plugin"
    }
    assert manifest_data["python_paths"] == ["src"]

    manifests = discover_installed_manifests(plugins_dir=plugins_dir)
    assert len(manifests) == 1
    assert manifests[0].addon_id == "estisketch-demo-studio"

    mgr = PluginManager()
    ctx = PluginContext(
        app=SimpleNamespace(),
        window=None,
        canvas=SimpleNamespace(),
        config=SimpleNamespace(),
    )
    loaded = mgr.load_all(ctx, plugins_dir=plugins_dir, include_entry_points=False)
    assert [m.plugin_id for m in loaded] == ["estisketch_demo_studio.demo_studio"]

    assert any(item.action_name == "demo_studio_open" for item in ctx.menu_items)
    assert any(
        sc.key == "d" and sc.ctrl and sc.alt and not sc.shift for sc in ctx.shortcuts
    )
    assert callable(getattr(ctx.app, "_demo_studio_launcher", None))

    mgr.unload_all()
    assert not hasattr(ctx.app, "_demo_studio_launcher")

    uninstall_addon(res.install_path, plugins_dir=plugins_dir)
    assert not res.install_path.exists()

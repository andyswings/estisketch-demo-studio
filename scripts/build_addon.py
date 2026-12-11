"""Build a GUI-installable EstiSketch add-on archive (``.zip``)."""

from __future__ import annotations

import argparse
from pathlib import Path
import re
import sys
import zipfile

try:
    import tomllib  # Python 3.11+
except ModuleNotFoundError:  # pragma: no cover - Python 3.10 fallback
    tomllib = None  # type: ignore[assignment]

ENTRY_POINT_GROUP = "estisketch.plugins"
_EXCLUDED_DIR_PARTS = {
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".git",
}
_EXCLUDED_SUFFIXES = (".pyc", ".pyo")
_EXCLUDED_FILENAMES = {".DS_Store"}
_OPTIONAL_ROOT_FILES = ("README.md", "LICENSE", "LICENSE.md", "LICENSE.txt")


def _read_pyproject_metadata(pyproject_path: Path) -> tuple[str, str, dict[str, str]]:
    """Return ``(name, version, entry_points)`` from ``pyproject.toml``."""
    if not pyproject_path.is_file():
        raise FileNotFoundError(f"Missing pyproject.toml at '{pyproject_path}'")

    raw_text = pyproject_path.read_text(encoding="utf-8")
    name = ""
    version = ""
    entry_points: dict[str, str] = {}

    if tomllib is not None:
        data = tomllib.loads(raw_text)
        project = data.get("project", {}) if isinstance(data, dict) else {}
        if isinstance(project, dict):
            raw_name = project.get("name")
            raw_version = project.get("version")
            if isinstance(raw_name, str):
                name = raw_name.strip()
            if isinstance(raw_version, str):
                version = raw_version.strip()
            eps = project.get("entry-points", {})
            if isinstance(eps, dict):
                group_eps = eps.get(ENTRY_POINT_GROUP, {})
                if isinstance(group_eps, dict):
                    for ep_name, ep_val in group_eps.items():
                        if isinstance(ep_name, str) and isinstance(ep_val, str):
                            entry_points[ep_name.strip()] = ep_val.strip()
    else:  # pragma: no cover - Python 3.10 fallback
        section = ""
        kv_re = re.compile(r'^([A-Za-z0-9._-]+)\s*=\s*["\']([^"\']+)["\']')
        for line in raw_text.splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            if stripped.startswith("[") and stripped.endswith("]"):
                section = stripped[1:-1].strip()
                continue
            match = kv_re.match(stripped)
            if not match:
                continue
            key, val = match.group(1), match.group(2).strip()
            if section == "project":
                if key == "name":
                    name = val
                elif key == "version":
                    version = val
            elif section in (
                f'project.entry-points."{ENTRY_POINT_GROUP}"',
                f"project.entry-points.'{ENTRY_POINT_GROUP}'",
            ):
                entry_points[key] = val

    if not name:
        raise ValueError(f"Missing [project].name in '{pyproject_path}'")
    if not version:
        raise ValueError(f"Missing [project].version in '{pyproject_path}'")
    if not entry_points:
        raise ValueError(
            f'Missing [project.entry-points."{ENTRY_POINT_GROUP}"] in \'{pyproject_path}\''
        )
    return name, version, entry_points


def _is_excluded_rel_path(rel_path: Path) -> bool:
    """Return True when ``rel_path`` should not be packaged into the add-on archive."""
    for part in rel_path.parts:
        if part in _EXCLUDED_DIR_PARTS or part.endswith(".egg-info"):
            return True
    filename = rel_path.name
    if filename in _EXCLUDED_FILENAMES or filename.endswith(_EXCLUDED_SUFFIXES):
        return True
    return False


def _collect_archive_files(repo_root: Path) -> list[tuple[Path, str]]:
    """Collect ``(source_path, archive_posix_path)`` pairs in deterministic sorted order."""
    entries: dict[str, Path] = {}

    pyproject_path = repo_root / "pyproject.toml"
    entries["pyproject.toml"] = pyproject_path

    for filename in _OPTIONAL_ROOT_FILES:
        cand = repo_root / filename
        if cand.is_symlink():
            raise ValueError(f"Symlink entries are not permitted in add-on archive: '{cand}'")
        if cand.is_file():
            entries[filename] = cand

    src_dir = repo_root / "src"
    if not src_dir.is_dir():
        raise FileNotFoundError(f"Missing src/ directory at '{src_dir}'")

    for path in sorted(src_dir.rglob("*")):
        rel_path = path.relative_to(repo_root)
        if _is_excluded_rel_path(rel_path):
            continue
        if path.is_symlink():
            raise ValueError(f"Symlink entries are not permitted in add-on archive: '{path}'")
        if path.is_file():
            entries[rel_path.as_posix()] = path

    return [(entries[arcname], arcname) for arcname in sorted(entries)]


def build_addon_archive(repo_root: Path, output_dir: Path | None = None) -> Path:
    """Build ``<name>-<version>-addon.zip`` for EstiSketch's Add-on Manager."""
    root = repo_root.resolve()
    name, version, _entry_points = _read_pyproject_metadata(root / "pyproject.toml")

    target_dir = output_dir.resolve() if output_dir is not None else (root / "dist")
    target_dir.mkdir(parents=True, exist_ok=True)

    archive_path = target_dir / f"{name}-{version}-addon.zip"
    files = _collect_archive_files(root)

    with zipfile.ZipFile(archive_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for src_path, arcname in files:
            zf.write(src_path, arcname=arcname)

    return archive_path


def main(argv: list[str] | None = None) -> int:
    """CLI entry point for building the EstiSketch add-on zip archive."""
    default_root = Path(__file__).resolve().parents[1]
    parser = argparse.ArgumentParser(
        description="Build a GUI-installable EstiSketch add-on .zip archive."
    )
    parser.add_argument(
        "-o",
        "--output-dir",
        type=Path,
        default=None,
        help="Destination directory for the built archive (default: <repo-root>/dist).",
    )
    parser.add_argument(
        "--repo-root",
        type=Path,
        default=default_root,
        help="Path to the add-on repository root.",
    )
    args = parser.parse_args(argv)
    archive_path = build_addon_archive(args.repo_root, output_dir=args.output_dir)
    print(archive_path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))

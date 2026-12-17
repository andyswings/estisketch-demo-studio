"""Keyframe data model, 3D camera math, model snapshots, and progressive diffing."""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
import hashlib
import json
import math
from pathlib import Path
from typing import Any
import uuid
import xml.etree.ElementTree as ET

KEYFRAME_SCHEMA_VERSION = 1
EASING_MODES: tuple[str, ...] = ("ease_in_out", "linear", "ease_in", "ease_out")
TRANSITION_MODES: tuple[str, ...] = ("animate", "cut")

CAMERA_NEAR_CLIP_M = 0.05
ORBIT_DRAG_SENS = 0.0065
WALK_EYE_HEIGHT_M = 1.676

_ANNOTATION_ATTRS: tuple[str, ...] = (
    "dimensions",
    "dimension_chains",
    "leader_callouts",
    "texts",
    "polyline_sets",
    "circles",
    "arcs",
    "floor_openings",
    "custom_assets",
)


def clamp(val: float, lo: float, hi: float) -> float:
    """Clamp ``val`` to ``[lo, hi]``."""
    return max(lo, min(hi, float(val)))


def lerp(a: float, b: float, u: float) -> float:
    """Linearly interpolate between ``a`` and ``b`` at ``u``."""
    return float(a) + (float(b) - float(a)) * float(u)


def wrap_angle_delta(delta_rad: float) -> float:
    """Wrap an angular delta in radians to ``[-pi, pi)``."""
    return (float(delta_rad) + math.pi) % (2.0 * math.pi) - math.pi


def apply_easing(u: float, mode: str = "ease_in_out") -> float:
    """Evaluate easing curve for normalized progress ``u`` in ``[0, 1]``."""
    t = clamp(u, 0.0, 1.0)
    if mode == "linear":
        return t
    if mode == "ease_in":
        return t * t
    if mode == "ease_out":
        inv = 1.0 - t
        return 1.0 - inv * inv
    return t * t * (3.0 - 2.0 * t)


@dataclass
class Camera3DPose:
    """Serializable 3D camera pose for Orbit or Walkthrough navigation."""

    mode: str = "orbit"
    eye: tuple[float, float, float] = (8.5, -11.9, 9.3)
    yaw_rad: float = -0.95
    pitch_rad: float = 0.48

    def to_dict(self) -> dict[str, Any]:
        """Serialize pose to a JSON-compatible dictionary."""
        return {
            "mode": self.mode,
            "eye": [float(self.eye[0]), float(self.eye[1]), float(self.eye[2])],
            "yaw_rad": float(self.yaw_rad),
            "pitch_rad": float(self.pitch_rad),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Camera3DPose:
        """Deserialize pose from a dictionary."""
        raw_eye = data.get("eye", (8.5, -11.9, 9.3))
        eye = (
            float(raw_eye[0]),
            float(raw_eye[1]),
            float(raw_eye[2]),
        )
        mode = str(data.get("mode", "orbit")).lower()
        if mode not in ("orbit", "walkthrough"):
            mode = "orbit"
        return cls(
            mode=mode,
            eye=eye,
            yaw_rad=float(data.get("yaw_rad", -0.95)),
            pitch_rad=float(data.get("pitch_rad", 0.48)),
        )


def interpolate_camera_3d(a: Camera3DPose, b: Camera3DPose, u: float) -> Camera3DPose:
    """Smoothly interpolate between two 3D camera poses along shortest yaw arc."""
    t = clamp(u, 0.0, 1.0)
    target_mode = b.mode if b.mode in ("orbit", "walkthrough") else "orbit"
    a_yaw = float(a.yaw_rad)
    a_pitch = float(a.pitch_rad)
    if a.mode != target_mode:
        # Orbit yaw/pitch point from target->eye; walkthrough points eye->forward.
        a_yaw = a_yaw + math.pi
        a_pitch = -a_pitch

    eye = (
        lerp(a.eye[0], b.eye[0], t),
        lerp(a.eye[1], b.eye[1], t),
        lerp(a.eye[2], b.eye[2], t),
    )
    yaw = a_yaw + wrap_angle_delta(float(b.yaw_rad) - a_yaw) * t
    pitch = lerp(a_pitch, float(b.pitch_rad), t)
    if target_mode == "walkthrough":
        pitch = clamp(pitch, -1.35, 1.35)
    else:
        pitch = clamp(pitch, -1.45, 1.54)
    return Camera3DPose(mode=target_mode, eye=eye, yaw_rad=yaw, pitch_rad=pitch)


@dataclass
class ViewState3D:
    """3D viewport rendering and environment state captured at a keyframe."""

    render_style: str = "textured"
    dollhouse_level: str = ""
    auto_hide_roofs: bool = True
    ssao_enabled: bool = True
    time_of_day: float = 13.5
    camera: Camera3DPose | None = None

    def to_dict(self) -> dict[str, Any]:
        """Serialize 3D view state to a JSON-compatible dictionary."""
        return {
            "render_style": self.render_style,
            "dollhouse_level": self.dollhouse_level,
            "auto_hide_roofs": bool(self.auto_hide_roofs),
            "ssao_enabled": bool(self.ssao_enabled),
            "time_of_day": float(self.time_of_day),
            "camera": self.camera.to_dict() if self.camera is not None else None,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ViewState3D:
        """Deserialize 3D view state from a dictionary."""
        raw_cam = data.get("camera")
        cam = Camera3DPose.from_dict(raw_cam) if isinstance(raw_cam, dict) else None
        return cls(
            render_style=str(data.get("render_style", "textured")),
            dollhouse_level=str(data.get("dollhouse_level", "")),
            auto_hide_roofs=bool(data.get("auto_hide_roofs", True)),
            ssao_enabled=bool(data.get("ssao_enabled", True)),
            time_of_day=float(data.get("time_of_day", 13.5)),
            camera=cam,
        )


@dataclass
class Camera2DPose:
    """Serializable 2D canvas zoom and pan state."""

    zoom: float = 1.0
    offset_x: float = 0.0
    offset_y: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        """Serialize 2D camera pose to a dictionary."""
        return {
            "zoom": float(self.zoom),
            "offset_x": float(self.offset_x),
            "offset_y": float(self.offset_y),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Camera2DPose:
        """Deserialize 2D camera pose from a dictionary."""
        return cls(
            zoom=float(data.get("zoom", 1.0)),
            offset_x=float(data.get("offset_x", 0.0)),
            offset_y=float(data.get("offset_y", 0.0)),
        )


def interpolate_camera_2d(a: Camera2DPose, b: Camera2DPose, u: float) -> Camera2DPose:
    """Interpolate 2D camera using log-zoom when positive and linear pan offsets."""
    t = clamp(u, 0.0, 1.0)
    if a.zoom > 0.0 and b.zoom > 0.0:
        zoom = math.exp(lerp(math.log(a.zoom), math.log(b.zoom), t))
    else:
        zoom = lerp(a.zoom, b.zoom, t)
    return Camera2DPose(
        zoom=zoom,
        offset_x=lerp(a.offset_x, b.offset_x, t),
        offset_y=lerp(a.offset_y, b.offset_y, t),
    )


@dataclass
class ModelSnapshotRecord:
    """Deduplicated XML project snapshot paired with 3D metadata dictionaries."""

    xml: str
    overrides_3d: dict[str, Any] = field(default_factory=dict)
    views_3d: dict[str, Any] = field(default_factory=dict)
    window_width: int = 1280
    window_height: int = 720

    def content_hash(self) -> str:
        """Return deterministic SHA-256 hex digest of XML and 3D metadata."""
        payload = json.dumps(
            [self.xml, self.overrides_3d, self.views_3d],
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        return hashlib.sha256(payload).hexdigest()

    def to_dict(self) -> dict[str, Any]:
        """Serialize model snapshot to a JSON-compatible dictionary."""
        return {
            "xml": self.xml,
            "overrides_3d": copy.deepcopy(self.overrides_3d),
            "views_3d": copy.deepcopy(self.views_3d),
            "window_width": int(self.window_width),
            "window_height": int(self.window_height),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ModelSnapshotRecord:
        """Deserialize model snapshot from a dictionary."""
        return cls(
            xml=str(data.get("xml", "")),
            overrides_3d=dict(data.get("overrides_3d") or {}),
            views_3d=dict(data.get("views_3d") or {}),
            window_width=int(data.get("window_width", 1280)),
            window_height=int(data.get("window_height", 720)),
        )


@dataclass
class Keyframe:
    """Single timeline keyframe holding view mode, camera poses, timing, and snapshot ref."""

    id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    label: str = "Keyframe"
    view_mode: str = "2d"
    active_level_id: str = ""
    camera_2d: Camera2DPose = field(default_factory=Camera2DPose)
    view_3d: ViewState3D = field(default_factory=ViewState3D)
    snapshot_id: str | None = None
    duration_sec: float = 2.0
    hold_sec: float = 0.5
    easing: str = "ease_in_out"
    model_transition: str = "animate"

    def to_dict(self) -> dict[str, Any]:
        """Serialize keyframe to a JSON-compatible dictionary."""
        return {
            "id": self.id,
            "label": self.label,
            "view_mode": self.view_mode,
            "active_level_id": self.active_level_id,
            "camera_2d": self.camera_2d.to_dict(),
            "view_3d": self.view_3d.to_dict(),
            "snapshot_id": self.snapshot_id,
            "duration_sec": float(self.duration_sec),
            "hold_sec": float(self.hold_sec),
            "easing": self.easing,
            "model_transition": self.model_transition,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Keyframe:
        """Deserialize keyframe from a dictionary."""
        view_mode = str(data.get("view_mode", "2d")).lower()
        if view_mode not in ("2d", "3d", "split"):
            view_mode = "2d"
        easing = str(data.get("easing", "ease_in_out"))
        if easing not in EASING_MODES:
            easing = "ease_in_out"
        model_transition = str(data.get("model_transition", "animate"))
        if model_transition not in TRANSITION_MODES:
            model_transition = "animate"
        cam2d_raw = data.get("camera_2d")
        v3d_raw = data.get("view_3d")
        snap_id = data.get("snapshot_id")
        return cls(
            id=str(data.get("id") or uuid.uuid4().hex[:12]),
            label=str(data.get("label", "Keyframe")),
            view_mode=view_mode,
            active_level_id=str(data.get("active_level_id", "")),
            camera_2d=(
                Camera2DPose.from_dict(cam2d_raw) if isinstance(cam2d_raw, dict) else Camera2DPose()
            ),
            view_3d=(
                ViewState3D.from_dict(v3d_raw) if isinstance(v3d_raw, dict) else ViewState3D()
            ),
            snapshot_id=str(snap_id) if snap_id is not None else None,
            duration_sec=max(0.0, float(data.get("duration_sec", 2.0))),
            hold_sec=max(0.0, float(data.get("hold_sec", 0.5))),
            easing=easing,
            model_transition=model_transition,
        )


@dataclass(frozen=True)
class TimelineSample:
    """Evaluated timeline state at a specific timestamp ``time_sec``."""

    time_sec: float
    prev_index: int
    next_index: int
    prev_kf: Keyframe
    next_kf: Keyframe
    raw_u: float
    eased_u: float
    in_hold: bool


@dataclass
class KeyframeTimeline:
    """Ordered sequence of keyframes and deduplicated model snapshots."""

    version: int = KEYFRAME_SCHEMA_VERSION
    title: str = "Untitled Keyframe Sequence"
    keyframes: list[Keyframe] = field(default_factory=list)
    snapshots: dict[str, ModelSnapshotRecord] = field(default_factory=dict)

    def store_snapshot(self, record: ModelSnapshotRecord) -> str:
        """Deduplicate ``record`` by content hash, store it, and return its digest."""
        digest = record.content_hash()
        if digest not in self.snapshots:
            self.snapshots[digest] = record
        return digest

    def add_keyframe(self, kf: Keyframe, index: int | None = None) -> int:
        """Insert ``kf`` at ``index`` (or append) and return its index."""
        if index is None:
            self.keyframes.append(kf)
            return len(self.keyframes) - 1
        clamped = max(0, min(len(self.keyframes), int(index)))
        self.keyframes.insert(clamped, kf)
        return clamped

    def remove_keyframe(self, index: int) -> Keyframe:
        """Remove keyframe at ``index``, prune unused snapshots, and return removed keyframe."""
        removed = self.keyframes.pop(int(index))
        self.prune_unused_snapshots()
        return removed

    def move_keyframe(self, old_index: int, new_index: int) -> int:
        """Move keyframe from ``old_index`` to ``new_index`` (clamped) and return new index."""
        if not self.keyframes:
            raise IndexError("Cannot move keyframe in an empty timeline.")
        n = len(self.keyframes)
        src = max(0, min(n - 1, int(old_index)))
        dst = max(0, min(n - 1, int(new_index)))
        kf = self.keyframes.pop(src)
        self.keyframes.insert(dst, kf)
        return dst

    def prune_unused_snapshots(self) -> int:
        """Remove snapshots not referenced by any keyframe; return number removed."""
        used = {kf.snapshot_id for kf in self.keyframes if kf.snapshot_id is not None}
        stale = [sid for sid in self.snapshots if sid not in used]
        for sid in stale:
            del self.snapshots[sid]
        return len(stale)

    def total_duration(self) -> float:
        """Return total sequence duration in seconds."""
        if not self.keyframes:
            return 0.0
        total = max(0.0, float(self.keyframes[0].hold_sec))
        for kf in self.keyframes[1:]:
            total += max(0.0, float(kf.duration_sec)) + max(0.0, float(kf.hold_sec))
        return total

    def arrival_time(self, index: int) -> float:
        """Return timestamp at which keyframe ``index`` is reached (start of its hold)."""
        if not self.keyframes:
            return 0.0
        idx = max(0, min(len(self.keyframes) - 1, int(index)))
        if idx == 0:
            return 0.0
        t = max(0.0, float(self.keyframes[0].hold_sec))
        for i in range(1, idx):
            t += max(0.0, float(self.keyframes[i].duration_sec))
            t += max(0.0, float(self.keyframes[i].hold_sec))
        t += max(0.0, float(self.keyframes[idx].duration_sec))
        return t

    def evaluate_at(self, t: float) -> TimelineSample | None:
        """Evaluate timeline at timestamp ``t`` seconds, or ``None`` if empty."""
        if not self.keyframes:
            return None
        total = self.total_duration()
        cur = clamp(t, 0.0, total)

        first = self.keyframes[0]
        first_hold = max(0.0, float(first.hold_sec))
        if len(self.keyframes) == 1 or cur < first_hold or (cur == 0.0 and first_hold > 0.0):
            return TimelineSample(
                time_sec=cur,
                prev_index=0,
                next_index=0,
                prev_kf=first,
                next_kf=first,
                raw_u=1.0,
                eased_u=1.0,
                in_hold=True,
            )

        cursor = first_hold
        for i in range(1, len(self.keyframes)):
            prev_kf = self.keyframes[i - 1]
            next_kf = self.keyframes[i]
            dur = max(0.0, float(next_kf.duration_sec))
            hold = max(0.0, float(next_kf.hold_sec))

            if dur > 0.0 and cur < cursor + dur:
                raw_u = clamp((cur - cursor) / dur, 0.0, 1.0)
                eased_u = apply_easing(raw_u, next_kf.easing)
                return TimelineSample(
                    time_sec=cur,
                    prev_index=i - 1,
                    next_index=i,
                    prev_kf=prev_kf,
                    next_kf=next_kf,
                    raw_u=raw_u,
                    eased_u=eased_u,
                    in_hold=False,
                )
            cursor += dur

            if cur < cursor + hold or i == len(self.keyframes) - 1:
                return TimelineSample(
                    time_sec=cur,
                    prev_index=i,
                    next_index=i,
                    prev_kf=next_kf,
                    next_kf=next_kf,
                    raw_u=1.0,
                    eased_u=1.0,
                    in_hold=True,
                )
            cursor += hold

        last_idx = len(self.keyframes) - 1
        last = self.keyframes[last_idx]
        return TimelineSample(
            time_sec=cur,
            prev_index=last_idx,
            next_index=last_idx,
            prev_kf=last,
            next_kf=last,
            raw_u=1.0,
            eased_u=1.0,
            in_hold=True,
        )

    def to_dict(self) -> dict[str, Any]:
        """Serialize full timeline to a JSON-compatible dictionary."""
        return {
            "version": int(self.version),
            "title": self.title,
            "keyframes": [kf.to_dict() for kf in self.keyframes],
            "snapshots": {
                sid: rec.to_dict() for sid, rec in self.snapshots.items()
            },
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> KeyframeTimeline:
        """Deserialize timeline from a dictionary, validating schema version."""
        version = int(data.get("version", 1))
        if version > KEYFRAME_SCHEMA_VERSION:
            raise ValueError(
                f"Unsupported keyframe timeline version {version} "
                f"(max supported: {KEYFRAME_SCHEMA_VERSION})."
            )
        raw_kfs = data.get("keyframes", [])
        raw_snaps = data.get("snapshots", {})
        keyframes = [
            Keyframe.from_dict(item) for item in raw_kfs if isinstance(item, dict)
        ]
        snapshots = {
            str(sid): ModelSnapshotRecord.from_dict(rec)
            for sid, rec in raw_snaps.items()
            if isinstance(rec, dict)
        }
        return cls(
            version=version,
            title=str(data.get("title", "Untitled Keyframe Sequence")),
            keyframes=keyframes,
            snapshots=snapshots,
        )

    def save(self, path: str | Path) -> Path:
        """Write timeline JSON to ``path``."""
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(self.to_dict(), indent=2), encoding="utf-8")
        return target

    @classmethod
    def load(cls, path: str | Path) -> KeyframeTimeline:
        """Load timeline JSON from ``path``."""
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise ValueError("Keyframe timeline file must contain a JSON object.")
        return cls.from_dict(raw)


def read_camera_3d_pose(session: Any, *, mode: str = "orbit") -> Camera3DPose | None:
    """Read exact 3D camera ``(eye, yaw_rad, pitch_rad)`` from ``NativeSceneSession``."""
    if session is None or not hasattr(session, "screen_ray"):
        return None
    origin, direction = session.screen_ray(0.0, 0.0)
    eye = (
        float(origin[0]) - float(direction[0]) * CAMERA_NEAR_CLIP_M,
        float(origin[1]) - float(direction[1]) * CAMERA_NEAR_CLIP_M,
        float(origin[2]) - float(direction[2]) * CAMERA_NEAR_CLIP_M,
    )
    norm_mode = "walkthrough" if mode == "walkthrough" else "orbit"
    if norm_mode == "walkthrough":
        yaw = math.atan2(float(direction[1]), float(direction[0]))
        pitch = math.asin(clamp(float(direction[2]), -1.0, 1.0))
    else:
        yaw = math.atan2(-float(direction[1]), -float(direction[0]))
        pitch = math.asin(clamp(-float(direction[2]), -1.0, 1.0))
    return Camera3DPose(mode=norm_mode, eye=eye, yaw_rad=yaw, pitch_rad=pitch)


def apply_camera_3d_pose(
    session: Any,
    pose: Camera3DPose,
    *,
    reset_preset: bool = False,
) -> None:
    """Apply exact ``Camera3DPose`` onto ``NativeSceneSession`` without core edits."""
    if session is None:
        return
    if pose.mode == "walkthrough":
        session.jump_to_room(
            float(pose.eye[0]),
            float(pose.eye[1]),
            float(pose.eye[2]) - WALK_EYE_HEIGHT_M,
        )
        _, cur_d = session.screen_ray(0.0, 0.0)
        cur_yaw = math.atan2(float(cur_d[1]), float(cur_d[0]))
        target_pitch = clamp(pose.pitch_rad, -1.35, 1.35)
        dx = -wrap_angle_delta(pose.yaw_rad - cur_yaw) / ORBIT_DRAG_SENS
        dy = -target_pitch / ORBIT_DRAG_SENS
        session.orbit_drag(dx, dy)
        return

    session.set_camera_mode("orbit")
    if reset_preset:
        session.set_camera_preset("iso")
    _, cur_d = session.screen_ray(0.0, 0.0)
    cur_yaw = math.atan2(-float(cur_d[1]), -float(cur_d[0]))
    cur_pitch = math.asin(clamp(-float(cur_d[2]), -1.0, 1.0))
    target_pitch = clamp(pose.pitch_rad, -1.45, 1.54)
    dx = -wrap_angle_delta(pose.yaw_rad - cur_yaw) / ORBIT_DRAG_SENS
    dy = (target_pitch - cur_pitch) / ORBIT_DRAG_SENS
    session.orbit_drag(dx, dy)

    o2, d2 = session.screen_ray(0.0, 0.0)
    cur_eye = (
        float(o2[0]) - float(d2[0]) * CAMERA_NEAR_CLIP_M,
        float(o2[1]) - float(d2[1]) * CAMERA_NEAR_CLIP_M,
        float(o2[2]) - float(d2[2]) * CAMERA_NEAR_CLIP_M,
    )
    wd = (
        float(pose.eye[0]) - cur_eye[0],
        float(pose.eye[1]) - cur_eye[1],
        float(pose.eye[2]) - cur_eye[2],
    )
    fwd_yaw = float(pose.yaw_rad) + math.pi
    fx, fy = math.cos(fwd_yaw), math.sin(fwd_yaw)
    session.walk_move(wd[0] * fx + wd[1] * fy, wd[0] * fy - wd[1] * fx, wd[2])


def _safe_json_dict(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        return {}
    try:
        return json.loads(json.dumps(raw))
    except (TypeError, ValueError):
        return {}


def ensure_canvas_project_defaults(canvas: Any) -> None:
    """Ensure attributes expected by ``project_io`` exist on ``canvas``."""
    defaults: dict[str, Any] = {
        "_blueprint_surfaces": {},
        "blueprints": [],
        "overrides_3d": {},
        "views_3d": {},
        "blender_sync_state": {},
        "takeoff_state": {},
        "print_settings": None,
        "plugin_extensions": {},
        "plugin_xml_extensions": {},
        "groups": [],
        "custom_assets": [],
    }
    for attr, default_val in defaults.items():
        if not hasattr(canvas, attr):
            setattr(canvas, attr, copy.deepcopy(default_val))
    if not hasattr(canvas, "_ensure_valid_active_layer"):
        def _ensure_layer() -> None:
            layers = getattr(canvas, "layers", []) or []
            if layers and not any(
                getattr(ly, "id", None) == getattr(canvas, "active_layer_id", None)
                for ly in layers
            ):
                canvas.active_layer_id = layers[0].id

        setattr(canvas, "_ensure_valid_active_layer", _ensure_layer)


def capture_model_snapshot(canvas: Any) -> ModelSnapshotRecord:
    """Serialize current ``canvas`` project state into a ``ModelSnapshotRecord``."""
    from EstiSketch import project_io

    ensure_canvas_project_defaults(canvas)
    get_w = getattr(canvas, "get_width", None)
    get_h = getattr(canvas, "get_height", None)
    w = int(get_w()) if callable(get_w) and int(get_w() or 0) > 0 else 1280
    h = int(get_h()) if callable(get_h) and int(get_h() or 0) > 0 else 720
    root, _bp, _assets = project_io.build_project_xml_tree(
        canvas, w, h, embed_blueprints_inline=True
    )
    xml_str = ET.tostring(root, encoding="unicode")
    return ModelSnapshotRecord(
        xml=xml_str,
        overrides_3d=_safe_json_dict(getattr(canvas, "overrides_3d", {})),
        views_3d=_safe_json_dict(getattr(canvas, "views_3d", {})),
        window_width=w,
        window_height=h,
    )


def restore_model_snapshot(canvas: Any, record: ModelSnapshotRecord) -> None:
    """Load ``record`` XML and 3D metadata into ``canvas``."""
    from EstiSketch import project_io

    ensure_canvas_project_defaults(canvas)
    root = ET.fromstring(record.xml)
    project_io.load_project_xml_root(canvas, root)
    canvas.overrides_3d = copy.deepcopy(record.overrides_3d)
    canvas.views_3d = copy.deepcopy(record.views_3d)


def parse_snapshot_to_staging(record: ModelSnapshotRecord) -> Any:
    """Materialize a ``ModelSnapshotRecord`` into a headless ``_StagingCanvas``."""
    from .replay import _StagingCanvas

    staging = _StagingCanvas()
    restore_model_snapshot(staging, record)
    return staging


def _element_id(obj: Any) -> str:
    ident = getattr(obj, "identifier", None)
    if ident:
        return str(ident)
    oid = getattr(obj, "id", None)
    if oid:
        return str(oid)
    return str(id(obj))


def copy_canvas_model(src: Any, dst: Any) -> dict[str, Any]:
    """Deep-copy model geometry and rebind door/window tuples onto copied walls."""
    ensure_canvas_project_defaults(dst)
    dst.levels = copy.deepcopy(list(getattr(src, "levels", []) or []))
    dst.layers = copy.deepcopy(list(getattr(src, "layers", []) or []))

    wall_sets_copy: list[list[Any]] = []
    wall_by_id: dict[str, Any] = {}
    for ws in getattr(src, "wall_sets", []) or []:
        ws_copy = []
        for w in ws:
            w_copy = copy.deepcopy(w)
            wall_by_id[_element_id(w_copy)] = w_copy
            ws_copy.append(w_copy)
        wall_sets_copy.append(ws_copy)
    dst.wall_sets = wall_sets_copy
    if hasattr(dst, "walls"):
        dst.walls = [w for ws in wall_sets_copy for w in ws]

    for attr in (
        "rooms",
        "floor_openings",
        "fixtures",
        "stairs",
        "roofs",
        "dimensions",
        "dimension_chains",
        "leader_callouts",
        "texts",
        "polyline_sets",
        "circles",
        "arcs",
        "custom_assets",
    ):
        if hasattr(dst, attr) or hasattr(src, attr):
            setattr(dst, attr, copy.deepcopy(list(getattr(src, attr, []) or [])))

    doors_copy = []
    for wall, door, pos in getattr(src, "doors", []) or []:
        w_ref = wall_by_id.get(_element_id(wall))
        if w_ref is None:
            w_ref = copy.deepcopy(wall)
            wall_by_id[_element_id(w_ref)] = w_ref
        doors_copy.append((w_ref, copy.deepcopy(door), float(pos)))
    dst.doors = doors_copy

    windows_copy = []
    for wall, window, pos in getattr(src, "windows", []) or []:
        w_ref = wall_by_id.get(_element_id(wall))
        if w_ref is None:
            w_ref = copy.deepcopy(wall)
            wall_by_id[_element_id(w_ref)] = w_ref
        windows_copy.append((w_ref, copy.deepcopy(window), float(pos)))
    dst.windows = windows_copy

    dst.north_angle = float(getattr(src, "north_angle", 0.0) or 0.0)
    dst.cut_lower_ceiling_under_stairs = bool(
        getattr(src, "cut_lower_ceiling_under_stairs", False)
    )
    dst.overrides_3d = copy.deepcopy(getattr(src, "overrides_3d", {}) or {})
    dst.views_3d = copy.deepcopy(getattr(src, "views_3d", {}) or {})
    if hasattr(dst, "_ensure_valid_active_layer"):
        dst._ensure_valid_active_layer()
    return wall_by_id


@dataclass
class ModelDiffPlan:
    """Ordered plan of elements newly added between snapshot A and snapshot B."""

    added_levels: list[Any] = field(default_factory=list)
    added_layers: list[Any] = field(default_factory=list)
    added_walls: list[tuple[Any, bool]] = field(default_factory=list)
    added_doors: list[tuple[str, Any, float]] = field(default_factory=list)
    added_windows: list[tuple[str, Any, float]] = field(default_factory=list)
    added_rooms: list[Any] = field(default_factory=list)
    added_stairs: list[Any] = field(default_factory=list)
    added_fixtures: list[Any] = field(default_factory=list)
    added_roofs: list[Any] = field(default_factory=list)
    added_annotations: list[tuple[str, Any]] = field(default_factory=list)
    has_removals: bool = False

    @property
    def total_added_count(self) -> int:
        """Total number of progressively animatable added elements."""
        return (
            len(self.added_walls)
            + len(self.added_doors)
            + len(self.added_windows)
            + len(self.added_rooms)
            + len(self.added_stairs)
            + len(self.added_fixtures)
            + len(self.added_roofs)
            + len(self.added_annotations)
        )

    @property
    def has_changes(self) -> bool:
        """Whether any additions, deletions, or structural metadata changes exist."""
        return (
            self.total_added_count > 0
            or bool(self.added_levels)
            or bool(self.added_layers)
            or self.has_removals
        )


def _wall_ids(snap: Any) -> set[str]:
    return {
        _element_id(w)
        for ws in (getattr(snap, "wall_sets", []) or [])
        for w in ws
    }


def _level_elevation_map(snap: Any) -> dict[str, float]:
    return {
        str(getattr(lv, "id", "")): float(getattr(lv, "elevation", 0.0) or 0.0)
        for lv in (getattr(snap, "levels", []) or [])
    }


def _layer_level_lookup(snap: Any) -> dict[str, str]:
    return {
        str(getattr(ly, "id", "")): str(getattr(ly, "level_id", "") or "")
        for ly in (getattr(snap, "layers", []) or [])
    }


def _wall_level_id(wall: Any, layer_to_level: dict[str, str]) -> str:
    lid = getattr(wall, "level_id", None)
    if lid:
        return str(lid)
    return layer_to_level.get(str(getattr(wall, "layer_id", "") or ""), "")


def compute_model_diff(snap_a: Any, snap_b: Any) -> ModelDiffPlan:
    """Compute ordered newly-added elements from ``snap_a`` to ``snap_b``."""
    from .replay import order_walls_into_chains

    plan = ModelDiffPlan()

    a_level_ids = {_element_id(lv) for lv in (getattr(snap_a, "levels", []) or [])}
    b_levels = list(getattr(snap_b, "levels", []) or [])
    plan.added_levels = [lv for lv in b_levels if _element_id(lv) not in a_level_ids]
    b_level_ids = {_element_id(lv) for lv in b_levels}
    if not a_level_ids.issubset(b_level_ids):
        plan.has_removals = True

    a_layer_ids = {_element_id(ly) for ly in (getattr(snap_a, "layers", []) or [])}
    b_layers = list(getattr(snap_b, "layers", []) or [])
    plan.added_layers = [ly for ly in b_layers if _element_id(ly) not in a_layer_ids]
    b_layer_ids = {_element_id(ly) for ly in b_layers}
    if not a_layer_ids.issubset(b_layer_ids):
        plan.has_removals = True

    a_wids = _wall_ids(snap_a)
    b_walls = [w for ws in (getattr(snap_b, "wall_sets", []) or []) for w in ws]
    b_wids = {_element_id(w) for w in b_walls}
    if not a_wids.issubset(b_wids):
        plan.has_removals = True

    new_walls = [w for w in b_walls if _element_id(w) not in a_wids]
    elev_map = _level_elevation_map(snap_b)
    layer_map = _layer_level_lookup(snap_b)
    grouped: dict[tuple[float, str, int], list[Any]] = {}
    for w in new_walls:
        lid = _wall_level_id(w, layer_map)
        elev = elev_map.get(lid, 0.0)
        ext_rank = 0 if bool(getattr(w, "exterior_wall", False)) else 1
        grouped.setdefault((elev, lid, ext_rank), []).append(w)

    for key in sorted(grouped.keys()):
        chains = order_walls_into_chains(grouped[key])
        for chain in chains:
            for seg in chain:
                plan.added_walls.append((seg.source_wall, bool(seg.reversed_from_source)))

    a_door_ids = {_element_id(d) for _, d, _ in (getattr(snap_a, "doors", []) or [])}
    b_doors = list(getattr(snap_b, "doors", []) or [])
    b_door_ids = {_element_id(d) for _, d, _ in b_doors}
    if not a_door_ids.issubset(b_door_ids):
        plan.has_removals = True
    plan.added_doors = [
        (_element_id(w), d, float(pos))
        for w, d, pos in b_doors
        if _element_id(d) not in a_door_ids
    ]

    a_win_ids = {_element_id(win) for _, win, _ in (getattr(snap_a, "windows", []) or [])}
    b_wins = list(getattr(snap_b, "windows", []) or [])
    b_win_ids = {_element_id(win) for _, win, _ in b_wins}
    if not a_win_ids.issubset(b_win_ids):
        plan.has_removals = True
    plan.added_windows = [
        (_element_id(w), win, float(pos))
        for w, win, pos in b_wins
        if _element_id(win) not in a_win_ids
    ]

    for attr, target in (
        ("rooms", plan.added_rooms),
        ("stairs", plan.added_stairs),
        ("fixtures", plan.added_fixtures),
        ("roofs", plan.added_roofs),
    ):
        a_items = list(getattr(snap_a, attr, []) or [])
        b_items = list(getattr(snap_b, attr, []) or [])
        a_ids = {_element_id(x) for x in a_items}
        b_ids = {_element_id(x) for x in b_items}
        if not a_ids.issubset(b_ids):
            plan.has_removals = True
        target.extend(x for x in b_items if _element_id(x) not in a_ids)

    for attr in _ANNOTATION_ATTRS:
        a_items = list(getattr(snap_a, attr, []) or [])
        b_items = list(getattr(snap_b, attr, []) or [])
        if attr == "polyline_sets":
            a_ids = {
                _element_id(p[0]) if isinstance(p, list) and p else _element_id(p)
                for p in a_items
            }
            for item in b_items:
                iid = (
                    _element_id(item[0])
                    if isinstance(item, list) and item
                    else _element_id(item)
                )
                if iid not in a_ids:
                    plan.added_annotations.append((attr, item))
        else:
            a_ids = {_element_id(x) for x in a_items}
            b_ids = {_element_id(x) for x in b_items}
            if not a_ids.issubset(b_ids):
                plan.has_removals = True
            for item in b_items:
                if _element_id(item) not in a_ids:
                    plan.added_annotations.append((attr, item))

    return plan


def apply_progressive_diff(
    canvas: Any,
    snap_a: Any,
    snap_b: Any,
    diff: ModelDiffPlan,
    u: float,
) -> str:
    """Apply progressive additions from ``snap_a`` toward ``snap_b`` at ``u`` in ``[0, 1]``."""
    t = clamp(u, 0.0, 1.0)
    if t <= 0.0:
        copy_canvas_model(snap_a, canvas)
        return "base"
    if t >= 1.0 or diff.total_added_count == 0:
        copy_canvas_model(snap_b, canvas)
        return "final"

    wall_by_id = copy_canvas_model(snap_a, canvas)
    existing_lvl_ids = {_element_id(lv) for lv in canvas.levels}
    for lv in diff.added_levels:
        if _element_id(lv) not in existing_lvl_ids:
            canvas.levels.append(copy.deepcopy(lv))
            existing_lvl_ids.add(_element_id(lv))
    existing_ly_ids = {_element_id(ly) for ly in canvas.layers}
    for ly in diff.added_layers:
        if _element_id(ly) not in existing_ly_ids:
            canvas.layers.append(copy.deepcopy(ly))
            existing_ly_ids.add(_element_id(ly))

    openings: list[tuple[str, str, Any, float]] = [
        ("door", wid, d, pos) for wid, d, pos in diff.added_doors
    ] + [
        ("window", wid, win, pos) for wid, win, pos in diff.added_windows
    ]

    phases: list[tuple[str, float, int]] = []
    if diff.added_walls:
        phases.append(("walls", len(diff.added_walls) * 3.0, len(diff.added_walls)))
    if openings:
        phases.append(("openings", len(openings) * 1.0, len(openings)))
    if diff.added_rooms:
        phases.append(("rooms", len(diff.added_rooms) * 1.2, len(diff.added_rooms)))
    if diff.added_stairs:
        phases.append(("stairs", len(diff.added_stairs) * 1.5, len(diff.added_stairs)))
    if diff.added_fixtures:
        phases.append(("fixtures", len(diff.added_fixtures) * 0.6, len(diff.added_fixtures)))
    if diff.added_roofs:
        phases.append(("roofs", len(diff.added_roofs) * 2.5, len(diff.added_roofs)))
    if diff.added_annotations:
        phases.append(
            ("annotations", len(diff.added_annotations) * 0.3, len(diff.added_annotations))
        )

    total_w = sum(w for _, w, _ in phases)
    if total_w <= 0.0:
        copy_canvas_model(snap_b, canvas)
        return "final"

    progress_w = t * total_w
    phase_frac: dict[str, float] = {}
    acc = 0.0
    for name, weight, _cnt in phases:
        if progress_w >= acc + weight:
            phase_frac[name] = 1.0
        elif progress_w <= acc:
            phase_frac[name] = 0.0
        else:
            phase_frac[name] = (progress_w - acc) / weight
        acc += weight

    wall_prog = phase_frac.get("walls", 0.0) * len(diff.added_walls)
    full_walls = int(math.floor(wall_prog + 1e-9))
    partial_wall_frac = wall_prog - full_walls

    new_wall_objs: list[Any] = []
    for idx in range(min(full_walls, len(diff.added_walls))):
        w_src, _rev = diff.added_walls[idx]
        w_copy = copy.deepcopy(w_src)
        wall_by_id[_element_id(w_copy)] = w_copy
        new_wall_objs.append(w_copy)

    if full_walls < len(diff.added_walls) and partial_wall_frac > 0.02:
        w_src, reversed_flag = diff.added_walls[full_walls]
        w_copy = copy.deepcopy(w_src)
        sx, sy = float(w_copy.start[0]), float(w_copy.start[1])
        ex, ey = float(w_copy.end[0]), float(w_copy.end[1])
        if reversed_flag:
            w_copy.start = (lerp(ex, sx, partial_wall_frac), lerp(ey, sy, partial_wall_frac))
        else:
            w_copy.end = (lerp(sx, ex, partial_wall_frac), lerp(sy, ey, partial_wall_frac))
        wall_by_id[_element_id(w_copy)] = w_copy
        new_wall_objs.append(w_copy)

    if new_wall_objs:
        canvas.wall_sets.append(new_wall_objs)
        if hasattr(canvas, "walls"):
            canvas.walls.extend(new_wall_objs)

    openings_n = int(math.floor(phase_frac.get("openings", 0.0) * len(openings) + 1e-9))
    for kind, wid, obj, pos in openings[:openings_n]:
        w_ref = wall_by_id.get(wid)
        if w_ref is None:
            continue
        if kind == "door":
            canvas.doors.append((w_ref, copy.deepcopy(obj), pos))
        else:
            canvas.windows.append((w_ref, copy.deepcopy(obj), pos))

    rooms_n = int(math.floor(phase_frac.get("rooms", 0.0) * len(diff.added_rooms) + 1e-9))
    for rm in diff.added_rooms[:rooms_n]:
        canvas.rooms.append(copy.deepcopy(rm))

    stairs_n = int(math.floor(phase_frac.get("stairs", 0.0) * len(diff.added_stairs) + 1e-9))
    for st in diff.added_stairs[:stairs_n]:
        canvas.stairs.append(copy.deepcopy(st))

    fixtures_n = int(
        math.floor(phase_frac.get("fixtures", 0.0) * len(diff.added_fixtures) + 1e-9)
    )
    for fx in diff.added_fixtures[:fixtures_n]:
        canvas.fixtures.append(copy.deepcopy(fx))

    roofs_n = int(math.floor(phase_frac.get("roofs", 0.0) * len(diff.added_roofs) + 1e-9))
    for rf in diff.added_roofs[:roofs_n]:
        canvas.roofs.append(copy.deepcopy(rf))

    ann_n = int(
        math.floor(phase_frac.get("annotations", 0.0) * len(diff.added_annotations) + 1e-9)
    )
    for attr, item in diff.added_annotations[:ann_n]:
        lst = getattr(canvas, attr, None)
        if isinstance(lst, list):
            lst.append(copy.deepcopy(item))

    return (
        f"w{wall_prog:.2f}_o{openings_n}_r{rooms_n}_"
        f"s{stairs_n}_f{fixtures_n}_rf{roofs_n}_a{ann_n}"
    )

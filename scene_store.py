"""Validated, atomic persistence for named CAD viewer scenes."""
from __future__ import annotations

from datetime import datetime, timezone
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import re
import tempfile
import threading
import uuid

MAX_STORE_BYTES = 4 * 1024 * 1024
MAX_SCENES = 500
MAX_OVERLAYS = 256
MAX_NAME_LENGTH = 120
MAX_KEY_LENGTH = 4096
MAX_LABEL_LENGTH = 4096
COLORS = {"#E41A1C", "#FF7F00", "#D6A800", "#4DAF4A",
          "#4F99CF", "#984EA3", "#7E8B96"}
LINE_STYLES = {"none", "8 5", "10 4 1 4", "10 4 1 4 1 4"}
LINE_WIDTHS = {2, 2.5, 3, 3.5, 4}
_COLOR = re.compile(r"^#[0-9a-fA-F]{6}$")
_LOCK = threading.RLock()


class SceneStoreError(ValueError):
    """The requested scene data is invalid or cannot be persisted."""


class SceneStoreConflict(SceneStoreError):
    """The store changed since the client last read it."""


class SceneAlreadyExists(SceneStoreConflict):
    """Legacy exception retained for compatibility; duplicate names now update in place."""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _empty_bytes() -> bytes:
    return b'{\n  "scenes": []\n}\n'


def _atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb", prefix=".scenes-", suffix=".tmp",
            dir=path.parent, delete=False,
        ) as stream:
            temporary = Path(stream.name)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _read_document(path: Path) -> tuple[bytes, dict]:
    """Read only the current sidecar schema; replace any nonconforming file."""
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        # A missing sidecar is a valid empty state and remains absent until save.
        return _empty_bytes(), {"scenes": []}
    except OSError as error:
        raise SceneStoreError(f"无法读取场景文件：{error}") from error

    try:
        if len(raw) > MAX_STORE_BYTES:
            raise SceneStoreError("场景文件超过 4 MiB 限制")
        document = json.loads(raw.decode("utf-8"))
        if not isinstance(document, dict) or set(document) != {"scenes"}:
            raise SceneStoreError("场景文件必须仅包含 scenes 根字段")
        scenes = document.get("scenes")
        if not isinstance(scenes, list) or len(scenes) > MAX_SCENES:
            raise SceneStoreError("场景列表格式无效或数量超过限制")
        names, ids, normalized_scenes = set(), set(), []
        for scene in scenes:
            normalized = validate_scene(scene, Path("."), check_files=False, stored=True)
            name_key = normalized["name"].casefold()
            if name_key in names or normalized["id"] in ids:
                raise SceneStoreError("场景文件包含重复名称或 ID")
            names.add(name_key)
            ids.add(normalized["id"])
            normalized_scenes.append(normalized)
        return raw, {"scenes": normalized_scenes}
    except (UnicodeError, TypeError, ValueError):
        # Legacy sidecars are not migrated. Replace them with a clean current store.
        replacement = _empty_bytes()
        _atomic_write(path, replacement)
        return replacement, {"scenes": []}


def _selection_key(value: object) -> str:
    if not isinstance(value, str) or not value or len(value) > MAX_KEY_LENGTH:
        raise SceneStoreError("SVG 选择标识无效")
    try:
        parsed = json.loads(value)
    except (TypeError, json.JSONDecodeError) as error:
        raise SceneStoreError("SVG 选择标识格式无效") from error

    if not isinstance(parsed, dict) or set(parsed) != {
        "folder", "match", "timestamp", "axis",
    }:
        raise SceneStoreError("SVG 选择标识必须包含 folder、match、timestamp 和 axis")

    folder = parsed.get("folder")
    if (not isinstance(folder, str) or not folder.strip()
            or folder.strip() in {".", ".."} or len(folder.strip()) > 255
            or any(char in folder for char in ("/", "\\", ":", "\0"))
            or any(ord(char) < 32 for char in folder)):
        raise SceneStoreError("SVG 目录标识无效")
    match = parsed.get("match")
    if (not isinstance(match, str) or not match.strip()
            or len(match) > MAX_KEY_LENGTH
            or any(ord(char) < 32 for char in match)):
        raise SceneStoreError("SVG 测点匹配标识无效")

    timestamp = parsed.get("timestamp")
    if not isinstance(timestamp, str) or not re.fullmatch(r"\d{14}", timestamp):
        raise SceneStoreError("SVG 时间标识必须为 14 位数字")
    try:
        datetime.strptime(timestamp, "%Y%m%d%H%M%S")
    except ValueError as error:
        raise SceneStoreError("SVG 时间标识不是有效日期时间") from error
    axis = parsed.get("axis")
    if not isinstance(axis, str) or axis.upper() not in {"X", "Y", "Z"}:
        raise SceneStoreError("SVG 方向标识无效")

    normalized = {
        "folder": folder.strip(),
        "match": match.strip(),
        "timestamp": timestamp,
        "axis": axis.upper(),
    }
    result = json.dumps(normalized, ensure_ascii=False, separators=(",", ":"))
    if len(result) > MAX_KEY_LENGTH:
        raise SceneStoreError("SVG 选择标识过长")
    return result


def _vector(value: object, size: int, field: str) -> list[float]:
    if not isinstance(value, list) or len(value) != size:
        raise SceneStoreError(f"{field} 必须包含 {size} 个数字")
    result = []
    for item in value:
        if isinstance(item, bool) or not isinstance(item, (int, float)) or not math.isfinite(item):
            raise SceneStoreError(f"{field} 包含无效数字")
        if abs(item) > 1_000_000:
            raise SceneStoreError(f"{field} 超出允许范围")
        result.append(float(item))
    return result


def _view(value: object) -> dict:
    if not isinstance(value, dict) or value.get("space") != "picture-bounds-normalized-v1":
        raise SceneStoreError("场景视角坐标版本无效")
    target = _vector(value.get("target"), 3, "view.target")
    offset = _vector(value.get("offset"), 3, "view.offset")
    quaternion = _vector(value.get("quaternion"), 4, "view.quaternion")
    up = _vector(value.get("up"), 3, "view.up")
    q_length = math.sqrt(sum(v * v for v in quaternion))
    up_length = math.sqrt(sum(v * v for v in up))
    if not 0.9 <= q_length <= 1.1 or up_length < 0.5:
        raise SceneStoreError("相机旋转或上方向向量无效")
    zoom = value.get("zoom")
    if isinstance(zoom, bool) or not isinstance(zoom, (int, float)) or not math.isfinite(zoom) or not 0.01 <= zoom <= 100:
        raise SceneStoreError("场景缩放比例必须在 0.01 至 100 之间")
    return {
        "space": "picture-bounds-normalized-v1",
        "target": target,
        "offset": offset,
        "quaternion": [v / q_length for v in quaternion],
        "up": [v / up_length for v in up],
        "zoom": float(zoom),
    }


def _style(value: object) -> dict:
    if not isinstance(value, dict):
        raise SceneStoreError("SVG 样式格式无效")
    color, width, line = value.get("color"), value.get("lineWidth"), value.get("lineStyle")
    if color is not None and (not isinstance(color, str) or not _COLOR.fullmatch(color) or color.upper() not in COLORS):
        raise SceneStoreError("SVG 颜色不在允许列表中")
    if width is not None and (isinstance(width, bool) or width not in LINE_WIDTHS):
        raise SceneStoreError("SVG 线宽不在允许列表中")
    if line is not None and line not in LINE_STYLES:
        raise SceneStoreError("SVG 线型不在允许列表中")
    return {"color": color.upper() if color else None, "lineWidth": width, "lineStyle": line}


def validate_scene(value: object, assets_dir: Path, *, check_files: bool = True,
                   stored: bool = False) -> dict:
    if not isinstance(value, dict):
        raise SceneStoreError("场景必须是 JSON 对象")
    input_fields = {"name", "view", "overlays"}
    stored_fields = input_fields | {"id", "created_at"}
    allowed_fields = ({frozenset(stored_fields),
                       frozenset(stored_fields | {"updated_at"})}
                      if stored else {frozenset(input_fields)})
    if frozenset(value) not in allowed_fields:
        raise SceneStoreError("场景字段不符合当前 JSON 格式")
    name = value.get("name")
    if not isinstance(name, str):
        raise SceneStoreError("场景名称不能为空")
    name = name.strip()
    if not name or len(name) > MAX_NAME_LENGTH or any(ord(c) < 32 for c in name):
        raise SceneStoreError("场景名称不能为空、不能含控制字符且最多 120 个字符")
    overlays = value.get("overlays")
    if not isinstance(overlays, list) or len(overlays) > MAX_OVERLAYS:
        raise SceneStoreError("SVG 选择列表格式无效或数量超过限制")
    normalized_overlays, keys = [], set()
    for overlay in overlays:
        fields = set(overlay) if isinstance(overlay, dict) else set()
        if fields != {"key", "label", "style"} and not (
                stored and fields == {"key", "style"}):
            raise SceneStoreError("SVG 选择项必须包含 key、label 和 style")
        key = _selection_key(overlay.get("key"))
        if key in keys:
            raise SceneStoreError("场景包含重复的 SVG 选择项")
        keys.add(key)
        normalized = {"key": key}
        # Existing compact scenes without labels remain readable.
        if "label" in overlay:
            label = overlay["label"]
            if (not isinstance(label, str) or not label.strip()
                    or len(label.strip()) > MAX_LABEL_LENGTH
                    or any(ord(c) < 32 for c in label)):
                raise SceneStoreError("SVG 图例名称无效")
            normalized["label"] = label.strip()
        normalized["style"] = _style(overlay.get("style"))
        normalized_overlays.append(normalized)
    result = {
        "name": name,
        "view": _view(value.get("view")),
        "overlays": normalized_overlays,
    }
    if stored:
        scene_id = value.get("id")
        try:
            uuid.UUID(scene_id)
        except (ValueError, TypeError, AttributeError) as error:
            raise SceneStoreError("场景 ID 无效") from error
        created = value.get("created_at")
        if not isinstance(created, str) or not created:
            raise SceneStoreError("场景创建时间戳无效")
        updated = value.get("updated_at", created)
        if not isinstance(updated, str) or not updated:
            raise SceneStoreError("场景更新时间戳无效")
        result.update({
            "id": scene_id,
            "created_at": created,
            "updated_at": updated,
        })
    return result


def load_scene_store(path: Path, assets_dir: Path) -> dict:
    """Read a validated store and return a content revision for optimistic writes."""
    with _LOCK:
        raw, document = _read_document(path)
        return {
            "revision": sha256(raw).hexdigest(),
            "scenes": document["scenes"],
        }


def save_scene(path: Path, assets_dir: Path, expected_revision: object,
               scene_value: object) -> dict:
    """Create a scene or update the existing scene with the same normalized name."""
    with _LOCK:
        raw, document = _read_document(path)
        current_revision = sha256(raw).hexdigest()
        if not isinstance(expected_revision, str) or expected_revision != current_revision:
            raise SceneStoreConflict("场景列表已被其他操作更新，请重新载入后再保存")

        scene = validate_scene(scene_value, assets_dir, check_files=True)
        scenes = list(document["scenes"])
        existing_index = next(
            (index for index, item in enumerate(scenes)
             if item["name"].casefold() == scene["name"].casefold()),
            None,
        )
        now = _now()
        if existing_index is None:
            if len(scenes) >= MAX_SCENES:
                raise SceneStoreError("场景数量已达到 500 个上限")
            scene.update({
                "id": str(uuid.uuid4()),
                "created_at": now,
                "updated_at": now,
            })
            scenes.append(scene)
        else:
            existing = scenes[existing_index]
            # Keep the original identity and display name; replace its saved state.
            scene["name"] = existing["name"]
            scene.update({
                "id": existing["id"],
                "created_at": existing["created_at"],
                "updated_at": now,
            })
            scenes[existing_index] = scene

        updated = {"scenes": scenes}
        encoded = (json.dumps(updated, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        if len(encoded) > MAX_STORE_BYTES:
            raise SceneStoreError("保存后场景文件将超过 4 MiB 限制")
        _atomic_write(path, encoded)
        return {
            "revision": sha256(encoded).hexdigest(),
            "scenes": updated["scenes"],
        }

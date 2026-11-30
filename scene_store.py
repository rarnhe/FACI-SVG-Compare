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

VERSION = 1
MAX_STORE_BYTES = 4 * 1024 * 1024
MAX_SCENES = 500
MAX_OVERLAYS = 256
MAX_CSV_FILES = 64
MAX_NAME_LENGTH = 120
MAX_LABEL_LENGTH = 1024
MAX_KEY_LENGTH = 4096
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
    """Scene names are unique, ignoring case and surrounding whitespace."""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _empty_bytes() -> bytes:
    return b'{\n  "version": 1,\n  "scenes": []\n}\n'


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
    if not path.exists():
        _atomic_write(path, _empty_bytes())
    try:
        raw = path.read_bytes()
    except OSError as error:
        raise SceneStoreError(f"无法读取场景文件：{error}") from error
    if len(raw) > MAX_STORE_BYTES:
        raise SceneStoreError("场景文件超过 4 MiB 限制")
    try:
        document = json.loads(raw.decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError) as error:
        raise SceneStoreError(f"场景 JSON 格式无效：{error}") from error
    if not isinstance(document, dict) or document.get("version") != VERSION:
        raise SceneStoreError("不支持的场景文件版本")
    scenes = document.get("scenes")
    if not isinstance(scenes, list) or len(scenes) > MAX_SCENES:
        raise SceneStoreError("场景列表格式无效或数量超过限制")
    names, ids = set(), set()
    for scene in scenes:
        normalized = validate_scene(scene, Path("."), check_files=False, stored=True)
        name_key = normalized["name"].casefold()
        if name_key in names or normalized["id"] in ids:
            raise SceneStoreError("场景文件包含重复名称或 ID")
        names.add(name_key)
        ids.add(normalized["id"])
    return raw, document


def _asset_relative(value: object, assets_dir: Path, suffix: str,
                    *, check_file: bool) -> str:
    if not isinstance(value, str) or not value or len(value) > 2048:
        raise SceneStoreError("SVG/CSV 资源路径无效")
    if "\\" in value or "\x00" in value or ":" in value:
        raise SceneStoreError("资源路径包含非法字符")
    parts = value.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise SceneStoreError("资源路径不允许绝对路径或目录穿越")
    if not parts[-1].lower().endswith(suffix.lower()):
        raise SceneStoreError(f"资源文件必须以 {suffix} 结尾")
    if check_file:
        base = assets_dir.resolve()
        target = assets_dir.joinpath(*parts)
        cursor = assets_dir
        for part in parts:
            cursor = cursor / part
            if cursor.is_symlink():
                raise SceneStoreError("不允许通过符号链接访问资源")
        try:
            resolved = target.resolve(strict=True)
            resolved.relative_to(base)
        except (OSError, ValueError) as error:
            raise SceneStoreError("场景引用的资源不存在或位于 assets 之外") from error
        if not resolved.is_file():
            raise SceneStoreError("场景引用的资源不是普通文件")
    return "/".join(parts)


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
    name = value.get("name")
    if not isinstance(name, str):
        raise SceneStoreError("场景名称不能为空")
    name = name.strip()
    if not name or len(name) > MAX_NAME_LENGTH or any(ord(c) < 32 for c in name):
        raise SceneStoreError("场景名称不能为空、不能含控制字符且最多 120 个字符")
    workbook = value.get("workbook")
    if workbook is not None and (
        not isinstance(workbook, str) or len(workbook) > 255
        or "/" in workbook or "\\" in workbook or any(ord(c) < 32 for c in workbook)
    ):
        raise SceneStoreError("工作簿标识无效")
    overlays = value.get("overlays", [])
    if not isinstance(overlays, list) or len(overlays) > MAX_OVERLAYS:
        raise SceneStoreError("SVG 选择列表格式无效或数量超过限制")
    normalized_overlays, keys = [], set()
    for overlay in overlays:
        if not isinstance(overlay, dict):
            raise SceneStoreError("SVG 选择项格式无效")
        key, label = overlay.get("key"), overlay.get("label")
        if not isinstance(key, str) or not key or len(key) > MAX_KEY_LENGTH:
            raise SceneStoreError("SVG 选择标识无效")
        if key in keys:
            raise SceneStoreError("场景包含重复的 SVG 选择项")
        keys.add(key)
        if not isinstance(label, str) or not label or len(label) > MAX_LABEL_LENGTH:
            raise SceneStoreError("SVG 图例名称无效")
        files = overlay.get("files")
        if not isinstance(files, dict):
            raise SceneStoreError("SVG 成对资源路径缺失")
        psd = _asset_relative(files.get("psd"), assets_dir, "_PSD.svg", check_file=check_files)
        octave = _asset_relative(files.get("octave"), assets_dir, "_1-3-Octave.svg", check_file=check_files)
        if str(Path(psd).parent) != str(Path(octave).parent):
            raise SceneStoreError("PSD 与倍频程 SVG 必须位于同一目录")
        csv_files = overlay.get("csvFiles", [])
        if not isinstance(csv_files, list) or len(csv_files) > MAX_CSV_FILES:
            raise SceneStoreError("CSV 文件列表格式无效")
        normalized_csv = []
        for item in csv_files:
            if not isinstance(item, dict) or not isinstance(item.get("name"), str):
                raise SceneStoreError("CSV 文件项格式无效")
            path = _asset_relative(item.get("path"), assets_dir, ".csv", check_file=check_files)
            if Path(path).name != item["name"] or Path(path).parent != Path(psd).parent:
                raise SceneStoreError("CSV 文件名或目录与 SVG 资源不一致")
            normalized_csv.append({"name": item["name"], "path": path})
        normalized_overlays.append({
            "key": key, "label": label,
            "files": {"psd": psd, "octave": octave},
            "csvFiles": normalized_csv,
            "style": _style(overlay.get("style")),
        })
    result = {
        "name": name,
        "workbook": workbook,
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
        updated = value.get("updated_at")
        if not isinstance(created, str) or not isinstance(updated, str):
            raise SceneStoreError("场景时间戳无效")
        result.update({"id": scene_id, "created_at": created, "updated_at": updated})
    return result


def load_scene_store(path: Path, assets_dir: Path) -> dict:
    """Read a validated store and return a content revision for optimistic writes."""
    with _LOCK:
        raw, document = _read_document(path)
        return {
            "version": VERSION,
            "revision": sha256(raw).hexdigest(),
            "scenes": document["scenes"],
        }


def save_scene(path: Path, assets_dir: Path, expected_revision: object,
               scene_value: object) -> dict:
    """Append one uniquely named scene, using an atomic revision-checked write."""
    with _LOCK:
        raw, document = _read_document(path)
        current_revision = sha256(raw).hexdigest()
        if not isinstance(expected_revision, str) or expected_revision != current_revision:
            raise SceneStoreConflict("场景列表已被其他操作更新，请重新载入后再保存")
        if len(document["scenes"]) >= MAX_SCENES:
            raise SceneStoreError("场景数量已达到 500 个上限")
        scene = validate_scene(scene_value, assets_dir, check_files=True)
        if any(item["name"].casefold() == scene["name"].casefold()
               for item in document["scenes"]):
            raise SceneAlreadyExists("同名场景已经存在，请更换名称")
        now = _now()
        scene.update({"id": str(uuid.uuid4()), "created_at": now, "updated_at": now})
        updated = {"version": VERSION, "scenes": [*document["scenes"], scene]}
        encoded = (json.dumps(updated, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        if len(encoded) > MAX_STORE_BYTES:
            raise SceneStoreError("保存后场景文件将超过 4 MiB 限制")
        _atomic_write(path, encoded)
        return {
            "version": VERSION,
            "revision": sha256(encoded).hexdigest(),
            "scenes": updated["scenes"],
        }

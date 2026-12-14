"""Local Tornado + Three.js / SVG viewer.

Run from the repository parent: python -m FACI-SVG-Compare
Requires: pip install -r requirements.txt
"""

from __future__ import annotations

from time import perf_counter

if __name__ == "__main__":
    _entry_time = perf_counter()
    print("[FACI] Loading PPTX viewer...", flush=True)

import asyncio
import errno
from hashlib import sha256
import os
import sys
from pathlib import Path
from urllib.error import URLError
from urllib.request import urlopen
import webbrowser

from tornado.web import Application, HTTPError, RequestHandler, StaticFileHandler
from tornado.httpserver import HTTPServer
from tornado.ioloop import IOLoop
from tornado.netutil import bind_sockets

import colorsys
import posixpath
import re
import xml.etree.ElementTree as ET
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime
from io import BytesIO
from math import cos, hypot, radians, sin
from tempfile import NamedTemporaryFile
from urllib.parse import quote
from zipfile import BadZipFile, ZipFile

FROZEN = getattr(sys, "frozen", False)
HOST = "127.0.0.1"
PORT = int(os.environ.get("PORT", "8080"))
STATIC_DIR = Path(__file__).resolve().parent
IDENTITY_PATH = "/__onethree_identity__"


def data_dir():
    if FROZEN:
        return Path(sys.executable).resolve().parent
    return STATIC_DIR / "assets"


def build_revision():
    # The two-file deployment has no external modules. Frozen builds also
    # have no Python source file beside the embedded HTML.
    digest = sha256((STATIC_DIR / "index.html").read_bytes())
    if FROZEN:
        digest.update(str(data_dir()).encode())
        binary = Path(sys.executable).stat()
        digest.update(f"{binary.st_size}:{binary.st_mtime_ns}".encode())
    else:
        for name in ("__main__.py", "cad_viewer.js", "cad_geometry.mjs", "cad_ui.mjs"):
            source = STATIC_DIR / name
            if source.is_file():
                digest.update(source.read_bytes())
    return digest.hexdigest()[:12]


BUILD_REVISION = build_revision()
APP_ID = f"FACI-SVG-Compare:Tornado-Three.js:{BUILD_REVISION}"


# PowerPoint DrawingML and presentation relationships
EMUS_PER_PIXEL = 9525
EMUS_PER_POINT = 12700
EMUS_PER_MM = 360000
DEFAULT_THEME = {
    "dk1": "000000", "lt1": "FFFFFF", "dk2": "1F497D", "lt2": "EEECE1",
    "accent1": "4472C4", "accent2": "ED7D31", "accent3": "A5A5A5",
    "accent4": "FFC000", "accent5": "5B9BD5", "accent6": "70AD47",
    "hlink": "0563C1", "folHlink": "954F72",
}


# Standard DrawingML logical aliases, resolved against the actual workbook
# theme (not hard-coded RGB values). Optional explicit color maps override.
THEME_COLOR_MAP = {"tx1": "dk1", "bg1": "lt1", "tx2": "dk2", "bg2": "lt2"}
NO_PAINT = "无/透明"
UNRESOLVED_PAINT = "未解析"


class SpatialPptxError(ValueError):
    """Invalid PPTX geometry or ambiguous input files."""


def local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def first_child(parent: ET.Element | None, tag: str) -> ET.Element | None:
    if parent is None:
        return None
    return next((child for child in parent if local_name(child.tag) == tag), None)


def find_descendant(parent: ET.Element | None, tag: str) -> ET.Element | None:
    if parent is None:
        return None
    return next((child for child in parent.iter() if local_name(child.tag) == tag), None)


def resolve_part(source_part: str, target: str) -> str:
    """Resolve both absolute and relative OPC relationship targets."""
    if not target:
        raise SpatialPptxError(f"Missing relationship target in {source_part}")
    result = posixpath.normpath(target.lstrip("/") if target.startswith("/")
                                else posixpath.join(posixpath.dirname(source_part), target))
    if result.startswith("../") or result == "..":
        raise SpatialPptxError(f"Illegal relationship target: {target}")
    return result


def relationship_path(source_part: str) -> str:
    directory, basename = posixpath.split(source_part)
    return posixpath.join(directory, "_rels", basename + ".rels")


def relationships(z: ZipFile, source_part: str) -> dict[str, tuple[str, str]]:
    path = relationship_path(source_part)
    if path not in z.namelist():
        return {}
    root = ET.fromstring(z.read(path))
    return {
        elem.attrib["Id"]: (elem.attrib.get("Type", ""), elem.attrib.get("Target", ""))
        for elem in root if local_name(elem.tag) == "Relationship" and "Id" in elem.attrib
        and elem.get("TargetMode") != "External"
    }


def mapped_theme_palette(palette: dict[str, str], mapping: ET.Element | None = None) -> dict[str, str]:
    result = palette.copy()
    aliases = THEME_COLOR_MAP | (dict(mapping.attrib) if mapping is not None else {})
    for logical, actual in aliases.items():
        if actual in palette:
            result[logical] = palette[actual]
    return result


def parse_theme(z: ZipFile, theme: str) -> tuple[dict[str, str], list[ET.Element], list[ET.Element]]:
    palette = DEFAULT_THEME.copy()
    fills: list[ET.Element] = []
    lines: list[ET.Element] = []
    if theme not in z.namelist():
        return mapped_theme_palette(palette), fills, lines
    root = ET.fromstring(z.read(theme))
    for elem in root.iter():
        tag = local_name(elem.tag)
        if tag == "clrScheme":
            for color in elem:
                key = local_name(color.tag)
                for child in color:
                    if local_name(child.tag) in {"srgbClr", "sysClr"}:
                        value = child.get("lastClr") if local_name(child.tag) == "sysClr" else child.get("val")
                        if value and len(value) == 6:
                            palette[key] = value.upper()
                        break
        elif tag == "fillStyleLst":
            fills = list(elem)
        elif tag == "lnStyleLst":
            lines = list(elem)
    return mapped_theme_palette(palette), fills, lines


def apply_luminance(rgb: str, mod: int = 100000, offset: int = 0) -> str:
    if len(rgb) != 6:
        return rgb
    try:
        r, g, b = [int(rgb[k:k + 2], 16) / 255 for k in (0, 2, 4)]
    except ValueError:
        return rgb
    h, l, s = colorsys.rgb_to_hls(r, g, b)
    l = max(0, min(1, l * (mod / 100000) + offset / 100000))
    return "".join(f"{round(c * 255):02X}" for c in colorsys.hls_to_rgb(h, l, s))


def get_color(node: ET.Element | None, palette: dict[str, str],
              placeholder: str | None = None) -> str | None:
    """Resolve RGB/theme/system colors, including the style's phClr."""
    if node is None:
        return None
    for child in node.iter():
        kind = local_name(child.tag)
        if kind == "srgbClr":
            rgb = child.get("val")
        elif kind == "schemeClr":
            key = child.get("val", "")
            rgb = placeholder.lstrip("#") if key == "phClr" and placeholder else (
                palette.get(key) or palette.get(THEME_COLOR_MAP.get(key, "")))
        elif kind == "sysClr":
            rgb = child.get("lastClr")
        elif kind == "prstClr":
            rgb = {"black": "000000", "white": "FFFFFF"}.get(child.get("val", ""))
        else:
            continue
        if not rgb or len(rgb) != 6:
            continue
        try:
            int(rgb, 16)
        except ValueError:
            continue
        # Apply the transformations in XML order, including transforms on
        # the resolved phClr itself, after the reference's own transforms.
        rgb = rgb.upper()
        for adjust in child:
            tag = local_name(adjust.tag)
            try:
                value = int(adjust.get("val", "100000"))
            except ValueError:
                continue
            if tag == "lumMod":
                rgb = apply_luminance(rgb, mod=value)
            elif tag == "lumOff":
                rgb = apply_luminance(rgb, offset=value)
            elif tag in {"tint", "shade"}:
                factor = max(0, min(1, value / 100000))
                channels = [int(rgb[i:i+2], 16) for i in (0, 2, 4)]
                rgb = "".join(f"{round(c * factor + (255 * (1-factor) if tag == 'tint' else 0)):02X}"
                              for c in channels)
        return "#" + rgb
    return None


def direct_paint(node: ET.Element | None, palette: dict[str, str],
                 placeholder: str | None = None) -> str | None:
    """None = unspecified/inherit; NO_PAINT = explicitly absent;
    UNRESOLVED_PAINT = specified but not representable as a solid RGB."""
    if node is None:
        return None
    if first_child(node, "noFill") is not None:
        return NO_PAINT
    solid = first_child(node, "solidFill")
    if solid is not None:
        # A fully transparent solid paint is distinct from a failed lookup.
        alpha = 100000
        for transform in solid.iter():
            tag = local_name(transform.tag)
            if tag not in {"alpha", "alphaMod", "alphaOff"}:
                continue
            try:
                value = int(transform.get("val", "100000"))
            except ValueError:
                continue
            alpha = max(0, min(100000, value if tag == "alpha" else
                               alpha * value / 100000 if tag == "alphaMod" else alpha + value))
        if alpha == 0:
            return NO_PAINT
        return get_color(solid, palette, placeholder) or UNRESOLVED_PAINT
    if any(first_child(node, tag) is not None
           for tag in ("gradFill", "pattFill", "blipFill", "grpFill")):
        return UNRESOLVED_PAINT
    return None


def style_color(node: ET.Element | None, style: ET.Element | None, kind: str,
                palette: dict[str, str], fills: list[ET.Element],
                lines: list[ET.Element]) -> str:
    ref = first_child(style, {"fill": "fillRef", "line": "lnRef"}[kind])
    placeholder = get_color(ref, palette)
    # A direct shape paint always overrides the inherited style, even when
    # explicitly absent or unresolvable. Never substitute a different color.
    direct = direct_paint(node, palette, placeholder)
    if direct is not None:
        return direct
    if ref is None:
        return NO_PAINT if node is None or kind == "fill" else UNRESOLVED_PAINT
    try:
        idx = int(ref.get("idx", "0"))
    except ValueError:
        return UNRESOLVED_PAINT
    if idx == 0 or (kind == "fill" and idx == 1000):
        return NO_PAINT
    style_list = fills if kind == "fill" else lines
    if 0 < idx <= len(style_list):
        # The matrix entry decides the actual paint. lnRef color is only
        # the substitution for phClr, not an override of fixed RGB/noFill.
        inherited = direct_paint(style_list[idx - 1], palette, placeholder)
        if inherited is not None:
            return inherited
        return UNRESOLVED_PAINT
    # Legacy fill-only files may omit their style matrix. Preserve the
    # reference color for fills; a missing line style must not be guessed.
    return (placeholder or UNRESOLVED_PAINT) if kind == "fill" else UNRESOLVED_PAINT


def outline_width_px(outline: ET.Element | None, style: ET.Element | None,
                     lines: list[ET.Element]) -> float | None:
    """DrawingML line width in 96-DPI pixels, direct then theme reference."""
    value = outline.get("w") if outline is not None else None
    if value is None and style is not None:
        ref = first_child(style, "lnRef")
        try:
            index = int(ref.get("idx", "0")) if ref is not None else 0
            if 0 < index <= len(lines):
                value = lines[index - 1].get("w")
        except ValueError:
            pass
    try:
        return max(0, int(value)) / EMUS_PER_PIXEL if value is not None else None
    except ValueError:
        return None


def object_transform(node: ET.Element) -> ET.Element | None:
    """Only the top-level object's own transform, never a nested child's."""
    props = first_child(node, "spPr")
    if props is None:
        props = first_child(node, "grpSpPr")
    if local_name(node.tag) == "graphicFrame":
        return first_child(node, "xfrm")
    return first_child(props, "xfrm")


def emu_attribute(node: ET.Element | None, key: str, label: str) -> int:
    if node is None or key not in node.attrib:
        raise SpatialPptxError(f"missing {label}@{key}")
    try:
        return int(node.attrib[key])
    except ValueError as error:
        raise SpatialPptxError(f"invalid integer {label}@{key}: {node.attrib[key]!r}") from error


def rotation_degrees(node: ET.Element) -> float:
    xfrm = object_transform(node)
    try:
        return int(xfrm.get("rot", "0")) / 60000 if xfrm is not None else 0.0
    except ValueError as error:
        raise SpatialPptxError("invalid integer xfrm@rot") from error


def vertices_from_rect(rect: tuple[int, int, int, int], angle: float) -> list[dict[str, float]]:
    x1, y1, x2, y2 = rect
    cx, cy = (x1 + x2) / 2, (y1 + y2) / 2
    co, si = cos(radians(angle)), sin(radians(angle))
    result = []
    for x, y in ((x1, y1), (x2, y1), (x2, y2), (x1, y2)):
        result.append({
            "x": round((cx + (x - cx) * co - (y - cy) * si) / EMUS_PER_PIXEL, 3),
            "y": round((cy + (x - cx) * si + (y - cy) * co) / EMUS_PER_PIXEL, 3),
        })
    return result


def shape_kind(node: ET.Element) -> str:
    """Classify by DrawingML preset and textbox flag, then PowerPoint's object name."""
    non_visual = first_child(node, "nvSpPr")
    meta = first_child(non_visual, "cNvSpPr")
    if meta is not None and meta.get("txBox") in ("1", "true", "True"):
        return "textbox"
    props = first_child(node, "spPr")
    preset = first_child(props, "prstGeom")
    if preset is not None:
        value = preset.get("prst", "").lower()
        if value == "ellipse":
            return "ellipse"
        if value in ("rect", "roundrect", "round1samerect", "round2samerect"):
            return "rectangle"
    if first_child(props, "custGeom") is not None:
        return "other"
    label_node = find_descendant(node, "cNvPr")
    name = (label_node.get("name", "") if label_node is not None else "").strip().lower()
    if name.startswith(("文本框", "textbox")):
        return "textbox"
    if name.startswith(("椭圆", "ellipse", "oval")):
        return "ellipse"
    if name.startswith(("矩形", "rectangle")):
        return "rectangle"
    return "other"


def shape_alternative_text(node: ET.Element) -> dict[str, str]:
    """DrawingML Shape Format > Alt Text: cNvPr@descr/title, not visible txBody.

    PowerPoint may encode newline as _x000D_ inside OOXML attributes.
    """
    props = find_descendant(node, "cNvPr")
    def clean(raw: str) -> str:
        return re.sub(r"_x000[DaA]_", "\n", raw, flags=re.IGNORECASE).replace("\r\n", "\n").replace("\r", "\n").strip()
    return {
        "description": clean(props.get("descr", "") if props is not None else ""),
        "title": clean(props.get("title", "") if props is not None else ""),
    }


def workbook_signature(path: Path) -> tuple:
    info = path.stat()
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def shape_text(node: ET.Element) -> str:
    """Read visible shape text, preserving separate DrawingML paragraphs."""
    tx_body = first_child(node, "txBody")
    if tx_body is None:
        return ""
    paragraphs = []
    for paragraph in tx_body:
        if local_name(paragraph.tag) != "p":
            continue
        parts = [part.text or "" for part in paragraph.iter() if local_name(part.tag) == "t"]
        line = "".join(parts).strip()
        if line:
            paragraphs.append(line)
    return "\n".join(paragraphs)


def theme_text_fonts(z: ZipFile, theme: str) -> dict[str, dict[str, str]]:
    """Resolve DrawingML major/minor Latin and East Asian theme typefaces."""
    fonts = {
        "major": {"latin": "Calibri", "ea": "Microsoft YaHei"},
        "minor": {"latin": "Calibri", "ea": "Microsoft YaHei"},
    }
    if theme not in z.namelist():
        return fonts
    root = ET.fromstring(z.read(theme))
    scheme = find_descendant(root, "fontScheme")
    for key, tag in (("major", "majorFont"), ("minor", "minorFont")):
        family = first_child(scheme, tag)
        for role in ("latin", "ea"):
            entry = first_child(family, role)
            if entry is not None and entry.get("typeface"):
                fonts[key][role] = entry.attrib["typeface"]
    return fonts


def text_property_style(node: ET.Element | None, inherited: dict,
                        palette: dict[str, str], fonts: dict) -> dict:
    """Read DrawingML rPr/defRPr, keeping inherited defaults for omitted tags."""
    result = inherited.copy()
    if node is None:
        return result
    if node.get("sz"):
        try:
            size = int(node.attrib["sz"]) / 100
            if 0 < size <= 500:
                result["font_size_pt"] = size
        except ValueError:
            pass
    for tag, field in (("b", "bold"), ("i", "italic")):
        if tag in node.attrib:
            result[field] = node.attrib[tag] in ("1", "true", "on")
    for tag, field in (("latin", "font_family"), ("ea", "east_asian_font")):
        font = first_child(node, tag)
        if font is not None and font.get("typeface"):
            result[field] = font.attrib["typeface"]
    direct = get_color(first_child(node, "solidFill"), palette)
    if direct:
        result["color"] = direct
    return result


def textbox_text_layout(node: ET.Element, palette: dict[str, str],
                        theme_fonts: dict[str, dict[str, str]]) -> dict:
    """Text runs with per-run formatting and textbox-local insets/alignment.

    Coordinates are reference pixels (96 DPI). The JS renderer paints these
    in a transparent texture mapped onto the same PPTX rectangle as the box.
    """
    body = first_child(node, "txBody")
    body_pr = first_child(body, "bodyPr")
    style = first_child(node, "style")
    font_ref = first_child(style, "fontRef")
    family_key = font_ref.get("idx", "minor") if font_ref is not None else "minor"
    theme_family = theme_fonts.get(family_key, theme_fonts["minor"])
    defaults = {
        "font_family": theme_family["latin"],
        "east_asian_font": theme_family["ea"],
        "font_size_pt": 11.0,
        "color": get_color(font_ref, palette) or "#000000",
        "bold": False,
        "italic": False,
    }
    insets = {}
    for label, attr, fallback in (
        ("left", "lIns", 91440), ("right", "rIns", 91440),
        ("top", "tIns", 45720), ("bottom", "bIns", 45720),
    ):
        try:
            inset = int(body_pr.get(attr, str(fallback))) if body_pr is not None else fallback
        except ValueError:
            inset = fallback
        insets[label] = max(0, inset) / EMUS_PER_PIXEL
    anchor = body_pr.get("anchor", "t") if body_pr is not None else "t"
    vertical = {"ctr": "middle", "b": "bottom"}.get(anchor, "top")
    paragraphs = []
    if body is not None:
        for paragraph in body:
            if local_name(paragraph.tag) != "p":
                continue
            p_pr = first_child(paragraph, "pPr")
            p_defaults = text_property_style(first_child(p_pr, "defRPr"), defaults,
                                             palette, theme_fonts)
            alignment = (p_pr.get("algn", "l") if p_pr is not None else "l")
            alignment = {"ctr": "center", "r": "right"}.get(alignment, "left")
            runs = []
            for item in paragraph:
                tag = local_name(item.tag)
                if tag in ("r", "fld"):
                    content = first_child(item, "t")
                    if content is not None and content.text:
                        run = text_property_style(first_child(item, "rPr"), p_defaults,
                                                  palette, theme_fonts)
                        run["text"] = content.text
                        runs.append(run)
                elif tag == "br":
                    run = p_defaults.copy()
                    run["text"] = "\n"
                    runs.append(run)
            if not runs:
                text = "".join(x.text or "" for x in paragraph.iter()
                               if local_name(x.tag) == "t")
                if text:
                    run = text_property_style(first_child(paragraph, "endParaRPr"),
                                              p_defaults, palette, theme_fonts)
                    run["text"] = text
                    runs.append(run)
            paragraphs.append({"align": alignment, "runs": runs})
    return {"anchor": vertical, "insets_px": insets, "paragraphs": paragraphs}



def drawing_object(element, palette, fills, lines, theme_fonts, size=None):
    """A master background fill spans the slide. Pictures use their own transform."""
    tag = local_name(element.tag)
    nv = find_descendant(element, "cNvPr")
    name = nv.get("name", "未命名对象") if nv is not None else "Background"
    kind = "image" if tag in ("pic", "bg") else "shape"
    angle = rotation_degrees(element)
    if tag == "bg":
        x = y = 0
        width, height = size
    else:
        transform = object_transform(element)
        off, ext = first_child(transform, "off"), first_child(transform, "ext")
        x = emu_attribute(off, "x", name)
        y = emu_attribute(off, "y", name)
        width = emu_attribute(ext, "cx", name)
        height = emu_attribute(ext, "cy", name)
    if width <= 0 or height <= 0:
        raise SpatialPptxError(f"{name}: invalid dimensions")
    rect = x, y, x + width, y + height
    x1, y1, x2, y2 = rect
    obj = {
        "type": kind,
        "name": name,
        "geometry_source": "slide size" if tag == "bg" else "xfrm",
        "bounds_emu": {"x": x1, "y": y1, "width": x2 - x1, "height": y2 - y1},
        "width_px": round((x2 - x1) / EMUS_PER_PIXEL, 3),
        "height_px": round((y2 - y1) / EMUS_PER_PIXEL, 3),
        "rotation_degrees": angle,
        "vertices_px": vertices_from_rect(rect, angle),
    }

    if kind == "image":
        crop = find_descendant(element, "srcRect")
        obj["picture_crop"] = {k: crop.get(k, "0") if crop is not None else "0"
                               for k in ("l", "t", "r", "b")}
    if kind == "shape":
        obj["shape_kind"] = shape_kind(element) if tag == "sp" else "other"
        obj["text"] = shape_text(element)
        if obj["shape_kind"] != "ellipse":
            obj["alt_text"] = shape_alternative_text(element)
        if obj["shape_kind"] == "textbox":
            obj["text_layout"] = textbox_text_layout(
                element, palette, theme_fonts or {
                    "major": {"latin": "Calibri", "ea": "Microsoft YaHei"},
                    "minor": {"latin": "Calibri", "ea": "Microsoft YaHei"},
                })
        props = first_child(element, "spPr")
        if props is None:
            props = first_child(element, "grpSpPr")
        outline = first_child(props, "ln")
        style = first_child(element, "style")
        obj["outline_width_px"] = outline_width_px(outline, style, lines)
        obj["colors"] = {
            "fill": style_color(props, style, "fill", palette, fills, lines),
            "outline": style_color(outline, style, "line", palette, fills, lines),
        }
        obj["outline_status"] = (
            "none" if obj["colors"]["outline"] == NO_PAINT else
            "unresolved" if obj["colors"]["outline"] == UNRESOLVED_PAINT else
            "color"
        )
    return obj


def related(z, source, kind, rid=None):
    matches = [target for key, (rel_type, target) in relationships(z, source).items()
               if rel_type.endswith("/" + kind) and (rid is None or rid == key)]
    if len(matches) != 1:
        raise SpatialPptxError(f"{source}: expected one {kind} relationship ({rid})")
    return resolve_part(source, matches[0])


def parse_slide(z, part, index, size):
    layout = related(z, part, "slideLayout")
    master = related(z, layout, "slideMaster")
    roots = {p: ET.fromstring(z.read(p)) for p in (master, layout, part)}
    theme = next((resolve_part(master, target) for kind, target in relationships(z, master).values()
                  if kind.endswith("/theme")), "ppt/theme/theme1.xml")
    palette, fills, lines = parse_theme(z, theme)
    fonts = theme_text_fonts(z, theme)
    palette = mapped_theme_palette(palette, first_child(roots[master], "clrMap"))
    pictures = []
    background = None
    for source in (master, layout, part):
        root = roots[source]
        content = first_child(root, "cSld")
        if content is None:
            raise SpatialPptxError(f"{source}: missing cSld")
        override = first_child(first_child(root, "clrMapOvr"), "overrideClrMapping")
        if override is not None:
            palette = mapped_theme_palette(palette, override)
        if root.get("showMasterSp") in ("0", "false"):
            pictures.clear()
        if source != part:
            bg = first_child(content, "bg")
            if bg is not None:
                background = (source, bg) if find_descendant(bg, "blip") is not None else None
            pictures.extend((source, node) for node in content.iter() if local_name(node.tag) == "pic")
    if background:
        pictures.append(background)
    if len(pictures) != 1:
        raise SpatialPptxError(f"{part}: expected exactly 1 master image, found {len(pictures)}")
    source, picture = pictures[0]
    blip = find_descendant(picture, "blip")
    rid = next((v for k, v in blip.attrib.items() if local_name(k) == "embed"), "") if blip is not None else ""
    image = related(z, source, "image", rid)
    if not image.startswith("ppt/media/") or image not in z.namelist():
        raise SpatialPptxError(f"{source}: missing embedded image {image}")
    obj = drawing_object(picture, palette, fills, lines, fonts, size)
    obj["image_part"] = image
    objects = [obj]
    tree = first_child(content, "spTree")
    if tree is None:
        raise SpatialPptxError(f"{part}: missing spTree")
    for node in tree:
        if local_name(node.tag) not in ("sp", "cxnSp", "grpSp", "graphicFrame"):
            continue
        if object_transform(node) is None and find_descendant(node, "ph") is not None:
            continue
        objects.append(drawing_object(node, palette, fills, lines, fonts))
    return {"sheet": content.get("name") or ("Fab", "Subfab")[index], "objects": objects}


def parse_pptx(path: Path | str) -> list[dict]:
    presentation = "ppt/presentation.xml"
    try:
        with ZipFile(path) as z:
            root = ET.fromstring(z.read(presentation))
            ids = first_child(root, "sldIdLst")
            slides = [] if ids is None else [n for n in ids if local_name(n.tag) == "sldId"]
            if len(slides) != 2:
                raise SpatialPptxError(f"PPTX must contain exactly 2 slides, found {len(slides)}")
            size = tuple(emu_attribute(first_child(root, "sldSz"), k, "sldSz") for k in ("cx", "cy"))
            result = []
            for index, slide in enumerate(slides):
                rid = next((v for k, v in slide.attrib.items() if k.endswith("}id")), "")
                result.append(parse_slide(z, related(z, presentation, "slide", rid), index, size))
            return result
    except (BadZipFile, ET.ParseError, KeyError) as error:
        raise SpatialPptxError(f"Invalid PPTX: {error}") from error


def select_assets_pptx(directory: Path | str) -> Path:
    directory = Path(directory)
    candidates = sorted(
        (p for p in directory.iterdir() if p.is_file() and p.suffix.lower() == ".pptx"
         and not p.name.startswith(("~$", ".", ".~"))),
        key=lambda p: p.name.casefold(),
    ) if directory.is_dir() else []
    if len(candidates) != 1:
        raise SpatialPptxError(
            f"assets/ expected one PPTX, found {len(candidates)} ({', '.join(p.name for p in candidates)}); "
            "keep exactly one .pptx file."
        )
    return candidates[0]


def validate_two_layer_workbook(sheets: list[dict]) -> None:
    """CAD requires exactly two slides and exactly one image on each."""
    if len(sheets) != 2:
        raise SpatialPptxError(
            f"PPTX must contain exactly 2 slides (Fab and Subfab); found {len(sheets)}."
        )
    for sheet in sheets:
        images = [obj for obj in sheet["objects"] if obj["type"] == "image"]
        if len(images) != 1:
            raise SpatialPptxError(
                f"Slide '{sheet['sheet']}' must contain exactly 1 image; "
                f"found {len(images)}."
            )


def format_spatial_report(workbook: Path | None, sheets: list[dict]) -> str:
    if workbook is None:
        return "[PPTX] assets/ 中未发现 .pptx 文件，跳过空间坐标解析。"
    lines = [
        f"[PPTX] 读取: {workbook}",
        "[坐标系] 每页幻灯片左上角为 (0, 0)；X 向右，Y 向下；单位: px (96 DPI 参考像素)",
    ]
    for sheet in sheets:
        images = sum(obj["type"] == "image" for obj in sheet["objects"])
        lines.append(f"[Slide: {sheet['sheet']}] 图片 {images}，形状 {len(sheet['objects']) - images}")
        for obj in sheet["objects"]:
            lines.append(
                f"  {obj['type'].upper()}: {obj['name']}  "
                f"宽={obj['width_px']:.3f}px 高={obj['height_px']:.3f}px"
            )
            if obj["type"] == "image" and "picture_crop" in obj:
                crop = obj["picture_crop"]
                lines.append("    图片裁剪 srcRect: " + " ".join(
                    f"{key}={value}" for key, value in crop.items()))
            for title, point in zip(("左上", "右上", "右下", "左下"), obj["vertices_px"]):
                lines.append(f"    {title}: ({point['x']:.3f}, {point['y']:.3f}) px")
            if obj["rotation_degrees"]:
                lines.append(
                    f"    旋转: {obj['rotation_degrees']:.3f}°"
                    "（顶点已旋转，宽高是未旋转包围框）"
                )
            if obj["type"] == "shape":
                if obj.get("text"):
                    lines.append("    文字: " + obj["text"].replace("\n", " / "))
                alt = obj.get("alt_text", {})
                if alt.get("title") or alt.get("description"):
                    parts = []
                    if alt.get("title"):
                        parts.append("[标题: " + alt["title"].replace("\n", " / ") + "]")
                    if alt.get("description"):
                        parts.append(alt["description"].replace("\n", " / "))
                    lines.append("    替换文字: " + " ".join(parts))
                colors = obj["colors"]
                lines.append(
                    f"    颜色: 背景={colors['fill']} "
                    f"轮廓={colors['outline']}"
                )
    return "\n".join(lines)


# CAD geometry validation
EMU_PER_PX = 9525
TOLERANCE = 1e-9


@dataclass(frozen=True)
class Rectangle:
    label: str
    cx: float
    cy: float
    half_width: float
    half_height: float
    angle: float

    @classmethod
    def from_object(cls, obj: dict) -> "Rectangle":
        bounds = obj["bounds_emu"]
        x, y = bounds["x"] / EMU_PER_PX, -bounds["y"] / EMU_PER_PX
        width = bounds["width"] / EMU_PER_PX
        height = bounds["height"] / EMU_PER_PX
        return cls(
            label=obj.get("text") or obj.get("name") or "矩形",
            cx=x + width / 2, cy=y - height / 2,
            half_width=width / 2, half_height=height / 2,
            angle=-radians(obj.get("rotation_degrees", 0)),
        )

    def axes(self) -> tuple[tuple[float, float], tuple[float, float]]:
        co, si = cos(self.angle), sin(self.angle)
        return (co, si), (-si, co)

    def to_local(self, x: float, y: float) -> tuple[float, float]:
        dx, dy = x - self.cx, y - self.cy
        return (dx * cos(self.angle) + dy * sin(self.angle),
                -dx * sin(self.angle) + dy * cos(self.angle))


def rectangles_overlap(a: Rectangle, b: Rectangle) -> bool:
    """Separating axis test: positive area overlap, not mere edge contact."""
    for axis in (*a.axes(), *b.axes()):
        x, y = axis
        center_gap = abs((a.cx - b.cx) * x + (a.cy - b.cy) * y)
        aa, ab = a.axes()
        ba, bb = b.axes()
        reach_a = a.half_width * abs(aa[0] * x + aa[1] * y) + a.half_height * abs(ab[0] * x + ab[1] * y)
        reach_b = b.half_width * abs(ba[0] * x + ba[1] * y) + b.half_height * abs(bb[0] * x + bb[1] * y)
        if center_gap >= reach_a + reach_b - TOLERANCE:
            return False
    return True


def ellipse_relation(ellipse: dict, rectangle: Rectangle) -> str:
    """Exact inside/partial/outside, matching the Three.js analytic test."""
    shape = Rectangle.from_object(ellipse)
    rx, ry = shape.half_width, shape.half_height
    if rx <= 0 or ry <= 0:
        raise ValueError("Invalid ellipse semiaxes")
    x, y = rectangle.to_local(shape.cx, shape.cy)
    angle = shape.angle - rectangle.angle
    c, s = cos(angle), sin(angle)
    hw, hh = rectangle.half_width, rectangle.half_height
    ex, ey = hypot(rx*c, ry*s), hypot(rx*s, ry*c)
    if abs(x)+ex <= hw*(1+TOLERANCE) and abs(y)+ey <= hh*(1+TOLERANCE):
        return "inside"
    if abs(x) <= hw and abs(y) <= hh:
        return "partial"
    # Rotate and scale the rectangle into unit-circle space. Test the
    # closest point on each edge; a contained center was handled above.
    corners = [((c*(px-x)+s*(py-y))/rx, (-s*(px-x)+c*(py-y))/ry)
               for px, py in ((-hw,-hh),(hw,-hh),(hw,hh),(-hw,hh))]
    for i, (ax, ay) in enumerate(corners):
        bx, by = corners[(i+1) % 4]
        dx, dy = bx-ax, by-ay
        length2 = dx*dx+dy*dy
        t = max(0, min(1, -(ax*dx+ay*dy)/length2)) if length2 > 0 else 0
        if hypot(ax+t*dx, ay+t*dy) <= 1+TOLERANCE:
            return "partial"
    return "outside"


def intersecting_rectangles(objects: list[dict], circle: dict) -> list[dict]:
    """Shared selection for validation and catalog, including tangency."""
    return [obj for obj in objects
            if obj.get("type") == "shape" and obj.get("shape_kind") == "rectangle"
            and ellipse_relation(circle, Rectangle.from_object(obj)) != "outside"]


def validate_sheet_collisions(sheet: dict, error_type=ValueError) -> None:
    """Refuse overlapping rectangles or ellipses meeting multiple rectangles."""
    shapes = sheet["objects"]
    rectangles = [
        Rectangle.from_object(obj) for obj in shapes
        if obj.get("type") == "shape" and obj.get("shape_kind") == "rectangle"
    ]
    for i, a in enumerate(rectangles):
        for b in rectangles[i + 1:]:
            if rectangles_overlap(a, b):
                raise error_type(
                    f"Slide '{sheet['sheet']}': overlapping rectangles "
                    f"'{a.label}' and '{b.label}' (positive XY overlap)"
                )
    for circle in shapes:
        if circle.get("type") != "shape" or circle.get("shape_kind") != "ellipse":
            continue
        matches = [Rectangle.from_object(obj).label
                   for obj in intersecting_rectangles(shapes, circle)]
        if len(matches) >= 2:
            raise error_type(
                f"Slide '{sheet['sheet']}': ellipse "
                f"'{circle.get('text') or circle.get('name') or '椭圆'}' "
                f"intersects {len(matches)} rectangles ({', '.join(matches)})"
            )


# Browser manifest and embedded images
SUPPORTED_IMAGE_TYPES = {
    ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
    ".gif": "image/gif", ".webp": "image/webp", ".bmp": "image/bmp",
}
MAX_EMBEDDED_IMAGE_BYTES = 64 * 1024 * 1024
REFERENCE_SVGS = (
    ("psd", "PSD_base.svg"),
    ("octave", "1-3-Octave_base.svg"),
)


def build_cad_manifest(workbook: Path | None, sheets: list[dict],
                       asset_dir: Path) -> dict:
    """Public geometry only; avoid exposing local file paths or embedded bytes."""
    manifest = {
        "workbook": workbook.name if workbook else None,
        "layers": [],
        "reference_svgs": {
            key: {
                "available": (asset_dir / filename).is_file(),
                "url": f"/viewer/assets/{filename}",
            }
            for key, filename in REFERENCE_SVGS
        },
    }
    for layer_index, title in enumerate(("Fab", "Subfab")):
        source = sheets[layer_index] if layer_index < len(sheets) else None
        layer = {
            "title": title,
            "sheet": source["sheet"] if source else None,
            "available": source is not None,
            "objects": [],
            "image_origin_emu": None,
        }
        if source:
            images = [item for item in source["objects"] if item["type"] == "image"]
            if len(images) != 1:
                raise ValueError(
                    f"Slide {source['sheet']} needs exactly one image for CAD alignment"
                )
            image_rect = images[0]["bounds_emu"]
            ox, oy = image_rect["x"], image_rect["y"]
            layer["image_origin_emu"] = {"x": ox, "y": oy}
            for object_index, item in enumerate(source["objects"]):
                obj = {key: deepcopy(value) for key, value in item.items()
                       if key != "image_part"}
                # Use EACH sheet's picture top-left as (0, 0) for the shared
                # Fab/Subfab camera. Keep original coordinates in parser output.
                obj["bounds_emu"]["x"] -= ox
                obj["bounds_emu"]["y"] -= oy
                obj["vertices_px"] = [
                    {
                        "x": round(point["x"] - ox / 9525, 3),
                        "y": round(point["y"] - oy / 9525, 3),
                    }
                    for point in obj["vertices_px"]
                ]
                if (item.get("type") == "image" and item.get("image_part")
                        and Path(item["image_part"]).suffix.lower() in SUPPORTED_IMAGE_TYPES):
                    obj["image_url"] = f"/viewer/cad-image/{layer_index}/{object_index}"
                layer["objects"].append(obj)
        manifest["layers"].append(layer)
    return manifest


def extract_embedded_image(workbook: Path | None, sheets: list[dict],
                           layer_index: int, object_index: int) -> tuple[bytes, str]:
    """Read a single known image part, with bounds/type/size checks."""
    if workbook is None or layer_index not in (0, 1) or layer_index >= len(sheets):
        raise ValueError("Unknown CAD layer")
    objects = sheets[layer_index]["objects"]
    if object_index < 0 or object_index >= len(objects):
        raise ValueError("Unknown CAD object")
    obj = objects[object_index]
    if obj.get("type") != "image" or not obj.get("image_part"):
        raise ValueError("CAD object does not contain an embedded image")
    part = obj["image_part"]
    content_type = SUPPORTED_IMAGE_TYPES.get(Path(part).suffix.lower())
    if content_type is None or not part.startswith("ppt/media/"):
        raise ValueError("Unsupported embedded drawing format")
    with ZipFile(workbook) as package:
        info = package.getinfo(part)
        if info.file_size > MAX_EMBEDDED_IMAGE_BYTES:
            raise ValueError("Embedded image exceeds the 64 MiB safety limit")
        data = package.read(info)
    if len(data) > MAX_EMBEDDED_IMAGE_BYTES:
        raise ValueError("Embedded image exceeds the 64 MiB safety limit")
    return data, content_type


# SVG pairs and downloadable CSV files
TIMESTAMP = re.compile(r"_(\d{14})_")
CSV_TIMESTAMP = re.compile(r"(?<![0-9])[0-9]{14}(?![0-9])")


def csv_time_rank(filename: str, date: str) -> float | None:
    """Exact time first; otherwise strictly earlier by less than 60 seconds."""
    try:
        selected = datetime.strptime(date, "%Y%m%d%H%M%S")
    except ValueError:
        return None
    matches = []
    for token in CSV_TIMESTAMP.findall(filename):
        try:
            candidate = datetime.strptime(token, "%Y%m%d%H%M%S")
        except ValueError:
            continue
        delta = (selected - candidate).total_seconds()
        if 0 <= delta < 60:
            matches.append(delta)
    return min(matches, default=None)


# Match a standalone PSD marker, never a substring of the equipment name.
PSD_TOKEN = re.compile(r"(?<![A-Za-z0-9])PSD(?![A-Za-z0-9])", re.IGNORECASE)


def csv_companion_key(filename: str, *, psd: bool = False) -> str | None:
    """Ignore only independent 14-digit timestamps; retain all other text."""
    key = CSV_TIMESTAMP.sub("", filename)
    if psd:
        key, count = PSD_TOKEN.subn("Time", key)
        if count != 1:
            return None
    return key.casefold()


def select_csv_files(ranked: list[tuple[float, Path]], axis: str) -> list[Path]:
    """Keep all exact matches and at most one verified earlier Time companion."""
    eligible = [(delta, p) for delta, p in ranked
                if axis in [m.group(1).upper() for m in AXIS.finditer(p.name)]]
    exact = [p for delta, p in eligible if delta == 0]
    expected = {key for p in exact
                if (key := csv_companion_key(p.name, psd=True)) is not None}
    # ranked is already ordered by delta, then filename. No exact PSD
    # reference means no earlier companion can be safely selected.
    earlier = next((p for delta, p in eligible if delta > 0
                    and csv_companion_key(p.name) in expected), None)
    return exact + ([earlier] if earlier is not None else [])


AXIS = re.compile(r"(?:^|[_-])\+([XYZ])(?=[_.-])", re.IGNORECASE)
PSD_SUFFIX = re.compile(r"_PSD\.svg$", re.IGNORECASE)
OCTAVE_SUFFIX = re.compile(r"_1-3-Octave\.svg$", re.IGNORECASE)


def svg_directory(asset_dir: Path, name: str) -> Path | None:
    """No traversal, symlink escape, drive separator, or reserved path."""
    if not name or name in {".", ".."} or any(c in name for c in ("/", "\\", ":", "\x00")):
        return None
    base = asset_dir.resolve()
    target = asset_dir / name
    if not target.is_dir() or target.is_symlink() or not target.resolve().is_relative_to(base):
        return None
    return target


def enclosing_textbox(objects: list[dict], ellipse: dict) -> dict | None:
    """Smallest textbox fully containing the ellipse."""
    found = []
    for obj in objects:
        if obj.get("type") != "shape" or obj.get("shape_kind") != "textbox":
            continue
        box = Rectangle.from_object(obj)
        if ellipse_relation(ellipse, box) == "inside":
            found.append(obj)
    return min(found, key=lambda o: o["bounds_emu"]["width"] * o["bounds_emu"]["height"],
               default=None)


def enclosing_rectangle(objects: list[dict], ellipse: dict) -> dict | None:
    """Any contact (inside, partial, tangency) qualifies as rectangle search."""
    found = intersecting_rectangles(objects, ellipse)
    if len(found) > 1:
        raise ValueError("CAD ellipse intersects multiple rectangles")
    return found[0] if found else None


def name_matches(candidate: str, identifier: str) -> bool:
    """Literal rectangle name match with filename-token boundaries."""
    if not identifier:
        return False
    match = re.search(r"(?<![A-Za-z0-9])" + re.escape(identifier) + r"(?![A-Za-z0-9])",
                      candidate, re.IGNORECASE)
    return match is not None


def build_ellipse_svg_catalog(asset_dir: Path, sheets: list[dict],
                              layer_index: int, object_index: int, cache=None, *, include_csv=True) -> dict:
    """Return dated menu and optional paired PSD/octave links for one ellipse."""
    if layer_index not in (0, 1) or layer_index >= len(sheets):
        raise ValueError("Unknown CAD layer")
    objects = sheets[layer_index]["objects"]
    if object_index < 0 or object_index >= len(objects):
        raise ValueError("Unknown CAD shape")
    ellipse = objects[object_index]
    if ellipse.get("type") != "shape" or ellipse.get("shape_kind") != "ellipse":
        raise ValueError("CAD object is not an ellipse")
    textbox = enclosing_textbox(objects, ellipse)
    rectangle = enclosing_rectangle(objects, ellipse)
    label = lambda obj: ((obj.get("text") or obj.get("name") or "").strip()
                         if obj is not None else "")
    visible = lambda obj: ((obj.get("text") or "").strip() if obj is not None else "")
    folder_name = label(textbox)
    rectangle_name = label(rectangle)
    ellipse_name = label(ellipse)
    identifier = rectangle_name if rectangle is not None else ellipse_name
    # Outside any rectangle, match the PARENT TEXTBOX's name in the
    # filename, but still show the selected sensor name in the legend.
    search_identifier = visible(rectangle) if rectangle is not None else folder_name
    root = svg_directory(asset_dir, folder_name)
    result = {
        "folder": folder_name,
        "sheet": sheets[layer_index]["sheet"],
        "rectangle": rectangle_name,
        "ellipse": ellipse_name,
        "identifier": identifier,
        "search_identifier": search_identifier,
        "target_kind": "rectangle" if rectangle is not None else "ellipse",
        "dates": [],
        "pairs": {},
        "csv_files": {},
    }
    if root is None or not search_identifier:
        return result

    lookup = (root, search_identifier, include_csv)
    if cache is not None and lookup in cache:
        return result | cache[lookup]
    entries = sorted(
        (p for p in root.iterdir() if p.is_file() and not p.is_symlink()
         and p.suffix.lower() == ".svg"),
        key=lambda p: p.name.casefold()
    )
    csv_entries = sorted(
        (p for p in root.iterdir() if p.is_file() and not p.is_symlink()
         and p.suffix.lower() == ".csv" and name_matches(p.name, search_identifier)),
        key=lambda p: (p.name.casefold(), p.name),
    ) if include_csv else []
    # Index each SVG once. Keep the first matching file in sorted order.
    by_date = {}
    for file in entries:
        if not name_matches(file.name, search_identifier):
            continue
        kind = ("psd" if PSD_SUFFIX.search(file.name)
                else "octave" if OCTAVE_SUFFIX.search(file.name) else None)
        for match in TIMESTAMP.finditer(file.name):
            candidates = by_date.setdefault(match.group(1), {})
            if kind:
                for axis in AXIS.finditer(file.name):
                    pair = candidates.setdefault(axis.group(1).upper(), {})
                    pair.setdefault(kind, "/viewer/assets/" + quote(folder_name, safe="")
                                    + "/" + quote(file.name, safe=""))
    result["dates"] = sorted(by_date)
    for date in result["dates"]:
        axes = {axis: by_date[date][axis] for axis in "XYZ"
                if len(by_date[date].get(axis, {})) == 2}
        result["pairs"][date] = axes
        if not include_csv:
            continue
        ranked = [(rank, p) for p in csv_entries
                  if (rank := csv_time_rank(p.name, date)) is not None]
        ranked.sort(key=lambda entry: (entry[0], entry[1].name.casefold(), entry[1].name))
        result["csv_files"][date] = {
            axis: [{"name": p.name, "url": "/viewer/assets/" + quote(folder_name, safe="")
                    + "/" + quote(p.name, safe="")}
                   for p in select_csv_files(ranked, axis)]
            for axis in axes
        }
    if cache is not None:
        cache[lookup] = {k: result[k] for k in ("dates", "pairs", "csv_files")}
    return result


# XLSX notes
def valid_key(folder, stamp):
    if not isinstance(folder, str) or not folder.strip() or folder in (".", ".."):
        return False
    if re.search(r"[\\/:\x00-\x1f]", folder) or not re.fullmatch("[0-9]{14}", stamp):
        return False
    try:
        datetime.strptime(stamp, "%Y%m%d%H%M%S")
        return True
    except ValueError:
        return False


def catalog_keys(catalog):
    folder = catalog["folder"]
    return {(folder, stamp) for stamp, axes in catalog["pairs"].items()
            if axes and valid_key(folder, stamp)}


def sync_notes(path: Path, keys):
    """Validate before writing. Avoid replacing unrelated or concurrently edited files."""
    from openpyxl import Workbook, load_workbook

    if path.is_symlink():
        raise ValueError("Unexpected notes symlink")
    original = path.read_bytes() if path.exists() else None
    book = Workbook() if original is None else load_workbook(BytesIO(original))
    try:
        if len(book.sheetnames) != 1:
            raise ValueError("Expected one notes sheet")
        sheet = book.active
        if original is None:
            sheet.title = "测试备注"
            for col, width in zip("ABC", (25, 20, 65)):
                sheet.column_dimensions[col].width = width
        if sheet.max_column > 3 or sheet.merged_cells.ranges:
            raise ValueError("Expected three notes columns")
        rows = {}
        for number, cells in enumerate(sheet.iter_rows(max_col=3), 1):
            folder, stamp, note = [c.value for c in cells]
            if folder is None and stamp is None and note is None:
                continue
            if number == 1 and (folder, stamp, note) == ("文本框", "时间", "备注"):
                continue
            key = folder, str(stamp)
            if (not valid_key(*key) or key in rows or
                    any(c.data_type in ("f", "e") for c in cells)):
                raise ValueError(f"Invalid or duplicate notes row {number}")
            rows[key] = "" if note is None else str(note)
        missing = sorted(set(keys) - rows.keys())
        if not missing and original is not None:
            return rows
        for key in missing:
            if not valid_key(*key):
                raise ValueError("Invalid test key")
            row = 1 if not rows and sheet["A1"].value is None else sheet.max_row + 1
            for col, value in enumerate((*key, ""), 1):
                cell = sheet.cell(row, col, value)
                cell.data_type = "s"
                cell.number_format = "@"
            rows[key] = ""
        with NamedTemporaryFile(dir=path.parent, suffix=".tmp", delete=False) as tmp:
            staging = Path(tmp.name)
        try:
            book.save(staging)
            if (path.exists() and original is None) or (original is not None and path.read_bytes() != original):
                raise OSError("Notes changed during synchronization")
            staging.replace(path)
        finally:
            staging.unlink(missing_ok=True)
        return rows
    finally:
        book.close()


def discover_keys(asset_dir, sheets):
    keys, cache = set(), {}
    for i, sheet in enumerate(sheets):
        for j, obj in enumerate(sheet["objects"]):
            if obj.get("shape_kind") == "ellipse":
                catalog = build_ellipse_svg_catalog(asset_dir, sheets, i, j, cache, include_csv=False)
                keys.update(catalog_keys(catalog))
    return keys


def refresh_notes(state, asset_dir, *, rescan=False, catalog=None):
    """Track the two files independently. Preserve last good notes during Excel saves."""
    deck = state["workbook"]
    path = deck.with_suffix(".xlsx")
    if rescan:
        state["notes_dirty"] = True
    try:
        if state.get("notes_dirty"):
            state["note_keys"] = discover_keys(asset_dir, state["sheets"])
            state["notes_dirty"] = False
            state.pop("notes_signature", None)
        keys = state.setdefault("note_keys", set())
        if catalog is not None:
            new = catalog_keys(catalog) - keys
            if new:
                keys.update(new)
                state.pop("notes_signature", None)
        signature = workbook_signature(path) if path.exists() else None
        if signature is None or signature != state.get("notes_signature") or state.get("notes_warning"):
            if workbook_signature(deck) != state["signature"]:
                return
            rows = sync_notes(path, keys)
            if rows != state.get("notes"):
                state["notes_revision"] = state.get("notes_revision", 0) + 1
                state["notes"] = rows
            state["notes_signature"] = workbook_signature(path)
            state["notes_warning"] = None
    except Exception as error:
        warning = f"[XLSX] {path.name}: {error}"
        if warning != state.get("notes_warning"):
            print(warning, file=sys.stderr, flush=True)
        state["notes_warning"] = warning


def annotate_catalog(state, asset_dir, catalog):
    refresh_notes(state, asset_dir, catalog=catalog)
    rows = state.get("notes", {})
    catalog["time_descriptions"] = {key[1]: rows[key] for key in catalog_keys(catalog)
                                    if rows.get(key)}
    catalog["notes_revision"] = state.get("notes_revision", 0)


# Tornado viewer
class NoCacheIndexHandler(StaticFileHandler):
    """Ensure old HTML containing references to obsolete assets is not reused."""

    def get_cache_time(self, path, modified, mime_type):
        return 0

    def set_extra_headers(self, path):
        # Windows may map .mjs to text/plain. ES module scripts require a
        # JavaScript MIME type regardless of the host's MIME registry.
        if str(path).lower().endswith((".js", ".mjs")):
            self.set_header("Content-Type", "text/javascript; charset=utf-8")
        self.set_header("Cache-Control", "no-store, no-cache, must-revalidate, max-age=0")
        self.set_header("Pragma", "no-cache")
        self.set_header("Expires", "0")
        self.set_header("X-App-Revision", BUILD_REVISION)


def build_workbook_snapshot(workbook, sheets, asset_dir, signature):
    """Create a coherent cache generation, including image bytes for fallback."""
    manifest = build_cad_manifest(workbook, sheets, asset_dir)
    images = {}
    for i, sheet in enumerate(sheets):
        for j, obj in enumerate(sheet["objects"]):
            if obj.get("type") == "image" and obj.get("image_part"):
                images[i, j] = extract_embedded_image(workbook, sheets, i, j)
    if workbook is not None and workbook_signature(workbook) != signature:
        raise OSError("Workbook changed while building snapshot")
    return {"workbook": workbook, "sheets": sheets, "manifest": manifest,
            "signature": signature, "images": images}


def reload_workbook_if_changed(state, asset_dir):
    """Refresh only on a changed signature; publish only a complete snapshot.

    Retain the last successful generation on parse/validation/read failure.
    The existing server and its port stay alive.
    """
    path = state["workbook"]
    if path is None:
        return None
    try:
        signature = workbook_signature(path)
        if signature == state.get("signature"):
            return None
        sheets = parse_pptx(path)
        validate_two_layer_workbook(sheets)
        for sheet in sheets:
            validate_sheet_collisions(sheet, error_type=SpatialPptxError)
        snapshot = build_workbook_snapshot(path, sheets, asset_dir, signature)
    except (OSError, ValueError, SpatialPptxError, KeyError) as error:
        return f"演示文稿暂无法重新加载，已保留上次有效数据：{error}"
    changed = (snapshot["sheets"] != state["sheets"] or
               snapshot["images"] != state.get("images", {}))
    content_changed = changed or snapshot["manifest"] != state["manifest"]
    state.update(snapshot)
    state["generation"] = state.get("generation", 0) + int(changed)
    state["content_revision"] = state.get("content_revision", 0) + int(content_changed)
    refresh_notes(state, asset_dir, rescan=True)
    return None


class CadManifestHandler(RequestHandler):
    """Serve a read-only JSON manifest for two linked PPTX slides."""

    def initialize(self, state):
        self.state = state

    def get(self):
        self.set_header("Cache-Control", "no-store")
        warning = reload_workbook_if_changed(self.state, data_dir())
        refresh_notes(self.state, data_dir())
        payload = dict(self.state["manifest"])
        payload["notes_warning"] = self.state.get("notes_warning")
        payload["generation"] = self.state.get("generation", 0)
        payload["content_revision"] = self.state.get("content_revision", 0)
        if warning:
            payload["reload_warning"] = warning
        self.write(payload)


class WorkbookStatusHandler(RequestHandler):
    """Small read-only polling response; no manifest transfer on cache hit."""

    def initialize(self, state):
        self.state = state

    def get(self):
        self.set_header("Cache-Control", "no-store")
        warning = reload_workbook_if_changed(self.state, data_dir())
        refresh_notes(self.state, data_dir())
        self.write({"notes_revision": self.state.get("notes_revision", 0),
                    "notes_warning": self.state.get("notes_warning"),
                    "content_revision": self.state.get("content_revision", 0),
                    "reload_warning": warning})


class EllipseSvgCatalogHandler(RequestHandler):
    """SVG index and XLSX notes for the selected ellipse."""

    def initialize(self, state):
        self.state = state

    async def get(self, layer, object_index):
        self.set_header("Cache-Control", "no-store")
        try:
            # On read failure retain the last validated snapshot.
            reload_workbook_if_changed(self.state, data_dir())
            requested = self.request.headers.get("X-CAD-Generation")
            if requested is not None and requested != str(self.state.get("generation", 0)):
                self.set_status(409)
                self.write({"error": "演示文稿数据已更新，请刷新网页后重试"})
                return
            i, j = int(layer), int(object_index)
            sheets = self.state["sheets"]
            payload = await asyncio.to_thread(
                build_ellipse_svg_catalog, data_dir(), sheets, i, j)
            if sheets is not self.state["sheets"]:
                self.set_status(409)
                self.write({"error": "演示文稿数据已更新，请刷新网页后重试"})
                return
            annotate_catalog(self.state, data_dir(), payload)
        except (ValueError, OSError, KeyError, IndexError):
            self.send_error(404)
            return
        self.write(payload)


class CadImageHandler(RequestHandler):
    """Read only PPTX picture parts selected by trusted sheet/object indices."""

    def initialize(self, state):
        self.state = state

    def get(self, layer, image_index):
        try:
            key = (int(layer), int(image_index))
            if "images" in self.state:
                data, content_type = self.state["images"][key]
            else:
                data, content_type = extract_embedded_image(
                    self.state["workbook"], self.state["sheets"], *key,
                )
        except (ValueError, KeyError, FileNotFoundError, OSError):
            self.send_error(404)
            return
        self.set_header("Content-Type", content_type)
        self.set_header("Cache-Control", "no-store")
        self.set_header("X-Content-Type-Options", "nosniff")
        self.write(data)


class PublicAssetHandler(StaticFileHandler):
    """Check decoded paths so private Office files stay local."""

    def validate_absolute_path(self, root, absolute_path):
        path = super().validate_absolute_path(root, absolute_path)
        if path and (not Path(path).resolve().is_relative_to(Path(root).resolve()) or
                     (Path(path).resolve().suffix.lower() not in {".svg", ".csv"} and
                      (FROZEN or Path(path).name != "README.md"))):
            raise HTTPError(404)
        return path


class NoServiceWorkerHandler(RequestHandler):
    """Return no content for legacy/browser /sw.js probes; register no worker."""

    def get(self):
        self.set_header("Cache-Control", "no-store")
        self.set_status(204)
        self.finish()



class ApplicationIdentityHandler(RequestHandler):
    """Identify this local server before a later invocation reuses its URL."""

    def get(self):
        self.set_header("Content-Type", "text/plain; charset=utf-8")
        self.set_header("Cache-Control", "no-store")
        self.write(APP_ID)


def is_port_conflict(error: OSError) -> bool:
    """Handle Linux EADDRINUSE and Windows WSAEADDRINUSE (WinError 10048)."""
    return error.errno in (errno.EADDRINUSE, 10048) or getattr(error, "winerror", None) == 10048


def existing_server_is_ours() -> bool:
    """Do not open an unrelated application's URL simply because 8080 is busy."""
    try:
        with urlopen(f"http://{HOST}:{PORT}{IDENTITY_PATH}", timeout=1) as response:
            return response.status == 200 and response.read(256).decode("utf-8") == APP_ID
    except (OSError, URLError, UnicodeError):
        return False


def open_viewer(url: str) -> None:
    if os.environ.get("NO_BROWSER") != "1":
        try:
            if webbrowser.open(url):
                return
        except (OSError, webbrowser.Error) as error:
            print(f"[FACI] Browser error: {error}", flush=True)
        print(f"[FACI] Open this URL manually: {url}", flush=True)


def console_message(localized: str, fallback: str, stream) -> str:
    """Preserve Chinese in supported consoles, use ASCII on CP1252 Windows pipes."""
    encoding = getattr(stream, "encoding", None) or "utf-8"
    try:
        localized.encode(encoding)
    except (UnicodeEncodeError, LookupError):
        return fallback
    return localized

def print_spatial_report(workbook, sheets):
    """Print all PPTX objects; protect output in non-Unicode Windows consoles."""
    rendered = format_spatial_report(workbook, sheets)
    encoding = sys.stdout.encoding or "utf-8"
    try:
        rendered.encode(encoding)
    except (UnicodeEncodeError, LookupError):
        rendered = rendered.encode(encoding, errors="backslashreplace").decode(encoding)
    print(rendered, flush=True)


async def launch_viewer(url, workbook, sheets):
    # Neither a slow desktop browser nor a large coordinate dump can hold up HTTP.
    await asyncio.to_thread(open_viewer, url)
    await asyncio.to_thread(print_spatial_report, workbook, sheets)


def main():
    started = _entry_time if __name__ == "__main__" else perf_counter()
    previous = started

    def stage(name):
        nonlocal previous
        now = perf_counter()
        print(f"[FACI] {name} (+{(now-previous)*1000:.0f} ms, total {(now-started)*1000:.0f} ms)",
              flush=True)
        previous = now

    stage("Imports ready, selecting PPTX")
    # Exactly one .pptx is allowed in assets/. Compute geometry before opening
    # the browser; malformed/ambiguous input cannot silently choose a workbook.
    try:
        workbook = select_assets_pptx(data_dir())
        signature = workbook_signature(workbook)
        stage("PPTX selected, parsing slides and masters")
        spatial_sheets = parse_pptx(workbook)
        stage("PPTX parsed, validating geometry")
        validate_two_layer_workbook(spatial_sheets)
        for sheet in spatial_sheets:
            validate_sheet_collisions(sheet, error_type=SpatialPptxError)
        stage("Geometry validated, loading backgrounds")
        cad_state = build_workbook_snapshot(workbook, spatial_sheets, data_dir(), signature)
        cad_state["generation"] = 0
        stage("Backgrounds ready, synchronizing XLSX notes")
        refresh_notes(cad_state, data_dir(), rescan=True)
    except (SpatialPptxError, OSError, ValueError, KeyError) as error:
        raise SystemExit(f"[PPTX ERROR] {error}") from None

    stage("Starting HTTP server")
    # A workbook-specific tab caption, set by the HTML document after it loads
    # the manifest. No other data source is used as an arbitrary HTML title.
    # An explicit revision in the URL defeats old HTML caches on first launch.
    url = f"http://{HOST}:{PORT}/viewer/index.html?rev={BUILD_REVISION}"
    try:
        application = Application([
                (r"/__onethree_identity__", ApplicationIdentityHandler),
                (r"/sw\.js", NoServiceWorkerHandler),
                (r"/viewer/sw\.js", NoServiceWorkerHandler),
                (r"/viewer/cad-layout\.json", CadManifestHandler, {"state": cad_state}),
                (r"/viewer/workbook-status\.json", WorkbookStatusHandler, {"state": cad_state}),
                (r"/viewer/cad-image/([0-9]+)/([0-9]+)", CadImageHandler, {"state": cad_state}),
                (r"/viewer/cad-svg-catalog/([0-9]+)/([0-9]+)", EllipseSvgCatalogHandler,
                 {"state": cad_state}),
                (r"/viewer/(index\.html|cad_viewer\.js|cad_geometry\.mjs|cad_ui\.mjs)", NoCacheIndexHandler, {"path": str(STATIC_DIR)}),
                (r"/viewer/assets/(.*)", PublicAssetHandler, {"path": str(data_dir())}),
        ])
        server = HTTPServer(application)
        sockets = bind_sockets(PORT, address=HOST)
        server.add_sockets(sockets)
    except OSError as error:
        if not is_port_conflict(error):
            raise
        if existing_server_is_ours():
            print(console_message(
                f"程序已在运行 (Already running)，重新打开浏览器页面：{url}",
                f"Already running. Opening existing viewer: {url}",
                sys.stdout,
            ), flush=True)
            open_viewer(url)
            return
        raise SystemExit(console_message(
            f"端口已被占用 (Port already in use)：{HOST}:{PORT}。"
            "可能仍运行旧版服务器。请在旧终端按 Ctrl+C 后重新运行；"
            "也可以设置 PORT=8081。",
            f"Port already in use: {HOST}:{PORT}. A previous viewer may still be running. "
            "Stop the old Python process with Ctrl+C and restart, or set PORT=8081.",
            sys.stderr,
        )) from None
    stage("HTTP ready")
    print("Three.js + Tornado viewer:", url, flush=True)
    loop = IOLoop.current()
    loop.spawn_callback(launch_viewer, url, workbook, spatial_sheets)
    try:
        loop.start()
    except KeyboardInterrupt:
        pass
    finally:
        server.stop()


if __name__ == "__main__":
    try:
        main()
    except SystemExit as error:
        if FROZEN and sys.platform == "win32" and error.code:
            import ctypes
            ctypes.windll.user32.MessageBoxW(None, str(error), "FACI-SVG-Compare", 0x10)
        raise

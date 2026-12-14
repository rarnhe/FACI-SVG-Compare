"""Read two PowerPoint slides and inherited backgrounds in DrawingML EMUs."""

from __future__ import annotations

import colorsys
from math import cos, radians, sin
from pathlib import Path
import posixpath
import re
import xml.etree.ElementTree as ET
from zipfile import BadZipFile, ZipFile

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

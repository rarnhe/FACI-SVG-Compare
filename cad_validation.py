"""Validate 2D PowerPoint CAD geometry before starting Tornado.

Units are 96-DPI reference pixels; rectangles may carry DrawingML rotation.
Ellipses retain the saved width, height and rotation of their anchor box.
A collision is reported per sheet, independently of the picture origin.
"""

from __future__ import annotations

from dataclasses import dataclass
from math import cos, hypot, radians, sin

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

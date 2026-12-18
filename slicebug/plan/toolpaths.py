"""Compile SliceBug geometry into tool-specific polylines in machine inches.

This stage has no hardware dependencies. A new stroke always starts with a
travel move. Separate subpaths must never be joined with the tool engaged.
"""

import math
from dataclasses import dataclass

from slicebug.exceptions import UserError
from slicebug.plan.plan import PLAN_DPI, PlanPathOp

Point = tuple[float, float]
CURVE_TOLERANCE = 0.002  # inches


@dataclass(frozen=True)
class Stroke:
    tool: str
    clamp: str
    color: str | None
    points: tuple[Point, ...]

    @property
    def length(self):
        return sum(math.dist(a, b) for a, b in zip(self.points, self.points[1:]))


def _mid(a, b):
    return ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)


def _distance_to_segment(p, a, b):
    dx, dy = b[0] - a[0], b[1] - a[1]
    squared = dx * dx + dy * dy
    if not squared:
        return math.dist(p, a)
    t = ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / squared
    t = max(0.0, min(1.0, t))
    return math.dist(p, (a[0] + t * dx, a[1] + t * dy))


def _flatten(a, b, c, d, depth=0):
    # Use the finite chord so collinear control points beyond the endpoints
    # and loops with coincident endpoints still get subdivided.
    if max(_distance_to_segment(p, a, d) for p in (b, c)) <= CURVE_TOLERANCE:
        yield d
        return
    if depth >= 18:
        raise UserError("Curve exceeds the subdivision limit.")
    ab, bc, cd = _mid(a, b), _mid(b, c), _mid(c, d)
    left, right = _mid(ab, bc), _mid(bc, cd)
    center = _mid(left, right)
    yield from _flatten(a, ab, left, center, depth + 1)
    yield from _flatten(center, right, cd, d, depth + 1)


def _subpaths(steps, offset):
    points = []
    for step in steps:
        coords = [
            ((x + offset[0]) / PLAN_DPI, (y + offset[1]) / PLAN_DPI)
            for x, y in step.points
        ]
        if step.op == PlanPathOp.MOVE_TO:
            if len(points) > 1:
                yield tuple(points)
            points = [coords[0]]
            continue
        if not points:
            raise UserError("A stroke must begin with a move.")
        if step.op == PlanPathOp.CLOSE_PATH:
            if points[-1] != points[0]:
                points.append(points[0])
            if len(points) > 1:
                yield tuple(points)
            points = points[:1]
            continue
        if step.op == PlanPathOp.CURVE_TO:
            coords = _flatten(points[-1], *coords)
        elif step.op != PlanPathOp.LINE_TO:
            raise UserError("Unsupported tool path operation.")
        for point in coords:
            if point != points[-1]:
                points.append(point)
    if len(points) > 1:
        yield tuple(points)


def compile_strokes(groups, profile=None):
    """Take preflighted groups, preserving operation order and pen colors."""
    strokes = []
    for tool, paths in groups:
        calibration = profile.calibration_for_tool(tool) if profile else None
        offset = (calibration.x, calibration.y) if calibration else (0, 0)
        for path in paths:
            count = len(strokes)
            for points in _subpaths(path.steps, offset):
                strokes.append(
                    Stroke(tool.name, tool.head_type.name, path.color, points)
                )
            if len(strokes) == count:
                raise UserError(f"Empty or zero-length path for {tool.name}.")
    return strokes

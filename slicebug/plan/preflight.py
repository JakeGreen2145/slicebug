import math

from slicebug.cricut.material_settings import MaterialSettings
from slicebug.exceptions import UserError
from slicebug.plan.group_paths import group_and_order_paths
from slicebug.plan.plan import PLAN_DPI, PlanPathOp


def preflight(plan, profile):
    m = plan.material
    if (
        not plan.paths
        or m.cricut_api_global_id <= 0
        or not 0 < m.width <= min(plan.mat.width, 12) + 1e-6
        or not 0 < m.height <= plan.mat.height + 1e-6
        or plan.mat.height not in (12, 24)
        or plan.mat.width not in (12, 13)
    ):
        raise UserError("Invalid material, mat dimensions or empty plan.")
    groups = group_and_order_paths(plan)
    for tool, paths in groups:
        offset = profile.calibration_for_tool(tool) if profile else None
        for path in paths:
            if (
                not path.steps
                or path.steps[0].op != PlanPathOp.MOVE_TO
                or not any(
                    s.op in (PlanPathOp.LINE_TO, PlanPathOp.CURVE_TO)
                    for s in path.steps
                )
            ):
                raise UserError(
                    "A path must begin with a move and contain a line or curve."
                )
            for step in path.steps:
                if len(step.points) != step.op.point_count():
                    raise UserError(f"Wrong number of points for {step.op.value}.")
                for x, y in step.points:
                    if offset:
                        x, y = x + offset.x, y + offset.y
                    if not (
                        math.isfinite(x)
                        and math.isfinite(y)
                        and 0 <= x <= m.width * PLAN_DPI + 1e-6
                        and 0 <= y <= m.height * PLAN_DPI + 1e-6
                    ):
                        raise UserError(
                            f"{tool.name} has a point outside the material."
                        )

    if profile is None:
        return groups, None
    settings = MaterialSettings.load(profile.material_settings_path())
    material = settings.materials.get(m.cricut_api_global_id)
    if material is None:
        raise UserError(
            f"Unknown material {m.cricut_api_global_id}. Run slicebug list-materials."
        )
    for tool, _ in groups:
        if tool.cricut_api_name not in material.tools:
            raise UserError(f"Material {material.name} lacks {tool.name}.")
    return groups, material

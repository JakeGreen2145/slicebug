import unittest

from slicebug.cli.cut import preflight
from slicebug.exceptions import UserError
from slicebug.plan.plan import Plan, PlanPathStep
from slicebug.plan.toolpaths import compile_strokes


def compile_paths(*specs):
    plan = Plan.from_json(
        {
            "version": 2,
            "mat": {"width": 12, "height": 12},
            "material": {"width": 6, "height": 6, "type": 19},
            "paths": [
                {
                    "tool": tool,
                    "steps": [s.to_json() for s in PlanPathStep.many_from_svg(path)],
                    "color": "#0000ff" if tool == "pen" else None,
                }
                for tool, path in specs
            ],
        }
    )
    groups, _ = preflight(plan, None)
    return compile_strokes(groups)


class ToolPaths(unittest.TestCase):
    def test_three_operations(self):
        score, pen, cut = compile_paths(
            ("fine_point_blade", "M 72 72 L 144 72 L 144 144 Z"),
            ("pen", "M 10 10 L 20 20"),
            ("scoring_stylus", "M 36 36 L 36 108"),
        )
        self.assertEqual([s.clamp for s in (score, pen, cut)], ["A", "A", "B"])
        self.assertEqual(score.tool, "scoring_stylus")
        self.assertEqual(score.length, 1)
        self.assertEqual(pen.color, "#0000ff")
        self.assertEqual(cut.points, ((1, 1), (2, 1), (2, 2), (1, 1)))

    def test_separate_strokes(self):
        first, second = compile_paths(("pen", "M 0 0 L 72 0 M 144 0 L 216 0"))
        self.assertEqual(first.length + second.length, 2)

    def test_curve_loop(self):
        (stroke,) = compile_paths(("pen", "M 72 72 C 144 72 144 144 72 72"))
        self.assertEqual(stroke.points[0], stroke.points[-1])
        self.assertGreater(stroke.length, 1)

    def test_empty_stroke(self):
        with self.assertRaises(UserError):
            compile_paths(("fine_point_blade", "M 72 72 L 72 72"))

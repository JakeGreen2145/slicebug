import json
import struct
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from slicebug.cricut import linux_usb as usb
from slicebug.cricut import plot
from slicebug.cricut.material_settings import MaterialToolInfo
from slicebug.exceptions import UserError
from slicebug.plan.plan import Plan


def table(fd, query):
    assert fd == 7
    opcode, address = struct.unpack(">BH", query)
    assert opcode == 0xA0
    index = address - (33 if address >= 33 else 1)
    assert 0 <= index < 16
    record = struct.pack(">HH", 103 + 20 * index, 801 + 50 * index)
    return b"\x00\x0b" + query + record * 2


class PlotTests(unittest.TestCase):
    def setUp(self):
        path = Path(__file__).resolve().parents[1] / "examples" / "maker3-lines.json"
        self.plan = Plan.from_json(json.loads(path.read_text()))
        self.profile = Mock()
        self.profile.calibration_for_tool.return_value = None
        tools = {}
        self.tools = tools
        for name, grams in (("feltPen", 100), ("score", 400), ("dragKnife", 320)):
            tools[name] = MaterialToolInfo.from_json(
                {
                    "name": name,
                    "displayName": name,
                    "precisionMode": {
                        "pressure": grams,
                        "minPressure": 70,
                        "maxPressure": 400,
                        "multiPass": 1,
                    },
                }
            )
        mock = patch("slicebug.plan.preflight.MaterialSettings.load")
        mock.start().return_value.materials = {218: Mock(tools=tools)}
        self.addCleanup(mock.stop)

    @patch.object(usb, "exchange", side_effect=table)
    def test_three_tools(self, exchange):
        for name, flags, selector, count, y in (
            ("pen", 0x89, 2, 801, 2),
            ("scoring_stylus", 0x89, 3, 1543, 2.5),
            ("fine_point_blade", 8, 0, 1343, 3),
        ):
            with self.subTest(name=name):
                exchange.reset_mock()
                job = plot.prepare(self.plan, self.profile, name)
                state, speed, tool, cpr = job.setup(7)
                self.assertEqual(
                    state,
                    bytes([48, flags, 0, 0, 12, 12, 0, 0, 0, 0, selector])
                    + count.to_bytes(2, "big"),
                )
                self.assertEqual(len(speed), 46)
                self.assertEqual(speed[:6], b"1" + b"\x0f" * 5)
                self.assertEqual(tool, b">" + bytes(19))
                self.assertEqual(cpr, b"?\0")
                self.assertEqual(exchange.call_count, 16)
                start = 1 if selector == 0 else 33
                self.assertEqual(
                    [c.args[1][2] for c in exchange.call_args_list],
                    list(range(start, start + 16)),
                )
                self.assertEqual(
                    list(job.vectors()),
                    [
                        struct.pack("<BIff", 66, 2, 1.5, y),
                        struct.pack("<BIff", 66, 0, 1.5, y),
                        struct.pack("<BIff", 66, 0, 2, y),
                        struct.pack("<BIff", 66, 2, 2, y),
                    ],
                )

    def test_bad_curve(self):
        with patch.object(usb, "exchange", side_effect=table):
            for grams in (50, 450):
                with self.assertRaises(RuntimeError):
                    plot.pressure_count(7, "A", grams)
        first = table(7, b"\xa0\x00\x21")
        for bad in (first[:-1], first[:-1] + b"\x00", first):
            with (
                patch.object(usb, "exchange", return_value=bad),
                self.assertRaises(RuntimeError),
            ):
                plot.pressure_count(7, "A", 100)

    def test_bad_material_and_unavailable_tool(self):
        self.tools["dragKnife"].pb_tool.precisionMode.pressure = 399
        with self.assertRaises(UserError):
            plot.prepare(self.plan, self.profile, "fine_point_blade")
        with self.assertRaises(UserError):
            plot.prepare(self.plan, self.profile, "scoring_wheel")
        self.plan.material.cricut_api_global_id = 999
        with self.assertRaises(UserError):
            plot.prepare(self.plan, self.profile, "pen")

    def test_repeated_passes_restart_with_travel(self):
        self.tools["dragKnife"].pb_tool.precisionMode.multiPass = 2
        vectors = list(
            plot.prepare(self.plan, self.profile, "fine_point_blade").vectors()
        )
        self.assertEqual([v[1] for v in vectors], [2, 0, 0, 2] * 2)

    def test_reject_outside_inset(self):
        self.plan.paths[0].steps[0].points = [(10, 10)]
        with self.assertRaises(UserError):
            plot.prepare(self.plan, self.profile, "pen")

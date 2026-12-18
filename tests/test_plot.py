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
        confirm = patch(
            "builtins.input",
            side_effect=lambda prompt: prompt.split("type ")[1].split()[0],
        )
        self.confirm = confirm.start()
        self.addCleanup(confirm.stop)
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
        mock.start().return_value.materials = {
            key: Mock(tools=tools) for key in (19, 211, 218)
        }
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

    def test_fold_uses_strokes_and_lifts_in_tool_order(self):
        path = Path(__file__).resolve().parents[1] / "examples" / "maker3-fold.json"
        jobs = plot.prepare_jobs(
            Plan.from_json(json.loads(path.read_text())), self.profile
        )
        self.assertEqual(
            [j.tool for j in jobs], ["scoring_stylus", "pen", "fine_point_blade"]
        )
        _score, pen, cut = jobs
        self.assertEqual([len(j.strokes) for j in jobs], [1, 7, 1])
        self.assertEqual(sum(len(s.points) for s in pen.strokes), 52)
        self.assertEqual(cut.strokes[0].points[0], cut.strokes[0].points[-1])
        self.assertGreater(cut.strokes[0].length, 10)
        for job in jobs:
            vectors = iter(job.vectors())
            for stroke in job.strokes:
                commands = [
                    struct.unpack("<BIff", next(vectors))
                    for _ in range(len(stroke.points) + 2)
                ]
                self.assertEqual(
                    [c[1] for c in commands], [2] + [0] * len(stroke.points) + [2]
                )
                self.assertEqual(commands[0][2:], commands[1][2:])
                self.assertEqual(commands[-2][2:], commands[-1][2:])
            self.assertIsNone(next(vectors, None))

    def test_pen_colors_split_in_first_use_order(self):
        from dataclasses import replace

        pen = self.plan.paths[0]
        self.plan.paths.extend(
            [replace(pen, color="#00AAFF"), replace(pen, color="000000")]
        )
        jobs = plot.prepare_jobs(self.plan, self.profile, empty_clamps=True)
        self.assertEqual(
            [j.tool for j in jobs], ["scoring_stylus", "pen", "pen", "fine_point_blade"]
        )
        self.assertEqual([len(j.strokes) for j in jobs], [1, 2, 1, 1])
        self.assertTrue(all(j.empty_clamps for j in jobs))
        with self.assertRaises(UserError):
            plot.prepare(self.plan, self.profile, "pen")

    def test_invalid_last_tool_prevents_any_run(self):
        self.plan.paths[-1].steps[0].points = [(0, 0)]
        with self.assertRaises(UserError):
            plot.prepare_jobs(self.plan, self.profile)

    @patch.object(plot.offline, "check")
    @patch.object(plot.maker3, "check_loaded")
    @patch.object(usb, "exchange", side_effect=table)
    def test_rechecks_mat_after_each_stage(self, exchange, loaded, run):
        jobs = plot.prepare_jobs(self.plan, self.profile)

        def stage(*args, **kwargs):
            self.assertEqual(exchange.call_count, 48)

        run.side_effect = stage
        plot.execute(7, "root", "test", jobs, check=False, timeout=12)
        self.assertEqual(loaded.call_count, 4)
        self.assertEqual([c.kwargs["job"] for c in run.call_args_list], jobs)
        self.assertTrue(all(c.kwargs["timeout"] == 12 for c in run.call_args_list))

    @patch.object(plot.offline, "check")
    @patch.object(plot.maker3, "check_loaded")
    @patch.object(usb, "exchange", side_effect=table)
    def test_lost_mat_or_cancellation_stops_before_blade(self, exchange, loaded, run):
        jobs = plot.prepare_jobs(self.plan, self.profile)
        loaded.side_effect = [None, None, RuntimeError("unloaded")]
        with self.assertRaisesRegex(RuntimeError, "unloaded"):
            plot.execute(7, "root", "test", jobs, check=False, timeout=12)
        self.assertEqual(run.call_count, 2)
        loaded.side_effect = None
        run.reset_mock()
        run.side_effect = [None, RuntimeError("Go timeout")]
        with self.assertRaisesRegex(RuntimeError, "Go timeout"):
            plot.execute(7, "root", "test", jobs, check=False, timeout=12)
        self.assertEqual(run.call_count, 2)

    @patch.object(plot.offline, "check")
    @patch.object(plot.maker3, "check_loaded")
    def test_bad_blade_calibration_stops_before_score(self, loaded, run):
        jobs = plot.prepare_jobs(self.plan, self.profile)

        def bad_blade(fd, query):
            return table(fd, query) if query[2] >= 33 else b""

        with (
            patch.object(usb, "exchange", side_effect=bad_blade),
            self.assertRaisesRegex(RuntimeError, "calibration"),
        ):
            plot.execute(7, "root", "test", jobs, check=False, timeout=12)
        run.assert_not_called()

    @patch.object(usb, "poll_status", return_value=usb.IDLE)
    @patch.object(usb, "buttons", return_value=0)
    @patch.object(usb, "exchange", side_effect=table)
    @patch.object(plot.offline, "check")
    def test_check_only_never_starts_session(self, run, exchange, buttons, status):
        jobs = plot.prepare_jobs(self.plan, self.profile)
        plot.execute(7, "root", "test", jobs, check=True, timeout=12)
        self.assertEqual(exchange.call_count, 48)
        run.assert_not_called()

    def test_four_stages_with_two_colors_and_repeat_pass(self):
        """Run the actual stage and Go logic, simulating only device I/O and storage."""
        from dataclasses import replace

        from slicebug.cricut import session

        self.plan.paths.append(replace(self.plan.paths[0], color="#0088ff"))
        self.tools["dragKnife"].pb_tool.precisionMode.multiPass = 2
        jobs = plot.prepare_jobs(self.plan, self.profile)
        commands = []
        pressed = False

        def wait(fd, button, timeout):
            nonlocal pressed
            self.assertEqual((fd, button, timeout), (7, usb.GO, 90))
            self.assertFalse(pressed)
            pressed = True
            commands.append([])

        def clear(fd, button):
            nonlocal pressed
            self.assertTrue(pressed)
            pressed = False

        def reply(fd, key, body):
            if body == session.STATUS:
                return usb.LOADED
            commands[-1].append(body)
            if body[0] == 0x30:
                return b"\x00\x0d\x30\x00" + body[2:]
            return bytes([0, 5, 0, body[0], 0, 0, 0])

        with (
            patch.object(usb, "exchange", side_effect=table),
            patch.object(usb, "axes", return_value=(1, 1, 0, 1)),
            patch.object(
                usb,
                "poll_status",
                side_effect=lambda _: usb.GO_PRESSED if pressed else usb.LOADED,
            ),
            patch.object(
                usb, "buttons", side_effect=lambda _: usb.GO if pressed else 0
            ),
            patch.object(usb, "wait_for_button", side_effect=wait),
            patch.object(usb, "clear_button", side_effect=clear),
            patch.object(plot.offline.bridge_settings, "_read", return_value=b"test"),
            patch.object(plot.offline, "_credential", return_value=bytes(32)),
            patch.object(session, "firmware_version", return_value=(10165, 0)),
            patch.object(session, "reset_aes"),
            patch.object(session, "new_aes"),
            patch.object(session, "unwrap", return_value=bytes(32)),
            patch.object(session, "_exchange", side_effect=reply),
            patch.object(session.time, "sleep"),
        ):
            plot.execute(7, "test", "fake", jobs, check=False, timeout=90)
        self.assertEqual([stage[0][10] for stage in commands], [3, 2, 2, 0])
        for i, stage in enumerate(commands):
            self.assertEqual(
                [body[0] for body in stage],
                [48, 49, 62, 63, 33] + [66] * (8 if i == 3 else 4) + [34],
            )
        self.assertEqual(commands[-1][5:9], commands[-1][9:13])

    def test_rings_use_two_separate_pen_stages(self):
        path = Path(__file__).resolve().parents[1] / "examples" / "maker3-rings.json"
        plan = Plan.from_json(json.loads(path.read_text()))
        jobs = plot.prepare_jobs(plan, self.profile)
        self.assertEqual(plan.material.cricut_api_global_id, 19)
        self.assertEqual((plan.material.width, plan.material.height), (8.5, 14))
        with patch.object(usb, "exchange", side_effect=table):
            for job in jobs:
                self.assertEqual(job.setup(7)[0][4:6], bytes([12, 24]))
        self.assertEqual(
            [j.tool for j in jobs], ["scoring_stylus", "pen", "pen", "fine_point_blade"]
        )
        self.assertEqual(
            [j.strokes[0].color for j in jobs], [None, "#0000ff", "#008080", None]
        )
        self.assertEqual([len(j.strokes) for j in jobs], [1, 4, 4, 1])
        for job in jobs[1:]:
            self.assertEqual(job.strokes[0].points[0], job.strokes[0].points[-1])

    def test_legal_plot_is_opt_in_and_bounded(self):
        plan = self.plan
        with self.assertRaisesRegex(UserError, "requires"):
            plot.prepare_jobs(plan, self.profile, legal=True)
        plan.mat.height = 24
        plan.material.width, plan.material.height = 8.5, 14.000000000000002
        with self.assertRaisesRegex(UserError, "requires"):
            plot.prepare_jobs(plan, self.profile, legal=True)
        plan.material.cricut_api_global_id = 19
        pen = plan.paths[0]
        pen.steps[0].points = [(96, 57)]
        pen.steps[1].points = [(96, 950)]
        plan.paths = [pen] * 4
        with self.assertRaisesRegex(UserError, "Keep X"):
            plot.prepare_jobs(plan, self.profile)
        (job,) = plot.prepare_jobs(plan, self.profile, legal=True)
        self.assertEqual(len(job.strokes), 4)
        self.tools["feltPen"].pb_tool.precisionMode.multiPass = 2
        with self.assertRaisesRegex(UserError, "50 inches"):
            plot.prepare_jobs(plan, self.profile, legal=True)
        pen.steps[0].points = [(96, 44)]
        with self.assertRaisesRegex(UserError, "Keep X"):
            plot.prepare_jobs(plan, self.profile, legal=True)

    def test_limits_include_repeated_passes(self):
        blade = self.plan.paths[-1]
        self.plan.paths = [blade] * 17
        self.tools["dragKnife"].pb_tool.precisionMode.multiPass = 2
        with self.assertRaisesRegex(UserError, "64 positions"):
            plot.prepare_jobs(self.plan, self.profile)
        self.plan.paths = [blade] * 2
        blade.steps[1].points = [(144, 720)]
        with self.assertRaisesRegex(UserError, "24 inches"):
            plot.prepare_jobs(self.plan, self.profile)

    @patch.object(plot.offline, "check")
    @patch.object(plot.maker3, "check_loaded")
    @patch.object(usb, "exchange", side_effect=table)
    def test_tool_change_must_be_confirmed_before_next_go(self, exchange, loaded, run):
        jobs = plot.prepare_jobs(self.plan, self.profile)
        for answer in ("", "3", EOFError()):
            self.confirm.side_effect = [answer]
            run.reset_mock()
            with self.assertRaisesRegex(UserError, "Stopped before stage 2"):
                plot.execute(7, "root", "test", jobs, check=False, timeout=90)
            run.assert_called_once_with(7, "root", "test", job=jobs[0], timeout=90)

    @patch.object(plot.offline, "check")
    @patch.object(plot.maker3, "check_loaded")
    @patch.object(usb, "exchange", side_effect=table)
    def test_both_mounted_only_for_fixed_pair(self, exchange, loaded, run):
        jobs = plot.prepare_jobs(self.plan, self.profile)
        pair = [j for j in jobs if j.tool != "pen"]
        for invalid in (jobs, pair[::-1], pair[:1], jobs[1:]):
            with self.assertRaisesRegex(UserError, "both-mounted"):
                plot.execute(
                    7,
                    "root",
                    "test",
                    invalid,
                    check=False,
                    timeout=90,
                    both_mounted=True,
                )
        run.assert_not_called()
        plot.execute(
            7, "root", "test", pair, check=False, timeout=90, both_mounted=True
        )
        self.assertEqual([c.kwargs["job"] for c in run.call_args_list], pair)
        self.confirm.assert_not_called()

    def test_legal_sheet_rejects_short_mat(self):
        self.plan.material.height = 14
        self.plan.paths[0].steps[0].points = [(144, 936)]
        with self.assertRaises(UserError):
            plot.prepare_jobs(self.plan, self.profile)
        self.plan.mat.height = 24
        self.assertEqual(
            plot.prepare(self.plan, self.profile, "pen").strokes[0].points[0], (2, 13)
        )

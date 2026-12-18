"""Replay mat and optical travel commands without opening a USB device."""

import struct
from contextlib import nullcontext
from unittest import TestCase
from unittest.mock import patch

from slicebug.cli.main import main
from slicebug.cricut import linux_usb as usb
from slicebug.cricut import maker3
from slicebug.exceptions import UserError

IDLE = ("60000000", "0009606800000000000000")
LOADED = ("60000000", "0009606801000000000000")
GO_STATE = ("60000000", "0009606811000000000000")
UP = ("73", "000673d30f000300")
GO = ("73", "000673db0f020300")
LOAD = ("73", "000673ef0f040300")
CLEAR_LOAD = ("7104", "00027104")
CLEAR_GO = ("7102", "00027102")
ARROWS = ("78042000", "000500784501ff")
DARK = ("78040000", "000500780501ff")
MATERIAL = ("110041400000414000000000000000000000", "000500110501ff")
ENABLE = ("ed02", "000500ed0501ff")
BEGIN = ("e301", "000500e30501ff")
END = ("e302", "000500e30501ff")
NO_EDGE = "0011e201" + "00" * 15


def axes(x=8, y=1.75, z=0.086):
    return "bb", "0011bb" + struct.pack(">ffff", x, y, z, 1.62).hex()


def scan(x, y):
    return "e2" + struct.pack(">ff", x - 0.896, y + 0.051).hex() + "01"


READY = [
    LOADED,
    UP,
    axes(),
    CLEAR_GO,
    UP,
    ("78020800", "000500780501ff"),
    ("73", "000673db0f220300"),
    GO,
    ("78020000", "000500781501ff"),
    GO_STATE,
    GO,
    CLEAR_GO,
    UP,
    LOADED,
    UP,
    axes(),
    axes(),
    BEGIN,
]
SETUP = [IDLE, CLEAR_LOAD, UP, MATERIAL, ENABLE, IDLE, UP, ARROWS]


class Maker3Tests(TestCase):
    def replay(self, args, transcript):
        frames = iter(transcript)

        def exchange(fd, body, timeout=2):
            command, reply = next(frames)
            self.assertEqual(command, body.hex())
            if isinstance(reply, Exception):
                raise reply
            return bytes.fromhex(reply)

        with (
            patch.object(usb, "open_maker", return_value=nullcontext(("fake", 7))),
            patch.object(usb, "exchange", side_effect=exchange),
            patch("select.select", return_value=([], [], [])),
            patch("time.sleep"),
            patch("sys.argv", ["slicebug", *args.split()]),
            patch("builtins.print") as output,
        ):
            try:
                main()
            finally:
                self.assertIsNone(next(frames, None))
        return str(output.call_args_list)

    def test_load(self):
        self.assertIn(
            "Mat loaded",
            self.replay(
                "mat load",
                SETUP + [UP, IDLE, LOAD, LOADED, LOADED, DARK, CLEAR_LOAD, UP, axes()],
            ),
        )

    def test_long_mat(self):
        setup = SETUP.copy()
        setup[3] = ("11004140000041c000000000000000000000", MATERIAL[1])
        self.assertIn(
            "Mat loaded",
            self.replay(
                "mat load --cardstock --mat-height 24",
                setup + [UP, IDLE, LOAD, LOADED, LOADED, DARK, CLEAR_LOAD, UP, axes()],
            ),
        )

    def test_unload(self):
        self.assertIn(
            "Mat unloaded",
            self.replay(
                "mat unload",
                [
                    LOADED,
                    CLEAR_LOAD,
                    UP,
                    LOADED,
                    UP,
                    ARROWS,
                    LOAD,
                    IDLE,
                    IDLE,
                    DARK,
                    CLEAR_LOAD,
                    UP,
                    axes(8, -3),
                ],
            ),
        )

    def test_motion_rejected_without_mat(self):
        with self.assertRaises(SystemExit):
            self.replay("move 3 5", [IDLE])

    def test_no_second_feed(self):
        with self.assertRaises(SystemExit):
            self.replay("mat load", [LOADED])

    def test_feed_timeout_turns_off_light(self):
        with self.assertRaises(SystemExit):
            self.replay("mat load", SETUP + [("73", RuntimeError("timeout")), DARK])

    def test_invalid_path(self):
        for coords in (
            [],
            [1.5],
            [1.5, 3, 3],
            [0, 2],
            [5, 11.1],
            [3, float("nan")],
            [float("inf"), 6],
        ):
            with self.subTest(coords=coords), self.assertRaises(UserError):
                maker3.validate_points(coords)

    def test_abort_before_second_point_on_miss(self):
        with self.assertRaises(SystemExit):
            self.replay(
                "move 6 4 8 3",
                READY
                + [LOADED, UP, (scan(6, 4), NO_EDGE), LOADED, UP, axes(6.1, 4), END],
            )

    def test_mat_removed(self):
        with self.assertRaises(SystemExit):
            self.replay(
                "move 6 4 8 3", READY + [LOADED, UP, (scan(6, 4), NO_EDGE), IDLE, END]
            )

    def test_go_event_does_not_match_loaded_state(self):
        with self.assertRaises(SystemExit):
            self.replay("move 6 4", READY[:9] + [LOADED])

    def test_no_replay_on_lost_reply(self):
        with self.assertRaises(SystemExit):
            self.replay(
                "move 6 4",
                READY + [LOADED, UP, (scan(6, 4), RuntimeError("no reply")), END],
            )

    def test_unexpected_tool_movement(self):
        with self.assertRaises(SystemExit):
            self.replay(
                "move 6 4 8 3",
                READY
                + [
                    LOADED,
                    UP,
                    (scan(6, 4), NO_EDGE),
                    LOADED,
                    UP,
                    axes(6, 4, z=0.02),
                    END,
                ],
            )

    def test_wrong_reply(self):
        with self.assertRaises(SystemExit):
            self.replay("move 6 4", READY + [LOADED, UP, (scan(6, 4), IDLE[1]), END])

    def test_two_points_with_different_optical_results(self):
        no_data = "0011e204" + "00" * 15
        first = [LOADED, UP, (scan(6, 4), no_data), LOADED, UP, axes(5.99570, 4.00307)]
        second = [LOADED, UP, (scan(8, 3), NO_EDGE), LOADED, UP, axes(8.00618, 2.99580)]
        output = self.replay("move 6 4 8 3", READY + first + second + [END, LOADED, UP])
        self.assertIn("Travel verified", output)

    def test_unknown_optical_result(self):
        with self.assertRaises(SystemExit):
            self.replay(
                "move 6 4",
                READY + [LOADED, UP, (scan(6, 4), "0011e206" + "00" * 15), END],
            )

    def test_other_button_stops_path(self):
        with self.assertRaises(SystemExit):
            self.replay(
                "move 6 4 8 3",
                READY
                + [
                    LOADED,
                    UP,
                    (scan(6, 4), NO_EDGE),
                    LOADED,
                    UP,
                    axes(6, 4),
                    LOADED,
                    LOAD,
                    END,
                ],
            )

    def test_invalid_later_point_before_usb_open(self):
        with (
            patch("sys.argv", ["slicebug", "move", "6", "4", "8", "99"]),
            patch.object(usb, "open_maker") as connect,
            patch("builtins.print"),
            self.assertRaises(SystemExit),
        ):
            main()
        connect.assert_not_called()

    def test_normal_optical_reply(self):
        frames = [
            LOADED,
            UP,
            (scan(5, 3), "0011e2" + "00" * 16),
            LOADED,
            UP,
            axes(4.99293, 3.00231),
        ]
        output = self.replay("move 5 3", READY + frames + [END, LOADED, UP])
        self.assertIn("Travel verified", output)

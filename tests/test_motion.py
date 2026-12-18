"""Replay Maker 3 USB traffic with no access to hardware."""

from unittest import TestCase
from unittest.mock import patch

from slicebug.cricut import linux_usb as usb

IDLE = ("60000000", "0009606800000000000000")
LOADED = ("60000000", "0009606801000000000000")
POSITION = ("bb", "0011bb41007ea3c03fca7b3db1393600000000")
AFTER = ("bb", "0011bb41007ea3c03fca7b3db0fe3600000000")
CLEAR = ("7104", "00027104")
LIGHT = ("78042000", "000500784501ff")
DARK = ("78040000", "000500780501ff")
PRESSED = ("73", "000673ef0f040300")
RELEASED = ("73", "000673cf0f000300")
START = [IDLE, POSITION]
WAIT = [CLEAR, RELEASED, LIGHT]
VERIFY = [PRESSED, DARK, IDLE, PRESSED, POSITION, POSITION, IDLE, PRESSED]
READY = START + WAIT + VERIFY
HOME = ("f004", "000500f04501ff")
FINISH = [AFTER, IDLE, AFTER, CLEAR, RELEASED]


class MotionTests(TestCase):
    def simulate(self, transcript, timeout=3, motion="home-z"):
        responses = iter(transcript)

        def exchange(fd, message, **kwargs):
            expected, reply = next(responses)
            self.assertEqual(message.hex(), expected)
            if isinstance(reply, Exception):
                raise reply
            return bytes.fromhex(reply)

        with (
            patch.object(usb, "exchange", exchange),
            patch("select.select", return_value=([], [], [])),
            patch("time.sleep"),
            patch("builtins.print") as output,
        ):
            try:
                usb.supervised_motion(7, motion, timeout)
            finally:
                self.assertIsNone(next(responses, None))
            return str(output.call_args_list)

    def test_stale_press(self):
        with self.assertRaisesRegex(RuntimeError, "clean"):
            self.simulate(START + [CLEAR, PRESSED])

    def test_other_button(self):
        with self.assertRaisesRegex(RuntimeError, "Unexpected button"):
            self.simulate(START + WAIT + [("73", "000673ef0f020300"), DARK])

    def test_button_timeout_restores_light(self):
        with self.assertRaisesRegex(RuntimeError, "timeout"):
            self.simulate(START + WAIT + [DARK], timeout=0)

    def test_lost_reply_is_never_replayed(self):
        with self.assertRaisesRegex(RuntimeError, "detached"):
            self.simulate(READY + [("f004", RuntimeError("detached"))])

    def test_wait_for_button_release(self):
        held = ("73", "000673ef0f440300")
        output = self.simulate(START + WAIT + [held, held] + VERIFY + [HOME] + FINISH)
        self.assertIn("home-z acknowledged", output)

    def test_tool_check_waits_for_settling(self):
        detect = ("f020", "000500f04501ff")
        output = self.simulate(
            READY + [detect, POSITION, IDLE] + FINISH, motion="tool-check"
        )
        self.assertIn("tool-check acknowledged", output)
        self.assertIn("theta=", output)

    def test_motion_does_not_settle(self):
        with self.assertRaisesRegex(RuntimeError, "Idle position unconfirmed"):
            self.simulate(READY + [HOME, AFTER] + [LOADED, AFTER] * 8)

    def test_drift_after_release_cancels(self):
        with self.assertRaisesRegex(RuntimeError, "changed"):
            self.simulate(START + WAIT + VERIFY[:5] + [AFTER])

    def test_unchanged_position_is_reported(self):
        output = self.simulate(
            READY + [HOME, POSITION, IDLE, POSITION, CLEAR, RELEASED]
        )
        self.assertIn("unchanged", output)

    def test_no_home_if_mat_present(self):
        with self.assertRaisesRegex(RuntimeError, "idle"):
            self.simulate([LOADED])

    def test_state_changed_while_waiting(self):
        with self.assertRaisesRegex(RuntimeError, "changed"):
            self.simulate(START + WAIT + [PRESSED, DARK, LOADED])

    def test_changed_axis(self):
        with self.assertRaisesRegex(RuntimeError, "changed"):
            self.simulate(START + WAIT + VERIFY[:4] + [AFTER])

    def test_bad_position(self):
        with self.assertRaisesRegex(RuntimeError, "Invalid axis"):
            self.simulate([IDLE, ("bb", "0011bb7fc00000c03fca7b3db1393600000000")])

    def test_wrong_ack(self):
        with self.assertRaisesRegex(RuntimeError, "Unexpected motion"):
            self.simulate(READY + [("f004", DARK[1])])

    def test_error_frame(self):
        with (
            patch("os.write", return_value=5),
            patch("select.select", return_value=([7], [], [])),
            patch(
                "os.read",
                side_effect=[bytes.fromhex("0008"), bytes.fromhex("01720509ff460300")],
            ),
            self.assertRaisesRegex(RuntimeError, "rejected .*70"),
        ):
            usb.exchange(7, bytes.fromhex("724620"))


class NativeCliTests(TestCase):
    def test_native_commands_over_serial_port(self):
        import os
        import select
        from concurrent.futures import ThreadPoolExecutor

        from slicebug.cli.main import main

        for name, frame in (("home-z", "f004"), ("tool-check", "f020")):
            with self.subTest(command=name):
                master, slave = os.openpty()
                self.addCleanup(os.close, master)
                self.addCleanup(os.close, slave)

                def peer(master, frame):
                    for request, reply in READY + [(frame, HOME[1])] + FINISH:
                        body = bytes.fromhex(request)
                        expected = len(body).to_bytes(2, "big") + body
                        received = b""
                        while len(received) < len(expected):
                            self.assertTrue(select.select([master], [], [], 3)[0])
                            received += os.read(master, len(expected) - len(received))
                        self.assertEqual(received, expected)
                        os.write(master, bytes.fromhex(reply))

                with (
                    ThreadPoolExecutor(max_workers=1) as pool,
                    patch.object(usb, "find_maker", return_value=os.ttyname(slave)),
                    patch("sys.argv", ["slicebug", name, "--timeout", "5"]),
                    patch(
                        "slicebug.cli.main.Config.load",
                        side_effect=AssertionError("unexpected profile access"),
                    ),
                    patch("builtins.print"),
                ):
                    device = pool.submit(peer, master, frame)
                    main()
                    device.result(timeout=5)

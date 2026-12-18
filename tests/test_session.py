"""Synthetic protocol fixtures. No machine keys or captured envelopes."""

import socket
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from slicebug.cricut import linux_usb as usb
from slicebug.cricut import offline, session

# Independent OpenSSL fixtures for the inferred packet layout.
WRAPPING = b"\xab" * 32
KEY = bytes(range(32))
ENVELOPE = bytes.fromhex(
    "0030 389403b919ad6fcef877bbda48d2f660 c403ec621fb6cace7ad84b9129d092e1 2b6d2803e33ed4edb3c9f99da57cd963"
)
STATUS = bytes.fromhex("8010 6a3de128b339d5c9541dd18b97b64edf")
RESET_ACK = bytes.fromhex("0010 d35fd7238514e63b87d9ac5e499d5e28")
IDLE = bytes.fromhex("8010 f1f9aa918255593e0f707067e032c339")
LOADED = bytes.fromhex("8010 54fd11c192894e6610c78ad2a2491209")
BEGIN = bytes.fromhex("8010 2d22ee8a0d2c955f761824cb0baee245")
END = bytes.fromhex("8010 4bdac469039a96e626761aca9a1519e3")
BEGIN_ACK = bytes.fromhex("8010 08c5fce38394f693f3b7e661e07073ae")
END_ACK = bytes.fromhex("8010 f6a68f99e4bd1e7c291fcfeec31bb809")


class SessionCodec(unittest.TestCase):
    def test_known_packets(self):
        self.assertEqual(session.unwrap(WRAPPING, ENVELOPE[2:]), KEY)
        self.assertEqual(session.encode(KEY, session.STATUS), STATUS)
        self.assertEqual(session.decode(KEY, IDLE), usb.IDLE)
        self.assertEqual(
            session.decode(KEY, bytes.fromhex("8010 cf3417bcee4bc1f495985f57bfdd33d6")),
            usb.IDLE,
        )
        self.assertEqual(session.encode(KEY, session.BEGIN), BEGIN)
        self.assertEqual(session.encode(KEY, session.END), END)

    def test_entire_block_requires_space_for_checksum(self):
        data = b"X" * 14
        result = session.encode(KEY, data)
        self.assertEqual(result[:2], bytes.fromhex("8020"))
        self.assertEqual(session.decode(KEY, result), b"\0\x0e" + data)

    def test_decode_accepts_nonzero_hardware_padding(self):
        # Real Maker 3 firmware fills padding bytes before checksum with non-zero bytes.
        inner = bytearray(usb.IDLE + bytes.fromhex("9c8270e3"))
        inner.append(sum(inner) & 255)
        enc = session._cipher(KEY).encryptor()
        frame = b"\x80\x10" + enc.update(bytes(inner)) + enc.finalize()
        self.assertEqual(session.decode(KEY, frame), usb.IDLE)

    def test_reject_unprotected_corrupt_or_truncated(self):
        for reply in (
            usb.IDLE,
            b"",
            IDLE[:-1],
            b"\x80\x20" + IDLE[2:],
            IDLE[:-1] + b"\0",
        ):
            with self.subTest(length=len(reply)), self.assertRaises(RuntimeError):
                session.decode(KEY, reply)

    def test_envelope_length_and_offset(self):
        for data in (b"", bytes(47), bytes(48)):
            with self.assertRaises(RuntimeError):
                session.unwrap(WRAPPING, data)

    def test_wire(self):
        host, machine = socket.socketpair()
        with host, machine:
            machine.sendall(IDLE)
            self.assertEqual(
                usb.transfer(host.fileno(), STATUS, 1, allow_protected=True), IDLE
            )
            self.assertEqual(machine.recv(64), STATUS)
            machine.sendall(IDLE)
            with self.assertRaisesRegex(RuntimeError, "encrypted"):
                usb.exchange(host.fileno(), session.STATUS)

    def test_private_file(self):
        with tempfile.TemporaryDirectory() as directory:
            file = Path(directory) / "test"
            file.write_bytes(WRAPPING)
            file.chmod(0o600)
            self.assertEqual(session.load_wrapping_key(file), WRAPPING)
            link = file.with_suffix(".link")
            link.symlink_to(file)
            with self.assertRaises(OSError):
                session.load_wrapping_key(link)
            file.chmod(0o644)
            with self.assertRaises(RuntimeError):
                session.load_wrapping_key(file)
            file.chmod(0o600)
            file.write_bytes(WRAPPING + b"x")
            with self.assertRaises(RuntimeError):
                session.load_wrapping_key(file)


class SessionTests(unittest.TestCase):
    def setUp(self):
        for name, value in [
            ("poll_status", usb.IDLE),
            ("axes", (1, 2, 3, 4)),
            ("buttons", 0),
            ("transfer", ENVELOPE),
            ("wait_for_button", None),
            ("clear_button", None),
        ]:
            mock = patch.object(usb, name, return_value=value)
            setattr(self, name, mock.start())
            self.addCleanup(mock.stop)

        mock = patch.object(
            usb, "exchange", return_value=bytes.fromhex("0008 fffeff2f 27b5 0000")
        )
        self.firmware = mock.start()
        self.addCleanup(mock.stop)

    def test_firmware_fields(self):
        self.assertEqual(session.firmware_version(7), (10165, 0))
        self.firmware.assert_called_once_with(7, b"\x12\0\0\0")

    def test_unexpected_firmware_layout(self):
        self.firmware.return_value = b"\0\x06" + bytes(6)
        with self.assertRaisesRegex(RuntimeError, "firmware response"):
            session.check(7)
        self.transfer.assert_not_called()

    def test_probe_discards_opaque_reply(self):
        self.transfer.return_value = b"\0\x30\x01" + bytes(47)
        self.assertEqual(session.check(7), (10165, 0))
        self.transfer.assert_called_once()
        frame = self.transfer.call_args.args[1]
        self.assertEqual(len(frame), 51)
        self.assertEqual(frame[:3], b"\0\x31\xc7")
        self.assertIn(frame[3], range(2, 14))
        self.wait_for_button.assert_not_called()

    def test_probe_rejects_changed_axes(self):
        self.axes.side_effect = [(1, 2, 3, 4), (1, 2, 4, 4)]
        with self.assertRaisesRegex(RuntimeError, "changed"):
            session.check(7)

    def test_wrong_state_does_not_probe(self):
        self.poll_status.return_value = usb.LOADED
        with self.assertRaises(RuntimeError):
            session.check(7)
        self.transfer.assert_not_called()

    def test_protected_status_only(self):
        self.transfer.side_effect = [RESET_ACK, ENVELOPE, IDLE]
        session.check(7, WRAPPING)
        self.assertEqual(self.transfer.call_count, 3)
        self.assertEqual(self.transfer.call_args_list[0].args[1][:3], b"\x00\x04\xcf")
        self.assertEqual(self.transfer.call_args.args[1], STATUS)

    def test_encrypted_offline_provision_and_reload(self):
        def store(action, name, data):
            self.assertNotIn("FAKE123", name)
            if action == "encrypt":
                self.assertEqual(data, WRAPPING)
                return b"sealed"
            self.assertEqual(data, b"sealed")
            return WRAPPING

        with (
            tempfile.TemporaryDirectory() as folder,
            patch.object(offline, "_credential", side_effect=store),
        ):
            src = Path(folder) / "key"
            src.write_bytes(WRAPPING)
            src.chmod(0o600)
            self.transfer.side_effect = [
                RESET_ACK,
                ENVELOPE,
                IDLE,
                RESET_ACK,
                ENVELOPE,
                IDLE,
                RESET_ACK,
                ENVELOPE,
                b"bad",
            ]
            offline.check(7, folder, "FAKE123", provision=src)
            (stored,) = list((Path(folder) / "devices").glob("*.cred"))
            self.assertEqual(stored.read_bytes(), b"sealed")
            self.assertEqual(stored.stat().st_mode & 0o777, 0o600)
            offline.check(7, folder, "FAKE123")
            with self.assertRaisesRegex(RuntimeError, "No verified"):
                offline.check(7, folder, "OTHER")
            with (
                patch.object(session, "firmware_version", return_value=(10166, 0)),
                self.assertRaisesRegex(RuntimeError, "No verified"),
            ):
                offline.check(7, folder, "FAKE123")
            with self.assertRaisesRegex(RuntimeError, "protected response"):
                offline.check(7, folder, "FAKE123", provision=src)
            self.assertEqual(stored.read_bytes(), b"sealed")
            self.assertEqual(self.transfer.call_count, 9)

    def test_credential_failure_before_challenge(self):
        with tempfile.TemporaryDirectory() as folder:
            with self.assertRaisesRegex(RuntimeError, "No verified"):
                offline.check(7, folder, "FAKE123")
            with self.assertRaisesRegex(RuntimeError, "Firmware changed"):
                session.check(7, WRAPPING, expected_version=(10166, 0))
            self.transfer.assert_not_called()

    def arm(self):
        self.poll_status.side_effect = [
            usb.LOADED,
            usb.GO_PRESSED,
            usb.LOADED,
            usb.LOADED,
        ]
        self.buttons.side_effect = [0, usb.GO, 0, 0]

    @patch("slicebug.cricut.session.time.sleep")
    def test_empty_draw(self, sleep):
        self.arm()
        waits = []
        sleep.side_effect = lambda seconds: waits.append(
            (self.transfer.call_count, seconds)
        )
        self.transfer.side_effect = [
            RESET_ACK,
            ENVELOPE,
            LOADED,
            BEGIN_ACK,
            END_ACK,
            LOADED,
        ]
        session.check(7, WRAPPING, empty_draw=True)
        self.assertEqual(waits[-1], (5, 1.0))
        self.wait_for_button.assert_called_once_with(7, usb.GO, 90)
        self.assertEqual(
            [c.args[1] for c in self.transfer.call_args_list[2:]],
            [STATUS, BEGIN, END, STATUS],
        )

    @patch("slicebug.cricut.session.time.sleep")
    def test_end_draw_wrong_mat_state_stops_without_retry(self, _):
        self.arm()
        self.transfer.side_effect = [
            RESET_ACK,
            ENVELOPE,
            LOADED,
            BEGIN_ACK,
            END_ACK,
            IDLE,
        ]
        with self.assertRaisesRegex(
            RuntimeError, "Idle state after EndDraw unconfirmed"
        ):
            session.check(7, WRAPPING, empty_draw=True)
        self.assertEqual(self.transfer.call_count, 6)

    @patch("slicebug.cricut.session.time.sleep")
    def test_no_plaintext_fallback_or_retry(self, _):
        self.arm()
        self.transfer.side_effect = [RESET_ACK, ENVELOPE, usb.LOADED]
        with self.assertRaisesRegex(RuntimeError, "protected response"):
            session.check(7, WRAPPING, empty_draw=True)
        self.assertEqual(self.transfer.call_count, 3)

    @patch("slicebug.cricut.session.time.sleep")
    def test_tool_job_requires_go_and_echoes(self, _):
        self.arm()
        job = Mock()
        job.setup.return_value = [b"0", b"1", b">", b"?"]
        job.vectors.return_value = [b"B1", b"B2"]
        commands = [
            *job.setup.return_value,
            session.BEGIN,
            *job.vectors.return_value,
            session.END,
        ]
        responses = [session.encode(KEY, bytes([0, c[0], 0, 0, 0])) for c in commands]
        self.transfer.side_effect = [RESET_ACK, ENVELOPE, LOADED, *responses, LOADED]
        session.check(7, WRAPPING, job=job)
        self.wait_for_button.assert_called_once_with(7, usb.GO, 90)
        self.assertEqual(
            [c.args[1] for c in self.transfer.call_args_list[3:-1]],
            [session.encode(KEY, c) for c in commands],
        )

    @patch("slicebug.cricut.session.time.sleep")
    def test_buffered_draw_only_polls_status_after_end(self, sleep):
        self.arm()
        job = Mock()
        job.setup.return_value = []
        job.vectors.return_value = []
        settling = session.encode(KEY, bytes.fromhex("60 0a 01 00 00 00 00 00 00"))
        self.transfer.side_effect = [
            RESET_ACK,
            ENVELOPE,
            LOADED,
            BEGIN_ACK,
            END_ACK,
            settling,
            settling,
            LOADED,
        ]
        session.check(7, WRAPPING, job=job)
        self.assertEqual(
            [c.args[1] for c in self.transfer.call_args_list[2:]],
            [STATUS, BEGIN, END, STATUS, STATUS, STATUS],
        )

    @patch("slicebug.cricut.session.time.sleep")
    def test_buffered_draw_expires_without_resending(self, sleep):
        self.arm()
        job = Mock()
        job.setup.return_value = job.vectors.return_value = []
        settling = session.encode(KEY, session.DRAW_SETTLING[2:])
        self.transfer.side_effect = [
            RESET_ACK,
            ENVELOPE,
            LOADED,
            BEGIN_ACK,
            END_ACK,
            settling,
            settling,
        ]
        with (
            patch.object(session.time, "monotonic", side_effect=[0, 0.1, 91]),
            self.assertRaisesRegex(RuntimeError, "EndDraw unconfirmed"),
        ):
            session.check(7, WRAPPING, job=job)
        self.assertEqual(self.transfer.call_count, 7)

    @patch("slicebug.cricut.session.time.sleep")
    def test_buffered_draw_mat_loss_is_terminal(self, sleep):
        self.arm()
        job = Mock()
        job.setup.return_value = job.vectors.return_value = []
        settling = session.encode(KEY, session.DRAW_SETTLING[2:])
        self.transfer.side_effect = [
            RESET_ACK,
            ENVELOPE,
            LOADED,
            BEGIN_ACK,
            END_ACK,
            settling,
            IDLE,
        ]
        with self.assertRaisesRegex(RuntimeError, "EndDraw unconfirmed"):
            session.check(7, WRAPPING, job=job)
        self.assertEqual(self.transfer.call_count, 7)

    def test_missing_go_and_setup_failure_never_start_job(self):
        self.poll_status.return_value = usb.LOADED
        self.wait_for_button.side_effect = RuntimeError("timeout")
        job = Mock()
        with self.assertRaisesRegex(RuntimeError, "timeout"):
            session.check(7, WRAPPING, job=job)
        self.transfer.assert_not_called()
        job.setup.side_effect = RuntimeError("bad curve")
        with self.assertRaisesRegex(RuntimeError, "bad curve"):
            session.check(7, WRAPPING, job=job)
        self.assertEqual(self.wait_for_button.call_count, 1)
        self.transfer.assert_not_called()

    @patch.object(session, "_exchange")
    def test_machine_state_readback(self, exchange):
        body = bytes.fromhex("30 89 00 00 0c 0c 00 00 00 00 02 03 21")
        exchange.return_value = bytes.fromhex(
            "00 0d 30 00 00 00 0c 0c 00 00 00 00 02 03 21"
        )
        session._ack(7, KEY, body)
        for index in (3, 6, 12, 14):
            wrong = bytearray(exchange.return_value)
            wrong[index] ^= 1
            with (
                self.subTest(index=index),
                patch.object(session, "_exchange", return_value=bytes(wrong)),
                self.assertRaises(RuntimeError),
            ):
                session._ack(7, KEY, body)

    def test_wrong_tool_ack_stops_before_begin(self):
        self.arm()
        job = Mock()
        job.setup.return_value = [b"0", b"1"]
        self.transfer.side_effect = [RESET_ACK, ENVELOPE, LOADED, BEGIN_ACK]
        with self.assertRaisesRegex(RuntimeError, "0x30"):
            session.check(7, WRAPPING, job=job)
        self.assertEqual(self.transfer.call_count, 4)
        job.vectors.assert_not_called()

    def test_no_confirmation(self):
        self.poll_status.return_value = usb.LOADED
        self.wait_for_button.side_effect = RuntimeError("timeout")
        with self.assertRaisesRegex(RuntimeError, "timeout"):
            session.check(7, WRAPPING, empty_draw=True)
        self.transfer.assert_not_called()

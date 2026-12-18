"""Synthetic tests for native settings8 catalog decoding and wrapping-key selection."""

import base64
import hashlib
import json
import struct
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from slicebug.cricut import bridge_settings, linux_usb as usb, offline, session, settings8
from slicebug.cricut.protobufs.NativeModel_pb2 import SCAMANDER_MT, ZORRO_MT
from tests.test_session import ENVELOPE, IDLE, RESET_ACK, WRAPPING


def _varint(value: int) -> bytes:
    if value < 0:
        value &= (1 << 64) - 1
    out = bytearray()
    while value >= 0x80:
        out.append((value & 0x7F) | 0x80)
        value >>= 7
    out.append(value)
    return bytes(out)


def _field_varint(number: int, value: int) -> bytes:
    if value == 0:
        return b""
    return _varint(number << 3) + _varint(value)


def _field_bytes(number: int, data: bytes) -> bytes:
    return _varint((number << 3) | 2) + _varint(len(data)) + data


def _encode_bounds(low: float, high: float) -> str:
    (val,) = struct.unpack("<q", struct.pack("<ff", low, high))
    return str(val)


def _pack_interleaved_key(key: bytes, *, odd: bool, reverse: bool) -> str:
    """Inverse of FUN_00454750: build a 64-byte buffer that extracts `key`."""
    ordered = list(reversed(key)) if reverse else list(key)
    buf = bytearray(len(ordered) * 2)
    for idx, b in enumerate(ordered):
        buf[idx * 2 + (1 if odd else 0)] = b
        buf[idx * 2 + (0 if odd else 1)] = (idx * 17 + 3) & 0xFF
    return base64.b64encode(bytes(buf)).decode("ascii")


def _encode_record(
    *,
    key: bytes,
    cutter_stepper: int,
    low_fw: float,
    high_fw: float,
    odd: bool = False,
    reverse: bool = False,
    machine_id: int = 0,
) -> bytes:
    key_b64 = _pack_interleaved_key(key, odd=odd, reverse=reverse)
    return b"".join(
        [
            _field_bytes(2, key_b64.encode("ascii")),
            _field_varint(4, machine_id),
            _field_bytes(5, _encode_bounds(low_fw, high_fw).encode("ascii")),
            _field_varint(18, 0 if reverse else 1),
            _field_varint(43, cutter_stepper),
            _field_varint(50, 1 if odd else 0),
        ]
    )


def _encode_settings8(records: list[bytes], slice_bytes: bytes = b"K" * 33) -> str:
    catalog = b"".join(_field_bytes(2, rec) for rec in records)
    # Zero-pad to 16-byte block boundary (matching FUN_005cf150 trim).
    pad_len = (-len(catalog)) % 16 or 16
    padded = catalog + b"\x00" * pad_len
    part_b64 = base64.b64encode(slice_bytes).decode("ascii")
    assert len(part_b64) == 44
    combined = settings8._CATALOG_KEY_PREFIX + slice_bytes
    aes_key = bytes(
        combined[i] for i in range(len(combined) - 1, -1, -1) if (i & 1) == 0
    )[:32]
    enc = Cipher(algorithms.AES(aes_key), modes.ECB()).encryptor()
    ciphertext = enc.update(padded) + enc.finalize()
    rest_b64 = base64.b64encode(ciphertext).decode("ascii")
    assert len(rest_b64) >= 25
    return rest_b64[:25] + part_b64 + rest_b64[25:]


def _wrap_bridge_pair(settings8_str: str, settings3: str = "999999SliceBug@0.3") -> dict:
    mask = hashlib.sha512(settings3.encode("utf-8")).digest()
    raw = settings8_str.encode("utf-8")
    xored = bytes(b ^ mask[i % len(mask)] for i, b in enumerate(raw))
    return {
        "settings3": settings3,
        "settings8": base64.b64encode(xored).decode("ascii"),
    }


class Settings8Tests(unittest.TestCase):
    def test_firmware_lookup_value(self):
        self.assertAlmostEqual(settings8.firmware_lookup_value(10165, 0), 10.165000001)
        self.assertAlmostEqual(settings8.firmware_lookup_value(10165, 5), 10.165000005)

    def test_all_odd_reverse_combinations(self):
        target = bytes(range(10, 42))
        for odd in (False, True):
            for reverse in (False, True):
                with self.subTest(odd=odd, reverse=reverse):
                    rec = _encode_record(
                        key=target,
                        cutter_stepper=SCAMANDER_MT,
                        low_fw=10.0,
                        high_fw=11.0,
                        odd=odd,
                        reverse=reverse,
                    )
                    s8 = _encode_settings8([rec])
                    resolved = settings8.resolve_wrapping_key(
                        s8, firmware=(10165, 0), machine_type=SCAMANDER_MT
                    )
                    self.assertEqual(resolved, target)

    def test_strict_firmware_bounds_and_fallback(self):
        primary_key = b"\x11" * 32
        fallback_key = b"\x22" * 32
        s8 = _encode_settings8(
            [
                _encode_record(
                    key=primary_key,
                    cutter_stepper=SCAMANDER_MT,
                    low_fw=10.165,
                    high_fw=10.200,
                ),
                _encode_record(
                    key=fallback_key,
                    cutter_stepper=ZORRO_MT,
                    low_fw=0.0,
                    high_fw=0.0,
                ),
            ]
        )
        # 10.165000001 > float32(10.165) (approx 10.164999961853027) -> matches primary
        self.assertEqual(
            settings8.resolve_wrapping_key(s8, firmware=(10165, 0)), primary_key
        )
        # Strict upper bound: 10.250 > 10.200 -> falls back to ZORRO_MT
        self.assertEqual(
            settings8.resolve_wrapping_key(s8, firmware=(10250, 0)), fallback_key
        )
        # Exact lower boundary (low_fw == 10.0, fw_value == 10.0 is impossible since frac >= 1e-6,
        # test with low_fw=10.5) -> falls back to ZORRO_MT
        self.assertEqual(
            settings8.resolve_wrapping_key(s8, firmware=(10000, 0)), fallback_key
        )

    def test_serial_mix_when_machine_id_is_five(self):
        base_key = bytearray(range(32))
        serial = "A123456BC789"
        expected = bytearray(base_key)
        expected[2] = ord(serial[0])
        expected[5] = ord(serial[2])
        expected[7] = ord(serial[5])
        expected[10] = ord(serial[9])
        expected[13] = ord(serial[11])
        s8 = _encode_settings8(
            [
                _encode_record(
                    key=bytes(base_key),
                    cutter_stepper=SCAMANDER_MT,
                    low_fw=10.0,
                    high_fw=11.0,
                    machine_id=5,
                )
            ]
        )
        self.assertEqual(
            settings8.resolve_wrapping_key(s8, firmware=(10165, 0), serial=serial),
            bytes(expected),
        )
        # Short serial (< 12 bytes) leaves key untouched per FUN_0047a620.
        self.assertEqual(
            settings8.resolve_wrapping_key(s8, firmware=(10165, 0), serial="1234567890"),
            bytes(base_key),
        )

    def test_offline_provision_and_use_from_cached_settings(self):
        s8 = _encode_settings8(
            [
                _encode_record(
                    key=WRAPPING,
                    cutter_stepper=SCAMANDER_MT,
                    low_fw=10.0,
                    high_fw=11.0,
                )
            ]
        )
        pair = _wrap_bridge_pair(s8)

        def fake_cred(action, name, data):
            if action == "encrypt":
                self.assertEqual(data, WRAPPING)
                return b"sealed-from-settings8"
            self.assertEqual(data, b"sealed-from-settings8")
            return WRAPPING

        with (
            tempfile.TemporaryDirectory() as folder,
            patch.object(usb, "poll_status", return_value=usb.IDLE),
            patch.object(usb, "axes", return_value=(1, 2, 3, 4)),
            patch.object(usb, "buttons", return_value=0),
            patch.object(
                usb, "exchange", return_value=bytes.fromhex("0008 fffeff2f 27b5 0000")
            ),
            patch.object(
                usb,
                "transfer",
                side_effect=[
                    RESET_ACK,
                    ENVELOPE,
                    IDLE,
                    RESET_ACK,
                    ENVELOPE,
                    IDLE,
                    RESET_ACK,
                    ENVELOPE,
                    IDLE,
                ],
            ),
            patch.object(offline, "_credential", side_effect=fake_cred),
        ):
            bridge_settings.save(folder, pair)
            # 1. Direct --offline falls back to cached bridge-settings.json when no .cred exists.
            self.assertEqual(offline.check(7, folder, "FAKE123456"), (10165, 0))
            # 2. --provision-settings verifies live status and seals credential with systemd-creds.
            self.assertEqual(
                offline.check(
                    7, folder, "FAKE123456", from_settings=True, save_credential=True
                ),
                (10165, 0),
            )
            creds = list((Path(folder) / "devices").glob("*.cred"))
            self.assertEqual(len(creds), 1)
            self.assertEqual(creds[0].read_bytes(), b"sealed-from-settings8")
            # 3. Remove bridge-settings.json; --offline still works via systemd-creds.
            bridge_settings.cache_path(folder).unlink()
            self.assertEqual(offline.check(7, folder, "FAKE123456"), (10165, 0))

    def test_rejects_corrupt_settings8(self):
        for bad in ("", "short", "A" * 25 + "!" * 44 + "B" * 32):
            with self.subTest(bad=bad), self.assertRaises(RuntimeError):
                settings8.resolve_wrapping_key(bad, firmware=(10165, 0))

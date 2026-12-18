"""Stock Maker 3 USB session checks. The local bridge key is unrelated.

The Maker 3 has verified protected status over native USB.
The protected codec follows static analysis of the Windows 10.16.114 helper.
"""

import os
import secrets
import stat
import struct
import time

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from slicebug.cricut import linux_usb as usb
from slicebug.cricut import maker3

STATUS = b"\x60\x00\x00\x00"
BEGIN = b"\x21\x00\x00\x00"
END = b"\x22\x00\x00\x00"
# Observed after EndDraw on a loaded Maker 3 before it returned to idle.
DRAW_SETTLING = bytes.fromhex("00 09 60 0a 01 00 00 00 00 00 00")


def load_wrapping_key(path):
    """Accept one externally provisioned binary key, never a key on argv."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        meta = os.fstat(fd)
        if (
            not stat.S_ISREG(meta.st_mode)
            or meta.st_uid != os.getuid()
            or meta.st_mode & 0o077
        ):
            raise RuntimeError(
                "Use a private regular file owned by this user (mode 0600)."
            )
        data = os.read(fd, 33)
    finally:
        os.close(fd)
    if len(data) != 32:
        raise RuntimeError("Expected one provisioned 32-byte binary wrapping key.")
    return data


def firmware_version(fd):
    """Decode only the eight-byte, stock Maker 3 CheckFirmware reply."""
    reply = usb.exchange(fd, b"\x12\0\0\0")
    if len(reply) != 10 or reply[:2] != b"\0\x08":
        raise RuntimeError("Unexpected Maker 3 firmware response.")
    high, low = struct.unpack(">hh", reply[6:])
    if high <= 0 or low < 0:
        raise RuntimeError("Invalid Maker 3 firmware fields.")
    return high, low


def reset_aes(fd):
    """Send ZorroResetAESCommand (0xcf + 3 random bytes) before NewAES."""
    request = b"\x00\x04\xcf" + secrets.token_bytes(3)
    reply = usb.transfer(fd, request, timeout=5)
    if len(reply) < 2:
        raise RuntimeError("Unexpected ResetAES response. No protected commands sent.")
    return reply


def new_aes(fd):
    # The encrypted response is opaque. Its first byte can coincidentally be
    # an error marker, so never run the plaintext error decoder over it.
    request = (
        b"\x00\x31\xc7" + bytes([2 + secrets.randbelow(12)]) + secrets.token_bytes(47)
    )
    reply = usb.transfer(fd, request, timeout=5)
    if len(reply) != 50 or reply[:2] != b"\x00\x30":
        raise RuntimeError("Unexpected NewAES response. No protected commands sent.")
    return reply[2:]


def _cipher(key):
    if len(key) != 32:
        raise RuntimeError("Expected a 256-bit device key.")
    # ECB is the observed hardware format. This is not a general-purpose cipher.
    return Cipher(algorithms.AES(key), modes.ECB())


def unwrap(wrapping_key, reply):
    if len(reply) != 48:
        raise RuntimeError("Invalid NewAES envelope length.")
    decoder = _cipher(wrapping_key).decryptor()
    envelope = decoder.update(reply) + decoder.finalize()
    offset = envelope[0]
    if not 1 <= offset <= len(envelope) - 32:
        raise RuntimeError("Invalid session envelope. Check the provisioned material.")
    return envelope[offset : offset + 32]


def encode(key, body):
    # Include the plain big-endian length in the encrypted bytes. Reserve
    # one checksum byte even when the inner frame is already block aligned.
    inner = struct.pack(">H", len(body)) + body
    padded = inner + bytes(15 - len(inner) % 16) + bytes([sum(inner) & 255])
    encoder = _cipher(key).encryptor()
    ciphertext = encoder.update(padded) + encoder.finalize()
    return struct.pack(">H", 0x8000 | len(ciphertext)) + ciphertext


def decode(key, reply):
    if (
        len(reply) < 18
        or (len(reply) - 2) % 16
        or int.from_bytes(reply[:2], "big") != (0x8000 | (len(reply) - 2))
    ):
        raise RuntimeError("Expected a protected response. Stopping without retry.")
    decoder = _cipher(key).decryptor()
    inner = decoder.update(reply[2:]) + decoder.finalize()
    if (sum(inner[:-1]) & 255) != inner[-1]:
        raise RuntimeError("Protected response checksum mismatch.")
    # The stock response reader normalizes a reversed short length.
    header = inner[:2] if inner[0] == 0 else inner[1::-1]
    size = int.from_bytes(header, "big")
    if not 1 <= size <= len(inner) - 3:
        raise RuntimeError("Invalid protected response length.")
    body = inner[2 : 2 + size]
    if body[0] == 1 and size >= 6:
        raise RuntimeError(f"Protected command rejected (code {body[5]}).")
    return header + body


def _exchange(fd, key, body):
    request = encode(key, body)
    reply = usb.transfer(fd, request, timeout=5, allow_protected=True)
    return decode(key, reply)


def _ack(fd, key, body):
    reply = _exchange(fd, key, body)
    # The Maker 3 reports the resulting state for configuration commands.
    # Its 0x30 response clears the request flags and echoes the geometry,
    # pressure selector and encoder count. Compare the entire remaining body.
    if body[0] == 0x30 and len(body) == 13 and reply == b"\x00\x0d\x30\x00" + body[2:]:
        return
    if body[0] in (0x31, 0x3E, 0x3F) and reply == struct.pack(">H", len(body)) + body:
        return
    if len(reply) != 7 or reply[:4] != bytes([0, 5, 0, body[0]]):
        raise RuntimeError(
            f"Unconfirmed draw state for 0x{body[0]:02x} (reply {reply[:48].hex(' ')}). Inspect the cutter before continuing."
        )


def check(
    fd,
    wrapping_key=None,
    *,
    empty_draw=False,
    timeout=90,
    expected_version=None,
    job=None,
):
    """Use the locked port for one bounded test. Never retry a failed exchange."""
    drawing = empty_draw or job is not None
    if drawing:
        if wrapping_key is None:
            raise RuntimeError("A provisioned key is required for drawing.")
        maker3.check_loaded(fd)
        if job is not None:
            setup = job.setup(fd)
            print(
                "Rehearsal uses real tool motion. Remove both tools, close both clamps and keep clear."
                if job.empty_clamps
                else "Check the cardstock and selected tool. Secure both clamps and keep clear.",
                flush=True,
            )
        else:
            print(
                "Loaded empty mat only. Empty and close both clamps and keep the path clear.",
                flush=True,
            )
        usb.wait_for_button(fd, usb.GO, timeout)
        if usb.poll_status(fd) != usb.GO_PRESSED or usb.buttons(fd) != usb.GO:
            raise RuntimeError("Go press unconfirmed.")
        usb.clear_button(fd, usb.GO)
        time.sleep(0.35)
        maker3.check_loaded(fd)
    expected = usb.LOADED if drawing else usb.IDLE
    if usb.poll_status(fd) != expected or usb.buttons(fd):
        raise RuntimeError("Unexpected mat or panel state. No session requested.")
    start = usb.axes(fd)
    version = firmware_version(fd)
    if expected_version is not None and expected_version != version:
        raise RuntimeError("Firmware changed. No session requested.")
    if wrapping_key is not None:
        reset_aes(fd)
    envelope = new_aes(fd)
    if wrapping_key is None:
        if usb.poll_status(fd) != expected or usb.buttons(fd) or usb.axes(fd) != start:
            raise RuntimeError("Machine state changed during the probe.")
        return version
    key = unwrap(wrapping_key, envelope)
    if _exchange(fd, key, STATUS) != expected:
        raise RuntimeError("Protected status did not match the idle machine.")
    if drawing:
        if job is not None:
            for command in setup:
                _ack(fd, key, command)
        _ack(fd, key, BEGIN)
        if job is not None:
            for body in job.vectors():
                _ack(fd, key, body)
        _ack(fd, key, END)
        # An acknowledgement can precede the end of buffered motion.
        # Poll only status and only while the known loaded transition persists.
        time.sleep(1.0)
        final = _exchange(fd, key, STATUS)
        if job is not None and final == DRAW_SETTLING:
            deadline = time.monotonic() + 90
            while final == DRAW_SETTLING and time.monotonic() < deadline:
                time.sleep(0.5)
                final = _exchange(fd, key, STATUS)
        if final != expected:
            detail = (
                f"status {final.hex(' ')}"
                if len(final) == len(expected) and final[:3] == expected[:3]
                else "unexpected status frame"
            )
            raise RuntimeError(f"Idle state after EndDraw unconfirmed ({detail}).")
    return version

"""Poll one USB Cricut Maker 3 on Linux without starting a job."""

import os
import select
import sys
import time
from pathlib import Path

from slicebug.exceptions import UserError


def find_maker():
    ports = []
    for tty in Path("/sys/class/tty").glob("ttyACM*"):
        usb = (tty / "device").resolve().parent
        try:
            ids = [
                (usb / name).read_text().strip() for name in ("idVendor", "idProduct")
            ]
        except FileNotFoundError:
            continue
        if ids == ["20d3", "0028"]:
            ports.append(Path("/dev") / tty.name)
    if len(ports) != 1:
        raise RuntimeError(f"Expected one USB Maker 3 (20d3:0028), found {len(ports)}.")
    return ports[0]


def poll_status(fd):
    # GetMachineStatus, with a two-byte big-endian body length.
    request = bytes.fromhex("00 04 60 00 00 00")
    if select.select([fd], [], [], 0.1)[0]:
        raise RuntimeError("Unexpected input on port. No request sent.")
    if os.write(fd, request) != len(request):
        raise RuntimeError("Incomplete status request.")
    deadline = time.monotonic() + 2
    reply = bytearray()
    while len(reply) < 11:
        remaining = deadline - time.monotonic()
        if remaining <= 0 or not select.select([fd], [], [], remaining)[0]:
            raise RuntimeError(f"Status timed out after receiving {len(reply)} bytes.")
        chunk = os.read(fd, 11 - len(reply))
        if not chunk:
            raise RuntimeError("Cricut disconnected during status read.")
        reply.extend(chunk)
        if len(reply) >= 3 and reply[:3] != b"\x00\x09\x60":
            raise RuntimeError("Unexpected status length or command code.")
    return reply


def read_status():
    import fcntl
    import termios
    import tty

    port = find_maker()
    fd = os.open(port, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        fcntl.ioctl(fd, termios.TIOCEXCL)
        try:
            original = termios.tcgetattr(fd)
            try:
                tty.setraw(fd, termios.TCSANOW)
                return port, poll_status(fd)
            finally:
                termios.tcsetattr(fd, termios.TCSANOW, original)
        finally:
            fcntl.ioctl(fd, termios.TIOCNXCL)
    finally:
        os.close(fd)


def status(args, config):
    if sys.platform != "linux":
        raise UserError("USB status is currently available on Linux only.")
    import termios

    try:
        port, reply = read_status()
    except PermissionError as exc:
        raise UserError(
            str(exc), "Check serial port permissions (see docs/linux.md)."
        ) from exc
    except (OSError, RuntimeError, termios.error) as exc:
        raise UserError(f"USB status failed: {exc}") from exc
    print(f"Cricut Maker 3 on {port} replied to GetMachineStatus: {reply.hex(' ')}")
    print("Two-way USB communication verified. Job readiness unknown.")

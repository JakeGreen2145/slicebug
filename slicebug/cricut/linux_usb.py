"""Native Linux USB transport for a single stock Maker 3."""

import math
import os
import select
import struct
import sys
import time
from contextlib import contextmanager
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


def exchange(fd, body, timeout=2):
    """Exchange a short, unencrypted Maker frame. Never replay a write."""
    request = struct.pack(">H", len(body)) + body
    if os.write(fd, request) != len(request):
        raise RuntimeError("Incomplete USB write.")
    deadline = time.monotonic() + timeout
    reply = bytearray()
    size = 2
    while len(reply) < size:
        remaining = deadline - time.monotonic()
        if remaining <= 0 or not select.select([fd], [], [], remaining)[0]:
            raise RuntimeError(f"USB timed out after receiving {len(reply)} bytes.")
        chunk = os.read(fd, size - len(reply))
        if not chunk:
            raise RuntimeError("Cricut disconnected during USB read.")
        reply.extend(chunk)
        if len(reply) == 2:
            size = int.from_bytes(reply, "big") + 2
            if not 3 <= size <= 66:
                raise RuntimeError(
                    "Invalid reply length or unexpected encrypted frame."
                )
    if len(reply) != size:
        raise RuntimeError("Unexpected response length.")
    if reply[2] == 1 and len(reply) >= 8:
        raise RuntimeError(f"Command 0x{reply[3]:02x} rejected (code {reply[7]}).")
    return bytes(reply)


def poll_status(fd):
    if select.select([fd], [], [], 0.1)[0]:
        raise RuntimeError("Unexpected input on port. No request sent.")
    reply = exchange(fd, bytes.fromhex("60 00 00 00"))
    if reply[:3] != bytes.fromhex("00 09 60"):
        raise RuntimeError("Unexpected status length or command code.")
    return reply


def axes(fd):
    reply = exchange(fd, b"\xbb")
    if reply[:3] != bytes.fromhex("00 11 bb"):
        raise RuntimeError("Unexpected four-axis position response.")
    values = struct.unpack(">ffff", reply[3:])
    if not all(map(math.isfinite, values)):
        raise RuntimeError("Invalid axis reading.")
    return values


def buttons(fd):
    reply = exchange(fd, bytes([0x73]))
    if reply[:3] != bytes.fromhex("00 06 73"):
        raise RuntimeError("Unexpected control panel response.")
    return reply[5]


@contextmanager
def open_maker():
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
                yield port, fd
            finally:
                termios.tcsetattr(fd, termios.TCSANOW, original)
        finally:
            fcntl.ioctl(fd, termios.TIOCNXCL)
    finally:
        os.close(fd)


def read_status():
    with open_maker() as (port, fd):
        return port, poll_status(fd)


def set_load_light(fd, flashing):
    reply = exchange(fd, bytes([0x78, 0x04, 0x20 if flashing else 0, 0]))
    if reply[:4] != bytes.fromhex("00 05 00 78"):
        raise RuntimeError("Load light request was not acknowledged.")


def clear_load_button(fd):
    clear = bytes.fromhex("71 04")
    if exchange(fd, clear)[2:] != clear or buttons(fd):
        raise RuntimeError("Cannot establish a clean Load button state.")


def wait_for_load_button(fd, timeout):
    # A latched press survives closing the USB port. Clear only the Load event.
    clear_load_button(fd)
    try:
        set_load_light(fd, True)
        print(
            f"Tap the flashing Load button within {timeout} seconds and stand clear.",
            flush=True,
        )
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            event = buttons(fd)
            # Bit 6 indicates a held key. Bit 2 alone is the released Load event.
            if event == 4 and time.monotonic() < deadline:
                return
            if event & ~0x44:
                raise RuntimeError(
                    f"Unexpected button event 0x{event:02x}. Motion cancelled."
                )
            time.sleep(0.2)
        raise RuntimeError("Load button timeout. No motion requested.")
    finally:
        set_load_light(fd, False)


def format_axes(values):
    x, y, z, theta = values
    return f"X={x:.5f} Y={y:.5f} Z={z:.7f} theta={theta:.5f}"


def supervised_motion(fd, motion, timeout):
    request = {"home-z": b"\xf0\x04", "tool-check": b"\xf0\x20"}[motion]
    idle = bytes.fromhex("00 09 60 68 00 00 00 00 00 00 00")
    if poll_status(fd) != idle:
        raise RuntimeError("Expected an idle Maker 3 with no mat loaded.")
    start = axes(fd)
    print(
        "Remove the mat and all tools. Close both empty clamps, open the lid and tray, and keep hands clear.",
        flush=True,
    )
    if motion == "tool-check":
        print("The carriage can cross the bed and lower clamp B.", flush=True)
    wait_for_load_button(fd, timeout)
    if poll_status(fd) != idle or buttons(fd) != 4:
        raise RuntimeError("Machine state changed while waiting. Motion cancelled.")
    before = axes(fd)
    time.sleep(0.25)
    # A button press shifted the resting X reading by 0.00165 inches on our
    # test machine. Require two fully stable samples after release.
    if (
        abs(before[0] - start[0]) > 0.002
        or before[1:] != start[1:]
        or axes(fd) != before
        or poll_status(fd) != idle
        or buttons(fd) != 4
    ):
        raise RuntimeError("Position or panel state changed. Motion cancelled.")

    print(f"Requesting one {motion} cycle. Stay clear until motion stops.", flush=True)
    reply = exchange(fd, request, timeout=15)
    if reply[:4] != bytes.fromhex("00 05 00 f0"):
        raise RuntimeError(
            "Unexpected motion reply. Inspect the cutter before continuing."
        )
    print(f"{motion} acknowledged.", flush=True)
    # The carriage can settle slightly after the acknowledgement. Poll only
    # read-only commands and never retry the motion if a reply is lost.
    previous = axes(fd)
    for _ in range(8):
        time.sleep(0.5)
        report = poll_status(fd)
        after = axes(fd)
        if report == idle and after == previous:
            break
        previous = after
    else:
        raise RuntimeError(
            "Idle position unconfirmed after motion. Inspect the cutter."
        )
    print(f"Before {format_axes(before)}")
    print(f"After  {format_axes(after)}")
    if before == after:
        print("Position unchanged. A cycle can return to the same position.")
    print("The cutter reports idle. Verify movement visually.")
    clear_load_button(fd)


def native(args):
    if sys.platform != "linux":
        raise UserError("Native Maker 3 USB control is available on Linux only.")
    import termios

    try:
        with open_maker() as (port, fd):
            if args.motion:
                return supervised_motion(fd, args.motion, args.timeout)
            reply = poll_status(fd)
            position = axes(fd)
            event = buttons(fd)
    except PermissionError as exc:
        raise UserError(
            str(exc), "Check serial port permissions (see docs/linux.md)."
        ) from exc
    except (OSError, RuntimeError, termios.error) as exc:
        raise UserError(f"USB command failed: {exc}") from exc
    print(f"Cricut Maker 3 on {port} replied to GetMachineStatus: {reply.hex(' ')}")
    print(f"Reported position {format_axes(position)}")
    print(f"Button flags 0x{event:02x}.")
    print("Mat loaded flag:", bool(reply[4] & 1))

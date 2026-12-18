"""Native Linux USB transport for a single stock Maker 3."""

import math
import os
import select
import struct
import time
from contextlib import contextmanager
from pathlib import Path

IDLE = bytes.fromhex("00 09 60 68 00 00 00 00 00 00 00")
LOADED = bytes.fromhex("00 09 60 68 01 00 00 00 00 00 00")
GO_PRESSED = bytes.fromhex("00 09 60 68 11 00 00 00 00 00 00")
LOAD = 4
GO = 2


def maker_ports():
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
    return ports


def find_maker():
    ports = maker_ports()
    if len(ports) != 1:
        raise RuntimeError(f"Expected one USB Maker 3 (20d3:0028), found {len(ports)}.")
    return ports[0]


def exchange(fd, body, timeout=2):
    """Exchange a short, unencrypted Maker frame. Never replay a write."""
    request = struct.pack(">H", len(body)) + body
    reply = transfer(fd, request, timeout)
    if reply[2] == 1 and len(reply) >= 8:
        raise RuntimeError(f"Command 0x{reply[3]:02x} rejected (code {reply[7]}).")
    return bytes(reply)


def transfer(fd, request, timeout, *, allow_protected=False):
    """Send one complete wire frame and bound the reply before reading its body."""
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
            header = int.from_bytes(reply, "big")
            if header & 0x8000 and not allow_protected:
                raise RuntimeError("Unexpected encrypted frame.")
            size = (header & 0x7FFF) + 2
            if not 3 <= size <= 66:
                raise RuntimeError(
                    "Invalid reply length or unexpected encrypted frame."
                )
    if len(reply) != size:
        raise RuntimeError("Unexpected response length.")
    return bytes(reply)


def poll_status(fd, timeout=2):
    if select.select([fd], [], [], 0.1)[0]:
        raise RuntimeError("Unexpected input on port. No request sent.")
    reply = exchange(fd, bytes.fromhex("60 00 00 00"), timeout=timeout)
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


def buttons(fd, timeout=2):
    reply = exchange(fd, bytes([0x73]), timeout=timeout)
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


def acknowledged(fd, request, timeout=2):
    reply = exchange(fd, request, timeout=timeout)
    if reply[:4] != bytes([0, 5, 0, request[0]]):
        raise RuntimeError(f"Unexpected acknowledgement for 0x{request[0]:02x}.")


def set_light(fd, button, flashing, timeout=2):
    pattern = {LOAD: 0x20, GO: 0x08}[button] if flashing else 0
    acknowledged(fd, bytes([0x78, button, pattern, 0]), timeout)


def clear_button(fd, button):
    # A latched press survives closing the USB port. Clear only this event.
    clear = bytes([0x71, button])
    if exchange(fd, clear)[2:] != clear or buttons(fd):
        raise RuntimeError("Cannot establish a clean control panel state.")


def wait_for_button(fd, button, timeout):
    name = {LOAD: "Load", GO: "Go"}[button]
    clear_button(fd, button)
    try:
        set_light(fd, button, True)
        print(
            f"Tap the flashing {name} button within {timeout} seconds and stand clear.",
            flush=True,
        )
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            event = buttons(fd)
            if event == button and time.monotonic() < deadline:
                return
            # Held keys have the corresponding bit in the high nibble.
            if event & ~(button | (button << 4)):
                raise RuntimeError(
                    f"Unexpected button event 0x{event:02x}. Motion cancelled."
                )
            time.sleep(0.2)
        raise RuntimeError(f"{name} button timeout. No motion requested.")
    finally:
        set_light(fd, button, False)


def format_axes(values):
    x, y, z, theta = values
    return f"X={x:.5f} Y={y:.5f} Z={z:.7f} theta={theta:.5f}"


def supervised_motion(fd, motion, timeout):
    request = {"home-z": b"\xf0\x04", "tool-check": b"\xf0\x20"}[motion]
    if poll_status(fd) != IDLE:
        raise RuntimeError("Expected an idle Maker 3 with no mat loaded.")
    start = axes(fd)
    print(
        "Remove the mat and all tools. Close both empty clamps, open the lid and tray, and keep hands clear.",
        flush=True,
    )
    if motion == "tool-check":
        print("The carriage can cross the bed and lower clamp B.", flush=True)
    wait_for_button(fd, LOAD, timeout)
    if poll_status(fd) != IDLE or buttons(fd) != 4:
        raise RuntimeError("Machine state changed while waiting. Motion cancelled.")
    before = axes(fd)
    time.sleep(0.25)
    # A button press shifted the resting X reading by 0.00165 inches on our
    # test machine. Require two fully stable samples after release.
    if (
        abs(before[0] - start[0]) > 0.002
        or before[1:] != start[1:]
        or axes(fd) != before
        or poll_status(fd) != IDLE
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
        if report == IDLE and after == previous:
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
    clear_button(fd, LOAD)

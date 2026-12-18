"""Supervised mat transport and tool-free optical travel on the stock Maker 3."""

import math
import struct
import time

from slicebug.cricut import linux_usb as usb
from slicebug.exceptions import UserError

# Measured difference between reported carriage position and optical scan
# target on the test Maker 3. Check every endpoint on the actual machine.
SENSOR_OFFSET = (0.896, -0.051)
TOLERANCE = 0.025
FEED_TIMEOUT = 20


def feed_mat(fd, action, timeout, *, cardstock=False, mat_height=12):
    if mat_height not in (12, 24):
        raise UserError("Use a 12 × 12 or 12 × 24 mat.")
    before, target = {"load": (usb.IDLE, usb.LOADED), "unload": (usb.LOADED, usb.IDLE)}[
        action
    ]
    if usb.poll_status(fd) != before:
        raise RuntimeError(
            f"Expected idle cutter with mat {'absent' if action == 'load' else 'loaded'} for {action}."
        )
    print(
        (
            f"Use a 12 × {mat_height} mat with flat, secured cardstock. Secure any installed tools and close both clamps. "
            if cardstock
            else f"Use an empty 12 × {mat_height} inch mat. Empty and close both clamps. "
        )
        + "Open the lid and tray and clear both sides of the rollers.",
        flush=True,
    )
    usb.clear_button(fd, usb.LOAD)
    if action == "load":
        # Normal mat, width, height and zero X/Y offsets, then enable sensing.
        usb.acknowledged(fd, struct.pack(">BBffff", 0x11, 0, 12, mat_height, 0, 0))
        usb.acknowledged(fd, b"\xed\x02")
        print("Align the mat under the guides against the rollers.", flush=True)
    if usb.poll_status(fd) != before or usb.buttons(fd):
        raise RuntimeError("Machine changed during mat setup.")
    # The firmware owns the feed. A button press can block USB replies for
    # several seconds. Never send a second feed request in response.
    try:
        usb.set_light(fd, usb.LOAD, True)
        print(
            f"Tap the flashing arrows once within {timeout} seconds and stand clear.",
            flush=True,
        )
        deadline = time.monotonic() + timeout
        pressed = False
        while time.monotonic() < deadline:
            event = usb.buttons(fd, timeout=FEED_TIMEOUT)
            if event & ~0x44:
                raise RuntimeError("Unexpected button during mat feed.")
            report = usb.poll_status(fd, timeout=FEED_TIMEOUT)
            if event == usb.LOAD and not pressed:
                pressed = True
                deadline = time.monotonic() + FEED_TIMEOUT
            if report == target and pressed:
                time.sleep(0.25)
                if usb.poll_status(fd, timeout=FEED_TIMEOUT) == target:
                    break
            time.sleep(0.12)
        else:
            raise RuntimeError(
                f"Mat {action} unconfirmed. Inspect the cutter before continuing."
            )
    finally:
        usb.set_light(fd, usb.LOAD, False, timeout=FEED_TIMEOUT)
    usb.clear_button(fd, usb.LOAD)
    print(f"Mat {action}ed. {usb.format_axes(usb.axes(fd))}")


def validate_points(coordinates):
    if not coordinates or len(coordinates) % 2:
        raise UserError("Supply one or more X Y pairs in inches.")
    if any(not math.isfinite(v) or not 1.25 <= v <= 11 for v in coordinates):
        raise UserError("Each X and Y must be between 1.25 and 11 inches.")
    return list(zip(coordinates[::2], coordinates[1::2]))


def check_loaded(fd):
    if usb.poll_status(fd) != usb.LOADED or usb.buttons(fd):
        raise RuntimeError(
            "Expected an idle Maker 3 with a loaded mat and no button events."
        )


def scan_to(fd, x, y):
    # Ask the optical sensor to scan to an absolute point with one expected
    # edge. Optical readings can vary even on a bare mat.
    frame = struct.pack(">BffB", 0xE2, x - SENSOR_OFFSET[0], y - SENSOR_OFFSET[1], 1)
    reply = usb.exchange(fd, frame, timeout=30)
    # The optical result describes the scan, not endpoint accuracy. A normal
    # scan can return edge data. Both 01 and 04 occurred with zero edges at
    # verified endpoints. Use separate axis and machine status checks below.
    if reply[:3] != bytes.fromhex("00 11 e2") or not (
        (reply[3] == 0 and reply[4] <= 3)
        or (reply[3] in (1, 4) and reply[4:6] == b"\0\0")
    ):
        raise RuntimeError(
            f"Unexpected optical response {reply.hex(' ')}. Inspect the mat."
        )
    check_loaded(fd)
    position = usb.axes(fd)
    print(
        f"Target X={x:.4f} Y={y:.4f}   Reported {usb.format_axes(position)}   Optical 0x{reply[3]:02x}",
        flush=True,
    )
    if max(abs(position[0] - x), abs(position[1] - y)) > TOLERANCE:
        raise RuntimeError(
            "XY position outside tolerance. Stopped before the next point."
        )
    return position


def move(fd, points, timeout):
    check_loaded(fd)
    start = usb.axes(fd)
    print(
        "Use a loaded, empty 12 × 12 inch mat. Empty and close both clamps, open the lid and tray and keep clear of the carriage and rollers."
    )
    print(f"Start {usb.format_axes(start)}")
    print(
        "Requested XY positions in inches:",
        " → ".join(f"({x:g}, {y:g})" for x, y in points),
        flush=True,
    )
    usb.wait_for_button(fd, usb.GO, timeout)
    if usb.poll_status(fd) != usb.GO_PRESSED or usb.buttons(fd) != usb.GO:
        raise RuntimeError("Go press unconfirmed. Motion cancelled.")
    usb.clear_button(fd, usb.GO)
    time.sleep(0.35)
    check_loaded(fd)
    current = usb.axes(fd)
    if (
        max(abs(a - b) for a, b in zip(start, current)) > 0.003
        or usb.axes(fd) != current
    ):
        raise RuntimeError("Position changed before travel. Motion cancelled.")
    usb.acknowledged(fd, b"\xe3\x01", timeout=10)
    try:
        for x, y in points:
            check_loaded(fd)
            current = scan_to(fd, x, y)
            if abs(current[2] - start[2]) > 0.002:
                raise RuntimeError("Unexpected Z change. Inspect the cutter.")
    finally:
        usb.acknowledged(fd, b"\xe3\x02", timeout=10)
    check_loaded(fd)
    print("Travel verified. Mat remains loaded.")

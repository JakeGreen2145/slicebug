"""Native Linux USB commands, including the local device bridge."""

import argparse
import sys

from slicebug.cli.device import device_cli
from slicebug.cricut import linux_usb as usb
from slicebug.cricut import maker3
from slicebug.exceptions import UserError


def native_register_args(subparsers):
    check = subparsers.add_parser(
        "status", help="Read USB Maker 3 status on Linux without moving the cutter."
    )
    check.set_defaults(cmd_handler=native, motion=None)
    device = subparsers.add_parser(
        "device",
        help="Inspect a Maker 3 and optionally compile a plan through the native bridge.",
    )
    device.add_argument("plan", nargs="?", type=argparse.FileType("r"))
    device.add_argument(
        "--trace",
        action="store_true",
        help="Rehearse XY on an empty 12 × 12 mat with both clamps empty. Requires physical button presses.",
    )
    device.add_argument(
        "--timeout", type=int, choices=range(1, 301), metavar="SECONDS", default=90
    )
    device.set_defaults(cmd_handler=native, motion="device")
    plot = subparsers.add_parser(
        "plot",
        help="Run supervised cardstock jobs on a loaded 12 × 12 or 12 × 24 mat.",
    )
    plot.add_argument("plan", type=argparse.FileType("r"))
    selection = plot.add_mutually_exclusive_group(required=True)
    selection.add_argument(
        "--tool", choices=("pen", "scoring_stylus", "fine_point_blade")
    )
    selection.add_argument(
        "--all-tools",
        action="store_true",
        help="Run every stage on one mat, with a new Go press per tool or pen color.",
    )
    plot.add_argument(
        "--legal",
        action="store_true",
        help="Allow longer strokes on 8.5 × 14 medium cardstock on a 12 × 24 mat.",
    )
    plot.add_argument(
        "--both-mounted",
        action="store_true",
        help="Stylus in A and blade in B throughout. Require Go for each, no keyboard swap prompt.",
    )
    plot.add_argument(
        "--empty-clamps",
        action="store_true",
        help="Rehearse the full tool motion and pressure with both tools removed.",
    )
    plot.add_argument(
        "--check",
        action="store_true",
        help="Check local settings and read pressure calibration without arming Go.",
    )
    plot.add_argument(
        "--timeout", type=int, choices=range(1, 301), metavar="SECONDS", default=90
    )
    plot.set_defaults(cmd_handler=native, motion="plot")
    session = subparsers.add_parser(
        "session", help="Check the stock Maker 3 USB session handshake."
    )
    access = session.add_mutually_exclusive_group(required=True)
    access.add_argument(
        "--probe",
        action="store_true",
        help="Request and discard a fresh session envelope on an idle, unloaded machine.",
    )
    access.add_argument(
        "--offline",
        action="store_true",
        help="Verify a fresh session using the saved device and firmware credential.",
    )
    access.add_argument(
        "--from-settings",
        action="store_true",
        help="Verify a fresh session using the cached settings8 catalog natively on Linux.",
    )
    access.add_argument(
        "--provision-settings",
        action="store_true",
        help="Resolve the wrapping key from cached settings8, verify against idle status, then store with systemd-creds.",
    )
    access.add_argument(
        "--provision-key-file",
        metavar="FILE",
        help="Verify an authorized key against idle status, then store it with systemd-creds.",
    )
    access.add_argument(
        "--wrapping-key-file",
        help="Check encrypted status with a private, authorized 32-byte device key file.",
    )
    session.add_argument(
        "--empty-draw",
        action="store_true",
        help="Also test BeginDraw and EndDraw with a loaded empty mat, empty clamps and a fresh Go press.",
    )
    session.add_argument(
        "--timeout", type=int, choices=range(1, 301), metavar="SECONDS", default=90
    )
    session.set_defaults(cmd_handler=native, motion="session", trace=False, plan=None)
    for name, help_text in (
        (
            "mat",
            "Load or unload a 12 × 12 or 12 × 24 inch mat with the physical arrows.",
        ),
        (
            "move",
            "Move to one or more absolute X Y pairs in inches on an empty 12 × 12 inch mat. Confirm with Go.",
        ),
        ("home-z", "Home the empty Maker 3 clamps vertically."),
        (
            "tool-check",
            "Run the Maker 3 tool check. The carriage travels sideways and clamp B lowers.",
        ),
    ):
        command = subparsers.add_parser(
            name,
            help=help_text,
            description=help_text
            + (
                " Use empty clamps for a bare mat. With --cardstock, secure any installed tools and close both clamps."
                if name == "mat"
                else " Remove all tools and close the empty clamps."
            )
            + " Open the lid and tray, and keep clear."
            + (
                " Remove the mat before starting."
                if name in ("home-z", "tool-check")
                else ""
            ),
        )
        if name == "mat":
            command.add_argument(
                "--mat-height",
                type=int,
                choices=(12, 24),
                default=12,
                help="Mat length in inches (default: 12).",
            )
            command.add_argument(
                "--cardstock",
                action="store_true",
                help="Use a mat with flat, secured cardstock.",
            )
            command.add_argument("action", choices=("load", "unload"))
        elif name == "move":
            command.add_argument(
                "coordinates",
                nargs="+",
                type=float,
                metavar="INCHES",
                help="X Y [X Y ...] in reported machine coordinates. X and Y must be 1.25 to 11 inches.",
            )
        command.add_argument(
            "--timeout",
            type=int,
            choices=range(1, 301),
            metavar="SECONDS",
            default=90,
            help="Wait 1-300 seconds for the flashing button (default: %(default)s).",
        )
        command.set_defaults(cmd_handler=native, motion=name)


def native(args):
    if sys.platform != "linux":
        raise UserError("Native Maker 3 USB control is available on Linux only.")
    if args.motion in ("device", "session"):
        return device_cli(args)
    import termios

    if args.motion == "move":
        points = maker3.validate_points(args.coordinates)
    try:
        with usb.open_maker() as (port, fd):
            if args.motion == "plot":
                from slicebug.cricut import plot

                return plot.run(port, fd, args)
            if args.motion == "mat":
                return maker3.feed_mat(
                    fd,
                    args.action,
                    args.timeout,
                    cardstock=args.cardstock,
                    mat_height=args.mat_height,
                )
            if args.motion == "move":
                return maker3.move(fd, points, args.timeout)
            if args.motion:
                return usb.supervised_motion(fd, args.motion, args.timeout)
            reply = usb.poll_status(fd)
            position = usb.axes(fd)
            event = usb.buttons(fd)
    except PermissionError as exc:
        raise UserError(
            str(exc), "Check serial port permissions (see docs/linux.md)."
        ) from exc
    except (OSError, RuntimeError, termios.error) as exc:
        raise UserError(f"USB command failed: {exc}") from exc
    print(f"Cricut Maker 3 on {port} replied to GetMachineStatus: {reply.hex(' ')}")
    print(f"Reported position {usb.format_axes(position)}")
    print(f"Button flags 0x{event:02x}.")
    print("Mat loaded flag:", bool(reply[4] & 1))

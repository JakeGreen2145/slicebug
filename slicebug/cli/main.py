import argparse
import os.path
import sys
import traceback

from slicebug.cli.bootstrap import bootstrap_register_args
from slicebug.cli.cut import cut_register_args
from slicebug.cli.list_materials import list_materials_register_args
from slicebug.cli.list_tools import list_tools_register_args
from slicebug.cli.plan import plan_register_args
from slicebug.config.config import Config
from slicebug.cricut.linux_usb import native
from slicebug.exceptions import ProtocolError, UserError
from slicebug.version import VERSION


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--version", action="version", version=VERSION)
    parser.add_argument("--profile", help="pick a machine profile to use")

    parser.add_argument(
        "--config-dir",
        default="~/.slicebug",
        help="Private SliceBug configuration directory (default: %(default)s)",
    )
    subparsers = parser.add_subparsers()
    check = subparsers.add_parser(
        "status", help="Read USB Maker 3 status on Linux without moving the cutter."
    )
    check.set_defaults(cmd_handler=native, motion=None)
    for name, help_text in (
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
            + " Remove the mat and tools, close the empty clamps, open the lid and tray, and keep clear. Tap the flashing Load button to authorize one cycle.",
        )
        command.add_argument(
            "--timeout",
            type=int,
            choices=range(1, 301),
            metavar="SECONDS",
            default=90,
            help="Wait 1-300 seconds for the physical Load button (default: %(default)s).",
        )
        command.set_defaults(cmd_handler=native, motion=name)

    bootstrap_register_args(subparsers)
    list_materials_register_args(subparsers)
    list_tools_register_args(subparsers)
    plan_register_args(subparsers)
    cut_register_args(subparsers)

    args = parser.parse_args()

    if "cmd_handler" not in args:
        parser.print_help()
        sys.exit(1)

    try:
        if args.cmd_handler is native:
            return native(args)
        config_root = os.path.abspath(os.path.expanduser(args.config_dir))
        config = Config.load(config_root, args.profile)

        dry_run = getattr(args, "dry_run", False)
        if args.cmd_needs_profile and config.profile is None and not dry_run:
            raise UserError(
                "A machine profile is required to run this command, but it was not found.",
                "Import your Design Space data or use --config-dir with a bootstrapped profile.",
            )

        if args.cmd_needs_keys and config.keys is None and not dry_run:
            raise UserError(
                "Keys are required to run this command, but they were not found.",
                "Import your Design Space data or use --config-dir with a bootstrapped profile.",
            )

        args.cmd_handler(args, config)
    except (OSError, ProtocolError) as err:
        sys.exit(f"Error: {err}")
    except UserError as err:
        message, resolution = err.args
        print(f"Error: {message}", file=sys.stderr)
        if resolution is not None:
            print(resolution, file=sys.stderr)
        sys.exit(1)
    except KeyboardInterrupt:
        if args.cmd_handler is native and args.motion:
            sys.exit(
                "Interrupted. A motion already sent may continue. Keep clear until the cutter stops."
            )
        raise
    except Exception as err:  # noqa: BLE001 - last-resort CLI diagnostic
        traceback.print_exception(err)
        print(file=sys.stderr)
        print("An unexpected error has occurred!", file=sys.stderr)
        print(
            "This might be a bug in slicebug or unexpected Cricut behavior.",
            file=sys.stderr,
        )
        if args.cmd_handler is native:
            sys.exit("Inspect the cutter before continuing.")
        print(
            "Try again. If the error persists, send a copy or screenshot of this "
            "error message (including the details above) to slicebug developers.",
            file=sys.stderr,
        )
        sys.exit(1)

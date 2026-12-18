"""Check settings without opening the cutter or sending a job."""

from slicebug.cricut import bridge_settings
from slicebug.cricut.protobufs.Bridge_pb2 import PBCommonBridge
from slicebug.exceptions import UserError


def settings_register_args(subparsers):
    parser = subparsers.add_parser(
        "settings", help="Prepare and validate the device bridge settings locally."
    )
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument(
        "--user-settings",
        metavar="FILE",
        help="An authorized Design Space UserSettings JSON export.",
    )
    source.add_argument(
        "--access-token-file",
        metavar="FILE",
        help="Fetch settings over HTTPS with an authorized private API token file.",
    )
    source.add_argument(
        "--cached", action="store_true", help="Verify the saved settings offline."
    )
    parser.add_argument(
        "--save",
        action="store_true",
        help="Replace this config's private settings cache after successful decoding.",
    )
    parser.set_defaults(cmd_handler=settings)


def settings(args):
    if args.cached:
        if args.save:
            raise UserError(
                "Choose an input file or online session to update the cache."
            )
        fields = bridge_settings.cached(args.config_dir)
    elif args.user_settings:
        fields = bridge_settings.from_file(args.user_settings)
    else:
        fields = bridge_settings.fetch(args.access_token_file)
    auth = bridge_settings.to_auth_data(fields)
    message = PBCommonBridge(authData=auth)
    if PBCommonBridge.FromString(message.SerializeToString()).authData != auth:
        raise UserError("Bridge settings round trip failed.")
    if args.save:
        bridge_settings.save(args.config_dir, fields)
        print("Saved the private bridge settings cache.")
    print(
        "Prepared authData.settings8 and verified protobuf serialization. No USB session opened."
    )

"""Check settings without opening the cutter or sending a job."""

from slicebug.cricut import bridge_settings, machine_sync, oauth
from slicebug.cricut.protobufs.Bridge_pb2 import PBCommonBridge
from slicebug.exceptions import UserError


def settings_register_args(subparsers):
    parser = subparsers.add_parser(
        "settings", help="Prepare and validate the device bridge settings locally."
    )
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument(
        "--check-auth",
        action="store_true",
        help="Check Cricut public OAuth metadata without signing in.",
    )
    source.add_argument(
        "--login",
        metavar="CLIENT_ID",
        help="Sign in with a registered public native OAuth client for this integration.",
    )
    parser.add_argument(
        "--callback-port",
        type=int,
        metavar="PORT",
        help="Registered 127.0.0.1 port for --login (default: automatic).",
    )
    parser.add_argument(
        "--callback-pem",
        metavar="FILE",
        help="Use a registered HTTPS loopback redirect with a private local certificate and key PEM (Linux).",
    )
    source.add_argument(
        "--import-materials",
        metavar="FILE",
        help="Install a private Maker 3 material snapshot offline. Requires --save.",
    )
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
    parser.add_argument(
        "--with-materials",
        action="store_true",
        help="Also sync a material profile using the attached Maker 3 serial and the same API grant. Requires --save.",
    )
    parser.set_defaults(cmd_handler=settings)


def settings(args):
    if (
        args.callback_port is not None or args.callback_pem is not None
    ) and args.login is None:
        raise UserError("Callback options require --login.")
    if args.with_materials and (
        not args.save or (args.login is None and not args.access_token_file)
    ):
        raise UserError("--with-materials requires --save and an online sign-in.")
    if args.import_materials is not None:
        if not args.save:
            raise UserError("Use --save to install a material snapshot.")
        count = machine_sync.import_snapshot(
            machine_sync.destination(args.config_dir), args.import_materials
        )
        print(
            f"Installed {count} Maker 3 materials offline. No network or USB commands."
        )
        return
    if args.check_auth:
        if args.save:
            raise UserError("--check-auth cannot save account settings.")
        oauth.check_provider()
        print(
            "Cricut advertises authorization code with S256 PKCE. No account access tested."
        )
        return
    machine = machine_sync.destination(args.config_dir) if args.with_materials else None
    if args.cached:
        if args.save:
            raise UserError(
                "Choose an input file or online session to update the cache."
            )
        fields = bridge_settings.cached(args.config_dir)
    elif args.user_settings is not None:
        fields = bridge_settings.from_file(args.user_settings)
    else:
        token = (
            oauth.login(
                args.login, args.callback_port or 0, callback_pem=args.callback_pem
            )
            if args.login is not None
            else bridge_settings.read_token(args.access_token_file)
        )
        fields = bridge_settings.fetch_authorized(token)
    auth = bridge_settings.to_auth_data(fields)
    message = PBCommonBridge(authData=auth)
    if PBCommonBridge.FromString(message.SerializeToString()).authData != auth:
        raise UserError("Bridge settings round trip failed.")
    if machine is not None:
        count = machine_sync.sync(machine, token)
        print(f"Saved {count} machine materials for offline use.")
    if args.save:
        bridge_settings.save(args.config_dir, fields)
        print("Saved the private bridge settings cache.")
    print(
        "Prepared authData.settings8 and verified protobuf serialization. No USB session opened."
    )

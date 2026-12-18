from slicebug.cricut import catalog


def catalog_register_args(subparsers):
    parser = subparsers.add_parser(
        "catalog", help="Look up the offline Maker 3 material guide."
    )
    parser.add_argument(
        "search", nargs="?", help="Material name or substring (default: all)."
    )
    parser.add_argument(
        "--sync",
        action="store_true",
        help="Update the public reference table from Cricut and save it for offline use.",
    )
    parser.set_defaults(cmd_handler=show_catalog)


def show_catalog(args):
    data = catalog.sync(args.config_dir) if args.sync else catalog.load(args.config_dir)
    rows = data["rows"]
    print(
        f"Maker 3 reference from Cricut Help, updated {data['updated']}. {len(rows)} rows."
    )
    if args.sync:
        print("Saved for offline lookup. Machine profiles unchanged.")
        if args.search is None:
            return
    if args.search:
        rows = [r for r in rows if args.search.casefold() in r[0].casefold()]
    if not rows:
        print("No matching material.")
        return
    width = max(13, max(len(r[0]) for r in rows))
    for name, pressure, multi, blade in [catalog.HEADERS, *rows]:
        print(f"{name:<{width}}  {pressure:>12}  {multi:>9}  {blade}")

"""Explicit account-backed sync for one attached Maker 3. No device commands."""

import http.client
import json
import re
from contextlib import closing
from pathlib import Path
from urllib.parse import urlencode

from slicebug.cricut import bridge_settings as api
from slicebug.cricut.material_settings import Material
from slicebug.cricut.tools import TOOLS
from slicebug.exceptions import UserError


def destination(root):
    from slicebug.cricut.bridge import serial
    from slicebug.cricut.linux_usb import find_maker

    try:
        machine = serial(find_maker())
    except RuntimeError as exc:
        raise UserError("Connect exactly one USB Maker 3 to sync materials.") from exc
    if not re.fullmatch("[a-zA-Z0-9]{6,32}", machine):
        raise UserError("Unexpected Maker 3 serial format.")
    root = Path(root).expanduser()
    manifest = root / "profiles.json"
    profile = {"version": 1, "profiles": {"maker3": {"serial": machine}}}
    if manifest.exists():
        try:
            matches = json.loads(manifest.read_bytes()) == profile
        except (ValueError, RecursionError):
            matches = False
        if not matches:
            raise UserError(
                "Existing profiles kept. Use a separate --config-dir for sync."
            )
    return root, machine, profile


def _convert(items):
    custom, dial = [], []
    try:
        for item in items:
            material = Material.from_json(item)
            if (
                not material.tools
                or not isinstance(material.global_id, int)
                or not all(
                    isinstance(v, str) and v.isprintable() and v
                    for v in (material.name, material.category)
                )
            ):
                raise UserError("Invalid material record.")
            (custom if item["dialPosition"] in (0, 1) else dial).append(item)
    except (KeyError, IndexError, TypeError, AttributeError, ValueError, OverflowError):
        raise UserError(
            "Unsupported machine material record. Profile unchanged."
        ) from None
    if not custom:
        raise UserError("No usable machine materials. Profile unchanged.")
    return {
        "customMaterials": {"materials": custom},
        "dialSettings": {"materials": dial},
    }


def sync(target, token):
    root, machine, profile = target
    params = urlencode({"match:tools": ",".join(t.cricut_api_name for t in TOOLS)})
    path = f"/materials/Machines/{machine}/materials?{params}"
    try:
        with closing(http.client.HTTPSConnection(api.API_HOST, timeout=30)) as conn:
            items = api.get_api(conn, path, api.auth_headers(token), material_list=True)
    except (OSError, http.client.HTTPException):
        raise UserError("Cricut materials HTTPS request failed.") from None
    data = _convert(items)
    dest = root / "profiles" / machine / "material_settings.json"
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    (root / "profiles").mkdir(mode=0o700, exist_ok=True)
    api.atomic_write(dest, json.dumps(data).encode())
    if not (root / "profiles.json").exists():
        api.atomic_write(root / "profiles.json", json.dumps(profile).encode())
    return len(data["customMaterials"]["materials"])

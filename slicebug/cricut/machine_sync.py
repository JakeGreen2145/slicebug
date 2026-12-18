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
    seen = set()
    try:
        for item in items:
            # The stock 10.16 catalog includes a nonbreaking space in one name.
            item = dict(item)
            for field in ("materialName", "tag"):
                item[field] = item[field].replace("\u00a0", " ")
            material = Material.from_json(item)
            if (
                not material.tools
                or type(material.global_id) is not int
                or material.global_id <= 0
                or material.global_id in seen
                or not all(
                    isinstance(v, str) and v.isprintable() and v
                    for v in (material.name, material.category)
                )
            ):
                raise UserError("Invalid material record.")
            seen.add(material.global_id)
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
    machine = target[1]
    if re.fullmatch(r"[0-9]{10}", machine):
        raise UserError(
            "The USB identifier is not a machine label serial. Use --import-materials."
        )
    params = urlencode({"match:tools": ",".join(t.cricut_api_name for t in TOOLS)})
    path = f"/materials/Machines/{machine}/materials?{params}"
    try:
        with closing(http.client.HTTPSConnection(api.API_HOST, timeout=30)) as conn:
            items = api.get_api(conn, path, api.auth_headers(token), material_list=True)
    except (OSError, http.client.HTTPException):
        raise UserError("Cricut materials HTTPS request failed.") from None
    return _save(target, _convert(items))


def import_snapshot(target, path):
    """Import a local Design Space material snapshot without network or motion."""
    raw = api._read(Path(path).expanduser(), private=True, limit=16 * 1024 * 1024)
    snapshot = api._json(raw, limit=16 * 1024 * 1024)
    if snapshot.get("usbSerial") != target[1] or not re.fullmatch(
        r"[A-Z][0-9]{6}[A-Z][A-Z0-9][0-9]{3}", str(snapshot.get("machineSerial", ""))
    ):
        raise UserError("Snapshot does not identify this connected Maker 3.")
    try:
        custom = snapshot["customMaterials"]["materials"]
        dial = snapshot["dialSettings"]["materials"]
        if not isinstance(custom, list) or not isinstance(dial, list):
            raise TypeError
        items = custom + dial
        for item in items:
            (machine,) = item["machineMaterials"]
            if machine["machineTypeId"] != 14 or machine["name"] != "scamander":
                raise UserError("Expected only Maker 3 materials.")
    except (KeyError, TypeError, ValueError):
        raise UserError("Malformed Maker 3 material snapshot.") from None
    data = _convert(items)
    for group in ("customMaterials", "dialSettings"):
        for attr in ("name", "namei18nKey"):
            if attr in snapshot[group]:
                data[group][attr] = snapshot[group][attr]
    data["machineSerial"] = snapshot["machineSerial"]
    return _save(target, data)


def _save(target, data):
    root, machine, profile = target
    dest = root / "profiles" / machine / "material_settings.json"
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    (root / "profiles").mkdir(mode=0o700, exist_ok=True)
    api.atomic_write(dest, json.dumps(data).encode())
    if not (root / "profiles.json").exists():
        api.atomic_write(root / "profiles.json", json.dumps(profile).encode())
    return len(data["customMaterials"]["materials"])

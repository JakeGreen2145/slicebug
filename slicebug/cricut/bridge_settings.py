"""Acquire a user's bridge settings without a Windows install or local device.

The account API token, local pipe key and machine session key are distinct.
This module only prepares the opaque settings8 field for PBCommonBridge.
"""

import base64
import hashlib
import http.client
import json
import os
import re
import stat
import tempfile
from contextlib import closing
from pathlib import Path

from slicebug.cricut.protobufs.NativeModel_pb2 import PBUserSettings
from slicebug.exceptions import UserError
from slicebug.version import VERSION

API_HOST = "apis.cricut.com"
CLIENT = f"SliceBug@{VERSION}"
MAX_SIZE = 4 * 1024 * 1024
CACHE_NAME = "bridge-settings.json"


def _json(raw, *, limit=MAX_SIZE, expected=dict):
    if len(raw) > limit:
        raise UserError("Settings response exceeds the size limit.")
    try:
        obj = json.loads(raw.decode("utf-8-sig"))
    except (ValueError, RecursionError):
        raise UserError("Expected a JSON settings object.") from None
    if not isinstance(obj, expected):
        raise UserError("Unexpected settings format.")
    return obj


def _read(path, *, private, limit):
    if os.name != "posix":
        raise UserError("Private bridge settings files require a POSIX system.")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise UserError("Expected a regular input file.")
        if private and (info.st_uid != os.getuid() or info.st_mode & 0o077):
            raise UserError("Use a private file owned by this user (mode 0600).")
        data = stream.read(limit + 1)
    if not data or len(data) > limit:
        raise UserError("Input is empty or exceeds the size limit.")
    return data


def select_fields(obj):
    if not isinstance(obj, dict) or not all(
        isinstance(obj.get(k), str) and obj[k] for k in ("settings3", "settings8")
    ):
        raise UserError("Missing settings3 or settings8 in user settings.")
    return {name: obj[name] for name in ("settings3", "settings8")}


def from_file(path, *, private=False):
    return select_fields(_json(_read(path, private=private, limit=MAX_SIZE)))


def to_auth_data(settings):
    """Perform the Electron-side transform also used by SliceBug bootstrap."""
    fields = select_fields(settings)
    try:
        mask = hashlib.sha512(fields["settings3"].encode("utf-8")).digest()
        encoded = fields["settings8"]
        data = base64.b64decode(encoded + "=" * (-len(encoded) % 4), validate=True)
        value = bytes(b ^ mask[i % len(mask)] for i, b in enumerate(data)).decode(
            "utf-8"
        )
    except (ValueError, UnicodeError):
        raise UserError(
            "Cannot decode settings8. Check the source and account context."
        ) from None
    if not value or "\x00" in value:
        raise UserError("Invalid settings8 value.")
    return PBUserSettings(settings8=value)


def get_api(connection, path, headers, *, material_list=False):
    connection.request("GET", path, headers=headers)
    with connection.getresponse() as response:
        if response.status in (401, 403):
            raise UserError(
                f"Cricut declined account authorization (HTTP {response.status})."
            )
        if response.status != 200:
            raise UserError(f"Cricut settings request failed (HTTP {response.status}).")
        limit = 32 * 1024 * 1024 if material_list else MAX_SIZE
        return _json(
            response.read(limit + 1),
            limit=limit,
            expected=list if material_list else dict,
        )


def fetch(token_file):
    """Use an already authorized API session. No browser store access or redirects."""
    return fetch_authorized(read_token(token_file))


def read_token(path):
    return _read(path, private=True, limit=16384).strip()


def auth_headers(token):
    if len(token) > 16384 or not re.fullmatch(rb"[a-zA-Z0-9._~+/=-]+", token):
        raise UserError("Invalid access token format.")
    return {
        "Authorization": "Bearer " + token.decode("ascii"),
        "Accept": "application/json",
        "X-Cricut-Client": CLIENT,
    }


def fetch_authorized(token):
    """Use a bearer access token in memory for the two settings requests."""
    headers = auth_headers(token)
    try:
        with closing(http.client.HTTPSConnection(API_HOST, timeout=20)) as conn:
            account = get_api(conn, "/v6/users/getloggedinuser", headers)
            identity = account.get("cricutId")
            if not isinstance(identity, (str, int)) or not re.fullmatch(
                r"[1-9][0-9]{0,19}", str(identity)
            ):
                raise UserError("Cricut did not supply a valid account ID.")
            response = get_api(
                conn, "/v4/Users/Settings", {**headers, "X-Local-ID": "0"}
            )
    except (OSError, http.client.HTTPException):
        raise UserError("Cricut HTTPS request failed.") from None
    # Match the client identity used on this request, including the version.
    return select_fields(
        {"settings3": str(identity) + CLIENT, "settings8": response.get("settings8")}
    )


def cache_path(config_root):
    return Path(config_root).expanduser() / CACHE_NAME


def save(config_root, settings):
    """Persist only the source pair, never the token or other account fields."""
    fields = select_fields(settings)
    to_auth_data(fields)
    dest = cache_path(config_root)
    raw = json.dumps(fields, ensure_ascii=False).encode()
    if len(raw) > MAX_SIZE:
        raise UserError("Settings exceed the cache size limit.")
    atomic_write(dest, raw)


def atomic_write(dest, raw):
    """Replace a private cache only after the new data is fully written."""
    dest.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=dest.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(raw)
        os.replace(tmp, dest)
    finally:
        Path(tmp).unlink(missing_ok=True)


def cached(config_root):
    return from_file(cache_path(config_root), private=True)

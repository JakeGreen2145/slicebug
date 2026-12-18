"""User-scoped, firmware-specific storage of a verified device credential."""

import hashlib
import json
import subprocess
from pathlib import Path

from slicebug.cricut import bridge_settings, linux_usb, session, settings8
from slicebug.exceptions import UserError


def _credential(action, name, data):
    try:
        p = subprocess.run(
            ["/usr/bin/systemd-creds", action, "--user", f"--name={name}", "-", "-"],
            input=data,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=10,
            check=True,
        )
    except (OSError, subprocess.SubprocessError):
        raise RuntimeError(
            "Device credential operation failed. Check systemd-creds --user."
        ) from None
    if not p.stdout or (action == "decrypt" and len(p.stdout) != 32):
        raise RuntimeError("Invalid device credential.")
    return p.stdout


def _machine_serial(root, usb_serial):
    """Return the saved 12-character label serial when available, else usb_serial."""
    profile = Path(root).expanduser() / "profiles" / usb_serial / "material_settings.json"
    try:
        raw = bridge_settings._read(profile, private=True, limit=16 * 1024 * 1024)
        data = json.loads(raw.decode("utf-8"))
    except (OSError, ValueError, UserError):
        return usb_serial
    machine_serial = data.get("machineSerial")
    if isinstance(machine_serial, str) and len(machine_serial) >= 12:
        return machine_serial
    return usb_serial


def _key_from_settings(root, usb_serial, version, settings_source=True):
    """Resolve the 32-byte wrapping key natively from private bridge settings."""
    try:
        if settings_source is True:
            fields = bridge_settings.cached(root)
        else:
            fields = bridge_settings.from_file(settings_source, private=True)
        auth = bridge_settings.to_auth_data(fields)
    except (OSError, UserError) as exc:
        raise RuntimeError(str(exc.args[0]) if isinstance(exc, UserError) else "Cannot read private bridge settings.") from None
    return settings8.resolve_wrapping_key(
        auth.settings8,
        firmware=version,
        serial=_machine_serial(root, usb_serial),
    )


def check(
    fd,
    root,
    serial,
    *,
    provision=None,
    from_settings=None,
    save_credential=False,
    empty_draw=False,
    job=None,
    timeout=90,
):
    """Verify one new session. Never persist ephemeral challenges or session keys."""
    provisioning = provision is not None or save_credential
    if job is not None and (provisioning or from_settings is not None or empty_draw):
        raise RuntimeError("Tool jobs require an offline credential.")
    if provisioning and empty_draw:
        raise RuntimeError("Provision with an idle, unloaded machine only.")
    expected = linux_usb.LOADED if empty_draw or job is not None else linux_usb.IDLE
    if linux_usb.poll_status(fd) != expected or linux_usb.buttons(fd):
        raise RuntimeError("Unexpected mat or panel state. No session requested.")
    version = session.firmware_version(fd)
    identity = f"20d3:0028/{serial}/{version[0]}/{version[1]}"
    name = "maker3-" + hashlib.sha256(identity.encode()).hexdigest()
    path = Path(root).expanduser() / "devices" / (name + ".cred")
    sealed = None
    if provision is not None:
        key = session.load_wrapping_key(provision)
        sealed = _credential("encrypt", name, key)
        if _credential("decrypt", name, sealed) != key:
            raise RuntimeError("Credential storage check failed.")
    elif from_settings is not None:
        key = _key_from_settings(root, serial, version, from_settings)
        if save_credential:
            sealed = _credential("encrypt", name, key)
            if _credential("decrypt", name, sealed) != key:
                raise RuntimeError("Credential storage check failed.")
    else:
        try:
            sealed_existing = bridge_settings._read(path, private=True, limit=16384)
        except FileNotFoundError:
            if job is None and bridge_settings.cache_path(root).is_file():
                key = _key_from_settings(root, serial, version, True)
            else:
                raise RuntimeError(
                    "No verified device credential for this Maker 3 and firmware. No session requested."
                ) from None
        except (OSError, UserError):
            raise RuntimeError("Cannot read the private device credential.") from None
        else:
            key = _credential("decrypt", name, sealed_existing)
    result = session.check(
        fd, key, empty_draw=empty_draw, timeout=timeout, expected_version=version, job=job
    )
    if sealed is not None:
        bridge_settings.atomic_write(path, sealed)
    return result

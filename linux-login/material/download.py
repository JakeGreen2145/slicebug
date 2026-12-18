#!/usr/bin/python3 -I
"""One bounded import through Design Space's own material service."""

import fcntl
import hashlib
import json
import os
import re
import shutil
import signal
import struct
import subprocess as sp
import sys
import tempfile
import time
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE / "session"))
from vault import mounted

RUNTIME = Path(os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")) / "cricut-session"
CIPHER = Path.home() / ".local/state/cricut-session/profile"
DESKTOP = Path(
    os.environ.get(
        "CRICUT_DESKTOP_DIR",
        str(Path(os.environ.get("XDG_DATA_HOME", str(Path.home() / ".local/share"))) / "cricut-rea/10.16.114/desktop"),
    )
)
SLICEBUG = shutil.which("slicebug") or str(Path.home() / ".local/bin/slicebug")
os.umask(0o077)


def _walk_asar(node, prefix=""):
    for name, ent in node["files"].items():
        key = prefix + name
        if "files" in ent:
            yield from _walk_asar(ent, key + "/")
        elif "offset" in ent:
            yield key, ent


def prepare(folder, serial):
    # The installed archive is never modified. Use its local materials service
    # on a temporary copy. No change to authentication or authorization logic.
    sha_file = DESKTOP / "linux-app/archive.sha256"
    if sha_file.is_file():
        sp.run(["sha256sum", "-c", "--status", "archive.sha256"], cwd=sha_file.parent, check=True)
    asar = Path(os.environ.get("CRICUT_APP_ASAR", str(DESKTOP / "app.asar")))
    with asar.open("rb") as source:
        _, hdr, _, n = struct.unpack("<4I", source.read(16))
        root = json.loads(source.read(n))
        files = dict(_walk_asar(root))
        for name, entry in files.items():
            if name.startswith("/") or ".." in Path(name).parts:
                raise ValueError("unexpected archive path")
            target = folder / name
            target.parent.mkdir(parents=True, exist_ok=True)
            source.seek(hdr + 8 + int(entry["offset"]))
            content = source.read(entry["size"])
            if "integrity" in entry:
                if hashlib.sha256(content).hexdigest() != entry["integrity"]["hash"]:
                    raise ValueError("archive integrity mismatch")
            if name == "design-space-app/main.js":
                anchor = b"getLogger(`srvcMachinesLocal`,`@cricut`,`shared/local-data`,Oi$2)}setFirmwareValues"
                if content.count(anchor) != 1:
                    raise ValueError("unsupported materials service")
                request = (
                    (BASE / "material/one-shot.js")
                    .read_text()
                    .replace("LABEL_SERIAL", serial)
                )
                content = content.replace(
                    anchor,
                    anchor.replace(
                        b"}setFirmwareValues", request.encode() + b"}setFirmwareValues"
                    ),
                )
            target.write_bytes(content)


def fetch(serial, folder):
    archive = folder / "app"
    events = folder / "events"
    events.mkdir()
    prepare(archive, serial)
    (folder / "label").write_text(serial)
    with mounted(CIPHER, RUNTIME / "home"):
        env = dict(os.environ, CRICUT_DOWNLOAD_DIR=str(folder))
        with sp.Popen(
            [BASE / "cricut-login", "--cricut-headless"],
            env=env,
            start_new_session=True,
        ) as proc:
            try:
                deadline = time.monotonic() + 65
                while proc.poll() is None and time.monotonic() < deadline:
                    if any(
                        (events / name).is_file()
                        for name in (
                            "materials.json",
                            "login-required",
                            "materials-failed",
                            "settings-denied",
                            "materials-denied",
                        )
                    ):
                        break
                    time.sleep(0.3)
            finally:
                (events / "stop").touch()
                try:
                    proc.wait(timeout=8)
                except sp.TimeoutExpired:
                    os.killpg(proc.pid, signal.SIGTERM)
                    proc.wait(timeout=5)
    for flag in (
        "home",
        "app",
        "settings-http-ok",
        "materials-started",
        "materials-http-ok",
        "material-cache",
        "materials-denied",
        "materials-failed",
        "login-required",
        "settings-denied",
    ):
        if (events / flag).is_file():
            print("Design Space event", flag)
    if (
        not (events / "materials-http-ok").exists()
        or not (events / "materials.json").is_file()
    ):
        raise RuntimeError("Materials request incomplete. Profile unchanged.")
    return events / "materials.json"


def usb_serial():
    serials = []
    for tty in Path("/sys/class/tty").glob("ttyACM*"):
        device = (tty / "device").resolve().parent
        ids = [
            (device / name).read_text().strip() for name in ("idVendor", "idProduct")
        ]
        if ids == ["20d3", "0028"]:
            serials.append((device / "serial").read_text().strip())
    if len(serials) != 1 or not re.fullmatch("[A-Za-z0-9]{6,32}", serials[0]):
        raise RuntimeError("Connect just one USB Maker 3.")
    return serials[0]


def main():
    root = Path.home() / ".slicebug"
    RUNTIME.mkdir(mode=0o700, exist_ok=True)
    with (RUNTIME / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        device = usb_serial()
        manifest = root / "profiles.json"
        if manifest.exists():
            profiles = json.loads(manifest.read_bytes())["profiles"]
            if (
                profiles.get("maker3", {}).get("serial") == device
                and (root / "profiles" / device / "material_settings.json").is_file()
            ):
                print("Using the installed Maker 3 profile. No network request.")
                return
            raise RuntimeError("An existing profile cannot be replaced automatically.")
        if not (CIPHER / "gocryptfs.conf").is_file():
            raise RuntimeError("Sign in with cricut-session login first.")
        label = RUNTIME / "label-id"
        if not label.exists():
            sp.run([BASE / "material/identify.py"], check=True)
        if not label.exists():
            raise RuntimeError("No machine serial supplied.")
        serial = label.read_text()
        if not re.fullmatch("[A-Z][0-9]{6}[A-Z][A-Z0-9][0-9]{3}", serial):
            label.unlink()
            raise RuntimeError("Check the serial on the machine label.")
        with tempfile.TemporaryDirectory(dir="/tmp", prefix="cricut-materials-") as tmp:
            result = fetch(serial, Path(tmp))
            if usb_serial() != device:
                raise RuntimeError("USB device changed. No profile installed.")
            snapshot = Path(tmp) / "snapshot.json"
            data = json.loads(result.read_bytes())
            data["usbSerial"] = device
            data["machineSerial"] = serial
            snapshot.write_text(json.dumps(data))
            sp.run(
                [
                    "bwrap",
                    "--unshare-net",
                    "--ro-bind",
                    "/",
                    "/",
                    "--bind",
                    root,
                    root,
                    "--dev",
                    "/dev",
                    "--proc",
                    "/proc",
                    "--",
                    SLICEBUG,
                    "settings",
                    "--import-materials",
                    snapshot,
                    "--save",
                ],
                check=True,
            )
            label.unlink()
            print("One-time materials download complete. The app has stopped.")


if __name__ == "__main__":
    try:
        (Path.home() / ".slicebug").mkdir(mode=0o700, exist_ok=True)
        main()
    except BlockingIOError:
        sys.exit(
            "The encrypted profile is busy. Stop the managed app before importing."
        )
    except RuntimeError as exc:
        sys.exit(str(exc))
    except (OSError, ValueError, KeyError, sp.SubprocessError):
        sys.exit("Material import stopped. Check the profile and desktop keyring.")

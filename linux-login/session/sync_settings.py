#!/usr/bin/python3 -I
"""One-time sync of Design Space bridge settings (settings3/settings8) for offline use."""

import fcntl
import os
import shutil
import signal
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
SLICEBUG = shutil.which("slicebug") or str(Path.home() / ".local/bin/slicebug")
os.umask(0o077)


def fetch(folder):
    events = folder / "events"
    events.mkdir(mode=0o700)
    flag = folder / "export-flag"
    flag.touch(mode=0o600)
    with mounted(CIPHER, RUNTIME / "home"):
        env = dict(os.environ, CRICUT_SETTINGS_SYNC_DIR=str(folder))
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
                            "bridge-settings.json",
                            "login-required",
                            "settings-denied",
                            "bridge-invalid",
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
    for name in (
        "home",
        "settings-http-ok",
        "user-settings",
        "bridge-fields",
        "bridge-validated",
        "bridge-invalid",
        "login-required",
        "settings-denied",
    ):
        if (events / name).is_file():
            print("Design Space event:", name)
    target = events / "bridge-settings.json"
    if not target.is_file():
        raise RuntimeError(
            "Bridge settings were not received. Check sign-in with cricut-session login."
        )
    return target


def main():
    root = Path.home() / ".slicebug"
    root.mkdir(mode=0o700, exist_ok=True)
    RUNTIME.mkdir(mode=0o700, exist_ok=True)
    with (RUNTIME / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if not (CIPHER / "gocryptfs.conf").is_file():
            raise RuntimeError("Sign in with cricut-session login first.")
        with tempfile.TemporaryDirectory(dir="/tmp", prefix="cricut-settings-") as tmp:
            result = fetch(Path(tmp))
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
                    "--user-settings",
                    result,
                    "--save",
                ],
                check=True,
            )
            print("One-time settings sync complete. The app has stopped.")


if __name__ == "__main__":
    try:
        main()
    except BlockingIOError:
        sys.exit(
            "The encrypted profile is busy. Stop the managed app before syncing settings."
        )
    except RuntimeError as exc:
        sys.exit(str(exc))
    except (OSError, ValueError, KeyError, sp.SubprocessError):
        sys.exit("Settings sync stopped. Check the profile and desktop keyring.")

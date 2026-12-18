#!/usr/bin/python3
"""One private Design Space profile. Only the official app handles authentication."""

import fcntl
import os
import signal
import subprocess as sp
import sys
import time
from pathlib import Path

from vault import mounted

ROOT = Path(__file__).resolve().parents[1]
HOME = Path.home()
RUNTIME = Path(os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")) / "cricut-session"
EVENTS = RUNTIME / "events"
CIPHER = HOME / ".local/state/cricut-session/profile"
MODES = ("desktop", "headless")
MARKERS = (
    "user-settings",
    "bridge-fields",
    "bridge-validated",
    "settings-http-ok",
    "settings-denied",
    "bridge-invalid",
    "user-cache",
    "material-cache",
    "home",
    "tabs",
    "app",
    "login-required",
    "stop",
    "error",
    "mounted",
)
os.umask(0o077)


def mark(name):
    try:
        (EVENTS / name).touch(mode=0o600, exist_ok=False)
    except FileExistsError:
        pass


def run(mode):
    RUNTIME.mkdir(mode=0o700, exist_ok=True)
    if (
        RUNTIME.is_symlink()
        or RUNTIME.stat().st_uid != os.getuid()
        or RUNTIME.stat().st_mode & 0o077
    ):
        raise RuntimeError("invalid runtime directory")
    lock = (RUNTIME / "lock").open("a")
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    EVENTS.mkdir(mode=0o700, exist_ok=True)
    for flag in MARKERS:
        (EVENTS / flag).unlink(missing_ok=True)
    stopping = False

    def stop(*_):
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    with mounted(CIPHER, RUNTIME / "home"):
        mark("mounted")
        if stopping:
            return 0
        launcher = ROOT / "cricut-login"
        flag = "--cricut-headless" if mode == "headless" else "--cricut-interactive"
        with sp.Popen([launcher, flag], start_new_session=True) as process:
            started = time.monotonic()
            while process.poll() is None:
                if stopping or (EVENTS / "login-required").exists():
                    break
                if (
                    mode == "headless"
                    and time.monotonic() - started > 90
                    and not (EVENTS / "home").exists()
                ):
                    mark("error")
                    break
                time.sleep(0.25)
            if process.poll() is None:
                mark("stop")
                try:
                    process.wait(timeout=9)
                except sp.TimeoutExpired:
                    os.killpg(process.pid, signal.SIGTERM)
                    process.wait(timeout=5)
            if (
                not stopping
                and process.returncode
                and not (EVENTS / "login-required").exists()
            ):
                mark("error")
                return 1
    return 0


def unit(mode):
    return "cricut-session@" + mode + ".service"


def ctl(*args):
    return sp.run(["systemctl", "--user", *args], check=False).returncode


def active():
    return next((m for m in MODES if not ctl("is-active", "--quiet", unit(m))), None)


def status():
    mode = active()
    if not mode:
        if (EVENTS / "login-required").is_file():
            print("Sign-in required. Run cricut-session login on your desktop.")
            return 3
        if (EVENTS / "error").is_file():
            print(
                "Startup failed. Check the desktop keyring and cricut-session service."
            )
            return 1
        print("Stopped.")
        return 0
    print("Running in " + mode + " mode.")
    if (EVENTS / "settings-denied").is_file():
        print("Settings access denied. Run cricut-session login to review sign-in.")
    for flag, label in (
        ("mounted", "Encrypted profile mounted"),
        ("home", "Home loaded"),
        ("settings-http-ok", "Live account settings request returned HTTP 200"),
        ("user-settings", "User settings supplied at startup"),
        ("bridge-fields", "Both bridge settings fields supplied"),
        ("bridge-validated", "SliceBug bridge serialization verified"),
        ("user-cache", "User settings written to temporary cache"),
        ("material-cache", "Machine materials written to temporary cache"),
    ):
        print(label + ("  yes" if (EVENTS / flag).is_file() else "  not observed"))
    return 0


def checked():
    """Report startup checks from this launch only."""
    rc = status()
    if rc:
        return rc
    if not active() or (EVENTS / "stop").exists() or (EVENTS / "error").exists():
        return 1
    if (EVENTS / "login-required").exists() or (EVENTS / "settings-denied").exists():
        return 3
    if (EVENTS / "bridge-invalid").exists():
        return 4
    return (
        0
        if all(
            (EVENTS / name).is_file()
            for name in (
                "mounted",
                "home",
                "settings-http-ok",
                "user-settings",
                "bridge-fields",
                "bridge-validated",
            )
        )
        else 4
    )


def wait_for_start():
    deadline = time.monotonic() + 95
    while time.monotonic() < deadline:
        time.sleep(0.5)
        if not active():
            break
        if (EVENTS / "home").is_file() and any(
            (EVENTS / flag).is_file() for flag in ("bridge-validated", "bridge-invalid")
        ):
            break
    return checked()


def main(args):
    if len(args) == 2 and args[0] == "_run" and args[1] in MODES:
        try:
            return run(args[1])
        except (OSError, RuntimeError, sp.SubprocessError) as e:
            if EVENTS.is_dir() and not isinstance(e, BlockingIOError):
                mark("error")
            print(
                "Session unavailable ("
                + type(e).__name__
                + "). Check keyring, mount and profile lock.",
                flush=True,
            )
            return 1
    if args == ["download-materials"]:
        return sp.run([ROOT / "material/download.py"], check=False).returncode
    if args == ["sync-settings"]:
        return sp.run([ROOT / "session/sync_settings.py"], check=False).returncode
    if args == ["status"]:
        return status()
    if args == ["check"]:
        return checked()
    if args in (["login"], ["start"], ["refresh"], ["stop"]):
        target = {
            "start": "headless",
            "refresh": "headless",
            "login": "desktop",
            "stop": None,
        }[args[0]]
        if target == "desktop" and not os.environ.get("WAYLAND_DISPLAY"):
            print("Use a Wayland desktop for sign-in.")
            return 1
        previous = active()
        if args == ["refresh"] and previous == "desktop":
            print(
                "Desktop is open. Save your work and use cricut-session start to switch modes."
            )
            return 1
        if previous and (previous != target or args == ["refresh"]):
            if ctl("stop", unit(previous)):
                return 1
            previous = None
        if not target:
            print("Stopped.")
            return 0
        if previous != target:
            if target == "desktop" and ctl("import-environment", "WAYLAND_DISPLAY"):
                return 1
            if ctl("start", unit(target)):
                return 1
        if target == "headless":
            return wait_for_start()
        time.sleep(1)
        return status() if active() else 1
    print(
        "cricut-session login | start | status | check | refresh | stop | download-materials | sync-settings"
    )
    print(
        "check verifies the last settings request and serialization. refresh restarts the headless app."
    )
    print(
        "login opens the encrypted profile on Wayland. start reopens it on a private virtual display."
    )
    print("Switching modes closes the managed app. Save your work first.")
    return 0 if args in ([], ["--help"]) else 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

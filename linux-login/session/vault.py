"""Manage only this launcher's encrypted home. Keys never enter application arguments."""

import contextlib
import os
import secrets
import shutil
import subprocess as sp
import time
from pathlib import Path

_LOCAL_BIN = Path(__file__).resolve().parent / "tools/usr/bin"
GOC = str(_LOCAL_BIN / "gocryptfs") if (_LOCAL_BIN / "gocryptfs").is_file() else (shutil.which("gocryptfs") or "gocryptfs")
STORE = str(_LOCAL_BIN / "secret-tool") if (_LOCAL_BIN / "secret-tool").is_file() else (shutil.which("secret-tool") or "secret-tool")
ATTR = ["application", "cricut-linux-session", "purpose", "encrypted-home-v1"]
SILENT = {"stdout": sp.DEVNULL, "stderr": sp.DEVNULL}


def run(args, data=None):
    return sp.run(args, input=data, timeout=30, check=True, **SILENT)


def key(create):
    if create:
        prior = sp.run(
            [STORE, "lookup", *ATTR],
            stdout=sp.PIPE,
            stderr=sp.DEVNULL,
            timeout=15,
            check=False,
        )
        if prior.returncode != 0:
            run(
                [STORE, "store", "--label=Cricut Linux encrypted profile", *ATTR],
                secrets.token_hex(32).encode(),
            )
    data = sp.run(
        [STORE, "lookup", *ATTR],
        check=True,
        stdout=sp.PIPE,
        stderr=sp.DEVNULL,
        timeout=20,
    ).stdout.strip()
    if len(data) != 64 or not all(b in b"0123456789abcdef" for b in data):
        raise RuntimeError("keyring unavailable")
    return data + b"\n"


@contextlib.contextmanager
def mounted(cipher, plain, testing=False):
    for path in (cipher, plain):
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
        if (
            path.is_symlink()
            or path.stat().st_uid != os.getuid()
            or path.stat().st_mode & 0o077
        ):
            raise RuntimeError("profile permissions")
    if plain.is_mount() or any(plain.iterdir()):
        raise RuntimeError("profile busy")
    new = not any(cipher.iterdir())
    passwd = secrets.token_hex(32).encode() + b"\n" if testing else key(new)
    if new:
        run(
            [GOC, "-q", "-nosyslog", "-init", "-passfile", "/dev/stdin", cipher], passwd
        )
    process = sp.Popen(
        [
            GOC,
            "-fg",
            "-q",
            "-nosyslog",
            "-passfile",
            "/dev/stdin",
            "-ko",
            "nodev,nosuid,noexec",
            cipher,
            plain,
        ],
        stdin=sp.PIPE,
        **SILENT,
    )
    try:
        process.stdin.write(passwd)
        process.stdin.close()
        del passwd
        for _ in range(100):
            if process.poll() is not None:
                raise RuntimeError("mount failed")
            if plain.is_mount():
                break
            time.sleep(0.05)
        else:
            raise RuntimeError("mount timeout")
        yield
    finally:
        if plain.is_mount():
            for _ in range(10):
                if (
                    sp.run(
                        ["fusermount3", "-u", plain], check=False, **SILENT
                    ).returncode
                    == 0
                ):
                    break
                time.sleep(0.2)
            else:
                run(["fusermount3", "-uz", plain])
        try:
            process.wait(timeout=3)
        except sp.TimeoutExpired:
            process.terminate()
            process.wait(timeout=3)

#!/usr/bin/python3 -I
import os
import re
import subprocess
from pathlib import Path

os.umask(0o077)
root = Path(os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")) / "cricut-session"
p = root / "label-id"
answer = subprocess.run(
    [
        "kdialog",
        "--title",
        "SliceBug • Maker 3 materials",
        "--inputbox",
        "Enter the machine serial printed on your Maker 3 label (usually 12 letters and digits). "
        "This identifies the cutter for one materials download. Do not enter a password or a key. "
        "Cancel if unavailable.",
    ],
    stdout=subprocess.PIPE,
    stderr=subprocess.DEVNULL,
)
if answer.returncode:
    print("Label entry cancelled.")
else:
    value = answer.stdout.strip().replace(b" ", b"").upper()
    if not re.fullmatch(rb"[A-Z][A-Z0-9]{9,15}", value):
        print("Label format unrecognized. No value saved.")
    else:
        with p.open("xb") as f:
            f.write(value)
        print(
            "Label saved privately. Standard format:",
            bool(re.fullmatch(rb"[A-Z][0-9]{6}[A-Z][A-Z0-9][0-9]{3}", value)),
        )

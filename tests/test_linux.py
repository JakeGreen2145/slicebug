import io
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from slicebug.cli.bootstrap import setup_linux_usvg
from slicebug.config.config import Config
from slicebug.config.keys import Keys
from slicebug.cricut import linux_usb
from slicebug.exceptions import UserError

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / "examples" / "blobs.json"


class USBTests(unittest.TestCase):
    def test_fragmented_status(self):
        client, machine = socket.socketpair()
        with client, machine:
            reply = bytes.fromhex("00 09 60 68 00 00 00 00 00 00 00")

            def device():
                machine.settimeout(3)
                if machine.recv(128) == bytes.fromhex("00 04 60 00 00 00"):
                    machine.sendall(reply[:2])
                    machine.sendall(reply[2:])

            sender = threading.Thread(target=device)
            sender.start()
            self.assertEqual(linux_usb.poll_status(client.fileno()), reply)
            sender.join(3)

    def test_status_restores_terminal(self):
        import termios

        master, slave = os.openpty()
        self.addCleanup(os.close, master)
        self.addCleanup(os.close, slave)
        saved = termios.tcgetattr(slave)
        with (
            patch.object(linux_usb, "find_maker", return_value=os.ttyname(slave)),
            patch.object(linux_usb, "poll_status", side_effect=RuntimeError("failed")),
        ):
            with self.assertRaisesRegex(RuntimeError, "failed"):
                linux_usb.read_status()
        self.assertEqual(termios.tcgetattr(slave), saved)
        os.close(os.open(os.ttyname(slave), os.O_RDWR | os.O_NOCTTY))

    def test_bad_frames(self):
        for data in (b"\x00\x08\x60", b"\x00\x09\x73", b""):
            with (
                self.subTest(data=data),
                patch("select.select", side_effect=[([], [], []), ([1], [], [])]),
                patch("os.write", return_value=6),
                patch("os.read", return_value=data),
            ):
                with self.assertRaises(RuntimeError):
                    linux_usb.poll_status(1)

    def test_timeout(self):
        with (
            patch("select.select", return_value=([], [], [])),
            patch("os.write", return_value=6),
        ):
            with self.assertRaisesRegex(RuntimeError, "timed out"):
                linux_usb.poll_status(1)

    def test_missing_or_ambiguous(self):
        with tempfile.TemporaryDirectory() as directory:
            usb = Path(directory)
            (usb / "idVendor").write_text("20d3")
            (usb / "idProduct").write_text("0028")
            for count in (0, 2):
                ports = [usb / f"ttyACM{i}" for i in range(count)]
                for port in ports:
                    port.mkdir()
                    (port / "device").symlink_to(usb / "interface")
                with (
                    patch.object(Path, "glob", return_value=ports),
                    self.assertRaises(RuntimeError),
                ):
                    linux_usb.find_maker()


class LinuxCLI(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.config = self.root / "private"
        self.config.mkdir(mode=0o700)

    def cli(self, *args, ok=True):
        proc = subprocess.run(
            [sys.executable, "-m", "slicebug", "--config-dir", self.config, *args],
            cwd=ROOT,
            text=True,
            capture_output=True,
            timeout=10,
        )
        self.assertEqual(proc.returncode, 0 if ok else 1, proc.stderr + proc.stdout)
        return proc.stdout if ok else proc.stderr

    def test_offline(self):
        self.assertIn("No driver opened", self.cli("cut", EXAMPLE, "--dry-run"))
        self.assertIn("profile is required", self.cli("cut", EXAMPLE, ok=False))

    def test_cached_settings(self):
        import base64
        import hashlib

        context = "fixture-context"
        digest = hashlib.sha512(context.encode()).digest()
        data = base64.b64encode(
            bytes(a ^ b for a, b in zip(b"fixture", digest))
        ).decode()
        source = self.root / "UserSettings"
        source.write_text(
            json.dumps({"settings3": context, "settings8": data, "other": "discard"})
        )
        first = self.cli("settings", "--user-settings", source)
        self.assertFalse((self.config / "bridge-settings.json").exists())
        saved = self.cli("settings", "--user-settings", source, "--save")
        source.unlink()
        self.assertEqual(self.cli("settings", "--cached"), first)
        self.assertIn("No USB session opened", first)
        self.assertIn("Saved", saved)
        dry_run = self.cli("cut", EXAMPLE, "--dry-run", "--use-cached-settings")
        self.assertIn("Validated cached", dry_run)
        self.import_materials()
        Keys("unused-default", bytes(16)).save(self.config)
        fake = (ROOT / "tests/fake_bridge.py").read_text()
        bridge = self.root / "test driver"
        bridge.write_text(f"#!{sys.executable}\n" + fake)
        bridge.chmod(0o700)
        result = self.cli("cut", EXAMPLE, "--driver", bridge, "--use-cached-settings")
        self.assertIn("Cutting finished.", result)
        for private in (context, data, "fixture", "discard"):
            self.assertNotIn(private, first + saved + dry_run + result)

    def test_bad_geometry(self):
        plan = json.loads(EXAMPLE.read_text())
        plan["paths"][0]["steps"][0]["points"][0][0] = -1
        invalid = self.root / "unsafe.json"
        invalid.write_text(json.dumps(plan))
        self.assertIn("outside", self.cli("cut", invalid, "--dry-run", ok=False))

    def test_checksum(self):
        config = Config.load(self.config, None)
        with (
            patch.object(Config, "usvg_path", return_value=None),
            patch("platform.machine", return_value="x86_64"),
            patch("urllib.request.urlopen", return_value=io.BytesIO(b"invalid")),
        ):
            with self.assertRaisesRegex(UserError, "checksum"):
                setup_linux_usvg(config)

    def test_plan_legal(self):
        usvg = Config(
            os.path.expanduser("~/.slicebug"), None, None, None, None
        ).usvg_path()
        if usvg is None:
            self.skipTest("Run slicebug bootstrap for native usvg integration")
        self.install_usvg(usvg)
        svg = self.root / "input.svg"
        svg.write_text(
            '<svg xmlns="http://www.w3.org/2000/svg" width="8.5in" height="14in" viewBox="0 0 85 140">'
            '<path stroke="#f00" d="M10 20 H50" fill="none"/></svg>'
        )
        output = self.root / "plan.json"
        self.cli(
            "plan", svg, output, "--material", "19", "--map", "ff0000:scoring_stylus"
        )
        plan = json.loads(output.read_text())
        self.assertEqual(plan["mat"]["height"], 24)
        self.assertAlmostEqual(plan["paths"][0]["steps"][1]["points"][0][0], 360)
        self.assertIn("scoring_stylus", self.cli("cut", output, "--dry-run"))

    def install_usvg(self, executable):
        path = self.config / "plugins/usvg/usvg"
        path.parent.mkdir(parents=True)
        path.symlink_to(executable)

    def import_materials(self):
        # Bootstrap imports material data without requiring the Windows app.
        self.install_usvg("/bin/false")
        materials = self.root / "LocalData/account/MaterialSettings/fixture"
        materials.mkdir(parents=True)
        tools = [{"name": k, "displayName": k} for k in ("feltPen", "dragKnife")]
        material = {
            "_id": "fixture",
            "globalId": 218,
            "materialName": "Test paper",
            "tag": "Paper",
            "machineMaterials": [{"tools": tools}],
        }
        (materials / "MaterialSettings").write_text(
            json.dumps({"customMaterials": {"materials": [material]}})
        )
        self.cli("bootstrap", "--design-space-profile-path", self.root)

    def test_materials_and_driver(self):
        self.import_materials()
        self.assertIn("Test paper", self.cli("list-materials"))
        self.assertIn("fine_point_blade", self.cli("list-tools", "218"))
        self.assertIn("Profile checked", self.cli("cut", EXAMPLE, "--dry-run"))
        Keys("fixture", bytes(16)).save(self.config)
        bridge = self.root / "test driver"
        bridge.write_text(
            f"#!{sys.executable}\n" + (ROOT / "tests/fake_bridge.py").read_text()
        )
        bridge.chmod(0o700)
        self.assertIn("Cutting finished.", self.cli("cut", EXAMPLE, "--driver", bridge))
        self.assertIn(
            "bridge closed", self.cli("cut", EXAMPLE, "--driver", "/bin/true", ok=False)
        )

    def test_profile_checks_before_driver(self):
        self.import_materials()
        Keys("fixture", bytes(16)).save(self.config)
        plan = json.loads(EXAMPLE.read_text())
        plan["paths"][0]["tool"] = "scoring_stylus"
        invalid = self.root / "unsupported.json"
        invalid.write_text(json.dumps(plan))
        self.assertIn(
            "lacks scoring_stylus",
            self.cli("cut", invalid, "--driver", "/bin/false", ok=False),
        )

    def test_driver_selection(self):
        config = Config.load(self.config, None)
        exe = self.config / "plugins/device-common/CricutDevice.exe"
        exe.parent.mkdir(parents=True)
        exe.touch()
        with (
            patch("shutil.which", return_value=None),
            self.assertRaisesRegex(UserError, "Wine"),
        ):
            config.device_command(None)
        with patch("shutil.which", return_value="/bin/wine"):
            self.assertEqual(config.device_command(None), ["/bin/wine", str(exe)])
        with patch("sys.platform", "win32"):
            self.assertEqual(config.device_command(None), [str(exe)])

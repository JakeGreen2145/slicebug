import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from slicebug.cricut import machine_sync
from slicebug.cricut.material_settings import MaterialSettings
from slicebug.exceptions import UserError


class ProfileTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.source = self.root / "snapshot.json"
        self.dest = self.root / "profiles/1234567890/material_settings.json"
        self.target = (
            self.root,
            "1234567890",
            {"version": 1, "profiles": {"maker3": {"serial": "1234567890"}}},
        )
        self.item = {
            "_id": "paper",
            "globalId": 19,
            "dialPosition": 0,
            "tag": "Paper",
            "materialName": "Medium\u00a0Cardstock",
            "machineMaterials": [
                {
                    "machineTypeId": 14,
                    "name": "scamander",
                    "tools": [{"name": "dragKnife", "displayName": "Blade"}],
                }
            ],
        }
        self.data = {
            "usbSerial": "1234567890",
            "machineSerial": "A123456BC123",
            "customMaterials": {"materials": [self.item]},
            "dialSettings": {"materials": []},
        }

    def install(self):
        self.source.write_text(json.dumps(self.data))
        self.source.chmod(0o600)
        with patch("socket.create_connection", side_effect=AssertionError):
            return machine_sync.import_snapshot(self.target, self.source)

    def test_local_import(self):
        self.assertEqual(self.install(), 1)
        self.assertEqual(
            MaterialSettings.load(self.dest).materials[19].name, "Medium Cardstock"
        )
        self.assertEqual(self.dest.stat().st_mode & 0o777, 0o600)
        self.assertEqual(
            json.loads(self.dest.read_bytes())["machineSerial"],
            self.data["machineSerial"],
        )

    def test_keep_profile_on_bad_import(self):
        self.install()
        original = self.dest.read_bytes()
        for attr in ("machineSerial", "usbSerial"):
            with patch.dict(self.data, {attr: "wrong"}), self.assertRaises(UserError):
                self.install()
        with (
            patch.dict(self.item["machineMaterials"][0], {"machineTypeId": 11}),
            self.assertRaises(UserError),
        ):
            self.install()
        self.data["customMaterials"]["materials"].append(self.item)
        with self.assertRaises(UserError):
            self.install()
        self.assertEqual(self.dest.read_bytes(), original)

    def test_no_usb_descriptor_upload(self):
        with (
            patch("http.client.HTTPSConnection", side_effect=AssertionError),
            self.assertRaises(UserError),
        ):
            machine_sync.sync(self.target, b"fake")

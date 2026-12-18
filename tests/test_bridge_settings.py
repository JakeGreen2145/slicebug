import base64
import hashlib
import io
import json
import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest.mock import call, patch

from slicebug.cricut import bridge_settings as bridge
from slicebug.cricut.protobufs.Bridge_pb2 import PBCommonBridge
from slicebug.exceptions import UserError

# Generated independently with Node crypto and Buffer. Exercises mask wrap and UTF-8.
PAIR = {
    "settings3": "123456Fixture@1.0.0",
    "settings8": (
        "ttGZyKNV7LM0wTgpe89zKGs4r8b7ofUC4sjJtYVK0Q3DGFp7HPagx5WBoooHgF+c"
        "tQW1oUd+QsRfwrdT9rtgR63Ng9WoHeu/I5giImjIImt/Mvmf4L3vH+mAzrmSE8sG0B8LOJkZCw=="
    ),
}
VALUE = "synthetic-settings8-" * 5 + "✓"


def response(status, obj):
    stream = io.BytesIO(json.dumps(obj).encode())
    stream.status = status
    return stream


class BridgeSettings(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.token = self.root / "token"
        self.token.write_text("fixture-token\n")
        self.token.chmod(0o600)
        self.cache = self.root / "private"

    def test_desktop_vector(self):
        msg = PBCommonBridge(authData=bridge.to_auth_data(PAIR))
        self.assertEqual(msg.DESCRIPTOR.fields_by_name["authData"].number, 17)
        self.assertEqual(msg.authData.DESCRIPTOR.fields_by_name["settings8"].number, 10)
        self.assertEqual(
            PBCommonBridge.FromString(msg.SerializeToString()).authData.settings8, VALUE
        )
        self.assertEqual(len(msg.authData.ListFields()), 1)

    def test_cache_minimal_and_atomic(self):
        bridge.save(self.cache, dict(PAIR, other="discard"))
        dest = bridge.cache_path(self.cache)
        self.assertEqual(stat.S_IMODE(dest.stat().st_mode), 0o600)
        self.assertEqual(json.loads(dest.read_text()), PAIR)
        with (
            patch.object(os, "replace", side_effect=OSError),
            self.assertRaises(OSError),
        ):
            bridge.save(self.cache, PAIR)
        self.assertEqual(list(self.cache.iterdir()), [dest])
        self.assertEqual(bridge.cached(self.cache), PAIR)
        dest.chmod(0o644)
        with self.assertRaises(UserError):
            bridge.cached(self.cache)

    def test_invalid_values_cannot_replace_cache(self):
        bridge.save(self.cache, PAIR)
        for invalid in (
            None,
            [],
            {},
            dict(PAIR, settings3=1),
            dict(PAIR, settings8="secret!"),
            dict(PAIR, settings3="different"),
        ):
            with self.subTest(invalid=invalid), self.assertRaises(UserError) as caught:
                bridge.save(self.cache, invalid)
            self.assertNotIn("secret", str(caught.exception))
            self.assertEqual(bridge.cached(self.cache), PAIR)

    @patch("http.client.HTTPSConnection")
    def test_online(self, connect):
        context = "123456" + bridge.CLIENT
        digest = hashlib.sha512(context.encode()).digest()
        data = base64.b64encode(
            bytes(a ^ b for a, b in zip(b"example", digest))
        ).decode()
        conn = connect.return_value
        conn.getresponse.side_effect = [
            response(200, {"cricutId": 123456}),
            response(
                200, {"settings8": data, "settings3": "ignored", "other": "private"}
            ),
        ]
        fields = bridge.fetch(self.token)
        self.assertEqual(fields, {"settings3": context, "settings8": data})
        self.assertEqual(bridge.to_auth_data(fields).settings8, "example")
        connect.assert_called_once_with("apis.cricut.com", timeout=20)
        headers = {
            "Authorization": "Bearer fixture-token",
            "Accept": "application/json",
            "X-Cricut-Client": bridge.CLIENT,
        }
        self.assertEqual(
            conn.request.call_args_list,
            [
                call("GET", "/v6/users/getloggedinuser", headers=headers),
                call(
                    "GET", "/v4/Users/Settings", headers={**headers, "X-Local-ID": "0"}
                ),
            ],
        )
        conn.close.assert_called_once()

    @patch("http.client.HTTPSConnection")
    def test_no_redirect_or_retry(self, connect):
        for status in (302, 401, 403, 500):
            conn = connect.return_value
            conn.reset_mock()
            conn.getresponse.return_value = response(status, "sensitive")
            with (
                self.subTest(status=status),
                self.assertRaisesRegex(UserError, str(status)) as caught,
            ):
                bridge.fetch(self.token)
            self.assertNotIn("sensitive", str(caught.exception))
            conn.request.assert_called_once()
            conn.close.assert_called_once()

    @patch("http.client.HTTPSConnection")
    def test_bad_response(self, connect):
        for replies in (
            [response(200, {})],
            [response(200, {"cricutId": True})],
            [TimeoutError("sensitive")],
            [response(200, {"cricutId": "123"}), response(401, "sensitive")],
            [response(200, {"cricutId": "123"}), response(200, {})],
        ):
            connect.return_value.getresponse.side_effect = replies
            with self.assertRaises(UserError) as caught:
                bridge.fetch(self.token)
            self.assertNotIn("sensitive", str(caught.exception))

    @patch("http.client.HTTPSConnection")
    def test_reject_unsafe_token_before_connect(self, connect):
        link = self.root / "link"
        link.symlink_to(self.token)
        with self.assertRaises(OSError):
            bridge.fetch(link)
        self.token.chmod(0o644)
        with self.assertRaises(UserError):
            bridge.fetch(self.token)
        self.token.chmod(0o600)
        for data in ("bad\r\nHeader: injected", "x" * 16385, ""):
            self.token.write_text(data)
            with self.assertRaises(UserError):
                bridge.fetch(self.token)
        connect.assert_not_called()

    def test_malformed_input(self):
        for data in (b"[]", b"\xff", b"private!", b"x" * (bridge.MAX_SIZE + 1)):
            self.token.write_bytes(data)
            with self.assertRaises(UserError) as caught:
                bridge.from_file(self.token)
            self.assertNotIn("private!", str(caught.exception))

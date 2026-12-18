import base64
import datetime
import hashlib
import http.client
import io
import ipaddress
import json
import ssl
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, redirect_stderr, redirect_stdout
from http.client import HTTPSConnection
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlencode, urlsplit

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec

from slicebug.cli.main import main
from slicebug.cricut import bridge_settings as api
from slicebug.cricut import machine_sync, oauth
from slicebug.exceptions import UserError

PROVIDER = {
    "issuer": "https://auth.cricut.com/",
    "authorization_endpoint": "https://auth.cricut.com/authorize",
    "token_endpoint": "https://auth.cricut.com/oauth/token",
    "response_types_supported": ["code"],
    "grant_types_supported": ["authorization_code"],
    "code_challenge_methods_supported": ["S256"],
    "token_endpoint_auth_methods_supported": ["none"],
}
MATERIAL = {
    "_id": "test",
    "globalId": 218,
    "materialName": "Example paper",
    "tag": "Paper",
    "dialPosition": 0,
    "machineMaterials": [{"tools": [{"name": "dragKnife", "displayName": "Knife"}]}],
}


def connection(*responses):
    conn = Mock()
    streams = []
    for status, obj in responses:
        stream = io.BytesIO(json.dumps(obj).encode())
        stream.status = status
        streams.append(stream)
    conn.getresponse.side_effect = streams
    return conn


def local_certificate(pem):
    """Ephemeral test identity, trusted only by this test client."""
    now = datetime.datetime.now(datetime.timezone.utc)  # noqa: UP017 - Python 3.10
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "SliceBug test")])
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=1))
        .not_valid_after(now + datetime.timedelta(minutes=10))
        .add_extension(
            x509.SubjectAlternativeName(
                [x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]
            ),
            critical=False,
        )
        .sign(key, hashes.SHA256())
    )
    public = cert.public_bytes(serialization.Encoding.PEM)
    pem.touch(mode=0o600)
    pem.write_bytes(
        public
        + key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    return ssl.create_default_context(cadata=public.decode("ascii"))


def request(redirect, query, path="/callback", host=None, *, context=None):
    dest = urlsplit(redirect)
    if dest.scheme == "https":
        conn = HTTPSConnection(dest.hostname, dest.port, timeout=3, context=context)
    else:
        conn = http.client.HTTPConnection(dest.hostname, dest.port, timeout=3)
    try:
        conn.request(
            "GET",
            path + "?" + urlencode(query, doseq=True),
            headers={"Host": host or dest.netloc},
        )
        response = conn.getresponse()
        body = response.read()
        assert b"private-code" not in body
        assert response.getheader("Cache-Control") == "no-store"
        return response.status
    finally:
        conn.close()


class LoginTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.pool = ThreadPoolExecutor(max_workers=1)
        self.addCleanup(self.pool.shutdown)
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.output = io.StringIO()
        stack.enter_context(redirect_stdout(self.output))
        stack.enter_context(redirect_stderr(self.output))
        # Keep the real TLS client available to exercise the Linux loopback listener.
        self.https = Mock()
        remote = SimpleNamespace(
            client=SimpleNamespace(
                HTTPSConnection=self.https, HTTPException=http.client.HTTPException
            )
        )
        for module in (oauth, api, machine_sync):
            stack.enter_context(patch.object(module, "http", remote))
        self.browser = stack.enter_context(
            patch("webbrowser.open", side_effect=self.authorize)
        )
        stack.enter_context(patch.object(oauth, "LOGIN_TIMEOUT", 3))
        self.decline = False
        self.context = None

    def authorize(self, url, new):
        parsed = urlsplit(url)
        self.assertEqual(
            (parsed.scheme, parsed.netloc, parsed.path),
            ("https", "auth.cricut.com", "/authorize"),
        )
        self.query = {k: v[0] for k, v in parse_qs(parsed.query).items()}
        self.assertEqual(self.query["client_id"], "test-native")
        self.assertEqual(self.query["audience"], "https://apis.cricut.com/public")
        self.assertEqual(self.query["code_challenge_method"], "S256")
        self.assertEqual(self.query["scope"], "openid")
        self.assertNotIn("code_verifier", self.query)
        self.assertNotIn("client_secret", self.query)
        self.assertEqual(urlsplit(self.query["redirect_uri"]).hostname, "127.0.0.1")
        self.task = self.pool.submit(self.callback)
        return True

    def callback(self):
        redirect = self.query["redirect_uri"]
        state = self.query["state"]
        query = {"code": "private-code", "state": state}
        if self.context is not None:
            self.assertEqual(urlsplit(redirect).scheme, "https")
            with self.assertRaises(ssl.SSLCertVerificationError):
                request(redirect, query)
            self.assertEqual(request(redirect, query, context=self.context), 200)
            return
        if self.decline:
            self.assertEqual(
                request(redirect, {"state": state, "error": "access_denied"}), 400
            )
            return
        for bad in (
            {"state": "bad"},
            {"state": [state, state]},
            {"code": ["a", "b"]},
            {"iss": "https://invalid.example"},
            {"error": "access_denied"},
            {"code": ""},
            {"iss": [oauth.ISSUER, oauth.ISSUER]},
        ):
            self.assertEqual(request(redirect, {**query, **bad}), 400)
        self.assertEqual(request(redirect, query, path="/elsewhere"), 400)
        self.assertEqual(request(redirect, query, host="untrusted.invalid"), 400)
        self.assertEqual(request(redirect, query), 200)

    def cli(self, *args):
        with patch("sys.argv", ["slicebug", "--config-dir", str(self.root), *args]):
            main()

    def test_end_to_end(self):
        self.run_sync()

    def test_https_browser_return(self):
        pem = self.root / "callback.pem"
        self.context = local_certificate(pem)
        self.run_sync("--callback-pem", str(pem))
        self.assertTrue(self.query["redirect_uri"].startswith("https://127.0.0.1:"))

    def run_sync(self, *options):
        discovery = connection((200, PROVIDER))
        exchange = connection(
            (
                200,
                {
                    "access_token": "private-access",
                    "token_type": "Bearer",
                    "refresh_token": "private-refresh",
                    "id_token": "private-id",
                },
            )
        )
        digest = hashlib.sha512(("123" + api.CLIENT).encode()).digest()
        data = base64.b64encode(
            bytes(a ^ b for a, b in zip(b"example", digest))
        ).decode()
        account = connection((200, {"cricutId": 123}), (200, {"settings8": data}))
        materials = connection((200, [MATERIAL]))
        self.https.side_effect = [discovery, exchange, account, materials]
        with (
            patch(
                "slicebug.cricut.linux_usb.find_maker",
                return_value=Path("/dev/fixture"),
            ),
            patch("slicebug.cricut.bridge.serial", return_value="FAKE123456"),
        ):
            self.cli(
                "settings",
                "--login",
                "test-native",
                "--save",
                "--with-materials",
                *options,
            )
        self.task.result()
        self.assertEqual(
            [c.args[0] for c in self.https.call_args_list],
            ["auth.cricut.com"] * 2 + ["apis.cricut.com"] * 2,
        )
        method, path, body, headers = exchange.request.call_args.args
        self.assertEqual((method, path), ("POST", "/oauth/token"))
        self.assertEqual(headers["Content-Type"], "application/x-www-form-urlencoded")
        form = parse_qs(body)
        self.assertEqual(form["grant_type"], ["authorization_code"])
        self.assertEqual(form["redirect_uri"], [self.query["redirect_uri"]])
        self.assertEqual(form["code"], ["private-code"])
        verifier = form["code_verifier"][0]
        challenge = (
            base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
            .decode()
            .rstrip("=")
        )
        self.assertEqual(challenge, self.query["code_challenge"])
        self.assertNotIn("client_secret", form)
        for conn in [account, materials]:
            for call in conn.request.call_args_list:
                self.assertEqual(
                    call.kwargs["headers"]["Authorization"], "Bearer private-access"
                )
        self.assertIn(
            "/materials/Machines/FAKE123456/materials?",
            materials.request.call_args.args[1],
        )
        self.cli("settings", "--cached")
        self.cli("list-materials")
        self.cli("list-tools", "218")
        self.assertIn("Example paper", self.output.getvalue())
        self.assertIn("fine_point_blade", self.output.getvalue())
        self.assertEqual(self.https.call_count, 4)
        logs = self.output.getvalue() + "".join(
            f.read_text() for f in self.root.rglob("*.json")
        )
        for item in (
            verifier,
            self.query["state"],
            "private-code",
            "private-access",
            "private-id",
            "private-refresh",
        ):
            self.assertNotIn(item, logs)

    def test_reject_unsafe_or_unreadable_certificate_before_login(self):
        pem = self.root / "callback.pem"
        pem.write_text("bogus")
        for mode in (0o644, 0o600):
            pem.chmod(mode)
            with self.assertRaises(UserError):
                oauth.login("test-native", callback_pem=pem)
        link = self.root / "link"
        link.symlink_to(pem)
        with self.assertRaises(UserError):
            oauth.login("test-native", callback_pem=link)
        self.https.assert_not_called()
        self.browser.assert_not_called()

    def test_callback_only_consumed_once_even_on_failed_exchange(self):
        tx = oauth._Transaction("test-native", 8765, True)
        target = "/callback?" + urlencode({"state": tx.state, "code": "test-answer"})
        self.assertFalse(tx.accept(["cricut.com"], target))
        self.assertFalse(tx.accept([tx.host], target + "#unexpected"))
        self.assertTrue(tx.accept([tx.host], target))
        self.assertFalse(tx.accept([tx.host], target))
        self.https.return_value = connection((400, {}))
        with self.assertRaisesRegex(UserError, "HTTP 400"):
            tx.exchange()
        self.assertFalse(tx.accept([tx.host], target))
        with self.assertRaisesRegex(UserError, "No pending"):
            tx.exchange()
        self.assertIsNone(tx.verifier)
        self.assertIsNone(tx.code)
        self.https.assert_called_once()

    def test_delayed_response_cannot_finish_an_expired_or_newer_sign_in(self):
        tx = oauth._Transaction("test-native", 8765, True)
        other = oauth._Transaction("test-native", 8765, True)
        target = "/callback?" + urlencode({"state": tx.state, "code": "test-answer"})
        self.assertFalse(other.accept([other.host], target))
        with patch.object(oauth.time, "monotonic", return_value=tx.deadline):
            self.assertFalse(tx.accept([tx.host], target))
        self.assertTrue(tx.accept([tx.host], target))
        with (
            patch.object(oauth.time, "monotonic", return_value=tx.deadline),
            self.assertRaises(UserError),
        ):
            tx.exchange()
        self.https.assert_not_called()

    def test_declined(self):
        self.decline = True
        self.https.return_value = connection((200, PROVIDER))
        with self.assertRaisesRegex(UserError, "declined"):
            oauth.login("test-native")
        self.task.result()
        self.https.assert_called_once()

    def test_discovery_mismatch(self):
        for bad in (
            {"token_endpoint": "https://other.invalid/"},
            {"code_challenge_methods_supported": ["plain"]},
            {"issuer": "http://auth.cricut.com/"},
            {"grant_types_supported": "authorization_code"},
        ):
            self.https.return_value = connection((200, {**PROVIDER, **bad}))
            with self.assertRaises(UserError):
                oauth.login("test-native")
        self.browser.assert_not_called()

    def test_no_redirects_or_provider_errors_in_output(self):
        for code in (302, 400, 401, 403, 500):
            self.https.return_value = connection((code, {"error": "sensitive"}))
            with self.assertRaisesRegex(UserError, str(code)) as caught:
                oauth.check_provider()
            self.assertNotIn("sensitive", str(caught.exception))
            self.https.return_value.request.assert_called_once()

    def test_timeout_and_bad_options(self):
        for client, port in (
            ("abc\nb", 0),
            ("test-native", 80),
            ("test-native", 65536),
        ):
            with self.assertRaises(UserError):
                oauth.login(client, port)
        self.https.assert_not_called()
        self.browser.side_effect = None
        self.browser.return_value = True
        self.https.return_value = connection((200, PROVIDER))
        with (
            patch.object(oauth, "LOGIN_TIMEOUT", 0),
            self.assertRaisesRegex(UserError, "Timed out"),
        ):
            oauth.login("test-native")
        self.https.assert_called_once()

    def test_invalid_machine_response_keeps_cache(self):
        target = (self.root, "FAKE123456", {})
        self.https.side_effect = [
            connection((200, [MATERIAL])),
            connection((401, {})),
            connection((200, [{}])),
            connection((200, [])),
        ]
        machine_sync.sync(target, b"dummy")
        dest = self.root / "profiles/FAKE123456/material_settings.json"
        before = dest.read_bytes()
        for _ in range(3):
            with self.assertRaises(UserError):
                machine_sync.sync(target, b"dummy")
            self.assertEqual(dest.read_bytes(), before)

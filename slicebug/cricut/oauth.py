"""One-shot Cricut OAuth authorization for a registered public native client."""

import base64
import hashlib
import http.client
import json
import re
import secrets
import time
import webbrowser
from contextlib import closing
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlencode

from slicebug.exceptions import UserError
from slicebug.version import VERSION

HOST = "auth.cricut.com"
ISSUER = f"https://{HOST}/"
AUTHORIZE = ISSUER + "authorize"
TOKEN_PATH = "/oauth/token"
AUDIENCE = "https://apis.cricut.com/public"
MAX_BODY = 64 * 1024
LOGIN_TIMEOUT = 300


def _request(path, form=None):
    """Only contact the fixed issuer. Never echo response bodies or follow redirects."""
    headers = {"Accept": "application/json"}
    body = None
    if form is not None:
        headers["Content-Type"] = "application/x-www-form-urlencoded"
        body = urlencode(form)
    try:
        with closing(http.client.HTTPSConnection(HOST, timeout=20)) as conn:
            conn.request("GET" if form is None else "POST", path, body, headers)
            with conn.getresponse() as response:
                if response.status != 200:
                    raise UserError(
                        f"Cricut OAuth request failed (HTTP {response.status})."
                    )
                raw = response.read(MAX_BODY + 1)
        if len(raw) <= MAX_BODY:
            data = json.loads(raw.decode("utf-8"))
            if isinstance(data, dict):
                return data
    except (OSError, http.client.HTTPException):
        raise UserError(
            "Cannot reach Cricut's authorization service over HTTPS."
        ) from None
    except (ValueError, RecursionError):
        pass
    raise UserError("Invalid response from Cricut's authorization service.")


def check_provider():
    """Check public metadata without starting a login or visiting the account API."""
    metadata = _request("/.well-known/openid-configuration")
    expected = {
        "issuer": ISSUER,
        "authorization_endpoint": AUTHORIZE,
        "token_endpoint": f"https://{HOST}{TOKEN_PATH}",
    }
    required = {
        "response_types_supported": "code",
        "grant_types_supported": "authorization_code",
        "code_challenge_methods_supported": "S256",
        "token_endpoint_auth_methods_supported": "none",
    }
    if any(metadata.get(k) != v for k, v in expected.items()) or any(
        not isinstance(metadata.get(k), list) or v not in metadata[k]
        for k, v in required.items()
    ):
        raise UserError("Cricut's OAuth configuration does not match this client.")


class _Callback(BaseHTTPRequestHandler):
    # A callback URL can contain short-lived credentials. Never log the request.
    timeout = 2

    def log_message(self, *args):
        pass

    def send_error(self, code, *args, **kwargs):
        self._reply(code, b"Invalid request.")

    def _reply(self, status, text):
        self.send_response(status)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(text)))
        self.end_headers()
        self.wfile.write(text)

    def do_GET(self):
        path, _, query = self.path.partition("?")
        expected_host = f"127.0.0.1:{self.server.server_port}"
        try:
            fields = parse_qs(
                query, keep_blank_values=True, max_num_fields=16, errors="strict"
            )
        except ValueError:
            fields = {}
        if (
            self.headers.get_all("Host") != [expected_host]
            or path != "/callback"
            or len(fields.get("state", [])) != 1
            or not secrets.compare_digest(
                fields["state"][0].encode(), self.server.state.encode()
            )
            or fields.get("iss", [ISSUER]) != [ISSUER]
        ):
            self._reply(400, b"Unrecognized sign-in request.")
            return
        if "error" in fields:
            self.server.denied = True
            self._reply(400, b"Sign-in declined. Return to SliceBug.")
            return
        codes = fields.get("code", [])
        if len(codes) != 1 or not re.fullmatch(r"[!-~]{1,4096}", codes[0]):
            self._reply(400, b"Invalid authorization response.")
            return
        self.server.code = codes[0]
        self._reply(200, b"Response received. Close this tab and check SliceBug.")


class _Receiver(HTTPServer):
    allow_reuse_address = False
    code = None
    denied = False

    def handle_error(self, request, client_address):
        # A disconnected client must not cause a traceback containing request data.
        pass

    def receive(self):
        deadline = time.monotonic() + LOGIN_TIMEOUT
        while not self.denied and self.code is None:
            self.timeout = deadline - time.monotonic()
            if self.timeout <= 0:
                raise UserError("Timed out waiting for Cricut sign-in.")
            self.handle_request()
        if self.denied:
            raise UserError("Cricut sign-in was declined or cancelled.")
        return self.code


def login(client_id, port=0):
    """Use an external browser and a loopback redirect with S256 PKCE."""
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", client_id):
        raise UserError("Expected a registered public OAuth client ID.")
    if port != 0 and not 1024 <= port <= 65535:
        raise UserError("Use a callback port from 1024 to 65535, or 0 for automatic.")
    check_provider()
    verifier = secrets.token_urlsafe(32)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    with _Receiver(("127.0.0.1", port), _Callback) as receiver:
        receiver.state = secrets.token_urlsafe(32)
        redirect = f"http://127.0.0.1:{receiver.server_port}/callback"
        params = {
            "client_id": client_id,
            "response_type": "code",
            "scope": "openid",
            "redirect_uri": redirect,
            "audience": AUDIENCE,
            "state": receiver.state,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "appName": "SliceBug",
            "cricutClient": f"SliceBug@{VERSION}",
        }
        print(
            "Complete sign-in at auth.cricut.com in your browser. Waiting up to five minutes.",
            flush=True,
        )
        if not webbrowser.open(AUTHORIZE + "?" + urlencode(params), new=2):
            raise UserError("Could not open the system browser for Cricut sign-in.")
        code = receiver.receive()
    result = _request(
        TOKEN_PATH,
        {
            "grant_type": "authorization_code",
            "client_id": client_id,
            "redirect_uri": redirect,
            "code": code,
            "code_verifier": verifier,
        },
    )
    kind = result.get("token_type")
    token = result.get("access_token")
    if (
        not isinstance(kind, str)
        or kind.lower() != "bearer"
        or not isinstance(token, str)
        or not token.isascii()
    ):
        raise UserError("Cricut did not return a bearer access token.")
    return token.encode("ascii")

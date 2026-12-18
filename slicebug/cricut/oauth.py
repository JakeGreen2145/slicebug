"""One-shot Cricut OAuth authorization for a registered public native client."""

import base64
import hashlib
import http.client
import json
import os
import re
import secrets
import ssl
import stat
import sys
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


def _tls_context(pem):
    """Load a user-owned loopback certificate chain and key from one Linux file."""
    if sys.platform != "linux":
        raise UserError("HTTPS loopback callbacks currently require Linux.")
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    try:
        fd = os.open(pem, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_uid != os.getuid()
                or info.st_mode & 0o077
            ):
                raise UserError(
                    "Use a private callback PEM owned by this user (mode 0600)."
                )
            # Keep the checked file open and avoid an interactive OpenSSL password prompt.
            context.load_cert_chain(f"/proc/self/fd/{fd}", password=b"")
    except (OSError, ValueError):
        raise UserError("Cannot load the local callback certificate and key.") from None
    return context


class _Transaction:
    """Only the initiating process owns the verifier and can consume the result."""

    def __init__(self, client_id, port, secure):
        self.client_id = client_id
        self.host = f"127.0.0.1:{port}"
        self.redirect = f"{'https' if secure else 'http'}://{self.host}/callback"
        self.state = secrets.token_urlsafe(32)
        self.verifier = secrets.token_urlsafe(32)
        self.deadline = time.monotonic() + LOGIN_TIMEOUT
        self.code = None
        self.denied = False

    def authorization_url(self):
        digest = hashlib.sha256(self.verifier.encode("ascii")).digest()
        challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
        params = {
            "client_id": self.client_id,
            "response_type": "code",
            "scope": "openid",
            "redirect_uri": self.redirect,
            "audience": AUDIENCE,
            "state": self.state,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "appName": "SliceBug",
            "cricutClient": f"SliceBug@{VERSION}",
        }
        return AUTHORIZE + "?" + urlencode(params)

    def accept(self, hosts, target):
        """Handle a single response for the exact local origin and pending login."""
        if (
            self.code is not None
            or self.denied
            or self.verifier is None
            or time.monotonic() >= self.deadline
        ):
            return False
        path, _, query = target.partition("?")
        if hosts != [self.host] or path != "/callback" or "#" in query:
            return False
        try:
            fields = parse_qs(
                query,
                keep_blank_values=True,
                max_num_fields=16,
                errors="strict",
                strict_parsing=True,
            )
        except ValueError:
            return False
        if (
            any(len(values) != 1 for values in fields.values())
            or not secrets.compare_digest(
                fields.get("state", [""])[0].encode(), self.state.encode()
            )
            or fields.get("iss", [ISSUER]) != [ISSUER]
            or ("code" in fields) == ("error" in fields)
        ):
            return False
        if "error" in fields:
            self.denied = bool(fields["error"][0])
            return self.denied
        code = fields["code"][0]
        if not re.fullmatch(r"[!-~]{1,4096}", code):
            return False
        self.code = code
        return True

    def exchange(self):
        if self.denied:
            raise UserError("Cricut sign-in was declined or cancelled.")
        if not self.code or not self.verifier or time.monotonic() >= self.deadline:
            raise UserError("No pending Cricut sign-in to complete.")
        # Consume before sending, including on a network failure.
        code, verifier = self.code, self.verifier
        self.code = self.verifier = None
        return _exchange(self.client_id, self.redirect, code, verifier)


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
        pending = self.server.pending
        if not pending.accept(self.headers.get_all("Host"), self.path):
            self._reply(400, b"Unrecognized sign-in request.")
        elif pending.denied:
            self._reply(400, b"Sign-in declined. Return to SliceBug.")
        else:
            self._reply(200, b"Response received. Close this tab and check SliceBug.")


class _Receiver(HTTPServer):
    allow_reuse_address = False

    def __init__(self, client_id, port, context):
        self.context = context
        super().__init__(("127.0.0.1", port), _Callback)
        self.pending = _Transaction(client_id, self.server_port, context is not None)

    def get_request(self):
        sock, address = super().get_request()
        if self.context:
            # Bound each handshake separately so an idle connection cannot block login.
            sock.settimeout(min(2, max(0.01, self.pending.deadline - time.monotonic())))
            try:
                sock = self.context.wrap_socket(sock, server_side=True)
            except OSError:
                sock.close()
                raise
        return sock, address

    def handle_error(self, request, client_address):
        # Do not print request data on disconnected clients.
        pass

    def receive(self):
        while not self.pending.denied and self.pending.code is None:
            self.timeout = self.pending.deadline - time.monotonic()
            if self.timeout <= 0:
                raise UserError("Timed out waiting for Cricut sign-in.")
            self.handle_request()
        return self.pending


def login(client_id, port=0, *, callback_pem=None):
    """Use the system browser and a one-shot local HTTP or HTTPS redirect."""
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", client_id):
        raise UserError("Expected a registered public OAuth client ID.")
    if port != 0 and not 1024 <= port <= 65535:
        raise UserError("Use a callback port from 1024 to 65535, or 0 for automatic.")
    context = _tls_context(callback_pem) if callback_pem is not None else None
    check_provider()
    with _Receiver(client_id, port, context) as receiver:
        print(
            "Complete sign-in at auth.cricut.com in your browser. Waiting up to five minutes.",
            flush=True,
        )
        if not webbrowser.open(receiver.pending.authorization_url(), new=2):
            raise UserError("Could not open the system browser for Cricut sign-in.")
        pending = receiver.receive()
    # Stop listening before contacting the issuer.
    return pending.exchange()


def _exchange(client_id, redirect, code, verifier):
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

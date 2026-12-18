"""Unit tests for the portable linux-login session manager and local-data IPC helper."""

import contextlib
import importlib.util
import io
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1] / "linux-login"


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


sys.path.insert(0, str(ROOT / "session"))
manage = _load("linux_login_manage", ROOT / "session" / "manage.py")
service = _load("linux_login_service", ROOT / "helpers" / "local-data-service.py")


def _packet(op, payload=b"", request_id=b"sample"):
    return service.field(2, b"fixture") + service.field(3, request_id) + service.field(op, payload)


def _framed(data):
    return service.FRAME.pack(len(data)) + data


class LinuxLoginSessionTests(unittest.TestCase):
    def setUp(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        self.events = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        stack.enter_context(patch.object(manage, "EVENTS", self.events))
        stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
        self.active = stack.enter_context(
            patch.object(manage, "active", return_value="headless")
        )
        self.ctl = stack.enter_context(patch.object(manage, "ctl", return_value=0))
        for name in (
            "mounted",
            "home",
            "settings-http-ok",
            "user-settings",
            "bridge-fields",
            "bridge-validated",
        ):
            manage.mark(name)

    def test_status_does_not_start_app(self):
        self.assertEqual(manage.main(["check"]), 0)
        self.ctl.assert_not_called()

    def test_incomplete_or_denied_checks(self):
        for name in ("home", "settings-http-ok", "bridge-validated", "bridge-fields"):
            (self.events / name).unlink()
            self.assertEqual(manage.checked(), 4)
            manage.mark(name)
        manage.mark("settings-denied")
        self.assertEqual(manage.checked(), 3)

    def test_stopped_state_and_login_required(self):
        self.active.return_value = None
        self.assertEqual(manage.checked(), 1)
        manage.mark("login-required")
        self.assertEqual(manage.checked(), 3)

    def test_sync_settings_dispatches_helper(self):
        with patch.object(manage.sp, "run") as run_mock:
            run_mock.return_value.returncode = 0
            self.assertEqual(manage.main(["sync-settings"]), 0)
            run_mock.assert_called_once_with(
                [manage.ROOT / "session/sync_settings.py"], check=False
            )


class LinuxLoginLocalDataTests(unittest.TestCase):
    def setUp(self):
        self.cache = service.Cache()
        self.start = _packet(6, service.field(3, 42) + service.field(4, b"synthetic"))
        start = service.fields(self.cache.reply(self.start))
        self.assertEqual(start[3], b"sample")
        self.assertEqual(service.fields(start[7]), {1: 42, 2: 1, 3: 1})

    def query(self, op, payload=b""):
        message = service.fields(self.cache.reply(_packet(op, payload)))
        self.assertEqual(message.pop(3), b"sample")
        self.assertEqual(message.pop(2), b"fixture")
        return message

    def test_account_isolation_and_ram_only_cache(self):
        path = service.field(1, b"/etc") + service.field(2, b"passwd")
        self.assertEqual(self.query(10, path), {11: b""})
        self.assertEqual(self.query(12, path + service.field(3, b"ram")), {13: b""})
        self.assertEqual(self.query(10, path), {11: service.field(1, b"ram")})
        self.query(6, service.field(3, 43))
        self.assertEqual(self.query(10, path), {11: b""})

    def test_subprocess_framing(self):
        messages = [
            self.start,
            _packet(44, service.field(1, b"fixture"), b"r2"),
            _packet(42, b"", b"r3"),
        ]
        proc = subprocess.run(
            [str(ROOT / "helpers" / "local-data-service.py")],
            input=b"".join(map(_framed, messages)),
            capture_output=True,
            check=True,
            timeout=4,
        )
        self.assertEqual(proc.stderr, b"")
        output = io.BytesIO(proc.stdout)
        for code, ident in [(7, b"sample"), (45, b"r2"), (43, b"r3")]:
            (length,) = service.FRAME.unpack(output.read(4))
            msg = service.fields(output.read(length))
            self.assertEqual(msg[3], ident)
            self.assertIn(code, msg)
        self.assertEqual(output.read(), b"")

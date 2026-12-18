import select
import struct
import subprocess
import sys
from contextlib import suppress

from slicebug.exceptions import ProtocolError


class BasePlugin:
    def __init__(self, path):
        self._first_reply = True
        self._process = subprocess.Popen(
            path,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
        )

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.close()

    def close(self):
        proc = self._process
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
        with suppress(BrokenPipeError):
            proc.stdin.close()
        proc.stdout.close()

    def send_bytes(self, message):
        message_len = struct.pack("<i", len(message))
        try:
            self._process.stdin.write(message_len)
            self._process.stdin.write(message)
            self._process.stdin.flush()
        except BrokenPipeError as exc:
            raise ProtocolError(
                "Device bridge closed while receiving a command."
            ) from exc

    def recv_bytes(self):
        # Only startup has a deadline. Later replies can wait for physical buttons.
        if self._first_reply and sys.platform == "linux":
            if not select.select([self._process.stdout], [], [], 30)[0]:
                raise ProtocolError("Device bridge did not respond within 30 seconds.")
            self._first_reply = False
        message_len_encoded = self._process.stdout.read(4)
        if len(message_len_encoded) != 4:
            raise ProtocolError("Device bridge closed before sending a reply.")
        (message_len,) = struct.unpack("<i", message_len_encoded)
        if not 0 < message_len <= 16 * 1024 * 1024:
            raise ProtocolError("Invalid device bridge reply length.")
        message = self._process.stdout.read(message_len)
        if len(message) != message_len:
            raise ProtocolError("Incomplete device bridge reply.")
        return message

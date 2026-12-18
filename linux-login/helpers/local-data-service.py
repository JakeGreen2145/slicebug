#!/usr/bin/python3 -I
"""Session-only Design Space 10.16 local cache. No network or filesystem storage."""

import json
import os
import struct
import sys

if os.path.isfile("/opt/validator/check_settings.py"):
    sys.path.insert(0, "/opt/validator")
    from check_settings import compatible
else:
    compatible = None

FRAME = struct.Struct("<I")
MAX_FRAME = 32 * 1024 * 1024
MAX_CACHE = 96 * 1024 * 1024
MAX_ENTRIES = 4096


def integer(n):
    buf = bytearray()
    while n >= 128:
        buf.append((n & 127) | 128)
        n >>= 7
    buf.append(n)
    return bytes(buf)


def varint(raw, pos):
    n = 0
    for shift in range(0, 70, 7):
        if pos == len(raw):
            raise ValueError
        b = raw[pos]
        pos += 1
        if shift == 63 and b > 1:
            raise ValueError
        n |= (b & 127) << shift
        if b < 128:
            return n, pos
    raise ValueError


def fields(raw):
    """Only the envelope and the non-nested cache fields are interpreted."""
    pos = 0
    values = {}
    while pos < len(raw):
        key, pos = varint(raw, pos)
        number, wire = divmod(key, 8)
        if not 0 < number < (1 << 29) or number in values or len(values) >= 64:
            raise ValueError
        if wire == 0:
            values[number], pos = varint(raw, pos)
            continue
        if wire == 2:
            size, pos = varint(raw, pos)
        elif wire in (1, 5):
            size = 8 if wire == 1 else 4
        else:
            raise ValueError
        if size > len(raw) - pos:
            raise ValueError
        values[number] = raw[pos : pos + size]
        pos += size
    return values


def field(num, data):
    if isinstance(data, int):
        return integer(num << 3) + integer(data)
    return integer((num << 3) | 2) + integer(len(data)) + data


class Unavailable(Exception):
    pass


# PBLocalDataInteractionMessage getter -> number of identifier fields.
# Each writer immediately follows its getter/response pair. File paths are
# opaque cache keys, never supplied to the OS.
GETTERS = {
    10: 2,
    14: 0,
    18: 0,
    30: 0,
    34: 0,
    38: 1,
    42: 0,
    46: 0,
    50: 0,
    54: 0,
    58: 1,
    62: 2,
    66: 1,
    70: 1,
    74: 0,
    78: 0,
    94: 1,
    98: 1,
}
SETTERS = {n + 2: n for n in GETTERS}
# The image and font reply tags in this build are not request + 1.
REPLY_IDS = {94: 93, 96: 95, 98: 97, 100: 99}
READ_EMPTY = {
    22: 23,
    24: 25,
    84: 107,
    86: 85,
    102: 101,
    108: 109,
    110: 111,
    118: 119,
    122: 123,
    134: 135,
    140: 141,
}


def mark(name):
    # Only the managed sandbox mounts this directory. No record contents,
    # identifiers or paths from requests are ever put into the status files.
    try:
        fd = os.open(
            "/tmp/cricut-state/" + name,
            os.O_WRONLY | os.O_EXCL | os.O_CREAT | os.O_NOFOLLOW,
            0o600,
        )
        os.close(fd)
    except OSError:
        pass


class Cache:
    def __init__(self):
        self.clear()
        self.account = None

    def clear(self):
        self.items = {}
        self.used = 0

    def dispatch(self, op, payload):
        if op == 6:
            start = fields(payload)
            account = start.get(3, 0)
            if type(account) is not int or account > 0xFFFFFFFF:
                raise ValueError
            if account != self.account or start.get(5):
                self.clear()
            self.account = account
            if account and isinstance(start.get(4), bytes) and start[4]:
                mark("user-settings")
                try:
                    supplied = fields(start[4])
                except ValueError:
                    supplied = {}
                if all(
                    isinstance(supplied.get(k), bytes) and supplied[k] for k in (5, 10)
                ):
                    mark("bridge-fields")
                    if compatible is not None:
                        ok = compatible(supplied[5], supplied[10])
                        mark("bridge-validated" if ok else "bridge-invalid")
                        if ok and os.path.isfile("/opt/export-bridge-settings"):
                            payload_bytes = json.dumps(
                                {
                                    "settings3": supplied[5].decode("utf8"),
                                    "settings8": supplied[10].decode("utf8"),
                                },
                                ensure_ascii=False,
                            ).encode("utf8")
                            try:
                                fd = os.open(
                                    "/tmp/cricut-state/bridge-settings.tmp",
                                    os.O_WRONLY | os.O_EXCL | os.O_CREAT | os.O_NOFOLLOW,
                                    0o600,
                                )
                                try:
                                    os.write(fd, payload_bytes)
                                finally:
                                    os.close(fd)
                                os.rename(
                                    "/tmp/cricut-state/bridge-settings.tmp",
                                    "/tmp/cricut-state/bridge-settings.json",
                                )
                            except FileExistsError:
                                pass
            return 7, field(1, account) + field(2, 1) + field(3, 1)
        if self.account is None:
            raise Unavailable
        if op in (8, 82):
            self.clear()
            self.account = None
            return op + 1, b""
        if op in READ_EMPTY:
            return READ_EMPTY[op], b""
        if op in (114, 116):
            return op + 1, b""
        if op not in GETTERS and op not in SETTERS:
            raise Unavailable
        reply_id = REPLY_IDS.get(op, op + 1)
        kind = SETTERS.get(op, op)
        count = GETTERS[kind]
        record = fields(payload)
        key = (kind, *(record.get(i, b"") for i in range(1, count + 1)))
        if any(isinstance(x, bytes) and len(x) > 4096 for x in key):
            raise ValueError
        if op == kind:
            if key not in self.items:
                return reply_id, b""
            return reply_id, field(1, self.items[key])
        value = record.get(count + 1)
        if not isinstance(value, bytes):
            raise TypeError
        size = self.used - len(self.items.get(key, b"")) + len(value)
        if size > MAX_CACHE or (
            key not in self.items and len(self.items) >= MAX_ENTRIES
        ):
            raise Unavailable
        self.items[key] = value
        if value and op in (48, 60):
            mark("user-cache" if op == 48 else "material-cache")
        if op == 60 and value and os.path.isfile("/opt/machine-label"):
            with open("/opt/machine-label", "rb") as expected:
                match = expected.read(32) == key[1]
            if match:
                try:
                    with open("/tmp/cricut-state/material.tmp", "xb") as export:
                        export.write(value)
                    os.rename(
                        "/tmp/cricut-state/material.tmp",
                        "/tmp/cricut-state/materials.json",
                    )
                except FileExistsError:
                    pass
        self.used = size
        return reply_id, b""

    def reply(self, data):
        envelope = fields(data)
        request = envelope.get(3)
        instance = envelope.get(2, b"")
        if (
            not isinstance(request, bytes)
            or not 0 < len(request) <= 256
            or not isinstance(instance, bytes)
            or len(instance) > 256
        ):
            raise ValueError
        header = field(2, instance) + field(3, request)
        try:
            (op,) = [tag for tag in envelope if tag >= 6]
            if not isinstance(envelope[op], bytes):
                raise TypeError
            tag, result = self.dispatch(op, envelope[op])
            reply = header + field(tag, result)
            if len(reply) <= MAX_FRAME:
                return reply
        except (ValueError, TypeError, Unavailable):
            pass
        return header + field(
            5, field(1, b"Local cache data unavailable") + field(2, 1)
        )


def serve(source, sink):
    cache = Cache()
    while True:
        header = source.read(4)
        if not header:
            return 0
        if len(header) != 4:
            return 1
        (size,) = FRAME.unpack(header)
        if not 0 < size <= MAX_FRAME:
            return 1
        raw = source.read(size)
        if len(raw) != size:
            return 1
        reply = cache.reply(raw)
        sink.write(FRAME.pack(len(reply)))
        sink.write(reply)
        sink.flush()
        del raw, reply


if __name__ == "__main__":
    if sys.argv[1:] == ["--version"]:
        print("10.16.114-linux-cache")
    else:
        try:
            sys.exit(serve(sys.stdin.buffer, sys.stdout.buffer))
        except (ValueError, OSError):
            sys.exit(1)

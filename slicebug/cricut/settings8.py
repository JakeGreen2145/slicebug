"""Native Linux replication of CricutDevice settings8 catalog decoding.

Matches the static behavior of Design Space 10.16.114 CricutDevice.exe
(both device-common and device-common-next builds):
- Extracts the embedded 44-character slice at offset 25 from authData.settings8,
  combines it with the fixed 33-byte table, and derives the 32-byte AES-256-ECB
  catalog key.
- Decrypts the remaining base64 payload and parses PBMachineMaterialsSettingsV2.
- Selects the matching PBMaterialSettingV2 entry by machine type and strict
  firmware bounds (or the fallback ZORRO_MT entry), extracts the odd/even bytes
  in forward/reverse order, and applies the optional serial byte mix.
"""

from __future__ import annotations

import base64
import struct
from dataclasses import dataclass

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from slicebug.cricut.protobufs.NativeModel_pb2 import SCAMANDER_MT, ZORRO_MT

# Fixed 33-byte prefix from CricutDevice.exe (0x453e10 / 0x480d80).
_CATALOG_KEY_PREFIX = struct.pack(
    "<8IB",
    0xEE4D4C5C,
    0x91580D8C,
    0x732AD639,
    0xB484F28D,
    0xCEB03A37,
    0xEFC85212,
    0x77A11F8E,
    0xB71B3551,
    0x3C,
)
_SLICE_OFFSET = 25
_SLICE_LENGTH = 44
_SERIAL_MIX_MACHINE_ID = 5


@dataclass(frozen=True)
class CatalogRecord:
    """Subset of PBMaterialSettingV2 fields inspected during session setup."""

    key_b64: str = ""  # field 2: type
    machine_id: int = 0  # field 4: machineID
    firmware_range: str = ""  # field 5: materialName
    cut_pressure_max: int = 0  # field 18: cutPressureMax
    cutter_stepper: int = 0  # field 43: cutterStepper
    blade_type: int = 0  # field 50: bladeType


def _b64decode(text: str) -> bytes:
    """Decode base64 after stripping ASCII whitespace, matching FUN_005d1ca0."""
    compact = "".join(text.split())
    if not compact:
        return b""
    padded = compact + "=" * (-len(compact) % 4)
    try:
        return base64.b64decode(padded, validate=True)
    except ValueError:
        raise RuntimeError("Invalid base64 data in settings8.") from None


def _aes256_ecb_decrypt(key: bytes, ciphertext: bytes) -> bytes:
    if len(key) != 32:
        raise RuntimeError("Expected a 32-byte AES key.")
    if not ciphertext or len(ciphertext) % 16:
        raise RuntimeError("Invalid encrypted catalog length.")
    decryptor = Cipher(algorithms.AES(key), modes.ECB()).decryptor()
    return decryptor.update(ciphertext) + decryptor.finalize()


def _read_varint(buf: bytes, pos: int) -> tuple[int, int]:
    value = 0
    for shift in range(0, 70, 7):
        if pos >= len(buf):
            raise RuntimeError("Truncated protobuf varint in settings8 catalog.")
        byte = buf[pos]
        pos += 1
        value |= (byte & 0x7F) << shift
        if byte < 0x80:
            return value, pos
    raise RuntimeError("Malformed protobuf varint in settings8 catalog.")


def _to_int32(value: int) -> int:
    value &= 0xFFFFFFFF
    return value - 0x100000000 if value & 0x80000000 else value


def _iter_fields(buf: bytes):
    pos = 0
    end = len(buf)
    while pos < end:
        tag, pos = _read_varint(buf, pos)
        field_no = tag >> 3
        wire = tag & 7
        if field_no == 0:
            raise RuntimeError("Invalid protobuf field number in settings8 catalog.")
        if wire == 0:
            val, pos = _read_varint(buf, pos)
            yield field_no, wire, val
        elif wire == 1:
            if pos + 8 > end:
                raise RuntimeError("Truncated 64-bit protobuf field.")
            yield field_no, wire, buf[pos : pos + 8]
            pos += 8
        elif wire == 2:
            size, pos = _read_varint(buf, pos)
            if pos + size > end:
                raise RuntimeError("Truncated length-delimited protobuf field.")
            yield field_no, wire, buf[pos : pos + size]
            pos += size
        elif wire == 5:
            if pos + 4 > end:
                raise RuntimeError("Truncated 32-bit protobuf field.")
            yield field_no, wire, buf[pos : pos + 4]
            pos += 4
        else:
            raise RuntimeError("Unsupported protobuf wire type in settings8 catalog.")


def _parse_record(raw: bytes) -> CatalogRecord:
    key_b64 = ""
    machine_id = 0
    firmware_range = ""
    cut_pressure_max = 0
    cutter_stepper = 0
    blade_type = 0
    for field_no, wire, value in _iter_fields(raw):
        if field_no == 2 and wire == 2:
            key_b64 = value.decode("utf-8")
        elif field_no == 4 and wire == 0:
            machine_id = _to_int32(value)
        elif field_no == 5 and wire == 2:
            firmware_range = value.decode("utf-8")
        elif field_no == 18 and wire == 0:
            cut_pressure_max = _to_int32(value)
        elif field_no == 43 and wire == 0:
            cutter_stepper = _to_int32(value)
        elif field_no == 50 and wire == 0:
            blade_type = _to_int32(value)
    return CatalogRecord(
        key_b64=key_b64,
        machine_id=machine_id,
        firmware_range=firmware_range,
        cut_pressure_max=cut_pressure_max,
        cutter_stepper=cutter_stepper,
        blade_type=blade_type,
    )


def decode_catalog(settings8: str) -> bytes:
    """Decrypt authData.settings8 into raw PBMachineMaterialsSettingsV2 bytes."""
    if not isinstance(settings8, str) or len(settings8) < _SLICE_OFFSET:
        raise RuntimeError("Invalid settings8 payload.")
    part = settings8[_SLICE_OFFSET : _SLICE_OFFSET + _SLICE_LENGTH]
    rest = settings8[:_SLICE_OFFSET] + settings8[_SLICE_OFFSET + len(part) :]
    part_bytes = _b64decode(part)
    combined = _CATALOG_KEY_PREFIX + part_bytes
    # FUN_00453e10 / FUN_00480d80: walk backwards, keeping even indices.
    derived = bytes(
        combined[i] for i in range(len(combined) - 1, -1, -1) if (i & 1) == 0
    )
    if len(derived) < 32:
        raise RuntimeError("Derived catalog key is shorter than 32 bytes.")
    ciphertext = _b64decode(rest)
    plaintext = _aes256_ecb_decrypt(derived[:32], ciphertext)
    # FUN_005cf150: trim trailing NUL padding bytes.
    return plaintext.rstrip(b"\x00")


def parse_catalog(raw: bytes) -> list[CatalogRecord]:
    """Parse customMaterials (field 2) records from PBMachineMaterialsSettingsV2."""
    records = []
    try:
        for field_no, wire, value in _iter_fields(raw):
            if field_no == 2 and wire == 2:
                records.append(_parse_record(value))
    except UnicodeDecodeError:
        raise RuntimeError("Invalid UTF-8 string in settings8 catalog.") from None
    return records


def firmware_lookup_value(high: int, low: int) -> float:
    """Compute the floating-point firmware selector matching FUN_00476520."""
    frac = 1e-6 if low < 1 else low * 1e-6
    return (frac + high) / 1000.0


def firmware_bounds(encoded_range: str) -> tuple[float, float]:
    """Decode the packed 64-bit stoll integer into (min_fw, max_fw) float32s."""
    try:
        value = int(encoded_range.strip(), 10)
        packed = struct.pack("<q", value)
    except (ValueError, struct.error):
        raise RuntimeError("Invalid firmware range in settings8 catalog.") from None
    return struct.unpack("<ff", packed)


def extract_record_key(
    record: CatalogRecord, serial: str = "", *, apply_serial: bool = True
) -> bytes:
    """Apply FUN_00454750 byte selection and optional FUN_0047a620 serial mix."""
    raw = _b64decode(record.key_b64)
    odd = bool(record.blade_type & 1)
    reverse = not bool(record.cut_pressure_max & 1)
    indices = range(len(raw) - 1, -1, -1) if reverse else range(len(raw))
    out = bytearray(raw[i] for i in indices if bool(i & 1) == odd)
    if apply_serial and record.machine_id == _SERIAL_MIX_MACHINE_ID:
        serial_bytes = serial.encode("utf-8")
        if len(out) >= 32 and len(serial_bytes) >= 12:
            out[2] = serial_bytes[0]
            out[5] = serial_bytes[2]
            out[7] = serial_bytes[5]
            out[10] = serial_bytes[9]
            out[13] = serial_bytes[11]
    return bytes(out)


def resolve_wrapping_key(
    settings8: str,
    *,
    firmware: tuple[int, int],
    machine_type: int = SCAMANDER_MT,
    serial: str = "",
) -> bytes:
    """Resolve the 32-byte device wrapping key from authData.settings8."""
    records = parse_catalog(decode_catalog(settings8))
    fw_value = firmware_lookup_value(*firmware)
    key = b""
    for record in records:
        if record.cutter_stepper != machine_type:
            continue
        low_fw, high_fw = firmware_bounds(record.firmware_range)
        if low_fw < fw_value < high_fw:
            key = extract_record_key(record, serial, apply_serial=True)
            break
    if not key:
        for record in records:
            if record.cutter_stepper == ZORRO_MT:
                key = extract_record_key(record, apply_serial=False)
                break
    if len(key) != 32:
        raise RuntimeError(
            "Could not resolve a 32-byte device wrapping key from settings8."
        )
    return key

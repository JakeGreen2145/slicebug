"""One SliceBug device interaction over stdin/stdout on Linux."""

import argparse
import hashlib
import signal
import struct
import sys
from contextlib import redirect_stdout
from pathlib import Path

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.padding import PKCS7
from google.protobuf.message import DecodeError

from slicebug.config.keys import Keys
from slicebug.cricut import linux_usb as usb
from slicebug.cricut import maker3, session
from slicebug.cricut.protobufs.Bridge_pb2 import (
    USB_CT,
    PBCricutDeviceSerialized,
    SBLinuxReport,
)
from slicebug.cricut.protobufs.Bridge_pb2 import PBCommonBridge as Message
from slicebug.cricut.protobufs.Bridge_pb2 import PBInteractionStatus as S
from slicebug.cricut.protobufs.NativeModel_pb2 import SCAMANDER_MT
from slicebug.cricut.tools import TOOLS_BY_PB_TOOL_TYPE
from slicebug.cricut.vectors import vector_bodies
from slicebug.exceptions import ProtocolError, UserError
from slicebug.plan.plan import Plan, PlanMat, PlanMaterial, PlanPath, PlanPathStep
from slicebug.plan.preflight import preflight
from slicebug.plan.toolpaths import compile_strokes


def frame(stream, limit=16 * 1024 * 1024):
    header = stream.read(4)
    if len(header) != 4:
        raise ProtocolError("Missing request length.")
    (size,) = struct.unpack("<i", header)
    if not 0 < size <= limit:
        raise ProtocolError("Invalid request size.")
    data = stream.read(size)
    if len(data) != size:
        raise ProtocolError("Truncated request.")
    return data


class Channel:
    def __init__(self, source, sink, key):
        self.source = source
        self.sink = sink
        self.cipher = Cipher(algorithms.AES(key), modes.ECB())

    def receive(self, expect=None):
        ciphertext = frame(self.source)
        decrypt = self.cipher.decryptor()
        clear = decrypt.update(ciphertext) + decrypt.finalize()
        unpad = PKCS7(128).unpadder()
        request = Message.FromString(unpad.update(clear) + unpad.finalize())
        if expect is not None and request.status != expect:
            raise ProtocolError(f"Expected {S.Name(expect)}.")
        return request

    def send(self, status, **fields):
        data = Message(status=status, **fields).SerializeToString()
        self.sink.write(struct.pack("<i", len(data)) + data)
        self.sink.flush()


def serial(port):
    path = (Path("/sys/class/tty") / port.name / "device").resolve().parent
    value = (path / "serial").read_text().strip()
    if not value:
        raise ProtocolError("No USB serial number.")
    return value


def read_job(channel):
    channel.send(S.riWaitingOnMaterialSelected)
    selection = channel.receive(S.riMaterialSelected)
    mat = selection.materialSelectedPayload
    if not mat.selected or mat.matHeight != 12 or mat.matWidth not in (12, 13):
        raise ProtocolError("Use a 12 × 12 inch mat.")
    channel.send(S.riSendToolArray)
    tools = {}
    for info in channel.receive(S.riToolInfoReceived).toolInfo.tools:
        tool = TOOLS_BY_PB_TOOL_TYPE.get(info.tool)
        if (
            not tool
            or tool.name not in {"pen", "scoring_stylus", "fine_point_blade"}
            or info.line != tool.cricut_pb_art_type
            or info.line in tools
        ):
            raise ProtocolError("Unsupported or conflicting tool selection.")
        tools[info.line] = tool
    channel.send(S.riMATCUTNeedPathData)
    data = channel.receive(S.riMATCUTSetPathData).matPathData
    channel.send(S.riMATCUTProcessingPathData)
    paths = []
    for image in data.imageData:
        tool = tools.get(image.actualPathType)
        if not tool or bool(image.pathColor) != (tool.name == "pen"):
            raise ProtocolError("Invalid tool or pen color in path data.")
        paths.append(
            PlanPath(
                tool,
                image.pathColor or None,
                PlanPathStep.many_from_svg(image.pathData),
            )
        )
    size = data.materialSize
    plan = Plan(
        PlanMat(mat.matWidth, mat.matHeight),
        PlanMaterial(size.width, size.height, selection.linuxReport.materialId),
        paths,
    )
    groups, _ = preflight(plan, None)
    strokes = compile_strokes(groups)
    channel.send(S.riMATCUTProcessingPathDataComplete)
    return strokes


def serve(
    channel,
    *,
    allow_trace=False,
    timeout=90,
    session_probe=False,
    wrapping_key=None,
    offline_root=None,
    provision=None,
    from_settings=None,
    save_credential=False,
    empty_draw=False,
):
    first = channel.receive()
    if first.status == S.riPing:
        channel.send(S.riPingReply)
        return
    mode = first.interaction
    if mode == S.sbSession and not (
        session_probe or wrapping_key is not None or offline_root is not None
    ):
        raise ProtocolError("Session checks disabled.")
    if mode not in (S.sbInspect, S.sbTrace, S.sbSession, S.riMATCUT):
        raise ProtocolError("Unsupported interaction.")
    if mode == S.sbTrace and not allow_trace:
        raise ProtocolError("Empty-mat trace disabled.")
    channel.send(S.riStartSuccess)
    ports = usb.maker_ports()
    if len(ports) != 1:
        channel.send(
            S.riNoDeviceConnected if not ports else S.riMultipleDevicesConnected
        )
        return
    device = PBCricutDeviceSerialized(
        deviceType="Maker 3",
        deviceTypeEnum=SCAMANDER_MT,
        serial=serial(ports[0]),
        connectionType=USB_CT,
    )
    channel.send(S.riSingleDeviceConnected, device=device)
    if channel.receive(S.riSelectDevice).device != device:
        raise ProtocolError("Device selection changed.")
    channel.send(S.riOpeningDevice)
    with usb.open_maker() as (port, fd):
        if port != ports[0] or serial(port) != device.serial:
            raise ProtocolError("USB device changed.")
        channel.send(S.riOPENDEVICEGetAnalyticMachineSummary, device=device)
        channel.receive(S.riOPENDEVICESetAnalyticMachineSummary)
        if mode == S.riMATCUT:
            channel.send(
                S.riDeviceOpenFail,
                linuxReport=SBLinuxReport(
                    error="No stock Maker 3 authenticated tool session available. Job stopped before loading."
                ),
            )
            return
        report = SBLinuxReport(
            machineStatus=usb.poll_status(fd),
            axes=usb.axes(fd),
            buttons=usb.buttons(fd),
        )
        channel.send(S.riDeviceOpenSuccess, linuxReport=report)
        request = channel.receive()
        if mode == S.sbSession:
            if request.status != S.sbSession:
                raise ProtocolError("Session check was not confirmed.")
            if offline_root is not None:
                from slicebug.cricut import offline

                high, low = offline.check(
                    fd,
                    offline_root,
                    device.serial,
                    provision=provision,
                    from_settings=from_settings,
                    save_credential=save_credential,
                    empty_draw=empty_draw,
                    timeout=timeout,
                )
            else:
                high, low = session.check(
                    fd, wrapping_key, empty_draw=empty_draw, timeout=timeout
                )
            if empty_draw:
                result = S.sbEmptyDrawClosed
            elif wrapping_key is not None or offline_root is not None:
                result = S.sbSessionVerified
            else:
                result = S.sbChallengeReceived
            channel.send(
                result, linuxReport=SBLinuxReport(firmwareHi=high, firmwareLo=low)
            )
            channel.receive(S.riCloseInteraction)
        elif request.status != S.riCloseInteraction:
            run_job(channel, mode, request, report, fd, timeout)
    channel.send(S.riCloseInteractionSuccess)


def run_job(channel, mode, request, report, fd, timeout):
    if request.status != mode:
        raise ProtocolError("Unexpected job mode.")
    strokes = read_job(channel)
    points = [p for stroke in strokes for p in stroke.points]
    report.strokes = len(strokes)
    report.positions = len(points)
    digest = hashlib.sha256()
    for record in vector_bodies(strokes):
        digest.update(record)
    report.vectorDigest = digest.digest()
    if mode == S.sbTrace:
        points = maker3.validate_points([v for p in points for v in p])
    channel.send(S.sbReady, linuxReport=report)
    if mode == S.sbTrace:
        channel.receive(S.sbTrace)
        if usb.poll_status(fd) == usb.IDLE:
            channel.send(S.riWaitOnMatLoad)
            maker3.feed_mat(fd, "load", timeout)
            channel.send(S.riMatLoaded)
        channel.send(S.riWaitOnGo)
        maker3.move(fd, points, timeout)
        channel.send(S.riWaitOnMatUnload)
        maker3.feed_mat(fd, "unload", timeout)
        channel.send(S.sbTraceFinished)
    channel.receive(S.riCloseInteraction)


def stop(*_):
    raise KeyboardInterrupt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--local",
        action="store_true",
        help="Read a one-use 32-byte framing key from the first private pipe frame.",
    )
    parser.add_argument("--config-dir", default="~/.slicebug")
    parser.add_argument(
        "--allow-trace",
        action="store_true",
        help="Allow empty-mat travel with physical confirmation.",
    )
    parser.add_argument(
        "--timeout", type=int, choices=range(1, 301), metavar="SECONDS", default=90
    )
    access = parser.add_mutually_exclusive_group()
    access.add_argument(
        "--session-probe", action="store_true", help="Allow one session envelope check."
    )
    access.add_argument(
        "--offline",
        action="store_true",
        help="Verify a fresh session using the saved device and firmware credential.",
    )
    access.add_argument(
        "--from-settings",
        action="store_true",
        help="Resolve the wrapping key natively from the cached bridge-settings.json.",
    )
    access.add_argument(
        "--provision-settings",
        action="store_true",
        help="Resolve the wrapping key from cached bridge-settings.json, verify against idle status, then store with systemd-creds.",
    )
    access.add_argument(
        "--provision-key-file",
        metavar="FILE",
        help="Verify an authorized key against idle status, then store it with systemd-creds.",
    )
    access.add_argument(
        "--wrapping-key-file",
        help="Private provisioned device key for protected status verification.",
    )
    parser.add_argument(
        "--empty-draw",
        action="store_true",
        help="Allow supervised BeginDraw and EndDraw with no vectors.",
    )
    args = parser.parse_args()
    if args.empty_draw and not (
        args.wrapping_key_file or args.offline or args.from_settings
    ):
        parser.error(
            "--empty-draw requires --wrapping-key-file, --offline, or --from-settings"
        )
    if sys.platform != "linux":
        parser.error("Linux required.")
    import termios

    signal.signal(signal.SIGTERM, stop)
    output = sys.stdout.buffer
    with redirect_stdout(sys.stderr):
        channel = None
        try:
            if args.local:
                key = frame(sys.stdin.buffer, 32)
                if len(key) != 32:
                    raise ProtocolError("Expected a 32-byte local framing key.")
            else:
                keys = Keys.load(Path(args.config_dir).expanduser())
                if not keys:
                    raise ProtocolError(
                        "Missing SliceBug keys. Use slicebug device for local inspection."
                    )
                key = keys.cricutdevice_request_key
            channel = Channel(sys.stdin.buffer, output, key)
            serve(
                channel,
                allow_trace=args.allow_trace,
                timeout=args.timeout,
                session_probe=args.session_probe,
                offline_root=args.config_dir
                if (
                    args.offline
                    or args.provision_key_file
                    or args.from_settings
                    or args.provision_settings
                )
                else None,
                provision=args.provision_key_file,
                from_settings=True
                if (args.from_settings or args.provision_settings)
                else None,
                save_credential=args.provision_settings,
                wrapping_key=session.load_wrapping_key(args.wrapping_key_file)
                if args.wrapping_key_file
                else None,
                empty_draw=args.empty_draw,
            )
            return 0
        except KeyboardInterrupt:
            return 130
        except (
            OSError,
            termios.error,
            RuntimeError,
            ProtocolError,
            UserError,
            DecodeError,
            KeyError,
            IndexError,
            ValueError,
        ) as exc:
            reason = (
                str(exc.args[0])
                if isinstance(exc, (UserError, ProtocolError, RuntimeError))
                else "Invalid bridge input or device I/O failure."
            )
            if channel is None:
                print(reason, file=sys.stderr)
            else:
                try:
                    channel.send(S.riError, linuxReport=SBLinuxReport(error=reason))
                except BrokenPipeError:
                    pass
            return 1


if __name__ == "__main__":
    sys.exit(main())

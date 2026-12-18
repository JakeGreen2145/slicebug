"""Run the native Maker 3 bridge without a Design Space profile."""

import json
import os
import sys

from slicebug.cli.cut import plan_mat_path_data, plan_tool_info
from slicebug.cricut import linux_usb as usb
from slicebug.cricut.device_plugin import DevicePlugin
from slicebug.cricut.protobufs.Bridge_pb2 import PBCommonBridge as Message
from slicebug.cricut.protobufs.Bridge_pb2 import PBInteractionStatus as S
from slicebug.cricut.protobufs.Bridge_pb2 import (
    PBMaterialSelected,
    SBLinuxReport,
)
from slicebug.exceptions import UserError
from slicebug.plan.plan import Plan
from slicebug.plan.preflight import preflight


def send_plan(dev, plan, groups, mode):
    dev.send(Message(status=mode))
    dev.recv(S.riWaitingOnMaterialSelected)
    dev.send(
        Message(
            status=S.riMaterialSelected,
            materialSelectedPayload=PBMaterialSelected(
                selected=True, matHeight=plan.mat.height, matWidth=plan.mat.width
            ),
            linuxReport=SBLinuxReport(materialId=plan.material.cricut_api_global_id),
        )
    )
    dev.recv(S.riSendToolArray)
    dev.send(
        Message(
            status=S.riToolInfoReceived, toolInfo=plan_tool_info(None, None, groups)
        )
    )
    dev.recv(S.riMATCUTNeedPathData)
    dev.send(
        Message(
            status=S.riMATCUTSetPathData,
            matPathData=plan_mat_path_data(None, plan, groups),
        )
    )
    dev.recv(S.riMATCUTProcessingPathData)
    dev.recv(S.riMATCUTProcessingPathDataComplete)
    report = dev.recv(S.sbReady).linuxReport
    print(
        f"{report.strokes} strokes, {report.positions} positions. Offline vector SHA-256 {report.vectorDigest.hex()}",
        flush=True,
    )
    if mode == S.sbTrace:
        print(
            "Empty-mat travel only. Keep both clamps empty and closed and the path clear.",
            flush=True,
        )
        dev.send(Message(status=S.sbTrace))
        reply = dev.recv()
        if reply.status == S.riWaitOnMatLoad:
            dev.recv(S.riMatLoaded)
            reply = dev.recv()
        if reply.status != S.riWaitOnGo:
            raise UserError("Unexpected travel state.")
        dev.recv(S.riWaitOnMatUnload)
        dev.recv(S.sbTraceFinished)
        print("Empty-mat travel and unload verified.")
    else:
        print("Inspection complete. No motion or tool commands sent.")


def device_cli(args):
    if args.trace and not args.plan:
        raise UserError("Empty-mat travel requires a plan.")
    if args.plan:
        try:
            plan = Plan.from_json(json.load(args.plan))
            groups, _ = preflight(plan, None)
        except (ValueError, KeyError, TypeError, IndexError) as exc:
            raise UserError("Invalid SliceBug plan.") from exc
    command = [sys.executable, "-m", "slicebug.cricut.bridge", "--local"]
    mode = S.sbTrace if args.trace else S.sbInspect
    if args.motion == "session":
        mode = S.sbSession
        if args.probe:
            if args.empty_draw:
                raise UserError("--empty-draw requires --wrapping-key-file.")
            command.append("--session-probe")
        else:
            if (
                args.offline
                or args.provision_key_file
                or args.from_settings
                or args.provision_settings
            ):
                command.extend(["--config-dir", args.config_dir])
                if args.offline:
                    command.append("--offline")
                elif args.from_settings:
                    command.append("--from-settings")
                elif args.provision_settings:
                    if args.empty_draw:
                        raise UserError(
                            "Provision with an idle, unloaded machine only."
                        )
                    command.append("--provision-settings")
                else:
                    if args.empty_draw:
                        raise UserError(
                            "Provision with an idle, unloaded machine only."
                        )
                    command.extend(["--provision-key-file", args.provision_key_file])
            else:
                command.extend(["--wrapping-key-file", args.wrapping_key_file])
            if args.empty_draw:
                command.extend(["--empty-draw", "--timeout", str(args.timeout)])
    if args.trace:
        command.extend(["--allow-trace", "--timeout", str(args.timeout)])
    key = os.urandom(32)
    with DevicePlugin(command, key) as dev:
        dev.send_bytes(key)
        dev.send(Message(interaction=mode))
        dev.recv(S.riStartSuccess)
        connected = dev.recv()
        if connected.status != S.riSingleDeviceConnected:
            raise UserError("Connect exactly one USB Maker 3.")
        dev.send(Message(status=S.riSelectDevice, device=connected.device))
        dev.recv(S.riOpeningDevice)
        dev.recv(S.riOPENDEVICEGetAnalyticMachineSummary)
        dev.send(Message(status=S.riOPENDEVICESetAnalyticMachineSummary))
        report = dev.recv(S.riDeviceOpenSuccess).linuxReport
        print(
            f"Maker 3 over native USB. Mat loaded {bool(report.machineStatus[4] & 1)}, buttons 0x{report.buttons:02x}."
        )
        print(usb.format_axes(report.axes))
        if mode == S.sbSession:
            sys.stdout.flush()
            dev.send(Message(status=S.sbSession))
            result = dev.recv()
            expected = (
                S.sbChallengeReceived
                if args.probe
                else (S.sbEmptyDrawClosed if args.empty_draw else S.sbSessionVerified)
            )
            if result.status != expected or not result.linuxReport.firmwareHi:
                raise UserError("Unexpected session check result.")
            high = result.linuxReport.firmwareHi
            print(
                f"Firmware lookup value {high // 1000}.{high % 1000:03d} (high {high}, low {result.linuxReport.firmwareLo})."
            )
            if args.probe:
                print(
                    "NewAES returned a 48-byte envelope. State unchanged. Protected session unverified."
                )
            elif args.provision_key_file or args.provision_settings:
                print(
                    "Protected status verified. Saved an encrypted device credential."
                )
            elif args.empty_draw:
                print(
                    "Protected status, BeginDraw and EndDraw verified. No vectors sent."
                )
            else:
                print("Protected USB status verified. No drawing commands sent.")
        elif args.plan:
            send_plan(dev, plan, groups, mode)
        dev.send(Message(status=S.riCloseInteraction))
        dev.recv(S.riCloseInteractionSuccess)

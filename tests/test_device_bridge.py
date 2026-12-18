import io
import struct
import sys
import unittest
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import call, patch

from slicebug.cli.cut import plan_mat_path_data, plan_tool_info
from slicebug.cricut import bridge
from slicebug.cricut import linux_usb as usb
from slicebug.cricut.device_plugin import DevicePlugin
from slicebug.cricut.protobufs.Bridge_pb2 import (
    USB_CT,
    PBCricutDeviceSerialized,
    PBMaterialSelected,
    SBLinuxReport,
)
from slicebug.cricut.protobufs.Bridge_pb2 import PBCommonBridge as Message
from slicebug.cricut.protobufs.Bridge_pb2 import PBInteractionStatus as S
from slicebug.cricut.protobufs.NativeModel_pb2 import SCAMANDER_MT
from slicebug.cricut.tools import TOOLS_BY_NAME
from slicebug.cricut.vectors import vector_bodies
from slicebug.exceptions import ProtocolError, UserError
from slicebug.plan.plan import Plan, PlanMat, PlanMaterial, PlanPath, PlanPathStep
from slicebug.plan.preflight import preflight
from slicebug.plan.toolpaths import compile_strokes


def job(path="M 144 180 L 180 216"):
    return Plan(
        PlanMat(13, 12),
        PlanMaterial(6, 6, 19),
        [PlanPath(TOOLS_BY_NAME["pen"], "#0000ff", PlanPathStep.many_from_svg(path))],
    )


def requests(mode, plan):
    groups, _ = preflight(plan, None)
    device = PBCricutDeviceSerialized(
        deviceType="Maker 3",
        deviceTypeEnum=SCAMANDER_MT,
        serial="test",
        connectionType=USB_CT,
    )
    return [
        Message(interaction=mode),
        Message(status=S.riSelectDevice, device=device),
        Message(status=S.riOPENDEVICESetAnalyticMachineSummary),
        Message(status=mode),
        Message(
            status=S.riMaterialSelected,
            materialSelectedPayload=PBMaterialSelected(
                selected=True, matHeight=12, matWidth=13
            ),
            linuxReport=SBLinuxReport(materialId=19),
        ),
        Message(
            status=S.riToolInfoReceived, toolInfo=plan_tool_info(None, None, groups)
        ),
        Message(
            status=S.riMATCUTSetPathData,
            matPathData=plan_mat_path_data(None, plan, groups),
        ),
        *([Message(status=S.sbTrace)] if mode == S.sbTrace else []),
        Message(status=S.riCloseInteraction),
    ]


class BridgeTests(unittest.TestCase):
    def setUp(self):
        port = Path("/dev/fake")
        for name, result in [
            ("usb.maker_ports", [port]),
            ("serial", "test"),
            ("usb.open_maker", nullcontext((port, 7))),
            ("usb.poll_status", usb.IDLE),
            ("usb.axes", (1, 2, 3, 4)),
            ("usb.buttons", 0),
            ("maker3.move", None),
            ("maker3.feed_mat", None),
        ]:
            mock = patch("slicebug.cricut.bridge." + name, return_value=result)
            setattr(self, name.split(".")[-1], mock.start())
            self.addCleanup(mock.stop)

    def run_session(self, messages, allow_trace=False, **options):
        source, sink = io.BytesIO(), io.BytesIO()
        key = bytes(32)
        with patch("slicebug.cricut.base_plugin.subprocess.Popen") as proc:
            proc.return_value.stdin = source
            client = DevicePlugin(["unused"], key)
            for request in messages:
                client.send(request)
        source.seek(0)
        bridge.serve(
            bridge.Channel(source, sink, key), allow_trace=allow_trace, **options
        )
        sink.seek(0)
        replies = []
        while sink.tell() < len(sink.getvalue()):
            replies.append(Message.FromString(bridge.frame(sink)))
        return replies

    def test_session_requires_separate_opt_in(self):
        with self.assertRaisesRegex(ProtocolError, "Session checks disabled"):
            self.run_session([Message(interaction=S.sbSession)], allow_trace=True)
        self.open_maker.assert_not_called()

    def test_probe_never_claims_protected_status(self):
        messages = requests(S.sbSession, job())[:4] + [
            Message(status=S.riCloseInteraction)
        ]
        with patch(
            "slicebug.cricut.bridge.session.check", return_value=(10165, 0)
        ) as check:
            replies = self.run_session(messages, session_probe=True)
        check.assert_called_once_with(7, None, empty_draw=False, timeout=90)
        self.assertEqual(
            replies[-2],
            Message(
                status=S.sbChallengeReceived,
                linuxReport=SBLinuxReport(firmwareHi=10165),
            ),
        )
        self.assertEqual(replies[-1].status, S.riCloseInteractionSuccess)
        self.feed_mat.assert_not_called()
        self.move.assert_not_called()

    def test_protected_status_failure_propagates(self):
        messages = requests(S.sbSession, job())[:4]
        with (
            patch(
                "slicebug.cricut.bridge.session.check",
                side_effect=RuntimeError("bad status"),
            ),
            self.assertRaisesRegex(RuntimeError, "bad status"),
        ):
            self.run_session(messages, wrapping_key=bytes(32))
        self.feed_mat.assert_not_called()
        self.move.assert_not_called()

    def test_real_process_local_ping(self):
        with DevicePlugin(
            [sys.executable, "-m", "slicebug.cricut.bridge", "--local"], bytes(32)
        ) as dev:
            dev.send_bytes(bytes(32))
            dev.send(Message(status=S.riPing))
            dev.recv(S.riPingReply)

    def test_real_process_unarmed_trace(self):
        with DevicePlugin(
            [sys.executable, "-m", "slicebug.cricut.bridge", "--local"], bytes(32)
        ) as dev:
            dev.send_bytes(bytes(32))
            dev.send(Message(interaction=S.sbTrace))
            with self.assertRaisesRegex(ProtocolError, "trace disabled"):
                dev.recv()

    def test_frames(self):
        for data in (
            b"",
            b"x",
            struct.pack("<i", -1),
            struct.pack("<i", 2) + b"a",
            struct.pack("<i", 17 * 1024**2),
        ):
            with self.assertRaises(ProtocolError):
                bridge.frame(io.BytesIO(data))

    def test_vector_layout(self):
        groups, _ = preflight(job("M 144 180 L 180 216 M 72 72 L 72 144"), None)
        records = list(vector_bodies(compile_strokes(groups)))
        self.assertEqual(records[0], bytes.fromhex("42 02000000 00000040 00002040"))
        self.assertEqual(records[1], bytes.fromhex("42 00000000 00002040 00004040"))
        self.assertEqual(records[2][1], 2)

    def test_inspect(self):
        replies = self.run_session(requests(S.sbInspect, job()), True)
        self.assertEqual(replies[-2].status, S.sbReady)
        self.assertEqual(replies[-2].linuxReport.positions, 2)
        self.assertEqual(replies[-1].status, S.riCloseInteractionSuccess)
        self.move.assert_not_called()
        self.feed_mat.assert_not_called()

    def test_cut_fails_before_loading(self):
        replies = self.run_session(requests(S.riMATCUT, job()), True)
        self.assertEqual(replies[-1].status, S.riDeviceOpenFail)
        self.assertIn("authenticated", replies[-1].linuxReport.error)
        self.move.assert_not_called()
        self.feed_mat.assert_not_called()

    def test_trace(self):
        replies = self.run_session(requests(S.sbTrace, job()), True)
        self.assertEqual(
            self.feed_mat.call_args_list, [call(7, "load", 90), call(7, "unload", 90)]
        )
        self.move.assert_called_once_with(7, [(2, 2.5), (2.5, 3)], 90)
        self.assertEqual(replies[-2].status, S.sbTraceFinished)
        self.assertNotIn(S.riMATCUTCompleteSuccess, [reply.status for reply in replies])

    def test_out_of_range_before_feed(self):
        with self.assertRaises(UserError):
            self.run_session(requests(S.sbTrace, job("M 0 0 L 144 180")), True)
        self.move.assert_not_called()
        self.feed_mat.assert_not_called()

    def test_changed_usb(self):
        self.serial.side_effect = ["test", "different"]
        with self.assertRaisesRegex(ProtocolError, "USB device changed"):
            self.run_session(requests(S.sbTrace, job()), True)
        self.feed_mat.assert_not_called()

    def test_wrong_tool(self):
        messages = requests(S.sbTrace, job())
        messages[5].toolInfo.tools[0].line = 42
        with self.assertRaisesRegex(ProtocolError, "tool selection"):
            self.run_session(messages, True)
        self.feed_mat.assert_not_called()

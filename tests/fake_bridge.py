"""Exercise the real subprocess protocol with synthetic data and no hardware."""

import struct
import sys

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.padding import PKCS7

from slicebug.cricut.protobufs.Bridge_pb2 import PBCommonBridge
from slicebug.cricut.protobufs.Bridge_pb2 import PBInteractionStatus as S


def receive(status=None):
    (size,) = struct.unpack("<i", sys.stdin.buffer.read(4))
    decrypt = Cipher(algorithms.AES(bytes(16)), modes.ECB()).decryptor()
    clear = decrypt.update(sys.stdin.buffer.read(size)) + decrypt.finalize()
    unpad = PKCS7(128).unpadder()
    message = PBCommonBridge.FromString(unpad.update(clear) + unpad.finalize())
    if status is not None:
        assert message.status == status, message.status
    return message


def send(*statuses):
    for status in statuses:
        message = PBCommonBridge(status=status)
        message.device.serial = "fixture"
        body = message.SerializeToString()
        sys.stdout.buffer.write(struct.pack("<i", len(body)) + body)
    sys.stdout.buffer.flush()


first = receive()
assert first.interaction == S.riMATCUT
assert first.authData.settings8 == "fixture"
send(S.riStartSuccess, S.riSingleDeviceConnected)
receive(S.riSelectDevice)
send(S.riOpeningDevice, S.riOPENDEVICEGetAnalyticMachineSummary)
receive(S.riOPENDEVICESetAnalyticMachineSummary)
send(S.riDeviceOpenSuccess, S.riDialChanged, S.riWaitingOnMaterialSelected)
assert receive(S.riMaterialSelected).materialSelectedPayload.matHeight == 12
send(
    S.riWaitOnMatLoad,
    S.riMatLoaded,
    S.riWaitClear,
    S.riWaitOnGo,
    S.riGoPressed,
    S.riGoPressed,
    S.riWaitClear,
    S.riSendToolArray,
)
assert len(receive(S.riToolInfoReceived).toolInfo.tools) == 2
send(S.riMATCUTNeedPathData)
assert len(receive(S.riMATCUTSetPathData).matPathData.imageData) == 3
send(
    S.riMATCUTProcessingPathData,
    S.riMATCUTProcessingPathDataComplete,
    S.riMATCUTCompleteSuccess,
    S.riWaitOnMatUnload,
    S.riMatUnloaded,
    S.riMatUnloaded,
    S.riNeedRestartInteractionConfirmation,
)

"""Run the existing SliceBug serializer locally. Return a boolean only."""

from slicebug.cricut.bridge_settings import to_auth_data
from slicebug.cricut.protobufs.Bridge_pb2 import PBCommonBridge
from slicebug.exceptions import UserError


def compatible(first, second):
    if not (0 < len(first) <= 65536 and 0 < len(second) <= 65536):
        return False
    try:
        auth = to_auth_data(
            {"settings3": first.decode("utf8"), "settings8": second.decode("utf8")}
        )
        message = PBCommonBridge(authData=auth)
        return PBCommonBridge.FromString(message.SerializeToString()).authData == auth
    except (UserError, ValueError, TypeError):
        return False

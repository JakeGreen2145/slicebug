"""Unframed single-vector bodies for offline verification only.

The Windows float-vector encoder divides plan coordinates by 72. The stroke
compiler has already done that conversion. No session, tool settings, path
terminators, or device transport are implied by this stream.
"""

import struct
from enum import IntEnum


class VectorType(IntEnum):
    LINE_TO = 0
    MOVE_TO = 2


def vector_bodies(strokes):
    for stroke in strokes:
        for index, (x, y) in enumerate(stroke.points):
            action = VectorType.LINE_TO if index else VectorType.MOVE_TO
            yield struct.pack("<BIff", 0x42, action, x, y)

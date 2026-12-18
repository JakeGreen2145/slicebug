"""Unframed single-vector bodies for preview and supervised tool strokes.

The Windows float-vector encoder divides plan coordinates by 72. The stroke
compiler has already done that conversion. No session, tool settings, path
terminators, or device transport are implied by this stream.
"""

import struct
from enum import IntEnum


class VectorType(IntEnum):
    LINE_TO = 0
    MOVE_TO = 2


def vector_bodies(strokes, *, contact=False):
    for stroke in strokes:
        for index, (x, y) in enumerate(stroke.points):
            action = VectorType.LINE_TO if index else VectorType.MOVE_TO
            yield struct.pack("<BIff", 0x42, action, x, y)
            # Repeat the endpoints to lower and lift at rest, as in the
            # stock single-vector sequence. Keep preview digests unchanged.
            if contact and index == 0:
                yield struct.pack("<BIff", 0x42, VectorType.LINE_TO, x, y)
        if contact:
            yield struct.pack("<BIff", 0x42, VectorType.MOVE_TO, *stroke.points[-1])

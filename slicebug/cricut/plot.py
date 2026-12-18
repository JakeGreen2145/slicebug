"""Small, supervised cardstock jobs on a stock Maker 3, one tool per Go."""

import itertools
import json
import math
import struct
from dataclasses import dataclass
from pathlib import Path

from slicebug.config.machine_profile import MachineProfiles
from slicebug.cricut import linux_usb as usb
from slicebug.cricut import offline
from slicebug.cricut.bridge import serial
from slicebug.cricut.vectors import vector_bodies
from slicebug.exceptions import UserError
from slicebug.plan.plan import Plan
from slicebug.plan.preflight import preflight
from slicebug.plan.toolpaths import compile_strokes

# Machine state selector (not the bridge's tool type), clamp and maximum grams.
TOOLS = {
    "pen": (2, "A", 100),
    "scoring_stylus": (3, "A", 400),
    "fine_point_blade": (0, "B", 350),
}
CARDSTOCK = {218, 19, 211}


def pressure_count(fd, clamp, grams):
    """Read just the factory low-force table for this clamp. Never write it."""
    start = {"A": 0x21, "B": 0x01}[clamp]
    rows = []
    for address in range(start, start + 16):
        query = struct.pack(">BH", 0xA0, address)
        reply = usb.exchange(fd, query)
        if (
            len(reply) != 13
            or reply[:5] != b"\x00\x0b" + query
            or reply[5:9] != reply[9:]
        ):
            raise RuntimeError("Unconfirmed pressure calibration row.")
        g, count = struct.unpack(">HH", reply[5:9])
        if not (0 < g < 1000 and 0 < count < 0x8000) or (
            rows
            and (
                g < rows[-1][0]
                or count < rows[-1][1]
                or (g == rows[-1][0] and count != rows[-1][1])
            )
        ):
            raise RuntimeError("Invalid pressure calibration curve.")
        rows.append((g, count))
    # Clamp to the first calibrated value at the low end (e.g. a 100 g pen).
    if grams <= rows[0][0]:
        if rows[0][0] - grams > 10:
            raise RuntimeError("Pressure below calibrated range.")
        return rows[0][1]
    for (low, a), (high, b) in itertools.pairwise(rows):
        if grams <= high:
            return a + (grams - low) * (b - a) // (high - low)
    raise RuntimeError("Pressure above calibrated range.")


@dataclass(frozen=True)
class Job:
    tool: str
    material: str
    grams: int
    passes: int
    strokes: tuple
    speed: bytes
    empty_clamps: bool = False

    def setup(self, fd):
        selector, clamp, _ = TOOLS[self.tool]
        count = pressure_count(fd, clamp, self.grams)
        state = struct.pack(
            ">BBxxBB4xBH", 0x30, 0x89 if clamp == "A" else 0x08, 12, 12, selector, count
        )
        # Standard tools only. No rotary/knife blade compensation or CPR.
        tool = struct.pack(">BBBfff5x", 0x3E, 0, 0, 0, 0, 0)
        return (state, self.speed, tool, b"\x3f\x00")

    def vectors(self):
        for _ in range(self.passes):
            yield from vector_bodies(self.strokes, contact=True)

    def describe(self):
        clamp = TOOLS[self.tool][1]
        points = [p for stroke in self.strokes for p in stroke.points]
        x, y = zip(*points)
        label = (
            f"Empty-clamp rehearsal of {self.tool}"
            if self.empty_clamps
            else f"{self.tool} in Clamp {clamp}"
        )
        print(f"{self.material}, {label}, {self.grams} g, {self.passes} pass(es).")
        print(
            f"{len(self.strokes)} stroke(s), X {min(x):g}–{max(x):g}, Y {min(y):g}–{max(y):g} inches.",
            flush=True,
        )


def speed_state(mode):
    # X, Y, ZA, ZB, theta in hundredths. Use slower XY limits for small jobs.
    def limit(value, maximum):
        if not math.isfinite(value) or value < 0:
            raise UserError("Invalid material speed.")
        return min(value or maximum, maximum)

    values = []
    for x, y, cap, z in (
        (mode.cutSpeed, mode.yCutSpeed, 2, 4),
        (mode.moveToSpeed, mode.yMoveToSpeed, 4, 4),
        (mode.cutAccel, mode.yCutAccel, 13, 120),
        (mode.moveToAccel, mode.yMoveToAccel, 20, 120),
    ):
        values.extend((limit(x, cap), limit(y or x, cap), z, z, 0))
    return (
        b"\x31" + b"\x0f" * 5 + struct.pack(">20H", *(round(v * 100) for v in values))
    )


def prepare(plan, profile, name, *, empty_clamps=False):
    if plan.mat.height != 12 or plan.material.cricut_api_global_id not in CARDSTOCK:
        raise UserError("Use a 12 × 12 mat and light, medium or heavy cardstock.")
    groups, material = preflight(plan, profile)
    chosen = [(tool, paths) for tool, paths in groups if tool.name == name]
    if not chosen or name not in TOOLS:
        raise UserError("Requested tool is absent or unsupported.")
    tool, paths = chosen[0]
    if len({path.color for path in paths}) != 1:
        raise UserError("Split pen colors into separate plans.")
    mode = material.tools[tool.cricut_api_name].pb_tool.precisionMode
    if not (
        0 < mode.minPressure <= mode.pressure <= min(mode.maxPressure, TOOLS[name][2])
        and mode.multiPass in (1, 2)
        and all(v == mode.pressure for v in mode.multiPressure)
    ):
        raise UserError("Unsupported pressure or pass count.")
    strokes = tuple(compile_strokes(chosen, profile))
    m = plan.material
    if any(
        not (
            1.25 <= x <= min(11, m.width - 0.25)
            and 1.25 <= y <= min(11, m.height - 0.25)
        )
        for s in strokes
        for x, y in s.points
    ):
        raise UserError(
            "Keep paths within 1.25–11 inches and 0.25 inch inside the stock."
        )
    if (
        sum(len(s.points) for s in strokes) * mode.multiPass > 64
        or sum(s.length for s in strokes) * mode.multiPass > 24
    ):
        raise UserError(
            "Split this tool into jobs of at most 64 positions and 24 inches of strokes."
        )
    return Job(
        name,
        material.name,
        mode.pressure,
        mode.multiPass,
        strokes,
        speed_state(mode),
        empty_clamps,
    )


def run(port, fd, args):
    root = Path(args.config_dir).expanduser()
    device = serial(port)
    try:
        profiles = MachineProfiles.load(root)
        matches = (
            [
                p
                for n, p in profiles.profiles.items()
                if p.serial == device and (args.profile is None or n == args.profile)
            ]
            if profiles
            else []
        )
        if len(matches) != 1:
            raise UserError(
                "Select a single local material profile matching this Maker 3."
            )
        job = prepare(
            Plan.from_json(json.load(args.plan)),
            matches[0],
            args.tool,
            empty_clamps=args.empty_clamps,
        )
    except (
        ValueError,
        TypeError,
        KeyError,
        IndexError,
        AttributeError,
        OverflowError,
    ) as exc:
        raise UserError("Invalid plan or local material profile.") from exc
    job.describe()
    if args.check:
        if usb.poll_status(fd) not in (usb.IDLE, usb.LOADED) or usb.buttons(fd):
            raise RuntimeError("Expected an idle Maker 3.")
        job.setup(fd)
        print("Pressure calibration checked. No job sent.")
        return
    offline.check(fd, root, device, job=job, timeout=args.timeout)
    print("EndDraw acknowledged and loaded state verified. Inspect the result.")

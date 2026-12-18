"""Small, supervised cardstock jobs on a stock Maker 3, one tool per Go."""

import itertools
import json
import math
import re
import struct
from dataclasses import dataclass
from pathlib import Path

from slicebug.config.machine_profile import MachineProfiles
from slicebug.cricut import linux_usb as usb
from slicebug.cricut import maker3, offline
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
    mat_height: int
    empty_clamps: bool = False

    def setup(self, fd):
        selector, clamp, _ = TOOLS[self.tool]
        count = pressure_count(fd, clamp, self.grams)
        state = struct.pack(
            ">BBxxBB4xBH",
            0x30,
            0x89 if clamp == "A" else 0x08,
            12,
            self.mat_height,
            selector,
            count,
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
        if self.tool == "pen" and not self.empty_clamps:
            label += f" ({self.strokes[0].color})"
        print(
            f"12 × {self.mat_height} mat, {self.material}, {label}, {self.grams} g, {self.passes} pass(es)."
        )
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


def prepare_jobs(plan, profile, name=None, *, empty_clamps=False, legal=False):
    """Validate the entire selection before arming the first stage."""
    if (
        plan.mat.height not in (12, 24)
        or plan.material.cricut_api_global_id not in CARDSTOCK
    ):
        raise UserError(
            "Use a 12 × 12 or 12 × 24 mat and light, medium or heavy cardstock."
        )
    if legal and not (
        plan.mat.height == 24
        and plan.material.cricut_api_global_id == 19
        and math.isclose(plan.material.width, 8.5, abs_tol=1e-6)
        and math.isclose(plan.material.height, 14, abs_tol=1e-6)
    ):
        raise UserError("--legal requires 8.5 × 14 medium cardstock on a 12 × 24 mat.")
    groups, material = preflight(plan, profile)
    jobs = []
    for tool, paths in groups:
        if name is not None and tool.name != name:
            continue
        if tool.name not in TOOLS:
            raise UserError(f"Unsupported Maker 3 tool: {tool.name}.")
        # Dict order preserves the first appearance of each ink color.
        colors = {}
        for path in paths:
            color = path.color
            if tool.name == "pen":
                if not isinstance(color, str) or not re.fullmatch(
                    r"#?[a-fA-F0-9]{6}", color
                ):
                    raise UserError("Use six-digit RGB pen colors.")
                color = color.lstrip("#").lower()
            colors.setdefault(color, []).append(path)
        if name and len(colors) > 1:
            raise UserError(
                "Use --all-tools to pause between pen colors or split the plan."
            )
        for batch in colors.values():
            jobs.append(
                _stage(plan, material, profile, tool, batch, empty_clamps, legal)
            )
    if not jobs:
        raise UserError("Requested tool is absent or unsupported.")
    return jobs


def prepare(plan, profile, name, *, empty_clamps=False):
    """Select a single tool from a plan."""
    if name is None:
        raise UserError("Choose one tool.")
    return prepare_jobs(plan, profile, name, empty_clamps=empty_clamps)[0]


def _stage(plan, material, profile, tool, paths, empty_clamps, legal):
    m = plan.material
    height = int(plan.mat.height)
    name = tool.name
    mode = material.tools[tool.cricut_api_name].pb_tool.precisionMode
    if not (
        0 < mode.minPressure <= mode.pressure <= min(mode.maxPressure, TOOLS[name][2])
        and mode.multiPass in (1, 2)
        and all(v == mode.pressure for v in mode.multiPressure)
    ):
        raise UserError("Unsupported pressure or pass count.")
    strokes = tuple(compile_strokes([(tool, paths)], profile))
    # A full Legal trifold proof draws two folds and a closed perimeter
    # (48.1 inches in total). Keep the short-job limits unless opted in.
    min_y, max_length = (0.625, 50) if legal else (1.25, 24)
    if any(
        not (
            1.25 <= x <= min(11, m.width - 0.25)
            and min_y <= y <= min(height - 1, m.height - 0.25)
        )
        for s in strokes
        for x, y in s.points
    ):
        raise UserError(
            f"Keep X within 1.25–11 and Y within {min_y}–{height - 1} inches and 0.25 inch inside the stock."
        )
    if (
        sum(len(s.points) for s in strokes) * mode.multiPass > 64
        or sum(s.length for s in strokes) * mode.multiPass > max_length
    ):
        raise UserError(
            f"Split this tool into jobs of at most 64 positions and {max_length} inches of strokes."
        )
    return Job(
        name,
        material.name,
        mode.pressure,
        mode.multiPass,
        strokes,
        speed_state(mode),
        height,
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
        jobs = prepare_jobs(
            Plan.from_json(json.load(args.plan)),
            matches[0],
            args.tool,
            empty_clamps=args.empty_clamps,
            legal=args.legal,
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
    execute(
        fd,
        root,
        device,
        jobs,
        check=args.check,
        timeout=args.timeout,
        both_mounted=args.both_mounted,
    )


def execute(fd, root, device, jobs, *, check, timeout, both_mounted=False):
    """Keep exclusive ownership of one mat. No job or stage is retried."""
    if both_mounted and (
        [job.tool for job in jobs] != ["scoring_stylus", "fine_point_blade"]
        or any(job.empty_clamps for job in jobs)
    ):
        raise UserError(
            "--both-mounted requires a stylus stage followed by a blade stage only."
        )
    if check:
        if usb.poll_status(fd) not in (usb.IDLE, usb.LOADED) or usb.buttons(fd):
            raise RuntimeError("Expected an idle Maker 3.")
    else:
        maker3.check_loaded(fd)
    # For a multi-stage run validate all calibrations before any motion.
    # The session also reads the current stage's calibration before Go.
    if check or len(jobs) > 1:
        for job in jobs:
            job.setup(fd)
    if check:
        for job in jobs:
            job.describe()
        print("Pressure calibration checked. No job sent.")
        return
    if both_mounted:
        print("Leave the stylus in A and blade in B. Press flashing Go once per stage.")
    elif (
        not jobs[0].empty_clamps
        and len(jobs) > 1
        and jobs[-1].tool == "fine_point_blade"
    ):
        print(
            "The fine-point blade can stay in B throughout. Swap the stylus and pens in A only when stopped."
        )
    for index, job in enumerate(jobs, 1):
        if index > 1 and not both_mounted:
            print(
                "Keep the mat loaded. Wait for all motion to stop before changing tools."
            )
        print(f"Stage {index} of {len(jobs)}")
        job.describe()
        if index > 1 and not both_mounted:
            # A Go event proves only a button press, not a tool change.
            # Do not arm the next stage while the operator is still swapping.
            try:
                answer = input(
                    f"Check the tools and type {index} to arm stage {index}, or Enter to cancel: "
                )
            except EOFError:
                answer = ""
            if answer.strip() != str(index):
                raise UserError(
                    f"Stopped before stage {index}. No further commands sent."
                )
        offline.check(fd, root, device, job=job, timeout=timeout)
        maker3.check_loaded(fd)
        print(
            f"Stage {index} complete. EndDraw acknowledged and loaded state verified.",
            flush=True,
        )
    print("Job complete. Inspect the result.")

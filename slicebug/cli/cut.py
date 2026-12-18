import argparse
import json
import math

from slicebug.cricut.device_plugin import DevicePlugin
from slicebug.cricut.material_settings import MaterialSettings
from slicebug.cricut.protobufs.Bridge_pb2 import (
    PBBridgeSelectedTools,
    PBCommonBridge,
    PBInteractionHandle,
    PBInteractionStatus,
    PBMaterialSelected,
    PBMatPathData,
    PBToolInfo,
)
from slicebug.cricut.protobufs.NativeModel_pb2 import (
    PBAnalyticMachineSummary,
    PBSize,
    PBUserSettings,
)
from slicebug.cricut.tools import TOOLS_BY_PB_TOOL_TYPE, HeadType
from slicebug.exceptions import ProtocolError, UserError
from slicebug.plan.group_paths import (
    first_pen_path_in_group,
    first_tool_in_group,
    group_and_order_paths,
)
from slicebug.plan.plan import PLAN_DPI, Plan, PlanPathOp, PlanPathStep


def cut_register_args(subparsers):
    parser = subparsers.add_parser("cut", help="Execute a planned cut.")
    parser.add_argument(
        "plan", type=argparse.FileType("r"), help="Path to your plan file."
    )

    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--dry-run",
        action="store_true",
        help="Validate geometry and tools without opening a driver.",
    )
    mode.add_argument(
        "--driver",
        help="Executable implementing the CricutDevice stdin/stdout protocol.",
    )
    parser.set_defaults(cmd_handler=cut)
    parser.set_defaults(cmd_needs_profile=True)
    parser.set_defaults(cmd_needs_keys=True)


def plan_tool_info(config, material, grouped_paths):
    tools = []

    for tool, _ in grouped_paths:
        tools.append(
            PBToolInfo(
                tool=tool.cricut_pb_tool_type,
                line=tool.cricut_pb_art_type,
                toolFromApi=material.tools[tool.cricut_api_name].pb_tool,
            )
        )

    selected_tools = PBBridgeSelectedTools(tools=tools)

    first_pen_path = first_pen_path_in_group(grouped_paths)
    if first_pen_path is not None:
        selected_tools.firstPen = first_pen_path.color

    return selected_tools


def step_apply_calibration(step, calibration):
    return PlanPathStep(
        step.op, [(x + calibration.x, y + calibration.y) for x, y in step.points]
    )


def plan_mat_path_data(config, plan, grouped_paths):
    paths = []

    for tool, tool_paths in grouped_paths:
        calibration = config.profile.calibration_for_tool(tool)

        for path in tool_paths:
            calibrated_steps = []
            for step in path.steps:
                calibrated_steps.append(step_apply_calibration(step, calibration))

            path_data = " ".join(step.to_svg() for step in calibrated_steps)

            path_pb = PBMatPathData(
                fiducialId=-1,
                pathData=path_data,
                actualPathType=tool.cricut_pb_art_type,
            )

            if path.color is not None:
                path_pb.pathColor = path.color

            paths.append(path_pb)

    return PBMatPathData(
        materialSize=PBSize(
            height=plan.material.height,
            width=plan.material.width,
        ),
        imageData=paths,
    )


def preflight(plan, profile):
    m = plan.material
    if (
        not plan.paths
        or m.cricut_api_global_id <= 0
        or not 0 < m.width <= min(plan.mat.width, 12) + 1e-6
        or not 0 < m.height <= plan.mat.height + 1e-6
        or plan.mat.height not in (12, 24)
        or plan.mat.width not in (12, 13)
    ):
        raise UserError("Invalid material, mat dimensions or empty plan.")
    groups = group_and_order_paths(plan)
    for tool, paths in groups:
        offset = profile.calibration_for_tool(tool) if profile else None
        for path in paths:
            if (
                not path.steps
                or path.steps[0].op != PlanPathOp.MOVE_TO
                or not any(
                    s.op in (PlanPathOp.LINE_TO, PlanPathOp.CURVE_TO)
                    for s in path.steps
                )
            ):
                raise UserError(
                    "A path must begin with a move and contain a line or curve."
                )
            for step in path.steps:
                if len(step.points) != step.op.point_count():
                    raise UserError(f"Wrong number of points for {step.op.value}.")
                for x, y in step.points:
                    if offset:
                        x, y = x + offset.x, y + offset.y
                    if not (
                        math.isfinite(x)
                        and math.isfinite(y)
                        and 0 <= x <= m.width * PLAN_DPI + 1e-6
                        and 0 <= y <= m.height * PLAN_DPI + 1e-6
                    ):
                        raise UserError(
                            f"{tool.name} has a point outside the material."
                        )

    if profile is None:
        return groups, None
    settings = MaterialSettings.load(profile.material_settings_path())
    material = settings.materials.get(m.cricut_api_global_id)
    if material is None:
        raise UserError(
            f"Unknown material {m.cricut_api_global_id}. Run slicebug list-materials."
        )
    for tool, _ in groups:
        if tool.cricut_api_name not in material.tools:
            raise UserError(f"Material {material.name} lacks {tool.name}.")
    return groups, material


def cut_inner(config, dev, plan, grouped_paths, material):
    dev.send(
        PBCommonBridge(
            interaction=PBInteractionStatus.riMATCUT,
            authData=PBUserSettings(settings8=config.keys.settings8_raw),
        )
    )

    dev.recv(PBInteractionStatus.riStartSuccess)

    device_connected_resp = dev.recv()
    match device_connected_resp.status:
        case PBInteractionStatus.riSingleDeviceConnected:
            # great, this is what we're looking for
            pass
        case PBInteractionStatus.riNoDeviceConnected:
            raise UserError(
                "No Cricut devices connected.",
                "Connect your cutter to your computer and try again.",
            )
        case PBInteractionStatus.riMultipleDevicesConnected:
            raise UserError(
                "Multiple Cricut devices connected.",
                "Disconnect all cutters except for the one you are trying to use and try again.",
            )
        case _:
            raise ProtocolError(
                f"unexpected status after start success: {device_connected_resp.status}"
            )

    dev.send(
        PBCommonBridge(
            handle=PBInteractionHandle(currentInteraction=999),
            status=PBInteractionStatus.riSelectDevice,
            device=device_connected_resp.device,
        )
    )

    dev.recv(PBInteractionStatus.riOpeningDevice)
    machine_summary_resp = dev.recv(
        PBInteractionStatus.riOPENDEVICEGetAnalyticMachineSummary
    )
    serial = machine_summary_resp.device.serial

    if serial != config.profile.serial:
        raise UserError(
            f"Serial of connected device ({serial}) does not match profile ({config.profile.serial}).",
            "Connect the correct device or switch to a different profile with --profile.",
        )

    dev.send(
        PBCommonBridge(
            handle=PBInteractionHandle(currentInteraction=999),
            status=PBInteractionStatus.riOPENDEVICESetAnalyticMachineSummary,
            deviceAnalyticMachineSummary=PBAnalyticMachineSummary(
                firmwareValuesStored="valuesStored",
                primaryUserSet=True,
            ),
        )
    )

    dev.recv(PBInteractionStatus.riDeviceOpenSuccess)
    dev.recv(PBInteractionStatus.riDialChanged)
    dev.recv(PBInteractionStatus.riWaitingOnMaterialSelected)

    dev.send(
        PBCommonBridge(
            handle=PBInteractionHandle(currentInteraction=999),
            status=PBInteractionStatus.riMaterialSelected,
            materialSelectedPayload=PBMaterialSelected(
                selected=True,
                matHeight=plan.mat.height,
                matWidth=plan.mat.width,
            ),
        )
    )

    print("Load the following tools:")
    for head_type in [HeadType.A, HeadType.B]:
        first_tool = first_tool_in_group(grouped_paths, head_type)

        if first_tool is None:
            tool_description = "(nothing)"
        elif first_tool.name == "pen":
            color = first_pen_path_in_group(grouped_paths).color
            tool_description = f"pen ({color})"
        else:
            tool_description = first_tool.name

        print(f"Clamp {head_type.name}: {tool_description}")
    print()

    resp = dev.recv()
    match resp.status:
        case PBInteractionStatus.riWaitOnMatLoad:
            print("Insert mat and press the Load/Unload button.")
            dev.recv(PBInteractionStatus.riMatLoaded)
        case PBInteractionStatus.riMatLoaded:
            print("Mat is already loaded.")
        case _:
            raise ProtocolError(
                f"unexpected status after material selected: {resp.status}"
            )

    dev.recv(PBInteractionStatus.riWaitClear)

    dev.recv(PBInteractionStatus.riWaitOnGo)
    print("Press the Go button.")

    dev.recv(PBInteractionStatus.riGoPressed)
    dev.recv(PBInteractionStatus.riGoPressed)
    dev.recv(PBInteractionStatus.riWaitClear)

    dev.recv(PBInteractionStatus.riSendToolArray)

    dev.send(
        PBCommonBridge(
            handle=PBInteractionHandle(currentInteraction=999),
            status=PBInteractionStatus.riToolInfoReceived,
            toolInfo=plan_tool_info(config, material, grouped_paths),
        )
    )

    dev.recv(PBInteractionStatus.riMATCUTNeedPathData)

    dev.send(
        PBCommonBridge(
            handle=PBInteractionHandle(currentInteraction=999),
            status=PBInteractionStatus.riMATCUTSetPathData,
            matPathData=plan_mat_path_data(config, plan, grouped_paths),
        )
    )

    dev.recv(PBInteractionStatus.riMATCUTProcessingPathData)
    dev.recv(PBInteractionStatus.riMATCUTProcessingPathDataComplete)

    while (resp := dev.recv()).status != PBInteractionStatus.riMATCUTCompleteSuccess:
        match resp.status:
            case PBInteractionStatus.riMATCUTNeedAccessoryChange:
                tool_names = []
                for tool in [resp.accessoryV2.current, resp.accessoryV2.required]:
                    tool_type = TOOLS_BY_PB_TOOL_TYPE[tool.toolType]
                    tool_name = tool_type.name
                    if tool_type.name == "pen":
                        tool_name = f"{tool_type.name} ({tool.color})"
                    tool_names.append(tool_name)

                current, required = tool_names
                print(f"Replace the {current} with {required} and press Go.")

                dev.recv(PBInteractionStatus.riWaitOnGo)
                dev.recv(PBInteractionStatus.riGoPressed)
                dev.recv(PBInteractionStatus.riWaitClear)
            case PBInteractionStatus.riDevicePaused:
                dev.recv(PBInteractionStatus.riWaitOnGoOrPause)
                print("Cutting paused. Press Go to resume or Load/Unload to abort cut.")

                choice = dev.recv()
                if choice.status == PBInteractionStatus.riMatUnloaded:
                    raise UserError("Cutting aborted.")
                elif choice.status == PBInteractionStatus.riPausePressed:
                    print("Cutting resumed.")
                    dev.recv(PBInteractionStatus.riWaitClear)
                    dev.recv(PBInteractionStatus.riDeviceResumed)
                else:
                    raise ProtocolError(
                        f"unexpected status after pause: {choice.status}"
                    )
            case PBInteractionStatus.riMATCUTReportTool:
                current_tool = TOOLS_BY_PB_TOOL_TYPE[resp.accessoryV2.current.toolType]
                required_tool = TOOLS_BY_PB_TOOL_TYPE[
                    resp.accessoryV2.required.toolType
                ]
                # TODO: actually implement this properly. The difficulty is
                # that the plugin follows this with riSendToolArray and
                # expects you to send tool info again.
                raise UserError(
                    f"Tool error: expected {required_tool.name}, got {current_tool.name}.",
                    "Sorry, we don't currently support recovering from this, you'll have to restart the whole cut.",
                )
            case (
                PBInteractionStatus.riMATCUTGettingDevicePressureSettings
                | PBInteractionStatus.riMATCUTAccessoryChanged
                | PBInteractionStatus.riDetectingTool
                | PBInteractionStatus.riMATCUTSetProgress
                | PBInteractionStatus.riWaitForEndMoveProgress
            ):
                pass
            case _:
                raise ProtocolError(f"unexpected status in cut loop: {resp.status}")

    dev.recv(PBInteractionStatus.riWaitOnMatUnload)
    print("Press the Load/Unload button to unload mat.")

    dev.recv(PBInteractionStatus.riMatUnloaded)
    dev.recv(PBInteractionStatus.riMatUnloaded)
    dev.recv(PBInteractionStatus.riNeedRestartInteractionConfirmation)

    print("Cutting finished.")

    # TODO:
    # status: riComplete
    # status: riCloseInteractionSuccess


def cut(args, config):
    try:
        with args.plan:
            plan = Plan.from_json(json.load(args.plan))
        groups, material = preflight(plan, config.profile)
    except (ValueError, TypeError, KeyError) as exc:
        raise UserError(f"Invalid plan or material data: {exc}") from exc

    if args.dry_run:
        print(
            f"Mat height {plan.mat.height:g} in. Material ID {plan.material.cricut_api_global_id}."
        )
        for tool, paths in groups:
            print(f"Clamp {tool.head_type.name}: {tool.name} ({len(paths)} paths)")
        if material is None:
            print("No profile. Material compatibility and calibration unchecked.")
        else:
            plan_tool_info(config, material, groups).SerializeToString()
            plan_mat_path_data(config, plan, groups).SerializeToString()
            print(f"Profile checked for {material.name}.")
        print("Dry run. No driver opened.")
        return

    command = config.device_command(args.driver)
    with DevicePlugin(command, config.keys.cricutdevice_request_key) as dev:
        cut_inner(config, dev, plan, groups, material)

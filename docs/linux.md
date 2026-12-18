# SliceBug on Linux

Install from the [quick start](../README.md#linux-quick-start). Python 3.11 on Debian x86-64 was used for the hardware check.

## USB status

Power on the Maker 3 and close other software using it. Run `slicebug status`. This checks for exactly one USB device with ID `20d3:0028` on a Linux CDC ACM port. It locks the port, temporarily sets raw mode, sends one status request, validates the response length and opcode, then restores the port settings. No profile or device plugin is opened.

If access is denied, check the device name with `ls -l /dev/serial/by-id/`. With one Maker 3 connected you can give your account access until disconnect with

```sh
sudo setfacl -m "u:$(id -un):rw" /dev/serial/by-id/usb-Cricut_Inc_Cricut_Maker_3_*-if00
slicebug status
```

For repeated use, an optional [udev rule](../packaging/70-slicebug.rules) grants the active local desktop user access on systems with systemd-logind. Install it, reload the rules and reconnect USB.

```sh
sudo install -m 0644 packaging/70-slicebug.rules /etc/udev/rules.d/70-slicebug.rules
sudo udevadm control --reload-rules
```

A real Maker 3 replied to `00 04 60 00 00 00` with `00 09 60 68 00 00 00 00 00 00 00`. See the community notes on [framing](https://github.com/tarnwick-dev/CricutControl/blob/HEAD/docs/protocol.md) and [command IDs](https://github.com/tarnwick-dev/CricutControl/blob/HEAD/crates/cricut-proto/src/commands.rs). This confirms two-way communication. Mat state, tool readiness and authorization to execute a job cannot be inferred from this response.

## Native planning

`slicebug bootstrap` uses an installed usvg or fetches the SHA-256 checked [usvg 0.27.0 Linux x86-64 archive](https://github.com/linebender/resvg/releases/tag/v0.27.0) into the private SliceBug directory. On other architectures provide usvg 0.27.0 on PATH. The SVG parser expects this version's output format.

Map each desired stroke color explicitly. Unmapped strokes are skipped. Material IDs are numeric placeholders until checked against your machine profile. The planner selects a 24-inch mat for sheets longer than 12 inches and keeps SliceBug's nominal 13-inch mat width in the plan. Verify actual usable margins and mat support separately.

`slicebug cut PLAN.json --dry-run` validates path structure, sheet bounds and tool grouping offline. If a profile is selected, it also checks material and tool availability, applies calibration to the bounds check and serializes the tool and path messages. It never launches the driver. A successful dry run cannot establish safe pressure, tool fit or registration.

## Materials and the device bridge

If you already have a working SliceBug configuration, use a private local copy with `slicebug --config-dir /path/to/.slicebug list-materials`. The global options `--config-dir` and `--profile` go before the subcommand. The default directory is `~/.slicebug`. Keep profiles, keys and vendor software private and outside Git.

To import just the material catalogs from your own Design Space data, point the importer at the directory containing `LocalData`. Use a fresh config directory when testing imports because they can replace saved profiles.

```sh
slicebug bootstrap --design-space-profile-path /path/to/.cricut-design-space
slicebug list-materials
slicebug list-tools 218
```

Adding `--design-space-path "/path/to/Cricut Design Space"` invokes the upstream Windows plugin and settings importer as well. It assumes the original installation layout. Current versions may be incompatible. Successful material import alone is insufficient for cutting.

A live `slicebug cut PLAN.json` opens the installed CricutDevice.exe via Wine on Linux. [Upstream reports Wine compatibility problems](https://github.com/XtremeCoder007/slicebug#things-that-dont-work-yet). Wine startup and USB discovery are unverified. Alternatively `--driver /absolute/path/to/bridge` launches a trusted compatible executable directly, without a shell. The bridge must accept SliceBug's existing length-prefixed encrypted requests on stdin and return length-prefixed protobuf messages on stdout. Keep any diagnostics on stderr. The selected bridge is responsible for communication with the cutter. No vendor binary, machine keys or firmware are distributed here.

A live job still requires matching credentials, the selected machine serial, a supported material and the physical Load and Go steps. Start with a pen on scrap, keep the machine attended and inspect it after any error. No automatic retry is performed.

## Development

Run `python -m pip install -e .`, then `slicebug bootstrap` and `python -m unittest discover -s tests -v`. The tests use a synthetic plugin process, isolated profiles and simulated USB responses. No hardware is accessed. The SVG integration test skips when usvg is unavailable.

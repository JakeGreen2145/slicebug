# SliceBug for Linux and Windows
slicebug is a command-line tool for preparing and executing cutting jobs on Cricut cutters.

slicebug interacts with cutters by reusing undocumented components of Cricut Design Space. It is not developed or authorized by Cricut. Using slicebug might damage your cutter.

## Linux quick start

This fork of [SliceBug](https://github.com/XtremeCoder007/slicebug) supports native Linux USB control, SVG planning, material profiles and dry runs. The following commands use stock Maker 3 firmware without Wine. The `device` command uses the new native `slicebug-device` bridge.

| Command | Purpose |
| --- | --- |
| `slicebug catalog --sync` | Cache the [public Maker 3 material table](docs/linux.md#offline-material-reference) without signing in |
| `slicebug catalog cardstock` | Search the reference offline by name |
| `slicebug settings --check-auth` | Check Cricut’s public [sign-in configuration](docs/linux.md#browser-authorization) |
| `slicebug settings --user-settings FILE` | [Prepare the account settings field](docs/linux.md#account-bridge-settings) offline without opening USB |
| `slicebug session --probe` | [Request a new USB session envelope](docs/linux.md#stock-usb-session) on an idle, unloaded Maker 3 |
| `slicebug device [PLAN.json]` | [Inspect the USB device and optionally compile the job](docs/linux.md#native-device-bridge) without motion |
| `slicebug plot PLAN.json --tool pen --check` | [Check a cardstock job](docs/linux.md#native-cardstock-jobs) and read the connected machine’s pressure calibration without arming motion |
| `slicebug plot PLAN.json --all-tools` | [Score, draw and cut on one loaded mat](docs/linux.md#multi-tool-folding-card) with a fresh physical Go press per stage |
| `slicebug status` | Read position, buttons and mat state |
| `slicebug mat load` | Prepare an empty 12 × 12 inch mat for a physical Load press |
| `slicebug mat load --cardstock --mat-height 24` | Prepare a [12 × 24 mat with legal-size cover stock](docs/linux.md#two-color-test-on-80-lb-cover) |
| `slicebug move 6 4 8 3` | Move to X 6, Y 4 then X 8, Y 3 in inches after a physical Go press |
| `slicebug mat unload` | Request and verify mat release with the physical arrows |
| `slicebug home-z` | Home the empty clamps vertically with the mat removed |
| `slicebug tool-check` | Run the built-in tool check with the mat removed |

**Read the [mat and XY procedure](docs/linux.md#mat-feed-and-xy-travel) and [empty-clamp procedure](docs/linux.md#supervised-motion) before physical tests.** Remove tools from both clamps and keep clear of the carriage and rollers. XY travel uses the optical scanner and verifies each reported position. For drawing, scoring and cutting, see [native cardstock jobs](docs/linux.md#native-cardstock-jobs). The experimental `plot` command uses the offline USB session directly. All three tools produced half-inch lines on light cardstock in a supervised Maker 3 test. The older `cut` command still uses a separate driver.

From the project directory with Python 3.10 or later, run

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install .
slicebug status
slicebug bootstrap
slicebug plan examples/blobs.svg blobs-plan.json --material 218 \
  --map 000000:fine_point_blade --map ff0000:pen --map 0000ff:pen
slicebug cut blobs-plan.json --dry-run
```

Of the commands above, only `status` requires a connected USB Maker 3. On Linux, plain `bootstrap` sets up native SVG support. No Cricut account or Windows installation is needed for these commands. See [Linux setup and driver limitations](docs/linux.md) for USB access, importing materials and testing a bridge.

## Windows requirements
- Windows
- Cricut Design Space installed and used at least once

slicebug is developed in Python 3.10. You don't need Python to run it, just download a compiled version by clicking the "Releases" section on the right.

## Windows usage example

slicebug is a command-line utility, so you'll need a terminal to use it. On Windows, I recommend [Windows Terminal](https://aka.ms/terminal).

After downloading and unpacking slicebug, go to the directory where you unpacked it:

```
PS C:\Users\Bill> cd Downloads\slicebug
PS C:\Users\Bill\Downloads\slicebug>
```

The first time you use slicebug, you'll need to "bootstrap" it. This will copy some information over from your install of Cricut Design Space:

```
PS C:\Users\Bill\Downloads\slicebug> .\slicebug.exe bootstrap
Importing plugins from C:\Users\Bill\AppData\Local\Program\Cricut Design Space.
...
Machines imported.
```

Take a quick look at the output and make sure there aren't any errors. If everything went well, try using the `list-materials` and `list-tools` commands:

```
PS C:\Users\Bill\Downloads\slicebug> .\slicebug.exe list-materials
...
Cardstock:
  ...
  - [218] Light Cardstock - 65 lb (176 gsm)
  - [ 19] Medium Cardstock - 80 lb (216 gsm)
  ...
...
PS C:\Users\Bill\Downloads\slicebug> .\slicebug.exe list-tools 218
Tools for Light Cardstock - 65 lb (176 gsm):
  - scoring_stylus
  - scoring_wheel
  - pen
  ...
```

To cut something out, you'll first need to create a _plan_. A plan is a file containing full instructions for how to cut a single mat: what to cut and with which tools. slicebug includes a command that can create a plan from an SVG, picking tools based on stroke color:

```
PS C:\Users\Bill\Downloads\slicebug> .\slicebug.exe plan examples\blobs.svg blobs_plan.json `
>> --material 218 `
>> --map 000000:fine_point_blade `
>> --map ff0000:pen `
>> --map 0000ff:pen
```
(The tick \` at the end of a line means that the command continues on the next line. Try `slicebug plan --help` to learn about other options that this command accepts.)
```
Found 3 paths:
 - 1 paths with stroke color #000000, mapped to fine_point_blade.
 - 1 paths with stroke color #0000ff, mapped to pen.
 - 1 paths with stroke color #ff0000, mapped to pen.
```
You should now have a `blobs_plan.json` file you can use for a cut:
```
PS C:\Users\Bill\Downloads\slicebug> .\slicebug.exe cut blobs_plan.json
Load the following tools:
Clamp A: pen (#000000)
Clamp B: fine_point_blade

Insert mat and press the Load/Unload button.
...
```

Just follow the instructions and your cut should complete!

## Limitations

- The upstream cutting workflow was tested on the original Cricut Maker. Native USB travel was tested on a stock Maker 3 with an empty 12 × 12 inch mat. Smart Materials are unsupported.
- The proprietary Windows plugin may fail under Wine. The native USB commands run independently of the plugin and do not cut, draw or score.
- Print then Cut
  - Should be doable.

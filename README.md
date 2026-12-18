# SliceBug for Linux and Windows
slicebug is a command-line tool for preparing and executing cutting jobs on Cricut cutters.

slicebug interacts with cutters by reusing undocumented components of Cricut Design Space. It is not developed or authorized by Cricut. Using slicebug might damage your cutter.

## Linux quick start

This fork of [SliceBug](https://github.com/XtremeCoder007/slicebug) supports native Linux USB status, two supervised motion commands, SVG planning, material profiles and dry runs. On a stock Maker 3, `slicebug home-z` moved the clamps vertically and `slicebug tool-check` moved the carriage sideways and lowered clamp B. Both use USB directly without Wine, a device bridge or firmware changes. **Read the [empty-clamp test procedure](docs/linux.md#supervised-motion) before running either command.**

Mat feed and arbitrary XY paths remain unverified on Linux. A real cut still requires a compatible device bridge and machine profile. The complete cut workflow has only been tested with a simulated bridge on Linux.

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

- Testing/support for anything other than the original Cricut Maker
  - Basic cutting will likely work on other machines supported by Cricut Design Space---please try it and report back!
  - Features specific to other machines, like Smart Materials, are not supported yet.
- The proprietary Windows plugin may fail under Wine. This fork does not ship a native driver for motion on stock firmware.
- Print then Cut
  - Should be doable.

# SliceBug on Linux

Install from the [quick start](../README.md#linux-quick-start). Python 3.11 on Debian x86-64 was used for the hardware check.

## USB status

Power on the Maker 3 and close other software using it. Run `slicebug status`. This checks for exactly one USB device with ID `20d3:0028` on a Linux CDC ACM port. It locks the port, temporarily sets raw mode, reads machine status, four axis positions and panel flags, then restores the port settings. It checks response lengths and opcodes and sends no movement commands. No profile or device plugin is opened.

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

A real Maker 3 replied to `00 04 60 00 00 00` with `00 09 60 68 00 00 00 00 00 00 00`. See the community notes on [framing](https://github.com/tarnwick-dev/CricutControl/blob/HEAD/docs/protocol.md) and [command IDs](https://github.com/tarnwick-dev/CricutControl/blob/HEAD/crates/cricut-proto/src/commands.rs). This confirms two-way communication. The CLI shows the apparent mat-loaded bit for diagnostics. Verify material and tool state in person.

## Mat feed and XY travel

Use a stock Maker 3 with an **empty 12 × 12 inch mat**. Remove all tools, close both clamps and open the lid and tray before starting. Leave room in front and behind for the full mat to move. Stay with the machine. Close any other software using the cutter.

1. Run `slicebug mat load`. Align the empty mat under both guides against the rollers. Tap the flashing arrows once, keep hands clear and wait for the loaded report.
2. Run `slicebug move 6 4` for one point or `slicebug move 6 4 8 3 5 3` for several. Read the path in the terminal. Tap the flashing **Go** button once when clear to authorize the displayed path. Each pair is an absolute X and Y position in inches as reported by the cutter. The mat stays loaded between commands.
3. Run `slicebug mat unload` and tap the flashing arrows once. Wait for the rollers to release the mat before removing it.

The button wait defaults to 90 seconds. Set `--timeout 30` for a shorter wait. The cutter can pause USB replies during feed. Wait for a verified mat state. After an error, inspect the machine and run `slicebug status` before continuing. No feed or coordinate is resent automatically. Interrupting the CLI cannot recall a command the machine has already received.

### How travel works

The CLI sets the normal mat size and enables material sensing. Firmware handles the feed when the physical button is pressed. Travel uses the optical sensor's scan command with both clamps empty. No drawing session, pressure setting or cutting instruction is sent. Coordinate limits of 1.25 to 11 inches on each axis keep targets inside the test mat with room for the sensor offset. These are conservative software bounds. Only part of that area has been tested.

The CLI subtracts a measured offset of (+0.896, −0.051) inches from each requested carriage position to get the scan target. This estimate comes from one machine and may vary with hardware and direction of travel. Every point is checked against the reported carriage coordinates. An axis error over 0.025 inches, unexpected Z change, button event, lost mat or invalid reply cancels subsequent points. The optical head can rotate during scanning. The readback measures machine position, not registration on paper. The software cannot check that the physical mat is empty or the clamps and path are clear.

### Hardware check

A supervised three-point run on one stock Maker 3 used `slicebug move 5 5 7.5 2.5 8 1.75`. The operator observed smooth travel. Z stayed at 0.0864224 throughout the run.

| Requested X, Y (in) | Reported X, Y (in) | Optical result |
| --- | --- | --- |
| 5, 5 | 4.99843, 5.00431 | `04` |
| 7.5, 2.5 | 7.50370, 2.49287 | `01` |
| 8, 1.75 | 8.00068, 1.74380 | `01` |

The largest absolute difference on either axis in this run was 0.00713 inches. This is one test of reported endpoints. It does not establish physical accuracy across the bed or repeatability on other machines.

## Supervised motion

These two commands run built-in routines over Linux USB on a stock Maker 3. They use no Wine, profile, keys or external driver. Each was observed moving one physical machine. Other models and firmware versions are untested.

1. Close other cutter software. Remove all material, the mat, any jig and tools from both clamps. Close the empty clamps and open the lid and tray. Clear the entire carriage path and both sides of the rollers.
2. Stay with the machine and run **one** command from the table. Keep hands clear.
3. Tap and release the flashing Load/Unload arrows once when ready. Leave Go alone. If you let the prompt expire, the arrows turn off and no motion is requested. The default wait is 90 seconds. Use `--timeout 30` for a shorter wait.
4. Watch the machine until all movement stops. The CLI shows the before and after readings and checks that the position settles at idle. An acknowledgement confirms receipt only. The carriage may travel across the bed and return near its starting point.

| Command | Observed motion with empty clamps |
| --- | --- |
| `slicebug home-z` | Vertical clamp homing |
| `slicebug tool-check` | Carriage travel to the side followed by clamp B lowering |

The commands clear a previous Load event, wait for a fresh press and release, and check that the machine stays idle before sending a single request. The Load button serves as local confirmation. SliceBug cannot verify that the clamps are empty or the path is clear. Interrupting the CLI after a request has been sent may leave the machine moving. After any error, inspect the machine before continuing. Motion requests are never retried automatically.

The two motion frames are `00 02 f0 04` and `00 02 f0 20`. The check runs the tool detection cycle without identifying a tool. Neither command accepts coordinates, applies a user-selected pressure, or starts a cut. Opening an unencrypted drawing session returned error 72 in the hardware test. Optical travel does not establish cutting support.

## Native planning

`slicebug bootstrap` uses an installed usvg or fetches the SHA-256 checked [usvg 0.27.0 Linux x86-64 archive](https://github.com/linebender/resvg/releases/tag/v0.27.0) into the private SliceBug directory. On other architectures provide usvg 0.27.0 on PATH. The SVG parser expects this version's output format.

Map each desired stroke color explicitly. Unmapped strokes are skipped. Material IDs are numeric placeholders until checked against your machine profile. The planner selects a 24-inch mat for sheets longer than 12 inches and keeps SliceBug's nominal 13-inch mat width in the plan. Verify actual usable margins and mat support separately.

`slicebug cut PLAN.json --dry-run` validates path structure, sheet bounds and tool grouping offline. If a profile is selected, it also checks material and tool availability, applies calibration to the bounds check and serializes the tool and path messages. It never launches the driver. A successful dry run cannot establish safe pressure, tool fit or registration.

## Native device bridge

Run `slicebug device` to inspect one connected USB Maker 3 through the Linux subprocess. It reports status, panel buttons and four axis readings. No Wine, Windows executable, account data or machine profile is needed. The native bridge supports the SliceBug framing and part of the interaction protocol. It stops live MATCUT requests before loading. The separate `plot` command runs tools directly over USB.

To exercise the job parser and geometry compiler with no motion, run the following from the checkout. Planning requires the SVG converter installed by `slicebug bootstrap`. Material ID 19 is a placeholder for the example.

```sh
slicebug plan examples/maker3-tools.svg proof.json --material 19 \
  --map 0000ff:pen --map ff0000:scoring_stylus --map 000000:fine_point_blade
slicebug cut proof.json --dry-run
slicebug device proof.json
```

The example has a fold, a pen mark and a closed contour. The dry run reports the clamp A change from scoring stylus to pen. The device command sends mat, tool and image messages through the local pipe. The subprocess validates them, flattens curves and calculates a digest over unframed travel and line records. Expect three strokes and ten positions. This check cannot verify material compatibility, pressure, calibration, blade offset or actual tool contact.

### Optional empty-mat rehearsal

Read [mat feed and XY travel](#mat-feed-and-xy-travel) first. Remove all tools and material, close both empty clamps, open the lid and tray, and clear the entire carriage and mat path. Stay at the machine. Run `slicebug device proof.json --trace` only for an empty 12 × 12 inch mat. The bridge checks every coordinate against the 1.25–11 inch range before arming. If unloaded, guide the mat into place and press the flashing arrows. Stand clear and press flashing Go once for all points. Wait for the arrows to flash again and press once to unload. A timeout or error may leave the mat loaded. Inspect the machine before continuing.

The rehearsal uses optical travel. It never sends the offline drawing records. It has simulated integration coverage and uses hardware-tested load, move and unload routines. The complete combined sequence still needs supervised verification.

### Protocol scope

The local launcher hands a random one-use key to its private child pipe. This only supplies the encrypted request framing used by SliceBug. Responses carry the normal length prefix and plain protobuf data. The fork reserves statuses 40001–40004 for inspection and trace, plus field 40001 for its report. Trace requires both explicit process opt-in and the physical panel. It cannot be selected by a normal cut request and never returns cut success.

Static checks against the Windows 10.16.114 helpers matched the existing 101 field numbers, kinds and cardinalities and 66 interaction statuses. The single-vector serializer converts 72-point coordinates to inches, then packs a type and two little-endian floats after the command byte. The stock cutter previously rejected opening a plain drawing session with error 72. Tool settings, speed, pressure and protected session handling are separate from geometry.

## Native cardstock jobs

The experimental Linux `plot` command opens the Maker 3 directly over USB. It needs the matching local material profile and a [sealed credential for the current firmware](#stock-usb-session). No network, Electron or Wine process is involved. Select one tool with `--tool` or the entire plan with `--all-tools`. It never changes firmware or writes pressure calibration.

[The line test](../examples/maker3-lines.json) uses a 4 × 11 inch piece of light cardstock (material 218) secured flat at the top left of a 12 × 12 mat. Each tool has a separate half-inch line, from X 1.5 to 2 inches. Run one step at a time, stay with the machine and keep the carriage and both sides of the mat path clear. The operator must check the installed tool, cardstock and mat alignment. The CLI cannot detect those.

1. Check the profile and read the pressure table with `slicebug plot examples/maker3-lines.json --tool pen --check`. The cutter must be idle. This does not arm Go.
2. With both clamps empty and closed and the lid and tray open, run `slicebug mat load --cardstock`. Guide the mat under the guides and tap the flashing arrows once.
3. Rehearse with `slicebug plot examples/maker3-lines.json --tool pen --empty-clamps`. This sends real tool motion including lowering the clamp. Leave both tools out. Tap flashing Go once and stand clear.
4. Wait for idle before changing tools. Before switching to the blade, repeat the empty-clamp rehearsal using `--tool fine_point_blade`. For each real line, install only the indicated tool and close both clamps. Run the corresponding command below and check the printed settings. Tap flashing Go once, stand clear and wait for the machine to stop completely. Inspect the result before changing tools.
5. Remove the last tool when idle, close both empty clamps and run `slicebug mat unload --cardstock`. Tap the flashing arrows and let the rollers release the mat.

| Operation | Tool | Command |
| --- | --- | --- |
| Draw at Y 2 | Cricut pen in A | `slicebug plot examples/maker3-lines.json --tool pen` |
| Score at Y 2.5 | Scoring stylus in A | `slicebug plot examples/maker3-lines.json --tool scoring_stylus` |
| Cut at Y 3 | Fine-point blade in B | `slicebug plot examples/maker3-lines.json --tool fine_point_blade` |

If any step fails, stay clear until everything stops. Inspect the machine, mat and tool before deciding whether to continue. The CLI stops on an unexpected response and never resends a path automatically. Already buffered commands may still execute.

### Multi-tool folding card

The [folding card](../examples/maker3-fold.svg) fits on flat 4 × 8 inch light cardstock or larger, aligned to the top left of a 12 × 12 mat. The layout uses X 1.375–3.375 and Y 4–7.5 inches so it clears the three line tests. The [compiled plan](../examples/maker3-fold.json) is ready to use. Rebuild it from the project directory after editing the SVG with

```sh
slicebug plan examples/maker3-fold.svg examples/maker3-fold.json --material 218 \
  --map ff0000:scoring_stylus --map 0000ff:pen --map 000000:fine_point_blade
slicebug plot examples/maker3-fold.json --all-tools --check
```

Load the mat using the instructions above. Run `slicebug plot examples/maker3-fold.json --all-tools --timeout 300`. Keep the same mat loaded between stages. The CLI verifies all selected paths, material settings and pressure tables before starting. It holds the USB port until the job ends. For a rehearsal, remove all tools before starting and add `--empty-clamps`.

1. Install the scoring stylus in A and the fine-point blade housing in B. Score the fold first. The blade can remain in B throughout.
2. When the CLI reports stage completion and the machine has stopped, replace the stylus with a pen in A. The drawing has mountains, a circular sun and four separate lake lines.
3. Wait for stage completion and a full stop. Leave the pen in A and the fine-point blade in B. The final stage cuts the outline with square and rounded corners.
4. After the job completes and the cutter stops, unload the mat with the flashing arrows using `slicebug mat unload --cardstock`. Inspect the back of the cut and fold along the crease.

For each stage, check the CLI tool and material, close both clamps and stand clear after pressing flashing Go once. Before each subsequent stage, type the displayed stage number in the terminal after checking the tools. Enter alone or end of input cancels the rest of the job. Each stage then requires one fresh Go press. The timer is per button prompt. A failed stage cancels the rest of the job. Do not restart the entire file on a partly cut sheet.

### Two-color test on 80 lb cover

The [rings design](../examples/maker3-rings.svg) and [compiled plan](../examples/maker3-rings.json) use the upper-left 4 × 5 inches of an 8½ × 14 inch legal sheet (80 lb cover, 216 gsm, material 19). Secure the sheet at the top left of a 12 × 24 mat. Leave room for the full mat on both sides. Use two standard pens with distinct colors. The two RGB values identify the pen changes. Choose the actual ink colors when loading the pens.

```sh
slicebug plot examples/maker3-rings.json --all-tools --check
```

Run `slicebug mat load --cardstock --mat-height 24` and tap the flashing arrows once. Once loaded, run `slicebug plot examples/maker3-rings.json --all-tools --timeout 300`. Leave the blade in B. In A, use the stylus, first pen (left ring) and second pen (right ring) in order. The final Go runs the blade. Once the job has completed, run `slicebug mat unload --cardstock --mat-height 24` and tap the flashing arrows once. Check for two overlapping circles, three detached marks beside each ring and a continuous cut around the clipped corners.

### Hardware validation

On a stock Maker 3 running firmware 10.165, the installed Linux CLI ran the sample over USB with networking disabled, access to the local profile and a sealed device credential. With the pen fully seated, the operator observed a continuous half-inch line. The scoring stylus produced a visible crease with the paper intact. The fine-point blade cut a clean half-inch slit through the cardstock in one pass. The controller returned to idle after each operation, and the mat unloaded normally. The local light-cardstock profile requested 100 g for the pen, 400 g for the stylus and 214 g for the blade. Actual force was not measured.

The folding card test kept both clamps populated and the same mat loaded. Scoring and seven pen strokes finished without stray cuts. The first run stopped after the drawing because the controller was still finishing buffered motion. The outline ran separately with `--tool fine_point_blade` and left no stray ink. The fold was centered and the corners looked clean. On closer inspection a few fibers still joined the back of the light cardstock. Complete separation on this stock is unverified. The CLI now polls only status during the observed loaded transition for up to 90 seconds. A different unexpected state stops the job. No vector is replayed.

On the 12 × 24 mat with 80 lb legal cover, one offline run completed all four stages, including 106 planned positions. The mat unloaded normally. The operator saw the two rings, accent marks, center line and surrounding cut. Repeated Go presses advanced the stages before tool changes could be confirmed. Two distinct inks, a physical crease and full separation on the back remain unverified. The subsequent terminal confirmation between stages has automated coverage.

The Maker 3 exposed a USB serial interface and no USB video interface. Its [Print Then Cut sensor](https://help.cricut.com/hc/en-us/articles/360009553673-Print-Then-Cut-Sensor-Light-Troubleshooting) scans marks under the carriage. The stock scan command used here reports edge data. A successful status reply alone cannot establish which tool is installed or whether the blade reached the back of the sheet.

### Plan limits

Use a version 2 SliceBug plan. Match the physical mat to the plan height. The load command defaults to 12 inches and takes `--mat-height 24` for a long mat. Match that flag when unloading. The plot command reads the height from the plan and uses a physical width of 12 inches for either accepted plan width (12 or 13). The optical `move` and `device --trace` procedures remain limited to empty 12 × 12 mats. Coordinates are in points (72 per inch). The runner accepts stock light (218), medium (19) and heavy (211) cardstock profiles. It reads the precision pressure and pass count, interpolates the connected cutter’s low-force calibration for the chosen clamp, and compares the duplicate values in each of the 16 rows. Small jobs use XY speeds capped at 2 inches per second on strokes and 4 in travel. For multiple pen colors, `--all-tools` groups paths by RGB color in first-use order with a separate Go press per color. Single-tool mode requires one pen color. By default the runner limits each stage to 64 planned positions and 24 inches of strokes including passes, with X from 1.25 to 11 inches, Y from 1.25 to one inch short of the mat length, and a quarter-inch minimum margin at the far edges of the material. It does not compensate for blade drag around corners. Heavy cardstock, repeated blade passes and positions beyond 11 inches on a long mat have software coverage only.

For a full-size trifold, `slicebug plot PLAN --all-tools --legal --check` validates an 8.5 × 14 inch sheet of medium cardstock (19) on a 12 × 24 mat. The explicit `--legal` option lowers the minimum Y to 0.625 inches and permits 50 inches of strokes per stage including passes. All other limits still apply. Check the far end with a sacrificial pen proof before using the blade. Omit `--check` only for supervised motion.

Use `--both-mounted` only when a scoring stylus is secured in A and the fine-point blade in B for the entire job. This skips the keyboard swap prompt for exactly those two stages in that order. Each stage still waits for a fresh physical Go press. Other combinations, including pen changes and empty-clamp rehearsals, reject this option.

`--empty-clamps` is a supervised rehearsal of the same path and pressure. `--check` is the read-only option. The CLI applies local calibration for each tool. With `--tool` it executes only that tool’s paths. Each stroke includes travel to the start, lowering at the start, movement along the stroke, and lifting at the end. Each step requires a matching protected reply. The previous `device --trace` command continues to use optical travel with empty clamps.

## Stock USB session

Close other cutter software and unload the mat. Run `slicebug session --probe` to request a new temporary session on an idle Maker 3. This is an active handshake. It may replace an existing temporary session. It sends no drawing, tool, motion or persistent settings commands. It reads the firmware fields, checks the response framing and compares status, position and panel readings before and after. The bridge discards the opaque envelope and reports only the outcome.

On the test Maker 3 the firmware lookup value was 10.165. The stock firmware returned a 48-byte envelope and the readings stayed unchanged. A successful probe establishes that the machine answered NewAES. It cannot establish that the host has the right key.

In both Windows 10.16.114 helpers, the catalog lookup starts with an empty PBMachineMaterialsSettingsV2 message and decodes it from `authData.settings8` supplied by the desktop bridge. SliceBug replicates that decoding and record selection natively in `slicebug.cricut.settings8`:

- Extracts the 44-character slice at offset 25 from `authData.settings8`, derives the catalog key, decrypts the remaining base64 payload, and parses `PBMachineMaterialsSettingsV2`.
- Selects the matching `PBMaterialSettingV2` entry by machine type (`SCAMANDER_MT = 14`) and strict float32 firmware bounds (falling back to `ZORRO_MT = 7`), extracts the odd/even bytes in forward/reverse order, and applies the optional `machineID == 5` serial byte mix.
- Sends `ResetAES` (`0x00 0x04 0xcf` + 3 random bytes) before `NewAES`, unwraps the 48-byte envelope, and verifies an encrypted `GetMachineStatus` exchange (accepting the hardware's non-zero padding bytes before the 8-bit checksum).

With `~/.slicebug/bridge-settings.json` cached from a one-time sync (see [Minimal Linux Electron sign-in](#minimal-linux-electron-sign-in)), run:

```sh
slicebug session --from-settings        # Resolve from cached settings8 and verify protected USB status
slicebug session --provision-settings   # Verify live status and seal credential with systemd-creds --user
slicebug session --offline              # Verify protected USB status offline (no network, no Electron)
```

For developers with an already resolved 32-byte binary wrapping key for this machine and firmware, `slicebug session --wrapping-key-file PATH` and `slicebug session --provision-key-file PATH` remain supported. Use a private regular file owned by the current user, mode 0600. Never pass key bytes on the command line. No session bytes are logged or saved by these commands.

Run `slicebug session --offline` on the same Linux user account and machine. It loads the `systemd-creds --user` credential bound to USB identity and firmware (falling back to cached `~/.slicebug/bridge-settings.json` if present) and starts a fresh `ResetAES` + `NewAES` handshake each time. No API or desktop session is needed. Temporary session keys and challenge responses are never saved.

On the test Maker 3 (firmware `10.165`), `--from-settings`, `--provision-settings`, and `--offline` all verified live protected USB status on the idle machine, including inside `bwrap --unshare-net` with networking disabled.

The experimental `--empty-draw` option additionally requires a loaded empty 12 × 12 mat and a fresh physical Go press. Remove both tools, close the empty clamps, open the lid and tray, clear the full carriage and mat path, and remain present. After a verified protected status it sends BeginDraw and EndDraw without vectors. It waits one second after the EndDraw acknowledgement, then requires a single protected status response matching the exact idle, mat-loaded state. A failure can leave session state uncertain. Stop and inspect the machine before continuing. No automatic retries or fallback to plaintext.

On a supervised Maker 3 running firmware 10.165, the first immediate status check after EndDraw failed. A later read showed the mat loaded and the machine idle. With the one-second delay, the protected empty drawing check passed with networking disabled and only the sealed device credential available. The mat was then released. The test did not select tools, set pressure or send paths.

Neither diagnostic authorizes live MATCUT yet. The native bridge uses private statuses 40005–40008 for the session request and its three possible success levels.

## Minimal Linux Electron sign-in

The [linux-login/](../linux-login/README.md) directory provides the minimal Linux Electron host bootstrap, local IPC helpers, `gocryptfs` + Secret Service encrypted profile manager, and one-time offline sync tools (`sync-settings` and `download-materials`). It launches the user's own unmodified Design Space `app.asar` inside a `bubblewrap` sandbox without USB access, performs a one-time read-only sync into `~/.slicebug/`, and immediately stops Design Space so subsequent SliceBug operation runs fully offline with no background cloud sync.

## Offline machine materials

Run `slicebug list-materials` and `slicebug list-tools 19` with a previously installed Maker 3 profile. Catalog lookup and cut dry runs need no network, account sign-in or USB connection.

To install a private local snapshot from the Linux materials helper, connect exactly one idle Maker 3 and run `slicebug settings --import-materials FILE --save`. The JSON file must be owned by the current user with mode 0600. The helper adds `usbSerial` from the USB descriptor and `machineSerial` from the printed machine label to the Design Space `customMaterials` and `dialSettings` collections. The importer checks the USB match, machine family, unique positive material IDs and tool data before replacing the catalog. It reads sysfs and sends no device commands. Keep the local profile private. It contains both identifiers in local files.

The supervised 10.16.114 import returned 361 Maker 3 entries. Medium Cardstock (19) passed a dry run with a scoring stylus, pen and fine-point blade with networking disabled. These are material parameters. A successful profile check does not authenticate the cutter.

## Offline material reference

Run `slicebug catalog --sync` once while online. Then use `slicebug catalog` to display every row or `slicebug catalog "light cardstock"` to filter by name offline. Only `--sync` contacts Cricut Help. No account or USB connection is required.

The CLI reads the Maker 3 and Maker 4 table from [Cricut’s published material guide](https://help.cricut.com/hc/en-us/articles/360009504773-Which-materials-can-I-cut-with-my-Cricut-smart-cutting-machine). It saves the date, names, pressure, multi-cut and blade columns in `~/.slicebug/maker3-reference.json`. Duplicate names are preserved. Failed downloads and unexpected table layouts leave the previous file intact. This reference has no machine IDs, calibration or complete tool settings. It is never used to drive the cutter.

## Account bridge settings

In Design Space 10.16.114, the signed-in app requests user settings, adds account and application context, and can cache the result for offline use. Electron prepares the `authData.settings8` field before a device interaction. This field comes from account data. It is separate from the material profile, local pipe key and protected USB session.

The Linux `settings` command works without USB, Wine or a Windows installation. With a private copy of your own Design Space `LocalData/<account>/UserSessionData/UserSettings` JSON containing both `settings3` and `settings8`, run

```sh
slicebug settings --user-settings /private/path/UserSettings
slicebug settings --user-settings /private/path/UserSettings --save
slicebug settings --cached
```

The first command checks decoding and protobuf serialization in memory. Only `--save` replaces the cache, and only after those checks succeed. It stores the two source fields in `~/.slicebug/bridge-settings.json` with mode 0600. The file is sensitive and unencrypted. Keep it out of Git and logs. To isolate accounts, supply a separate `--config-dir DIRECTORY` before the command for each account.

## Browser authorization

`slicebug settings --check-auth` checks [Cricut's public metadata](https://auth.cricut.com/.well-known/openid-configuration) without starting a login. This succeeded in live testing. The account, settings and machine catalog requests require API authorization. A signed-in My Account page alone returned HTTP 401 on the account and settings API. The machine catalog also returned HTTP 401 without a bearer token. Its challenge supplied no additional scope.

Design Space 10.16.114 uses an authorization code, S256 PKCE and a registered HTTPS callback. Its login bundle defaults to `openid profile email` and adds `offline_access` to support refresh. The API audience is `https://apis.cricut.com/public`. The material request uses the common bearer interceptor. No dedicated material scope was observed. The [OpenID offline_access scope](https://openid.net/specs/openid-connect-core-1_0.html#OfflineAccess) concerns refresh tokens. SliceBug caches the received settings themselves.

For an integration with its own Cricut-authorized public native client, use the registered client ID and loopback port. The default callback is `http://127.0.0.1:PORT/callback` and must match the registration. Omit the port option only if the registration allows dynamic ports. The desktop app's registration uses a different callback. A personal account alone does not supply a native client registration.

```sh
slicebug settings --login CLIENT_ID --callback-port PORT --save --with-materials
slicebug settings --cached
slicebug list-materials
```

The first command opens the system browser for a [native authorization code flow](https://www.rfc-editor.org/rfc/rfc8252.html). It identifies itself as SliceBug, requests only `openid` for the API audience and waits up to five minutes on IPv4 loopback. The CLI uses the access token in memory for one sync, ignores identity and refresh tokens and never reads browser storage. An already authorized bearer token in a user-owned mode 0600 regular file can also be supplied with `--access-token-file FILE` in place of the login and port options. No successful live account grant has been verified. Tests exercised HTTP and HTTPS loopback callbacks with simulated authorization and API responses.

Omit `--with-materials` to check just the bridge settings without a machine. Including it reads the single attached Maker 3 serial from Linux sysfs, sends that serial to Cricut's material service and stores a private `maker3` profile for offline lookup. It sends no USB commands. Use a separate `--config-dir` per account and cutter. The sync refuses to replace an unrelated profile manifest. A machine profile contains no new calibration measurements.

`slicebug cut PLAN.json --dry-run --use-cached-settings` checks the saved field alongside the plan. With a compatible external driver, `--use-cached-settings` explicitly selects this field for that job. Use a trusted driver and matching account configuration. A live job still requires a profile and pipe key. The checks establish message formatting only. They cannot authenticate a cutter or enable native tool motion.

### HTTPS callback handling

In Design Space 10.16.114, Electron recognizes the registered HTTPS return in its own browser session. The login window and the startup window coordinate a pending sign-in. The startup window completes authorization through the SDK. An ordinary browser session on Linux does not have that connection to Electron.

SliceBug keeps one pending sign-in in memory. It checks the local host and path, state, expiration and any supplied issuer. It closes the listener before the token exchange and consumes the code and PKCE verifier once, even if the exchange fails. A restart requires a new sign-in.

For a native client registered with `https://127.0.0.1:PORT/callback`, supply `--callback-pem FILE` alongside `--login CLIENT_ID --callback-port PORT`. The Linux listener accepts TLS only when that option is present. The PEM must contain a certificate chain valid for 127.0.0.1 and its unencrypted private key in a regular file owned by you, mode 0600. The browser must already trust the certificate. Do not bypass a certificate warning. SliceBug never changes browser or system trust settings. The port and scheme used in the token exchange match the original redirect.

This option handles SliceBug's own registered callback. It cannot receive a redirect to Cricut's domain or grant access under a Design Space registration. To check the handoff locally, run `python -m unittest discover -s tests -p test_oauth.py`. The test creates a temporary certificate trusted only by its own client, exercises a real loopback TLS connection and simulates the remote services.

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

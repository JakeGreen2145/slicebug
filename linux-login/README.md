# Minimal Linux Electron Sign-In & One-Time Offline Sync

This directory contains the minimal Linux host bootstrap, local IPC helpers,
encrypted profile manager, and one-time offline sync tools used to sign into
your own unmodified Cricut Design Space `app.asar` natively on Linux Electron
and hand off machine materials and `settings8` to SliceBug for fully offline
Maker 3 control.

No Cricut vendor binaries, Electron runtimes, account credentials, or machine
serials are stored in this repository.

## Prerequisites

1. **Linux packages**: `bubblewrap` (`bwrap`), `xvfb-run`, `gocryptfs`,
   `secret-tool` (libsecret), `fuse3` (`fusermount3`), `mawk`, `systemd-creds`,
   and optionally `kdialog` (for the local machine-label prompt).
2. **User-supplied runtime assets** under
   `${CRICUT_DESKTOP_DIR:-$HOME/.local/share/cricut-rea/10.16.114/desktop}`:
   - `app.asar`: unmodified Cricut Design Space 10.16.114 archive.
   - `linux-app/electron/`: native Linux Electron runtime with
     `Resources/app.asar -> ../../app.asar` and the Linux helpers from
     `helpers/` installed under `Resources/plugins/`:
     - `system-fonts/CricutSystemFont.exe` ← `helpers/system-font-helper.sh`
     - `local-data/CricutLocalData.exe` ← `helpers/local-data-service.py`
     - `device-common/CricutDevice.exe` ← `helpers/no-device.sh`
     - `device-common-next/CricutDevice.exe` ← `helpers/no-device.sh`
   - `linux-app/archive.sha256`: SHA-256 checksums for `../app.asar` and
     `electron/electron`.
3. **Systemd user unit**: copy `session/cricut-session@.service.in` to
   `~/.config/systemd/user/cricut-session@.service`, replacing
   `@MANAGE_PY@` with the absolute path to `session/manage.py`, then run
   `systemctl --user daemon-reload`.

## One-time sign-in and offline setup

```bash
# 1. Sign in once on your Wayland desktop using the encrypted profile.
#    Wait for Home to load, dismiss the OS notice, then stop the app.
./session/manage.py login
./session/manage.py stop

# 2. One-time read-only sync of bridge settings (settings3/settings8) -> ~/.slicebug/bridge-settings.json (0600)
./session/manage.py sync-settings

# 3. One-time read-only download of Maker 3 materials -> ~/.slicebug/profiles/<usb-serial>/material_settings.json (0600)
./session/manage.py download-materials

# 4. Verify the protected Maker 3 USB session natively and seal the credential with systemd-creds
slicebug session --provision-settings

# 5. Subsequent offline operation (no Electron, no network, no background cloud sync)
slicebug session --offline
slicebug list-materials
slicebug list-tools 19
```

## Security & privacy boundaries

- The sandboxed login launcher (`cricut-login`) isolates Electron inside
  `bubblewrap` (`--unshare-pid --unshare-ipc --new-session --clearenv`) with no
  USB access (`helpers/no-device.sh`).
- The encrypted Electron profile (`~/.local/state/cricut-session/profile`) is
  mounted via `gocryptfs` using a random key stored in the Linux desktop
  keyring (`secret-tool`), and unmounted when stopped.
- Both one-shot sync commands (`sync-settings` and `download-materials`) attach
  a strict read-only `webRequest` filter blocking cloud project/canvas sync and
  writes, stop Design Space immediately after capture, and run the final
  SliceBug import inside `bwrap --unshare-net`.

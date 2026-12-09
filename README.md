<img src="assets/icon.svg" width="64" height="64" alt="">

# macro-numpad

**Turn any spare keyboard or numpad into a context-aware macropad**, a free alternative
to a Stream Deck or a QMK macro board, on **Windows 11, Linux and macOS**.

[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![CI](https://github.com/OliverCastleton/macro-numpad/actions/workflows/ci.yml/badge.svg)](https://github.com/OliverCastleton/macro-numpad/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/OliverCastleton/macro-numpad?include_prereleases)](https://github.com/OliverCastleton/macro-numpad/releases)
[![OpenSSF Scorecard](https://api.scorecard.dev/projects/github.com/OliverCastleton/macro-numpad/badge)](https://scorecard.dev/viewer/?uri=github.com/OliverCastleton/macro-numpad)

<!-- TODO: replace with docs/demo.gif (pressing keys on the device, HUD appearing, editor) -->
<img src="docs/editor.png" alt="The keybinding editor: a picture of the keyboard with bound keys highlighted and a list of bindings">

> **Status: alpha.** I use it every day with a spare Logitech K380s on Windows 11.
> Linux and macOS adapters are written and unit-tested but have had far less real-world use.
> Expect rough edges.

## Why it exists

I wanted a macro pad for school and video editing, and I didn't want to buy a Stream Deck
or run a vendor app that needs an account. I had a spare Bluetooth keyboard in a drawer.
macro-numpad takes exclusive control of **only that device** (your main keyboard is never
touched) and turns every key into whatever you want, changing automatically with the app
you're in. Everything runs locally, from one YAML file you own.

<img src="docs/hud.png" width="260" align="right" alt="The HUD overlay showing what each key does in VS Code">

- **Single keys, holds, chords and a HUD layer.** Bind `F1`, `j:hold`, `q+w` (pressed
  together), or `space+j` (while the HUD key is held). Hold the HUD key to see a
  click-through overlay of what every key does right now.
- **Unbound keys keep typing normally.** Only the keys you bind change.
- **Automatic profiles** per focused app, window title or running process
  (VS Code, browser, DaVinci Resolve, "OBS is running"...), with inheritance.
- **Real macros:** key combos and sequences, typed text, shell commands, Python
  functions, HTTP requests, profile switches.
- **GUI editor and tray icon.** Click a key (or press it on the device), choose what it
  does, save. The daemon reloads instantly. Or edit the YAML by hand; it hot-reloads too.

## Quick start

Requires Python 3.10+. Install with [pipx](https://pipx.pypa.io/):

```bash
pipx install git+https://github.com/OliverCastleton/macro-numpad
macropad init                    # numpad template; or: macropad init --template k380s
macropad devices                 # find your device (Windows: macropad identify, then press a key on it)
```

Put your device's `vid`/`pid` (or name) under `device.match` in the config `macropad init`
printed, then:

```bash
macropad check                   # validates the config and lists every binding
macropad run                     # or: macropad run --dry-run   (logs keys instead of sending them)
macropad edit                    # open the keybinding editor
```

On Windows, `macropad autostart on` starts it hidden at login with a tray icon.
Each OS needs a one-time setup for exclusive device access:

<details>
<summary><b>Windows 11</b>: Interception driver (admin + reboot)</summary>

1. Download [Interception](https://github.com/oblitum/Interception/releases), run
   `install-interception.exe /install` from an **admin** prompt and **reboot**.
2. Copy `library\x64\interception.dll` into the config folder (`%APPDATA%\macropad\`), the
   working directory, or point `MACROPAD_INTERCEPTION_DLL` at it.
3. `macropad identify`, press a key on the macro device, and copy the `vid/pid` it prints.
4. To send keys into elevated (admin) windows, macropad must run elevated too (Windows UIPI).

Uninstall the driver with `install-interception.exe /uninstall` (admin) and reboot.
</details>

<details>
<summary><b>Linux</b>: udev rule + input group</summary>

```bash
sudo cp packaging/linux/99-macropad.rules /etc/udev/rules.d/ && sudo usermod -aG input $USER   # then log out and in
cp packaging/linux/macropad.service ~/.config/systemd/user/ && systemctl --user enable --now macropad
```

Note: membership of the `input` group lets your user read **every** input device. That's
how evdev tools work without root, but be aware of it on shared machines.
For app switching on Wayland install `kdotool` (KDE) or the *Window Calls* GNOME extension;
Hyprland and Sway work out of the box; X11 needs `xdotool`.
</details>

<details>
<summary><b>macOS</b>: permissions, or the Karabiner bridge</summary>

- **Native** (`backend: iohid`, default): grant *Input Monitoring* and *Accessibility* to
  your terminal / Python. Seizing a keyboard usually also needs `sudo`.
- **Karabiner bridge** (no root): set `backend: udp`, run
  `macropad karabiner > ~/.config/karabiner/assets/complex_modifications/macropad.json`
  and enable the rule in Karabiner-Elements.
</details>

**Upgrade:** `pipx upgrade macro-numpad` (then `macropad stop` and start it again).
**Back up:** copy the config folder (`%APPDATA%\macropad`, `~/.config/macropad` or
`~/Library/Application Support/macropad`). **Uninstall:** `macropad autostart off`,
`pipx uninstall macro-numpad`, delete the config folder, and remove the driver/udev rule.

Pure Python plus Qt (PySide6), so it runs on amd64 and arm64 wherever PySide6 has wheels;
only the Windows amd64 setup is tested on real hardware so far.

## Configuration

There is no `.env`; everything lives in one YAML file. `macropad init` writes a fully
commented example ([numpad](src/macropad/data/example.yaml),
[K380s / full keyboard](src/macropad/data/k380s.yaml)).

```yaml
device:
  match: [{vid: 0x1234, pid: 0x5678}]   # from `macropad devices` / `macropad identify`
  kind: numpad                          # or: keyboard (a spare full keyboard)
hud_key: "0"
timing: {hold_ms: 300, chord_ms: 60, hud_delay_ms: 180}

profiles:
  default:                              # fallback; every other profile inherits from it
    bindings:
      "0+5": {keys: mute, label: Mute}
      "enter:hold": {keys: "mod+s", label: Save}   # mod = Cmd on macOS, Ctrl elsewhere
  code:
    match: {app: [code, Code.exe, com.microsoft.VSCode]}
    bindings:
      "1+2": {keys: "mod+k mod+s", label: Save all}   # chord: 1 and 2 together
      "4+5": {shell: "git pull --rebase", wait: true}
      "0+9": {python: "demo_macros:wrap_selection", args: {left: "[", right: "]"}}
```

| Environment variable | Default | Purpose |
|---|---|---|
| `MACROPAD_CONFIG` | per-user config dir | Path to `config.yaml` (same as `-c PATH`) |
| `MACROPAD_INTERCEPTION_DLL` | config dir / working dir | Windows: path to `interception.dll` |

`match` accepts `app`, `title` (regex) and `process_running`; all given conditions must
hold and the first matching profile wins. `macropad window` shows what the focused window
reports. `{profile: video}` pins a profile and `{profile: null}` returns to automatic.
Python macros receive a context object (`ctx.keys(...)`, `ctx.type(...)`, `ctx.shell(...)`,
`ctx.window`, `ctx.switch_profile(...)`); see [demo_macros.py](src/macropad/data/demo_macros.py).

**Treat the config file like a script:** `shell`, `python` and `http` actions run with your
user's permissions, so only use configs you trust.

### The editor

`macropad edit`, or double-click the tray icon. Click a key (or **Find key on device**),
Ctrl+click several keys for a chord, then **Add binding…**:

- **When:** *Tap*, *Hold*, *While the HUD key is held*, or *Chord*.
- **Do:** a shortcut (**Record** it on your normal keyboard), typed text, a command, a Python
  function, an HTTP request, a profile switch, or *block the key*.
- **Save** validates everything, keeps your original file as `config.yaml.bak` the first
  time, and the running daemon reloads it. (Saving rewrites the YAML without comments.)

`macropad pause` / `resume` / `status` / `stop` control the running daemon from a terminal.

### Timing

- **Tap** fires on press, or on release if the key also has a `:hold` binding.
- **Chord** keys wait up to `chord_ms` for their partners; pressed alone they act normally.
- **HUD key:** while held, other keys only trigger their layer binding; the overlay
  appears after `hud_delay_ms`; a quick tap still types the key itself.

## How it works

```
 device ──► OS adapter ──► Engine (pure state machine) ──► ActionRunner ──► virtual keys / shell / python / http
            exclusive grab     taps · holds · chords · layer     serial key worker + job pool
                                     ▲            │
          Context watcher ───────────┘            └──► HUD (PySide6)          Control socket (127.0.0.1, token)
          focused app / title / processes                                     ◄── editor · tray · CLI
```

| Layer | Linux | Windows 11 | macOS |
|---|---|---|---|
| Grab one device | `evdev` `EVIOCGRAB` | Interception, filter **only on that device** | `IOHIDManager` seize, or Karabiner |
| Emit keys | `uinput` | `SendInput` | Quartz `CGEvent` |
| Focused app | Hyprland / Sway / KDE / GNOME / X11 | Win32 (UWP-aware) | `NSWorkspace` |

The engine never reads the clock or sleeps, so its behaviour is covered by unit tests with a
fake clock.

## Features, limits and roadmap

**Works today:** everything above, on Windows 11 with a real device daily.

**Known limitations**
- Windows: the Interception driver needs admin rights and a reboot; media keys on some
  keyboards never reach it; some Bluetooth keypads with NumLock off send arrow keys.
- Wayland: most compositors ignore "always on top", so the HUD runs through XWayland.
- macOS: window titles need *Screen Recording*; a held pass-through key doesn't auto-repeat.
- The editor rewrites the YAML without comments (a `.bak` of the original is kept).

**Roadmap:** demo GIF and docs site · import/export of profiles · per-key icons in the HUD ·
signed Windows installer · more real-world testing on Linux and macOS.

## More projects

Other things I've published: [omarchy-setup](https://github.com/OliverCastleton/omarchy-setup)
(one-line Omarchy setup).

## How it was built

Built with heavy help from AI coding tools (Claude), then tested on my own hardware.
Every change goes through the test suite (`pytest`) and CI.

## Contributing, license, security

Bug reports and PRs are welcome; see [CONTRIBUTING.md](CONTRIBUTING.md).
Licensed under the [MIT License](LICENSE).
Please report vulnerabilities privately, as described in [SECURITY.md](SECURITY.md).

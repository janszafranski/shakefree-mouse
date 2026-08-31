# Shakefree Mouse

**A hand‑tremor mouse filter for Linux.** It smooths shaky pointer motion and
steadies clicks — for essential tremor, Parkinson's, MS, cerebral palsy, RSI, or
just a jittery day. Inspired by the Windows app *SteadyMouse*, rebuilt natively
for Linux on **evdev/uinput**, so it works on **any desktop** (X11 or Wayland,
Hyprland/KDE/GNOME/…) and needs **no root**.

<p align="center"><img src="assets/screenshot.png" alt="Shakefree Mouse control panel" width="320"></p>

> Independent open‑source project. Not the Windows *SteadyMouse*, not affiliated
> with it, and shares no code with it.

## Install (Arch / AUR)

```bash
paru -S shakefree-mouse        # or: yay -S shakefree-mouse
```

Then, one‑time, so it can filter the mouse without root:

```bash
sudo usermod -aG input "$USER"
sudo modprobe uinput
# log out and back in (or reboot)
```

Launch **Shakefree Mouse** from your app menu, or run `shakefree-mouse`.

## How it works

Grabs your physical mouse via evdev, runs the motion through an adaptive
**One Euro filter** (heavy smoothing when slow/near‑still where tremor lives,
low‑lag passthrough on deliberate fast moves), and emits a smoothed virtual
mouse via uinput. Adds click‑freeze (a wobble on press can't drag the cursor)
and double‑click debounce. Full details: [`DOCUMENTATION.md`](DOCUMENTATION.md).

## Usage

- **On/off:** the switch in the panel, the tray icon, or `shakefree-mouse-toggle`
  (bind it to e.g. `Super+Shift+M`).
- **Tune:** five live sliders — Smoothing, Responsiveness, Click freeze,
  Double‑click block, Dead zone. Changes apply instantly.
- **Tray:** a mouse icon — filled when on, outline when off.

## Components

| Command | Role |
|---------|------|
| `shakefree-mouse` | GTK4 control panel |
| `shakefree-mouse-daemon` | the evdev→uinput tremor filter |
| `shakefree-mouse-tray` | system‑tray indicator |
| `shakefree-mouse-autostart` | login launcher (honours the toggles) |
| `shakefree-mouse-toggle` | start/stop toggle for a keybind |

## Building from source

```bash
make            # builds the offline help (needs pandoc or python-markdown)
sudo make install PREFIX=/usr
```

The AUR packaging lives in [`packaging/aur/`](packaging/aur/).

## License

[MIT](LICENSE) © 2026 Jan Szafranski

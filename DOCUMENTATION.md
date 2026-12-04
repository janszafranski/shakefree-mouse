# Shakefree Mouse — Full Documentation

<p align="center"><img src="assets/screenshot.png" alt="Shakefree Mouse control panel" width="380"></p>

A hand‑tremor mouse filter for **Linux**. Shakefree Mouse smooths shaky pointer
motion and steadies clicks, so people with hand tremor (essential tremor,
Parkinson's, MS, cerebral palsy, RSI, or just a caffeine‑jittery day) can point
and click accurately. It is inspired by the well‑known Windows app **SteadyMouse**
— the same idea, rebuilt natively for Linux. This is an independent open‑source
project; it is **not** the Windows program, is not affiliated with it, and shares
no code with it.

- **Works on any desktop** — X11 or Wayland, Hyprland, KDE, GNOME, anything —
  because it filters at the **input layer**, below the windowing system.
- **No root** — runs entirely in userspace (it only needs your user to be in the
  `input` group).
- **Live tuning** — every setting applies instantly while you move the mouse.

---

## Table of contents

1. [How it works](#how-it-works)
2. [Requirements](#requirements)
3. [Installation](#installation)
4. [Permissions](#permissions)
5. [Turning it on and off](#turning-it-on-and-off)
6. [The tray icon](#the-tray-icon)
7. [Startup & tray toggles](#startup--tray-toggles)
8. [The settings, in depth](#the-settings-in-depth)
9. [Tuning guide](#tuning-guide)
10. [Where the config lives](#where-the-config-lives)
11. [The config file](#the-config-file)
12. [Troubleshooting](#troubleshooting)
13. [Uninstall](#uninstall)
14. [How it compares to SteadyMouse (Windows)](#how-it-compares-to-steadymouse-windows)
15. [Technical appendix](#technical-appendix)

---

## How it works

Shakefree Mouse grabs your physical mouse via **evdev** (`/dev/input`), runs the
motion through an adaptive filter, and emits a *new*, smoothed virtual mouse via
**uinput**. The compositor sees only the smoothed pointer.

The core is a **One Euro filter** — an adaptive low‑pass filter designed for
noisy human input. Its trick is that the amount of smoothing depends on speed:

- **Slow / near‑still motion** (where tremor lives) is smoothed **hard**, so
  shake and the "stair‑stepping" of naive smoothing are cancelled.
- **Deliberate fast motion** passes through with **very low lag**, so the pointer
  still feels responsive and doesn't "swim" behind your hand.

On top of that, **click‑steadying** briefly freezes the pointer around a click so
a wobble on press doesn't drag the cursor, and a **debounce** suppresses
accidental double‑clicks caused by tremor on the button. Click‑steadying is
[off by default](#click-freeze-ms); debounce is on.

Because it works on the raw input device, it filters **every** application and
the whole desktop uniformly — no per‑app support needed.

---

## Requirements

- Linux with `uinput` available (standard on all modern kernels).
- **python‑evdev**, **python‑gobject**, **gtk4**, **gtk3**, and
  **libayatana‑appindicator** (all pulled in automatically by the package).
- Membership of the **`input`** group (see [Permissions](#permissions)).

---

## Installation

On Arch and derivatives, install from the **AUR**:

```bash
# with an AUR helper
paru -S shakefree-mouse      # or: yay -S shakefree-mouse

# or manually
git clone https://aur.archlinux.org/shakefree-mouse.git
cd shakefree-mouse
makepkg -si
```

After installing, do the one‑time [permissions](#permissions) setup, then launch
**Shakefree Mouse** from your application menu (or run `shakefree-mouse`).

---

## Permissions

Shakefree Mouse needs read access to `/dev/input/*` and write access to
`/dev/uinput`. The package ships a udev rule and a `modules-load` entry that put
`/dev/uinput` under the **`input`** group; you just need to be a member:

```bash
sudo usermod -aG input "$USER"
sudo modprobe uinput          # load it now; it auto‑loads on future boots
```

Then **log out and back in** (or reboot) for the new group to take effect. Until
you do, the daemon can't create its virtual pointer and will exit with a
permission error (see `/tmp/shakefree-mouse.log`).

---

## Turning it on and off

There are four equivalent ways:

| Method | Where |
|--------|-------|
| The main switch | top‑right of the control panel |
| The tray icon | click it → **Shakefree Mouse active** |
| Keyboard | bind `shakefree-mouse-toggle` to a shortcut (e.g. `Super+Shift+M`) |
| Command line | `shakefree-mouse-toggle` |

The filter starts and stops instantly; nothing needs a restart.

---

## The tray icon

When enabled, Shakefree Mouse shows a small **mouse** in your system tray:

- <img src="data/icons/shakefree-mouse-on.png" width="20" align="absmiddle"> **Filled (solid white)** — the filter is **ON**.
- <img src="data/icons/shakefree-mouse-off.png" width="20" align="absmiddle"> **Outline (empty)** — the filter is **OFF**.

Clicking it opens a menu: toggle the filter, open **Settings…** (the panel),
open **Help** (this document), or **Quit tray** (removes the icon without
stopping the filter).

The tray icon is a separate lightweight process (`shakefree-mouse-tray`) using
the Ayatana AppIndicator / StatusNotifierItem protocol, so it works in any tray
that supports the freedesktop SNI standard.

---

## Startup & tray toggles

Two switches in the control panel, **both ON by default**:

- **Launch at startup** — run Shakefree Mouse automatically when you log in
  (via an XDG autostart entry).
- **Show tray icon** — show (or hide) the tray mouse.

These are remembered in `gui.json` in the [config directory](#where-the-config-lives)
and honoured by the login launcher (`shakefree-mouse-autostart`), which starts the
daemon and/or tray to match your choices.

Prefer a service‑managed daemon instead of XDG autostart? A user unit is shipped:

```bash
systemctl --user enable --now shakefree-mouse.service
```

---

## The settings, in depth

All five live sliders apply immediately. Higher smoothing = steadier but a touch
more lag; lower = snappier but less tremor removed. Find the balance that suits
your hand.

### Smoothing
**Higher = steadier.** This sets how aggressively slow motion is filtered. Raise
it if the pointer still shakes when you're trying to hold still or move slowly;
lower it if the pointer feels laggy or "floaty" on deliberate moves. This is the
main dial — set it first.

### Responsiveness
**Lower = steadier / less wobble.** This controls how quickly the filter "opens
up" as you speed up. Low values keep heavy smoothing even during moderate
movement (very steady, slightly more lag). High values hand back control quickly
(snappier, but small mid‑move wobble can leak through). If fast moves feel
sluggish, raise it; if they feel wobbly, lower it.

### Click freeze (ms)
Holds the pointer **still for this many milliseconds around a click**, so a
tremor on press or release can't drag the cursor or start an accidental
selection. Raise it if clicks slip or drag; lower it (or zero) if it feels like
the pointer "sticks" when you click‑and‑drag intentionally.

**This ships at 0, i.e. off.** Up to and including v1.0.0 the hold never
actually engaged — the daemon compared the event's timestamp against a deadline
measured by a different clock, so the test could never be true, and any value
you set did nothing at all. That is fixed, which means the slider now *works*;
it is left at 0 so that fixing it does not silently change how clicking feels on
machines that have been running with a value set. Try **50–90 ms** if clicks
slip.

### Double‑click block (ms)
**Ignores accidental re‑clicks** within this window — a tremor that taps the
button twice in quick succession is treated as one click. Raise it if you get
unwanted double‑clicks; lower it if intentional double‑clicks are being
swallowed.

### Dead zone (px)
**Ignores sub‑pixel jitter** below this many pixels, so the pointer sits
perfectly still when you're not really moving it. A small value (0.5–1 px)
removes idle shimmer; too high and slow, deliberate nudges get eaten.

---

## Tuning guide

A reasonable starting point for noticeable tremor:

| Setting | Start at | Then… |
|---------|----------|-------|
| Smoothing | ~0.7 | raise if still shaky, lower if laggy |
| Responsiveness | ~0.4 | raise for snappier, lower for steadier |
| Click freeze | 0 (off) | try ~90 ms if clicks slip or drag |
| Double‑click block | ~60 ms | raise if you get accidental double‑clicks |
| Dead zone | ~0.5 px | raise if the idle pointer shimmers |

Leave the filter **ON while you slide** — changes apply live, so you can feel the
effect immediately and dial it in. Use **Reset to defaults** to start over.

---

## Where the config lives

`$XDG_CONFIG_HOME/shakefree-mouse/`, which on most desktops is
`~/.config/shakefree-mouse/`. To see the directory this machine is actually
using:

```bash
shakefree-mouse-daemon --config-dir
```

Ask rather than assume, because it is not always `~/.config`. Some sessions set
`$XDG_CONFIG_HOME` elsewhere, and all five components resolve the directory the
same way — from the **desktop session's** environment, read from the running
compositor when the shell you are typing in does not have it. That matters for
one file in particular: `pid` is shared, and it is the only thing stopping two
daemons grabbing the mouse and each emitting a filtered one.

If you had config under `~/.config/shakefree-mouse/` from an earlier version, it
is moved into the session's directory once, automatically, the first time any
component runs. All of it moves together, in one step.

`$SHAKEFREE_MOUSE_CONFIG_DIR` overrides the directory outright, which is how the
benchmarks and tests run without touching your real settings. It is honoured
verbatim and disables the one-time move.

## The config file

Settings live in `config.json` in that directory:

```json
{
  "smooth": 0.70,
  "beta": 0.40,
  "freeze": 0,
  "debounce": 60,
  "deadzone": 0.0,
  "device": "",
  "y_smooth": -1.0
}
```

- `device` empty = **auto‑detect** the mouse. To pin a specific device (e.g. if
  auto‑detect picks the wrong one), set it to a path from
  `/dev/input/by-id/…`.
- The daemon **hot‑reloads** the file on `SIGHUP` (the GUI sends this on every
  change), so edits apply without a restart.

### Extra vertical smoothing (`y_smooth`)

There is **no slider** for this one — it is config‑file only.

Tremor is often not symmetrical: many hands shake more up‑and‑down than
side‑to‑side. `y_smooth` smooths the **vertical axis separately**, so you can
hold the pointer steady vertically without making every horizontal move laggy.

- **`-1.0` (the default) means "same as `smooth`"** — both axes filtered
  identically, exactly as before this key existed. Any negative value means the
  same thing.
- Otherwise it works like `smooth`, but for the Y axis only: **higher =
  steadier**, clamped to the same `0.0 … 0.95` range.
- **`0.0` is not "off"** — it is the *lightest* setting, i.e. an almost
  unfiltered vertical axis. If you want the old behaviour back, use `-1.0`.

Set it a little above `smooth` if your tremor is mainly vertical. With
`smooth: 0.35`, for example:

| `y_smooth` | vertical filter cutoff | versus horizontal (5.37 Hz) |
|------------|------------------------|------------------------------|
| `-1.0`     | 5.37 Hz                | identical (default)          |
| `0.45`     | 3.93 Hz                | somewhat steadier            |
| `0.55`     | 2.73 Hz                | ~2× steadier — good first try |
| `0.65`     | 1.77 Hz                | noticeably steadier          |
| `0.75`     | 1.05 Hz                | heavy; vertical lag starts to show |

Two things to know: the GUI preserves this key when you move the sliders, but
**"Reset to defaults" does not reset it** (there is no slider to reset), so clear
it by hand if you want stock behaviour back.

GUI/startup preferences live separately in `gui.json` in the same
[config directory](#where-the-config-lives) (`autostart`, `tray`).

---

## Troubleshooting

**Nothing is being filtered.**
Check you're in the `input` group (`id -nG | grep input`) and have logged out/in
since. Confirm `uinput` is loaded (`lsmod | grep uinput`). Check the daemon is
running: `pgrep -af shakefree-mouse-daemon`. Read the log at
`/tmp/shakefree-mouse.log`.

**It's filtering the wrong device** (or a tablet/touchpad).
Set `device` in `config.json` to the correct `/dev/input/by-id/…` path and
toggle off/on.

**No tray icon.**
The tray needs `libayatana-appindicator` and its typelib. Without it the rest of
the app still works — you just won't get the icon. Also confirm your desktop has
a system tray / StatusNotifier host running.

**The pointer feels laggy.**
Lower **Smoothing** and/or raise **Responsiveness**.

**Clicks still slip / drag.**
Raise **Click freeze** — it starts at 0, so there is nothing holding the pointer
until you give it a value.

---

## Uninstall

```bash
sudo pacman -R shakefree-mouse
```

Your tuning is kept unless you delete it yourself; `shakefree-mouse-daemon
--config-dir` prints the directory it is in (see
[Where the config lives](#where-the-config-lives)). If you added an XDG autostart
entry, remove `shakefree-mouse-autostart.desktop` from
`$XDG_CONFIG_HOME/autostart/`.

---

## How it compares to SteadyMouse (Windows)

SteadyMouse (steadymouse.com) is a mature Windows application that pioneered
approachable tremor filtering, including motion smoothing, click steadying, and
"warp" assistance. Shakefree Mouse is an **independent reimplementation of the
same *ideas*** — motion smoothing (via a One Euro filter), click freeze, and
double‑click suppression — built natively on evdev/uinput. It does not use
SteadyMouse's code and is not affiliated with it; credit for popularising the
concept goes to that project.

---

## Technical appendix

| File | Role |
|------|------|
| `shakefree-mouse-daemon` | the evdev→uinput daemon (One Euro filter, click‑steadying) |
| `shakefree-mouse` | GTK4 control panel (on/off, sliders, startup + tray toggles, help) |
| `shakefree-mouse-tray` | GTK3 + Ayatana AppIndicator tray icon |
| `shakefree-mouse-autostart` | login launcher — starts daemon + tray per the toggles |
| `shakefree-mouse-toggle` | start/stop toggle (bind to a keyboard shortcut) |
| `config.json` | daemon tuning (device empty = auto‑detect) |
| `gui.json` | GUI prefs — `autostart`, `tray` |

**Signals to the daemon:** `TERM`/`INT` = exit, `HUP` = reload config,
`USR1` = bypass (pass the mouse through unfiltered).

#!/usr/bin/env bash
# verify-v1.0.1.sh — did the v1.0.1 install actually put the tremor filter on disk?
#
# Run after `sudo pacman -U ...`. Needs no root and no sudo.
#
# Why this exists instead of `make check` (JAN-236)
# ------------------------------------------------
# `make check` / tools/check-install.sh only exists on the jan65-rust-spike
# branch — `main` has neither the target nor the script. Worse, run from a spike
# checkout against a main-based install it *fails on purpose*: it asserts every
# component imports shakefree_paths and that the daemon answers --config-dir,
# which is JAN-84 work that is not on main. That failure would look like a
# broken release when nothing is broken.
#
# So this asks the narrower question that v1.0.1 is actually about: is the
# daemon on disk the one that understands y_smooth, and does it read the config
# Jan is really using?
set -u

# Normally the installed daemon. Override to question a built-but-not-yet-
# installed daemon instead: SHAKEFREE_BIN=/path/to/daemon ./verify-v1.0.1.sh
# (the pacman checks below then still report the installed package, not that file).
BIN="${SHAKEFREE_BIN:-/usr/bin/shakefree-mouse-daemon}"
# Override only when questioning a config outside your own HOME (agent runs do).
CONFIG="${SHAKEFREE_CONFIG:-$HOME/.config/shakefree-mouse/config.json}"
FAIL=()
note() { FAIL+=("$1"); }
ok()   { printf '  ok   %s\n' "$1"; }

# Real daemon processes only. A plain `pgrep -f shakefree-mouse-daemon` also
# matches this script's own shell — the path is on its command line — and then
# cheerfully reports a running daemon when there is none. Require argv[0] to be
# a python interpreter or the daemon itself, which no wrapper shell satisfies.
daemon_pids() {
    local pid cmd a0
    for pid in $(pgrep -f 'shakefree-mouse-daemon' 2>/dev/null); do
        [ "$pid" = "$$" ] && continue
        cmd="$(tr '\0' '\n' < "/proc/$pid/cmdline" 2>/dev/null)" || continue
        a0="$(printf '%s\n' "$cmd" | head -1)"
        case "$a0" in
            *python*|*shakefree-mouse-daemon) ;;
            *) continue ;;
        esac
        printf '%s\n' "$cmd" | grep -q 'shakefree-mouse-daemon' && printf '%s\n' "$pid"
    done
}

echo "shakefree-mouse v1.0.1 install check"
echo

# --- 1. the package the system thinks it has ---------------------------------
ver="$(pacman -Q shakefree-mouse 2>/dev/null | awk '{print $2}')"
if [ -z "$ver" ]; then
    note "shakefree-mouse is not installed according to pacman"
elif [ "$ver" = "1.0.1-1" ]; then
    ok "pacman reports $ver"
else
    note "pacman reports $ver, not 1.0.1-1 — the -U did not take"
fi

# --- 2. the files on disk are the ones that package shipped ------------------
# A commit is not an install, and an install is not intact: -Qkk compares every
# installed file against the package database.
if [ -n "$ver" ]; then
    if out="$(pacman -Qkk shakefree-mouse 2>&1)" && ! grep -q 'warning\|FAILED' <<<"$out"; then
        ok "every packaged file matches the package database"
    else
        note "pacman -Qkk disagrees with the package database:"
        printf '       %s\n' "$out" | head -5
    fi
fi

# --- 3. the feature, in the binary that will actually run -------------------
if [ ! -x "$BIN" ]; then
    note "$BIN is missing or not executable"
else
    ok "$BIN dated $(date -r "$BIN" '+%Y-%m-%d %H:%M')"
    if grep -q 'y_smooth' "$BIN"; then
        ok "the daemon understands y_smooth (JAN-79)"
    else
        note "the daemon does NOT contain y_smooth — this is still the pre-JAN-79 build"
    fi
    # Not a pass/fail: which of the two release options landed.
    if grep -qE 'EVIOCSCLOCKID|CLOCK_MONOTONIC' "$BIN"; then
        echo "  --   the JAN-66 clock fix is also present (this is a spike-based build)"
    else
        echo "  --   the JAN-66 click-freeze fix is not present (expected: v1.0.1 from main)"
    fi
fi

# --- 4. ask the daemon what it derives from the real config ------------------
# The point of the release is not that a string is in a file, it is that Jan's
# y_smooth produces a different vertical cutoff from the horizontal one. So
# compute it with the installed code and the real config rather than asserting
# the source looks right.
if [ -x "$BIN" ] && [ -f "$CONFIG" ]; then
    if ! python3 - "$BIN" "$CONFIG" <<'PY'
import json, sys, types
binpath, cfgpath = sys.argv[1], sys.argv[2]
# the daemon imports evdev at module scope; stub it so we can call derive()
# without opening a device or grabbing the mouse.
for m in ("evdev", "evdev.ecodes"):
    sys.modules.setdefault(m, types.ModuleType(m))
sys.modules["evdev"].ecodes = sys.modules["evdev.ecodes"]
sys.modules["evdev"].InputDevice = sys.modules["evdev"].UInput = object
ns = {"__name__": "_verify"}
try:
    exec(open(binpath).read(), ns)
except Exception as ex:
    print(f"  FAIL could not load the daemon to question it: {ex}")
    sys.exit(1)

# Ground truth for "is y_smooth configured" is the config FILE, not the config
# the daemon hands back: load_config() drops any key missing from its own
# DEFAULTS, so a daemon that predates y_smooth reports it as unset and makes
# its own blindness look like the user's choice. Ask the file, then ask the
# daemon what it did with it.
raw = json.load(open(cfgpath))
configured = float(raw.get("y_smooth", -1.0))

# Point the daemon at the very file we are asserting about. load_config() reads
# the module-level CONFIG, which it builds from its own HOME, and swallows every
# error — so if that is not this file, a missing config is indistinguishable
# from one that sets nothing, and the check fails for the wrong reason.
ns["CONFIG"] = cfgpath
cfg = ns["load_config"]()
d = ns["derive"](cfg)
print(f"  ok   the daemon reads {ns['CONFIG']}")
print(f"       config file says   smooth={raw.get('smooth')}  y_smooth={raw.get('y_smooth', '(unset)')}  freeze={raw.get('freeze')}")
print(f"       daemon understood  smooth={cfg['smooth']}  y_smooth={cfg.get('y_smooth', '(key unknown to this daemon)')}")
mx, my = d["mincutoff"], d.get("mincutoff_y", d["mincutoff"])
print(f"       horizontal cutoff {mx:.2f} Hz   vertical cutoff {my:.2f} Hz")
if abs(mx - my) >= 1e-9:
    print(f"  ok   vertical is {mx/my:.2f}x more heavily smoothed — per-axis smoothing is live")
elif configured < 0:
    print("  --   both axes equal, and the config file does not set y_smooth, so that is correct")
else:
    print(f"  FAIL the config sets y_smooth={configured} but both axes derive the same cutoff —")
    print("       per-axis smoothing is NOT live; this daemon ignores the key")
    sys.exit(1)
PY
    then
        note "the installed daemon does not apply the y_smooth set in your config"
    fi
elif [ ! -f "$CONFIG" ]; then
    note "$CONFIG does not exist — the daemon would run on defaults"
fi

# --- 5. installed is not running --------------------------------------------
# Reported, never failed: getting it running is JAN-78 / JAN-82 / JAN-83.
echo
running="$(daemon_pids | head -1)"
if [ -n "$running" ]; then
    echo "  --   a daemon is running (pid $running)"
else
    echo "  --   no daemon is running yet; start it with:"
    echo "         systemctl --user enable --now shakefree-mouse.service"
fi
if [ "$(grep -c shakefree /proc/bus/input/devices)" -gt 0 ]; then
    echo "  --   the virtual mouse exists, so the filter is in the input path"
else
    echo "  --   no virtual mouse yet, so nothing is being filtered"
fi

echo
if [ "${#FAIL[@]}" -eq 0 ]; then
    echo "v1.0.1 is installed and the daemon on disk understands y_smooth."
    exit 0
fi
echo "v1.0.1 did NOT install cleanly:" >&2
for f in "${FAIL[@]}"; do printf '  - %s\n' "$f" >&2; done
exit 1

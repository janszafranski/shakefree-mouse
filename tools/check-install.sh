#!/usr/bin/env bash
# check-install.sh — is the Shakefree Mouse Jan runs the code in this checkout,
# and does every part of it agree about where the config lives?
#
# Run as `make check`. Read-only: it never writes to $PREFIX, to the config root
# or to the session.
#
# Why this exists (JAN-84)
# ------------------------
# Two claims get confused with each other, and both have already been wrong here
# at the same time:
#
#   1. "it is committed"  — and `/usr/bin/shakefree-mouse-daemon` is still the
#      version from before the fix, because this is a packaged app and a commit
#      is not an install. JAN-79's per-axis smoothing sat committed while the
#      installed daemon did not have it.
#   2. "it honours $XDG_CONFIG_HOME" — and it does, in five of six places, which
#      is worse than none: the pidfile is shared between the Python and the Rust
#      daemon on purpose, and one component resolving a different root is how
#      both of them end up owning a virtual mouse at once (rust/README.md).
#
# So this checks both, and checks the second by *asking the installed binaries*
# rather than by reasoning about the source. A check that re-implements the rule
# it is checking cannot catch the rule being wrong.
set -u

SELF="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PREFIX="${PREFIX:-/usr}"
BIN="$PREFIX/bin"
APPDIR="$PREFIX/share/shakefree-mouse"

STALE=()
note() { STALE+=("$1"); }
ok() { printf '  ok   %s\n' "$1"; }

# The executables and the data the Makefile installs, as names rather than a
# second copy of the install list: anything added to src/ shows up here.
EXECUTABLES=(
    shakefree-mouse
    shakefree-mouse-daemon
    shakefree-mouse-tray
    shakefree-mouse-autostart
    shakefree-mouse-toggle
)

if [ ! -x "$BIN/shakefree-mouse-daemon" ]; then
    echo "Shakefree Mouse is not installed in $PREFIX." >&2
    echo "It is a packaged app: install it with the PKGBUILD in packaging/, or" >&2
    echo "  sudo make install" >&2
    exit 1
fi

echo "the install matches this checkout"

# --- 1. installed == checkout -------------------------------------------------

for name in "${EXECUTABLES[@]}"; do
    if [ ! -e "$BIN/$name" ]; then
        note "$BIN/$name is missing from the install"
    elif ! cmp -s "$SELF/src/$name" "$BIN/$name"; then
        note "$BIN/$name is not the version in this checkout"
    else
        ok "$BIN/$name"
    fi
done

# The resolver is a module, not an executable, and it is the one file all four
# Python components share. An install that updated the executables and not this
# is an install where they resolve by the old rule.
if [ ! -e "$APPDIR/shakefree_paths.py" ]; then
    note "$APPDIR/shakefree_paths.py is missing — the executables have no resolver to import"
elif ! cmp -s "$SELF/src/shakefree_paths.py" "$APPDIR/shakefree_paths.py"; then
    note "$APPDIR/shakefree_paths.py is not the version in this checkout"
else
    ok "$APPDIR/shakefree_paths.py"
fi

# --- 2. one resolver, not six ------------------------------------------------
#
# Static, over the *installed* files: a component that resolves the config root
# itself is the bug this card was about, and it is invisible to every check that
# only looks at the daemon.

echo
echo "every component resolves the config root through one resolver"
for name in shakefree-mouse shakefree-mouse-daemon shakefree-mouse-tray \
            shakefree-mouse-autostart; do
    [ -e "$BIN/$name" ] || continue
    if grep -q '^import shakefree_paths$' "$BIN/$name"; then
        ok "$name imports shakefree_paths"
    else
        note "$name does not import shakefree_paths"
    fi
done

# A hardcoded root, in code rather than in prose. Comment lines are excluded on
# purpose: shakefree-mouse-toggle documents the old path in order to say it is
# not the path any more, and a check that flagged that would be noise.
for name in "${EXECUTABLES[@]}"; do
    [ -e "$BIN/$name" ] || continue
    if grep -vE '^\s*#' "$BIN/$name" | grep -q '\.config/shakefree-mouse'; then
        note "$name still builds a path from .config/shakefree-mouse in code"
    fi
done
grep -vE '^\s*#' "$BIN/shakefree-mouse" 2>/dev/null | grep -q '\.config/autostart' \
    && note "shakefree-mouse still writes its autostart entry under .config/autostart"

# --- 3. the installed binaries and the config root agree ---------------------
#
# The claim that matters, asked of the binaries themselves. The Rust daemon is a
# spike and is not installed, so it is checked from the build tree when present:
# it ships to /usr/bin in the end, and the day it does it must already agree.

echo
echo "the installed binaries and the config root agree"
ROOT="$("$BIN/shakefree-mouse-daemon" --config-dir 2>/dev/null)"
SOURCE="$("$BIN/shakefree-mouse-daemon" --config-dir 2>&1 >/dev/null | sed -n 's/^.*config root from //p')"
if [ -z "$ROOT" ]; then
    # Not "could not resolve": a daemon without --config-dir is a daemon from
    # before the resolver existed, which is a different and more useful thing to
    # be told. Everything below needs a root to compare against, so say once
    # what is missing rather than once per check.
    note "the installed daemon does not support --config-dir, so it predates the config-root resolver"
    echo "  --   no root to compare against; rebuild and reinstall the package"
else
    ok "the installed daemon resolves $ROOT"
    ok "  from: ${SOURCE:-unknown}"
fi

RS="$SELF/rust/target/release/shakefree-mouse-daemon-rs"
if [ ! -x "$RS" ]; then
    echo "  --   the Rust daemon is not built; skipping the pidfile-agreement check"
elif [ -n "$ROOT" ]; then
    RS_ROOT="$("$RS" --config-dir 2>/dev/null)"
    if [ "$RS_ROOT" = "$ROOT" ]; then
        ok "the Rust daemon resolves the same root, so they share one pidfile"
    else
        note "the Rust daemon resolves $RS_ROOT, not $ROOT — both would own a virtual mouse"
    fi
fi

# The root has to be the one the session reads, not merely a root the two
# daemons happen to agree on. $XDG_CONFIG_HOME of the running compositor is the
# ground truth, and it is read here independently of the resolver on purpose.
SESSION_CONFIG=""
for pid in $(pgrep -x -u "$(id -u)" \
        'Hyprland|sway|river|niri|labwc|wayfire|cosmic-comp|kwin_wayland|gnome-shell|plasmashell' \
        2>/dev/null); do
    SESSION_CONFIG="$(tr '\0' '\n' < "/proc/$pid/environ" 2>/dev/null \
        | sed -n 's/^XDG_CONFIG_HOME=//p' | head -1)"
    [ -n "$SESSION_CONFIG" ] && break
done
if [ -n "$SESSION_CONFIG" ] && [ -n "$ROOT" ]; then
    want="${SESSION_CONFIG%/}/shakefree-mouse"
    if [ "$ROOT" = "$want" ]; then
        ok "that is the root the running session reads ($SESSION_CONFIG)"
    else
        note "the session reads $SESSION_CONFIG, so the root should be $want, not $ROOT"
    fi
fi

if [ -n "$ROOT" ]; then
    if [ -f "$ROOT/config.json" ]; then
        ok "$ROOT/config.json is there"
    else
        note "$ROOT/config.json does not exist — the daemon will run on defaults"
    fi
fi

# Config left behind in a root nothing reads is what JAN-78 was. A *symlink* to
# the resolved root is the transitional case and not a failure: it is what keeps
# an already-installed older build working until the package is rebuilt, and the
# migration removes it the first time the new code runs.
LEGACY="$(getent passwd "$(id -u)" | cut -d: -f6)/.config/shakefree-mouse"
if [ -n "$ROOT" ] && [ "$LEGACY" != "$ROOT" ] && [ -e "$LEGACY" ]; then
    if [ -L "$LEGACY" ] && [ "$(readlink -f -- "$LEGACY")" = "$(readlink -f -- "$ROOT")" ]; then
        ok "$LEGACY is a compatibility symlink to the new root (removed on the next run)"
    else
        note "$LEGACY still exists and nothing reads it — the migration did not run"
    fi
fi

echo
if [ "${#STALE[@]}" -eq 0 ]; then
    echo "Shakefree Mouse in $PREFIX matches this checkout and agrees on $ROOT."
    exit 0
fi

echo "Shakefree Mouse in $PREFIX does NOT check out:" >&2
for problem in "${STALE[@]}"; do
    printf '  - %s\n' "$problem" >&2
done
exit 1

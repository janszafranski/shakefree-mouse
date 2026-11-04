"""shakefree_paths — the one place Shakefree Mouse decides where its config lives.

Every Shakefree Mouse process resolves its config root through this module: the
GTK4 control panel, the daemon, the tray applet and the startup launcher. The
Rust daemon cannot import it, so it carries a line-for-line port in
`rust/src/paths.rs`; the two are held together by `tests/test_paths.py`, which
asks both implementations for their answer under the same environments and fails
if they ever differ.

That parity is the whole point. `config.json` is merely tuning, but `pid` is the
single-instance guard: the Python and Rust daemons bow out to each other only
because they read the *same* pidfile (rust/README.md). Two roots means two
pidfiles means both daemons grabbing the mouse and emitting a virtual one, which
is a pointer that moves twice as far as the hand does.

Why this is not just `$XDG_CONFIG_HOME`
---------------------------------------
Jan's Hyprland session runs with XDG_CONFIG_HOME=/home/jan/.config-ii. Config
written under ~/.config is invisible to it, which is how an app ends up
installed and never running (JAN-78). So honouring $XDG_CONFIG_HOME is
necessary.

It is not sufficient, which is the part that keeps biting. Launched from an
agent run, both HOME and XDG_CONFIG_HOME point into a /tmp sandbox that is
deleted when the run ends:

    HOME=/tmp/paperclip-ai-.../        XDG_CONFIG_HOME=/tmp/.../config

A daemon that trusted that would write its pidfile somewhere no other process
looks — so it would not bow out to a daemon that is already running, and the
sandbox would take Jan's tuning with it when it was removed. Every candidate is
therefore rejected unless it is an absolute path strictly inside the home from
the *passwd database*, and the session's own environment is read out of the
running compositor when this process's environment is not trustworthy.

Order of preference:

  1. $SHAKEFREE_MOUSE_CONFIG_DIR            (explicit, honoured verbatim)
  2. $XDG_CONFIG_HOME, if inside the real home
  3. the running compositor's own XDG_CONFIG_HOME, from /proc/<pid>/environ
  4. <real home>/.config

Steps 2-4 mirror link2ctl's `_session_config_home()`; see also
openclaw-flyout/tools/xdg-session-paths.sh for the shell shape of the same rule.
"""

import os
import pwd

APP = "shakefree-mouse"

#: Honoured verbatim, including outside the home, because the resolver above
#: deliberately refuses to be told where to write by the environment — so there
#: has to be one explicit way to say it on purpose. The benchmark harness and
#: `make check` both need to point the daemons at a throwaway tree, and without
#: this they would have to touch Jan's live config and pidfile to run at all.
#: Setting it also disables migration (see `migrate`).
OVERRIDE_ENV = "SHAKEFREE_MOUSE_CONFIG_DIR"

#: Compositors whose environment represents "the desktop session". The first one
#: running wins, so a Wayland compositor beats a stray X11 shell.
SESSION_PROCESSES = (
    "Hyprland", "sway", "river", "niri", "labwc", "wayfire", "cosmic-comp",
    "kwin_wayland", "gnome-shell", "plasmashell",
)


def real_home():
    """The user's home from the passwd database, not from $HOME.

    $HOME is not reliable: launched from an agent it points into a /tmp sandbox
    that is deleted when the run ends.
    """
    try:
        return pwd.getpwuid(os.getuid()).pw_dir
    except (KeyError, OSError):
        return os.path.expanduser("~")


def _proc_environ(pid, name):
    try:
        with open(f"/proc/{pid}/environ", "rb") as handle:
            raw = handle.read()
    except OSError:
        return None
    prefix = (name + "=").encode()
    for entry in raw.split(b"\0"):
        if entry.startswith(prefix):
            return entry[len(prefix):].decode("utf-8", "replace")
    return None


def _components(path):
    """Path components, with empty and "." dropped — `/a//b/./c` -> [a, b, c]."""
    return [c for c in path.split(os.sep) if c and c != "."]


def _usable(path, home):
    """The candidate, normalised, if it is an absolute path strictly inside the
    real home; otherwise None. Anything else is a sandbox, a typo or a system
    path, and is not a user config root.

    This is deliberately a comparison of *components* rather than of strings or
    of `os.path.commonpath`, because `rust/src/paths.rs` has to give the same
    answer and the obvious spelling in each language disagrees at the edges:
    `/home/jan/` and `/home/jan` are one string apart but the same directory,
    and `/home/jan/../root` passes a naive prefix test in Rust while
    `commonpath` rejects it in Python. A ".." anywhere is refused outright in
    both rather than resolved — nothing legitimate sets XDG_CONFIG_HOME that
    way, and refusing is the one behaviour both languages can agree on exactly.
    """
    if not path or not os.path.isabs(path):
        return None
    parts = _components(path)
    if ".." in parts:
        return None
    home_parts = _components(home)
    if parts[:len(home_parts)] != home_parts or len(parts) <= len(home_parts):
        return None
    return os.sep + os.sep.join(parts)


def _session_pids():
    """Candidate session compositors, lowest pid first.

    The sort is not cosmetic: the Rust port walks /proc too, and `readdir` order
    differs between the two. With one compositor running they agree either way,
    but "they happen to agree on this machine" is not the guarantee the shared
    pidfile needs.
    """
    pids = []
    try:
        entries = os.listdir("/proc")
    except OSError:
        return pids
    for entry in entries:
        if not entry.isdigit():
            continue
        try:
            with open(f"/proc/{entry}/comm", encoding="utf-8") as handle:
                comm = handle.read().strip()
        except OSError:
            continue
        if comm in SESSION_PROCESSES:
            pids.append(int(entry))
    pids.sort()
    return pids


def session_config_home(home=None):
    """(path, source) for the config root the user's desktop session reads."""
    home = home or real_home()

    usable = _usable(os.environ.get("XDG_CONFIG_HOME"), home)
    if usable:
        return usable, "$XDG_CONFIG_HOME"

    for pid in _session_pids():
        if _proc_environ(pid, "HOME") != home:
            continue  # a compositor somebody started inside a sandbox
        usable = _usable(_proc_environ(pid, "XDG_CONFIG_HOME"), home)
        comm = "session"
        try:
            with open(f"/proc/{pid}/comm", encoding="utf-8") as handle:
                comm = handle.read().strip() or comm
        except OSError:
            pass
        # A compositor that does not usefully set it is telling us the session
        # uses the default. Either way, stop at the first real session: a second
        # one would be a different answer for the same question.
        if usable:
            return usable, f"the {comm} session (pid {pid})"
        return os.path.join(home, ".config"), \
            f"XDG default ({comm} pid {pid} does not set XDG_CONFIG_HOME usefully)"

    return os.path.join(home, ".config"), "XDG default (no session found)"


def resolve():
    """(config dir, source) — the app's own config root, and where it came from."""
    override = os.environ.get(OVERRIDE_ENV)
    if override:
        return override, f"${OVERRIDE_ENV}"
    base, source = session_config_home()
    return os.path.join(base, APP), source


def config_dir():
    return resolve()[0]


def legacy_config_dir():
    """Where every version before this one kept its config, unconditionally."""
    return os.path.join(real_home(), ".config", APP)


def autostart_dir():
    """$XDG_CONFIG_HOME/autostart, where the session's autostart helper looks.

    This is the same bug as the config root and it was the same hardcoded
    `~/.config`: an autostart entry written to a root the session does not read
    is an app that never starts at login, which is JAN-78 again.

    Deliberately *not* affected by $SHAKEFREE_MOUSE_CONFIG_DIR. That override
    exists so a test or a benchmark can use a throwaway config root, and an
    autostart entry in a throwaway tree is not a thing — it only means anything
    in the real session, or nowhere.
    """
    return os.path.join(session_config_home()[0], "autostart")


def is_override():
    return bool(os.environ.get(OVERRIDE_ENV))


def migrate():
    """Move the config dir out of ~/.config into the session's root, once.

    Returns a list of human-readable notes (empty when there was nothing to do).

    Never migrates when $SHAKEFREE_MOUSE_CONFIG_DIR is set. The override points
    at throwaway trees (the bench harness, `make check`, the tests), and moving
    Jan's live config into one of those would destroy it on cleanup. It is also
    the only way the resolved root can be outside the home at all, so this guard
    is what keeps the move inside it.
    """
    if is_override():
        return []
    return migrate_between(legacy_config_dir(), config_dir())


def migrate_between(old, new):
    """The move itself, with both ends named. Called by `migrate` with the real
    roots, and by `tests/test_paths.py` with throwaway ones.

    `config.json`, `gui.json` and `pid` must arrive together: a window in which
    the tuning is in one root and the pidfile in the other is a window in which
    two daemons each think they are the only one. So the move is a single
    `rename(2)` of the directory, which is atomic and takes the contents with
    it. Two processes racing to migrate is therefore safe — one wins and the
    other finds nothing left to move.
    """
    notes = []

    if os.path.abspath(old) == os.path.abspath(new):
        return notes
    if not os.path.lexists(old):
        return notes

    def same(a, b):
        return os.path.realpath(a) == os.path.realpath(b)

    # Jan's stopgap for this bug is a symlink between the two roots. Replacing
    # it with the real directory is the point of the migration, so a symlinked
    # path on either side is not "already done".
    if os.path.islink(old) and os.path.lexists(new) and same(old, new):
        target = os.path.realpath(new)
        try:
            os.unlink(old)
        except OSError:
            return notes
        return [f"removed the stopgap symlink {old} -> {target}"]

    if os.path.islink(new):
        target = os.path.realpath(new)
        if same(new, old):
            try: os.unlink(new)
            except OSError: pass
            notes.append(f"removed the stopgap symlink {new} -> {target}")
        else:
            return [f"{new} is a symlink to {target} — leaving it alone"]

    if os.path.lexists(new):
        try:
            os.rmdir(new)           # only succeeds on an empty directory
        except OSError:
            return notes + [f"kept the config already in {new} ({old} left in place)"]

    # A failure here is reported, not raised. It cannot realistically happen —
    # one rename(2), same filesystem, both ends owned by the user — and a daemon
    # that aborts at login leaves a user with a hand tremor without a tremor
    # filter, which is a worse answer than a loud line in the log.
    try:
        os.makedirs(os.path.dirname(new), exist_ok=True)
        os.rename(old, new)
    except OSError as ex:
        return notes + [f"could NOT move {old} -> {new}: {ex}"]
    return notes + [f"moved your settings: {old} -> {new}"]

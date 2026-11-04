#!/usr/bin/env python3
"""
JAN-84: tests for the config-root resolver and the one-time migration.

Plain python3, no test framework — same idiom as tests/test_derive.py and the
rust/bench/ scripts. Run directly or via `make test`. Exits non-zero if anything
fails.

Four groups, in order of how much they would hurt if they broke:

  1. **Python/Rust parity.** The claim that matters. `src/shakefree_paths.py`
     and `rust/src/paths.rs` are two implementations of one rule, and the rule
     decides where `pid` lives. If they ever disagree the single-instance guard
     stops guarding and both daemons grab the mouse, each emitting a virtual one
     — a pointer that moves twice as far as the hand does (rust/README.md). So
     both daemons are asked for their answer (`--config-dir`) under the same
     environments and compared byte for byte, including the edges where the
     obvious spelling in each language diverges: a trailing slash, a `//`, a
     `..`, the home itself.

  2. **The shared pidfile, end to end.** Parity of the resolved string is
     necessary but it is not the claim; the claim is that one daemon bows out to
     the other. A live process whose cmdline names the daemon is planted in a
     throwaway config root, and *both* daemons must then refuse to start. No
     mouse and no /dev/uinput needed, so this runs in `make test` rather than
     only in rust/bench/realdev_check.py.

  3. **The real-home guard.** An agent run exports HOME and XDG_CONFIG_HOME into
     a /tmp sandbox that is deleted when the run ends. A daemon that believed it
     would write its pidfile where nothing else looks, so it would not bow out,
     and the sandbox would take Jan's tuning with it. Candidates outside the
     passwd home must be refused.

  4. **Migration.** `config.json`, `gui.json` and `pid` move together or not at
     all, including over Jan's stopgap symlink between the two roots.
"""
import importlib.machinery, importlib.util, json, os, shutil, subprocess, sys, tempfile, time

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY_DAEMON = os.path.join(REPO, "src", "shakefree-mouse-daemon")
RS_DAEMON = os.path.join(REPO, "rust", "target", "release", "shakefree-mouse-daemon-rs")
MODULE = os.path.join(REPO, "src", "shakefree_paths.py")

spec = importlib.util.spec_from_loader(
    "shakefree_paths", importlib.machinery.SourceFileLoader("shakefree_paths", MODULE))
paths = importlib.util.module_from_spec(spec)
spec.loader.exec_module(paths)

failures = []
skipped = []


def check(cond, what):
    if cond:
        print(f"  ok   {what}")
    else:
        print(f"  FAIL {what}")
        failures.append(what)


def resolved(env, binary):
    """What `binary` says its config root is, under `env`."""
    cmd = [binary] if binary == RS_DAEMON else [sys.executable, binary]
    r = subprocess.run(cmd + ["--config-dir"], env=env, capture_output=True,
                       text=True, timeout=30)
    if r.returncode != 0:
        return f"<rc={r.returncode}: {r.stderr.strip()}>"
    return r.stdout.strip()


# --------------------------------------------------------------------------- #
# 1. the two implementations agree
# --------------------------------------------------------------------------- #

HOME = paths.real_home()

#: (label, environment overlay). A value of None removes the variable.
#: These are not arbitrary: each one is a way the two languages' natural
#: spelling of "is this path inside the home" could disagree.
MATRIX = [
    ("inherited environment",        {}),
    ("session root",                 {"XDG_CONFIG_HOME": f"{HOME}/.config-ii"}),
    ("plain .config",                {"XDG_CONFIG_HOME": f"{HOME}/.config"}),
    ("XDG_CONFIG_HOME unset",        {"XDG_CONFIG_HOME": None}),
    ("XDG_CONFIG_HOME empty",        {"XDG_CONFIG_HOME": ""}),
    ("agent sandbox",                {"XDG_CONFIG_HOME": "/tmp/sandbox/config"}),
    ("agent sandbox, HOME too",      {"HOME": "/tmp/sandbox",
                                      "XDG_CONFIG_HOME": "/tmp/sandbox/config"}),
    ("HOME lies, XDG unset",         {"HOME": "/tmp/sandbox", "XDG_CONFIG_HOME": None}),
    ("escape with ..",               {"XDG_CONFIG_HOME": f"{HOME}/../root/x"}),
    ("trailing slash",               {"XDG_CONFIG_HOME": f"{HOME}/.config-ii/"}),
    ("doubled separators",           {"XDG_CONFIG_HOME": f"/{HOME}//.config-ii"}),
    ("a . component",                {"XDG_CONFIG_HOME": f"{HOME}/./.config-ii"}),
    ("the home itself",              {"XDG_CONFIG_HOME": HOME}),
    ("the home with a slash",        {"XDG_CONFIG_HOME": f"{HOME}/"}),
    ("a relative path",              {"XDG_CONFIG_HOME": "relative/path"}),
    ("a sibling of the home",        {"XDG_CONFIG_HOME": f"{HOME}-evil/config"}),
    ("the override",                 {paths.OVERRIDE_ENV: "/tmp/throwaway/root"}),
    ("the override beats XDG",       {paths.OVERRIDE_ENV: "/tmp/throwaway/root",
                                      "XDG_CONFIG_HOME": f"{HOME}/.config-ii"}),
    ("an empty override is no override", {paths.OVERRIDE_ENV: ""}),
]


def overlay(over):
    env = dict(os.environ)
    for key, value in over.items():
        if value is None:
            env.pop(key, None)
        else:
            env[key] = value
    return env


print("Python and Rust resolve the same config root")
if not os.path.exists(RS_DAEMON):
    msg = f"Rust/Python parity (no {os.path.relpath(RS_DAEMON, REPO)}; run `cargo build --release`)"
    print(f"  SKIP {msg}")
    skipped.append(msg)
else:
    for label, over in MATRIX:
        env = overlay(over)
        py, rs = resolved(env, PY_DAEMON), resolved(env, RS_DAEMON)
        check(py == rs and not py.startswith("<"), f"{label}: both say {py or '<nothing>'}")

print("\nthe resolver's answers are the intended ones")
for label, over, want in [
    ("an agent sandbox is refused",  {"XDG_CONFIG_HOME": "/tmp/sandbox/config"}, None),
    ("the home itself is refused",   {"XDG_CONFIG_HOME": HOME},                 None),
    ("a .. is refused",              {"XDG_CONFIG_HOME": f"{HOME}/../root/x"},  None),
    ("a sibling of the home is refused", {"XDG_CONFIG_HOME": f"{HOME}-evil/x"}, None),
    ("a real root inside the home is honoured",
     {"XDG_CONFIG_HOME": f"{HOME}/.config-xyz"}, f"{HOME}/.config-xyz/shakefree-mouse"),
    ("the override is honoured verbatim, outside the home",
     {paths.OVERRIDE_ENV: "/tmp/throwaway/root"}, "/tmp/throwaway/root"),
]:
    got = resolved(overlay(over), PY_DAEMON)
    if want is None:
        # Refused means the root is not derived from that candidate at all.
        # Anything else will do — on this machine that is the session's root or
        # the XDG default — so the assertion names only what must not happen.
        refused = os.path.join(over.get("XDG_CONFIG_HOME", ""), paths.APP)
        check(got != "" and got != refused, f"{label} (got {got}, not {refused})")
    else:
        check(got == want, f"{label} -> {got}")


# --------------------------------------------------------------------------- #
# 2. the shared pidfile, end to end
# --------------------------------------------------------------------------- #
#
# A daemon that is "already running" is detected by pid + a /proc cmdline that
# names shakefree-mouse-daemon. Both of those are reproducible without a mouse:
# run /bin/sleep under a name that contains the needle, and plant its pid.

print("\nboth daemons bow out to one pidfile")
sandbox = tempfile.mkdtemp(prefix="sfm-pidfile-")
decoy = None
try:
    bindir = os.path.join(sandbox, "bin")
    os.makedirs(bindir)
    # A copy, not a symlink: /proc/<pid>/cmdline is argv[0] as given, and a
    # symlink would work too, but a copy cannot be confused for the real binary.
    fake = os.path.join(bindir, "shakefree-mouse-daemon-decoy")
    shutil.copy(shutil.which("sleep"), fake)
    decoy = subprocess.Popen([fake, "30"])
    confdir = os.path.join(sandbox, "config")
    os.makedirs(confdir)
    with open(os.path.join(confdir, "pid"), "w") as handle:
        handle.write(str(decoy.pid))
    # The config names a device that does not exist, so even if the guard failed
    # the daemon would stop at find_mouse rather than grab Jan's real mouse.
    with open(os.path.join(confdir, "config.json"), "w") as handle:
        json.dump({"device": "/dev/input/by-id/sfm-test-does-not-exist"}, handle)

    env = overlay({paths.OVERRIDE_ENV: confdir})
    time.sleep(0.2)
    check(os.path.exists(f"/proc/{decoy.pid}"), f"the decoy daemon is live (pid {decoy.pid})")

    for name, binary in (("Python", PY_DAEMON), ("Rust", RS_DAEMON)):
        if binary == RS_DAEMON and not os.path.exists(RS_DAEMON):
            msg = f"{name} daemon bows out to the pidfile (not built)"
            print(f"  SKIP {msg}")
            skipped.append(msg)
            continue
        cmd = [binary] if binary == RS_DAEMON else [sys.executable, binary]
        r = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=30)
        check(f"already running (pid {decoy.pid})" in r.stderr and r.returncode == 0,
              f"the {name} daemon bows out, naming pid {decoy.pid} "
              f"({r.stderr.strip().splitlines()[-1] if r.stderr.strip() else f'rc={r.returncode}'})")

    # ...and it is the *resolved* root they read it from. The pid above is proof
    # enough on its own — it is a value that exists nowhere but in that one file,
    # so a daemon that reported it read that file — and this pins the other half
    # of the chain: both agree on which directory that was.
    #
    # Deliberately NOT tested by removing the pidfile and expecting them to
    # start: `find_mouse` falls back to auto-detect when the configured device is
    # missing, so a daemon that got past the guard would grab Jan's real mouse.
    for name, binary in (("Python", PY_DAEMON), ("Rust", RS_DAEMON)):
        if binary == RS_DAEMON and not os.path.exists(RS_DAEMON):
            continue
        check(resolved(env, binary) == confdir,
              f"the {name} daemon names {confdir} as the root it read that from")
finally:
    if decoy is not None:
        decoy.kill()
        decoy.wait()
    shutil.rmtree(sandbox, ignore_errors=True)


# --------------------------------------------------------------------------- #
# 3. the real-home guard, in the module itself
# --------------------------------------------------------------------------- #

print("\nthe real-home guard")
for candidate, home, want in [
    ("/home/jan/.config-ii", "/home/jan", "/home/jan/.config-ii"),
    ("/home/jan/.config-ii/", "/home/jan", "/home/jan/.config-ii"),
    ("//home/jan//.config-ii", "/home/jan", "/home/jan/.config-ii"),
    ("/home/jan/./.config-ii", "/home/jan", "/home/jan/.config-ii"),
    ("/home/jan/a/b/c", "/home/jan", "/home/jan/a/b/c"),
    ("/home/jan", "/home/jan", None),            # the home itself
    ("/home/jan/", "/home/jan", None),
    ("/home/janet/.config", "/home/jan", None),  # a sibling, not a child
    ("/home/jan/../root/x", "/home/jan", None),  # an escape
    ("/tmp/paperclip-ai-xyz/config", "/home/jan", None),  # the agent sandbox
    ("relative/path", "/home/jan", None),
    ("", "/home/jan", None),
    (None, "/home/jan", None),
]:
    got = paths._usable(candidate, home)
    check(got == want, f"_usable({candidate!r}, {home!r}) -> {got!r}")

check(paths.real_home() == os.path.expanduser("~" + os.environ.get("USER", "")) or
      os.path.isdir(paths.real_home()),
      f"real_home() is a real directory ({paths.real_home()})")
check(not paths.real_home().startswith("/tmp/"),
      f"real_home() ignores the agent sandbox in $HOME ({paths.real_home()})")


# --------------------------------------------------------------------------- #
# 4. migration moves everything, or nothing
# --------------------------------------------------------------------------- #

print("\nmigration")


def tree(root, files=("config.json", "gui.json", "pid")):
    os.makedirs(root, exist_ok=True)
    for name in files:
        with open(os.path.join(root, name), "w") as handle:
            handle.write(name)
    return root


def contents(root):
    return sorted(os.listdir(root)) if os.path.isdir(root) else None


work = tempfile.mkdtemp(prefix="sfm-migrate-")
try:
    # the ordinary case: nothing in the new root yet
    old, new = tree(f"{work}/a/old"), f"{work}/a/new/shakefree-mouse"
    notes = paths.migrate_between(old, new)
    check(contents(new) == ["config.json", "gui.json", "pid"] and not os.path.exists(old),
          f"all three files move together ({'; '.join(notes)})")

    # idempotent: a second run has nothing to do
    check(paths.migrate_between(old, new) == [], "running it again is a no-op")

    # the new root already has config: it is the user's, leave both alone
    old, new = tree(f"{work}/b/old"), tree(f"{work}/b/new/shakefree-mouse", ("config.json",))
    notes = paths.migrate_between(old, new)
    check(contents(new) == ["config.json"] and contents(old) == ["config.json", "gui.json", "pid"]
          and any("kept the config" in n for n in notes),
          f"config already in the new root wins ({'; '.join(notes)})")

    # an empty new root is not config, it is a directory somebody made
    old = tree(f"{work}/c/old")
    new = f"{work}/c/new/shakefree-mouse"
    os.makedirs(new)
    paths.migrate_between(old, new)
    check(contents(new) == ["config.json", "gui.json", "pid"], "an empty new root is replaced")

    # Jan's stopgap: the new root is a symlink to the old one. Replacing it with
    # the real directory is the point of the migration.
    old = tree(f"{work}/d/old")
    os.makedirs(f"{work}/d/new")
    new = f"{work}/d/new/shakefree-mouse"
    os.symlink(old, new)
    notes = paths.migrate_between(old, new)
    check(not os.path.islink(new) and contents(new) == ["config.json", "gui.json", "pid"]
          and not os.path.exists(old),
          f"the stopgap symlink is replaced by the real directory ({'; '.join(notes)})")

    # the stopgap the other way round: the old path is a link to the new root
    new = tree(f"{work}/e/new/shakefree-mouse")
    old = f"{work}/e/old"
    os.symlink(new, old)
    notes = paths.migrate_between(old, new)
    check(not os.path.lexists(old) and contents(new) == ["config.json", "gui.json", "pid"],
          f"a link from the old path to the new root is just removed ({'; '.join(notes)})")

    # a symlink at the new root pointing somewhere else entirely is the user's
    new = f"{work}/f/new/shakefree-mouse"
    os.makedirs(f"{work}/f/new")
    elsewhere = tree(f"{work}/f/elsewhere")
    os.symlink(elsewhere, new)
    old = tree(f"{work}/f/old")
    notes = paths.migrate_between(old, new)
    check(os.path.islink(new) and contents(old) == ["config.json", "gui.json", "pid"]
          and any("leaving it alone" in n for n in notes),
          f"an unrelated symlink at the new root is left alone ({'; '.join(notes)})")

    # nothing to migrate
    check(paths.migrate_between(f"{work}/g/missing", f"{work}/g/new") == [],
          "no old config means nothing to do")
    old = tree(f"{work}/h/same")
    check(paths.migrate_between(old, old) == [] and contents(old) == ["config.json", "gui.json", "pid"],
          "old and new being the same path is a no-op")
finally:
    shutil.rmtree(work, ignore_errors=True)

# The override must disable migration outright: it points at throwaway trees,
# and moving the live config into one would destroy it on cleanup.
print("\nthe override never migrates")
guard = tempfile.mkdtemp(prefix="sfm-guard-")
try:
    saved = os.environ.get(paths.OVERRIDE_ENV)
    os.environ[paths.OVERRIDE_ENV] = os.path.join(guard, "root")
    check(paths.migrate() == [], "migrate() does nothing while the override is set")
    if saved is None:
        del os.environ[paths.OVERRIDE_ENV]
    else:
        os.environ[paths.OVERRIDE_ENV] = saved
finally:
    shutil.rmtree(guard, ignore_errors=True)


print()
if skipped:
    print(f"SKIPPED: {len(skipped)}")
    for item in skipped:
        print(f"  - {item}")
if failures:
    print(f"FAILURES: {', '.join(failures)}")
    sys.exit(1)
print("ALL CHECKS PASSED")

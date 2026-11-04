#!/usr/bin/env python3
"""
JAN-65: integration check of the Rust daemon against the *real* mouse.

The bench harness runs against a synthetic source device. This script covers what
that cannot: the production launch path (no CLI args -> real config.json -> the
`device` by-id symlink), the real capability set, live signal handling, clean
ungrab on exit, and the shared-pidfile single-instance guard across the two
implementations.

WARNING: this briefly *grabs the real mouse* (a few seconds). The pointer keeps
working -- filtered, which is the daemon's job -- and the grab is released by the
kernel on process exit regardless of how the daemon ends. The real pidfile is
saved and restored.

Usage: realdev_check.py
"""
import os, pwd, shutil, signal, subprocess, sys, time
import evdev
from evdev import InputDevice

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
RS = f"{REPO}/rust/target/release/shakefree-mouse-daemon-rs"
PY = [sys.executable, f"{REPO}/src/shakefree-mouse-daemon"]

# Where the config really is. Since JAN-84 both daemons resolve their root from
# the desktop session's own XDG_CONFIG_HOME rather than from `~`, so this check
# cannot compute the path itself -- a second implementation of that rule is
# exactly how the two daemons would come to disagree about the pidfile. It asks
# the daemon instead, which is also the thing being checked: if the two
# implementations resolved differently, the mismatch assertion below fails.
#
# $HOME is still pinned to the passwd home. Agent sandboxes and systemd units do
# not always set it to the login home, and the resolver's fallback path reads the
# compositor's HOME to decide whether it is looking at the real session.
HOME = pwd.getpwuid(os.getuid()).pw_dir
ENV = dict(os.environ, HOME=HOME)
ENV.pop("SHAKEFREE_MOUSE_CONFIG_DIR", None)   # this check is the production path


def config_dir(cmd):
    """What `cmd` says its config root is."""
    r = subprocess.run(cmd + ["--config-dir"], env=ENV, capture_output=True,
                       text=True, timeout=30)
    if r.returncode != 0:
        sys.exit(f"{cmd[-1]} --config-dir failed: {r.stderr.strip()}")
    return r.stdout.strip()


CONFDIR = config_dir([RS])
PIDFILE = f"{CONFDIR}/pid"
VIRT_NAME = "shakefree-mouse virtual mouse"

fails = []


def check(name, ok, detail=""):
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f" -- {detail}" if detail else ""))
    if not ok:
        fails.append(name)


def find_virt(before):
    for p in set(evdev.list_devices()) - before:
        try:
            d = InputDevice(p)
        except Exception:
            continue
        if d.name == VIRT_NAME:
            return d
        d.close()
    return None


def main():
    # The claim the shared pidfile rests on: both implementations resolve the
    # same root. Checked first, because every assertion below about one daemon
    # bowing out to the other is meaningless if they are reading two files.
    py_dir = config_dir(PY)
    check("both daemons resolve the same config root", py_dir == CONFDIR,
          CONFDIR if py_dir == CONFDIR else f"rust={CONFDIR} python={py_dir}")
    if py_dir != CONFDIR:
        print("\nrefusing to go on: the two daemons would each own a virtual mouse")
        return 1
    check("the config root is the one the session reads",
          os.path.exists(f"{CONFDIR}/config.json"), f"{CONFDIR}/config.json")

    saved = None
    if os.path.exists(PIDFILE):
        saved = open(PIDFILE).read()
        shutil.copy(PIDFILE, PIDFILE + ".jan65-bak")

    before = set(evdev.list_devices())
    print("launching the Rust daemon exactly as production does (no arguments)")
    proc = subprocess.Popen([RS], env=ENV, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True, bufsize=1)
    time.sleep(1.2)

    check("daemon still running", proc.poll() is None,
          f"exit={proc.poll()}")

    virt = find_virt(before)
    check("virtual device created", virt is not None,
          virt.path if virt else "not found")
    if virt:
        caps = virt.capabilities()
        rel = caps.get(evdev.ecodes.EV_REL, [])
        keys = caps.get(evdev.ecodes.EV_KEY, [])
        real = InputDevice("/dev/input/event4")
        rcaps = real.capabilities()
        real.close()
        check("REL axes cloned from the real mouse",
              set(rcaps.get(evdev.ecodes.EV_REL, [])) <= set(rel),
              f"virtual={sorted(rel)}")
        check("buttons cloned from the real mouse",
              set(rcaps.get(evdev.ecodes.EV_KEY, [])) <= set(keys),
              f"{len(keys)} keys")
        virt.close()

    check("pidfile written with our pid",
          os.path.exists(PIDFILE) and open(PIDFILE).read().strip() == str(proc.pid),
          open(PIDFILE).read().strip() if os.path.exists(PIDFILE) else "missing")

    # single-instance guard, both directions
    r = subprocess.run([RS], env=ENV, capture_output=True, text=True, timeout=10)
    check("second Rust instance bows out", "already running" in r.stderr and r.returncode == 0,
          r.stderr.strip().splitlines()[-1] if r.stderr.strip() else f"rc={r.returncode}")
    r = subprocess.run(PY, env=ENV, capture_output=True, text=True, timeout=10)
    check("Python instance bows out to the Rust one (shared pidfile)",
          "already running" in r.stderr and r.returncode == 0,
          r.stderr.strip().splitlines()[-1] if r.stderr.strip() else f"rc={r.returncode}")

    # live signals
    proc.send_signal(signal.SIGHUP)
    time.sleep(0.4)
    proc.send_signal(signal.SIGUSR1)
    time.sleep(0.3)
    proc.send_signal(signal.SIGUSR1)
    time.sleep(0.4)
    proc.terminate()
    try:
        proc.wait(timeout=4)
    except subprocess.TimeoutExpired:
        proc.kill()
    _, err = proc.communicate()

    print("\n--- daemon stderr ---")
    print(err.rstrip())
    print("---------------------\n")

    check("named the real mouse as its source",
          "Compx 2.4G Receiver Mouse" in err, "")
    check("used the by-id path from config.json",
          "usb-Compx_2.4G_Receiver-if01-event-mouse" in err, "")
    check("grabbed the mouse", "mouse grabbed" in err, "")
    check("SIGHUP reloaded", "reloaded" in err and "mincutoff" in err, "")
    check("SIGUSR1 toggled bypass and back",
          "BYPASS" in err and "FILTERING" in err, "")
    check("exited on SIGTERM", proc.returncode in (0, -signal.SIGTERM),
          f"rc={proc.returncode}")

    # grab released?
    time.sleep(0.3)
    try:
        d = InputDevice("/dev/input/event4")
        d.grab()
        d.ungrab()
        d.close()
        check("real mouse grabbable again (grab was released)", True)
    except Exception as ex:
        check("real mouse grabbable again (grab was released)", False, str(ex))

    check("virtual device gone after exit", find_virt(before) is None)

    if saved is not None:
        open(PIDFILE, "w").write(saved)
        os.remove(PIDFILE + ".jan65-bak")
        print("restored the original pidfile")

    print(f"\n{'ALL CHECKS PASSED' if not fails else 'FAILURES: ' + ', '.join(fails)}")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())

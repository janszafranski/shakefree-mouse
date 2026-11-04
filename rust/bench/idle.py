#!/usr/bin/env python3
"""
JAN-65: idle-cost measurement at nanosecond resolution.

/proc/<pid>/stat reports CPU in clock ticks (10 ms here), which is too coarse --
both daemons showed a flat 0.000 s over 30 s. /proc/<pid>/schedstat field 0 is
sum_exec_runtime in nanoseconds, which resolves the real difference.

An idle daemon is blocked in read(2) on its source device, so the number that
matters is "what does it cost to sit there attached and grabbing", including the
interpreter's own background work. Context switches are reported too: a daemon
that wakes up for no reason shows up there.

Usage: idle.py <seconds>
"""
import os, subprocess, sys, time
import evdev
from evdev import InputDevice, UInput
from evdev import ecodes as e

REAL_MOUSE = "/dev/input/event4"
VIRT_NAME = "shakefree-mouse virtual mouse"
REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
DAEMONS = {
    "py": [sys.executable, f"{REPO}/src/shakefree-mouse-daemon"],
    "rs": [f"{REPO}/rust/target/release/shakefree-mouse-daemon-rs"],
}


def schedstat(pid):
    """(sum_exec_runtime_ns, run_delay_ns, timeslices)"""
    with open(f"/proc/{pid}/schedstat") as f:
        a, b, c = f.read().split()
    return int(a), int(b), int(c)


def ctxt(pid):
    v = {}
    with open(f"/proc/{pid}/status") as f:
        for line in f:
            if line.startswith(("voluntary_ctxt_switches:", "nonvoluntary_ctxt_switches:")):
                k, n = line.split()
                v[k.rstrip(":")] = int(n)
    return v


def rss_kb(pid):
    with open(f"/proc/{pid}/status") as f:
        for line in f:
            if line.startswith("VmRSS:"):
                return int(line.split()[1])
    return 0


def main():
    secs = float(sys.argv[1]) if len(sys.argv) > 1 else 60.0
    home = os.environ["BENCH_HOME"]

    src = InputDevice(REAL_MOUSE)
    caps = src.capabilities()
    out = {k: list(v) for k, v in caps.items() if k in (e.EV_REL, e.EV_KEY)}
    info = src.info
    src.close()

    rows = []
    for which in ("py", "rs"):
        ui = UInput(out, name="shakefree-bench source mouse", vendor=info.vendor,
                    product=info.product, version=info.version)
        before = set(evdev.list_devices())
        proc = subprocess.Popen(DAEMONS[which] + ["--device", ui.device.path],
                                # HOME alone no longer redirects the config: since
                                # JAN-84 both daemons resolve their root from the
                                # session, via the passwd home. See bench.bench_env.
                                env=dict(os.environ, HOME=home,
                                         SHAKEFREE_MOUSE_CONFIG_DIR=os.path.join(
                                             home, ".config", "shakefree-mouse")),
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        # wait for the virtual device, then grab it so nothing reaches the desktop
        virt = None
        end = time.monotonic() + 6
        while time.monotonic() < end and virt is None:
            for p in set(evdev.list_devices()) - before - {ui.device.path}:
                try:
                    d = InputDevice(p)
                except Exception:
                    continue
                if d.name == VIRT_NAME:
                    virt = d
                    break
                d.close()
            time.sleep(0.05)
        if virt is None:
            proc.kill(); ui.close()
            raise RuntimeError(f"{which}: virtual device never appeared")
        virt.grab()

        time.sleep(1.0)                     # let startup settle out of the window
        s0, d0, _ = schedstat(proc.pid)
        c0 = ctxt(proc.pid)
        t0 = time.monotonic()
        time.sleep(secs)
        s1, d1, _ = schedstat(proc.pid)
        c1 = ctxt(proc.pid)
        wall = time.monotonic() - t0
        rss = rss_kb(proc.pid)

        virt.ungrab(); virt.close()
        proc.terminate()
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            proc.kill()
        ui.close()

        cpu_ms = (s1 - s0) / 1e6
        rows.append((which, cpu_ms, wall, cpu_ms / (wall * 1000) * 100,
                     c1["voluntary_ctxt_switches"] - c0["voluntary_ctxt_switches"],
                     c1["nonvoluntary_ctxt_switches"] - c0["nonvoluntary_ctxt_switches"],
                     rss))

    print(f"{'run':<5}{'cpu over window':>20}{'% of one core':>16}"
          f"{'vol ctxsw':>11}{'nonvol':>8}{'RSS':>10}")
    for (which, cpu_ms, wall, pct, vol, nonvol, rss) in rows:
        print(f"{which:<5}{cpu_ms:>13.3f} ms/{wall:>4.0f}s{pct:>15.5f}%"
              f"{vol:>11}{nonvol:>8}{rss / 1024:>8.1f}MB")


if __name__ == "__main__":
    main()

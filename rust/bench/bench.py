#!/usr/bin/env python3
"""
JAN-65 differential + latency harness for shakefree-mouse-daemon (Python vs Rust).

Why a synthetic source device instead of driving Jan's hand:
  * per-event latency needs a known injection timestamp, which you cannot get from
    a human moving a mouse;
  * the daemon *grabs* its source and emits a virtual mouse, so benchmarking on the
    live mouse would hijack the pointer for the duration of the run.

So: clone the capability set *and report rate of Jan's real mouse* (Compx 2.4G
Receiver Mouse, /dev/input/event4, USB bInterval=2ms => 500 Hz) onto a uinput
source device, grab the daemon's virtual output device so nothing reaches the
compositor, and replay an identical deterministic trace into both daemons.

Latency is measured kernel-stamp to kernel-stamp:
    CLOCK_REALTIME just before our write(2) of the source report
 -> the kernel timestamp on the daemon's output SYN_REPORT
which covers read + filter + write and excludes this script's own read wakeup.

Usage: bench.py <py|rs> <out.json>
"""
import json, os, select, statistics, subprocess, sys, threading, time
import evdev
from evdev import ecodes as e, InputDevice, UInput

REAL_MOUSE = "/dev/input/event4"
VIRT_NAME = "shakefree-mouse virtual mouse"
RATE_HZ = 500.0                     # Jan's mouse: USB bInterval=2ms
PERIOD = 1.0 / RATE_HZ
REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

DAEMONS = {
    "py": [sys.executable, f"{REPO}/src/shakefree-mouse-daemon"],
    "rs": [f"{REPO}/rust/target/release/shakefree-mouse-daemon-rs"],
}


def log(*a):
    print("[bench]", *a, file=sys.stderr, flush=True)


def bench_env(home):
    """The daemons' environment, pointed at $BENCH_HOME's config tree.

    Overriding $HOME is no longer enough to redirect the config: since JAN-84
    both daemons resolve their root from the *session's* XDG_CONFIG_HOME via the
    passwd home, precisely so that an agent sandbox's $HOME cannot send the
    pidfile somewhere nothing else looks. $SHAKEFREE_MOUSE_CONFIG_DIR is the one
    explicit way to say it on purpose, and it is what keeps a bench run out of
    Jan's live config.json and pidfile.

    $HOME is still set, so the $BENCH_HOME layout in README.md is unchanged.
    """
    return dict(
        os.environ,
        HOME=home,
        SHAKEFREE_MOUSE_CONFIG_DIR=os.path.join(home, ".config", "shakefree-mouse"),
    )


# ----------------------------------------------------------------- trace

def build_latency_trace():
    """Trace for the latency measurement: every report carries motion large enough
    that the filtered integer position always changes, so each input report yields
    exactly one output report and report N can be paired with injection N.

    The varied parity trace cannot be used for latency: heavy smoothing often
    rounds to no integer change, and debounce swallows chatter outright, so the
    daemon emits a bare SYN which the kernel then suppresses -- the two streams
    are not 1:1. Speed is swept 4..40 counts/report so this is not a single
    operating point of the adaptive filter.
    """
    import math
    tr = []
    for i in range(int(4.0 * RATE_HZ)):
        t = i * PERIOD
        speed = 22.0 + 18.0 * math.sin(2 * math.pi * 0.25 * t)   # 4..40 counts
        ang = 0.7 * math.sin(2 * math.pi * 0.11 * t)
        dx = int(round(speed * math.cos(ang)))
        dy = int(round(speed * math.sin(ang)))
        tr.append((dx or 1, dy or 1, 0, []))
    return tr


def build_parity_trace():
    """Deterministic event trace: list of (rel_x, rel_y, wheel, btn_events).

    Phase 1  tremor-only near-still motion -- the case the filter exists for.
    Phase 2  deliberate fast flicks -- the case that must stay responsive.
    Phase 3  clicks, including re-fires inside the 90 ms debounce window.
    Phase 4  scroll wheel -- the pass-through path.
    """
    import math, random
    rnd = random.Random(20260065)
    tr = []

    # Phase 1: 2 s of 9 Hz tremor, amplitude ~2 counts, plus slow drift.
    for i in range(int(2.0 * RATE_HZ)):
        t = i * PERIOD
        tremor_x = 2.0 * math.sin(2 * math.pi * 9.0 * t)
        tremor_y = 1.6 * math.sin(2 * math.pi * 11.0 * t + 1.1)
        dx = int(round(tremor_x + 0.15 * math.sin(2 * math.pi * 0.4 * t) + rnd.gauss(0, 0.4)))
        dy = int(round(tremor_y + 0.10 * math.cos(2 * math.pi * 0.3 * t) + rnd.gauss(0, 0.4)))
        tr.append((dx, dy, 0, []))

    # Phase 2: 20 flicks, each ~60 ms of deliberate motion then a pause.
    for k in range(20):
        span = int(0.060 * RATE_HZ)
        peak = 18 + (k % 7) * 6
        ang = rnd.uniform(0, 2 * math.pi)
        for i in range(span):
            w = math.sin(math.pi * i / span)          # smooth accel/decel
            tr.append((int(round(peak * w * math.cos(ang))),
                       int(round(peak * w * math.sin(ang))), 0, []))
        for _ in range(int(0.040 * RATE_HZ)):
            tr.append((0, 0, 0, []))

    # Phase 3: 20 clicks. Every 3rd is a chatter re-fire 20 ms after release,
    # i.e. inside debounce_s, so the debounce + drop_release path is exercised.
    for k in range(20):
        btn = [e.BTN_LEFT, e.BTN_RIGHT, e.BTN_MIDDLE][k % 3]
        tr.append((0, 0, 0, [(btn, 1)]))
        for _ in range(int(0.030 * RATE_HZ)):           # held, with tremor
            tr.append((rnd.choice([-1, 0, 1]), rnd.choice([-1, 0, 1]), 0, []))
        tr.append((0, 0, 0, [(btn, 0)]))
        if k % 3 == 0:
            for _ in range(int(0.020 * RATE_HZ)):
                tr.append((0, 0, 0, []))
            tr.append((0, 0, 0, [(btn, 1)]))            # chatter: must be dropped
            for _ in range(int(0.005 * RATE_HZ)):
                tr.append((0, 0, 0, []))
            tr.append((0, 0, 0, [(btn, 0)]))
        for _ in range(int(0.050 * RATE_HZ)):
            tr.append((0, 0, 0, []))

    # Phase 4: scroll.
    for k in range(40):
        tr.append((0, 0, 1 if k % 2 == 0 else -1, []))
        for _ in range(int(0.020 * RATE_HZ)):
            tr.append((0, 0, 0, []))

    return tr


# ----------------------------------------------------------------- devices

def real_caps():
    """Clone Jan's real mouse capability set so the daemon builds the same
    uinput device it would in production."""
    d = InputDevice(REAL_MOUSE)
    caps = d.capabilities()
    out = {}
    if e.EV_REL in caps:
        out[e.EV_REL] = list(caps[e.EV_REL])
    if e.EV_KEY in caps:
        out[e.EV_KEY] = list(caps[e.EV_KEY])
    info = d.info
    d.close()
    return out, info


def make_source():
    caps, info = real_caps()
    ui = UInput(caps, name="shakefree-bench source mouse",
                vendor=info.vendor, product=info.product, version=info.version)
    path = ui.device.path
    return ui, path


def find_virtual(exclude, timeout=6.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        for p in evdev.list_devices():
            if p in exclude:
                continue
            try:
                d = InputDevice(p)
            except Exception:
                continue
            if d.name == VIRT_NAME:
                return d
            d.close()
        time.sleep(0.05)
    return None


# ----------------------------------------------------------------- run

class Drainer(threading.Thread):
    """Continuously drain the daemon's output so the evdev buffer never overflows."""

    def __init__(self, dev):
        super().__init__(daemon=True)
        self.dev = dev
        self.reports = []       # list of (syn_kernel_ts, [(type,code,value), ...])
        self.pending = []
        self.stop = threading.Event()
        self.dropped = 0

    def run(self):
        os.set_blocking(self.dev.fd, False)
        while not self.stop.is_set():
            r, _, _ = select.select([self.dev.fd], [], [], 0.05)
            if not r:
                continue
            try:
                for ev in self.dev.read():
                    if ev.type == e.EV_SYN:
                        if ev.code == e.SYN_REPORT:
                            self.reports.append((ev.timestamp(), self.pending))
                            self.pending = []
                        elif ev.code == e.SYN_DROPPED:
                            self.dropped += 1
                    else:
                        self.pending.append((ev.type, ev.code, ev.value))
            except (BlockingIOError, OSError):
                pass


def cpu_times(pid):
    """Seconds of CPU, from /proc/<pid>/schedstat field 0 (sum_exec_runtime, ns).

    /proc/<pid>/stat reports utime+stime in clock ticks -- 10 ms here, which is too
    coarse to resolve either the idle cost or a 6000-event burst.
    """
    with open(f"/proc/{pid}/schedstat") as f:
        return int(f.read().split()[0]) / 1e9


def rss_kb(pid):
    with open(f"/proc/{pid}/status") as f:
        for line in f:
            if line.startswith("VmRSS:"):
                return int(line.split()[1])
    return 0


def replay(ui, trace):
    """Pace `trace` into the source device at the real report rate.
    Returns (inject_timestamps, n_events_written)."""
    inject_ts = []
    n_events = 0
    next_t = time.monotonic()
    for (dx, dy, wheel, btns) in trace:
        next_t += PERIOD
        while True:
            slack = next_t - time.monotonic()
            if slack <= 0:
                break
            if slack > 0.0004:
                time.sleep(slack - 0.0003)
        k = 0
        for (btn, val) in btns:
            ui.write(e.EV_KEY, btn, val)
            k += 1
        if dx:
            ui.write(e.EV_REL, e.REL_X, dx)
            k += 1
        if dy:
            ui.write(e.EV_REL, e.REL_Y, dy)
            k += 1
        if wheel:
            ui.write(e.EV_REL, e.REL_WHEEL, wheel)
            k += 1
        if not k:
            # The kernel suppresses an input frame with no events in it, so an
            # all-zero report never reaches the daemon and must not be paired.
            continue
        t_inj = time.clock_gettime(time.CLOCK_REALTIME)
        ui.syn()
        n_events += k + 1
        inject_ts.append(t_inj)
    return inject_ts, n_events


def run_one(which, home, idle_s):
    lat_trace = build_latency_trace()
    par_trace = build_parity_trace()
    ui, src_path = make_source()
    before = set(evdev.list_devices())
    env = bench_env(home)
    env.pop("PYTHONPATH", None)
    cmd = DAEMONS[which] + ["--device", src_path]
    log(f"launching {which}: {' '.join(cmd)}")
    proc = subprocess.Popen(cmd, env=env, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True)

    virt = find_virtual(before | {src_path})
    if virt is None:
        proc.kill()
        ui.close()
        raise RuntimeError(f"{which}: virtual device never appeared; "
                           f"stderr={proc.stderr.read()}")
    # Grab the daemon's output so none of this reaches Jan's compositor.
    virt.grab()
    log(f"{which}: output device {virt.path} grabbed")

    # --- idle CPU: daemon is attached and grabbing, but no events flow.
    time.sleep(0.4)
    idle_cpu0 = cpu_times(proc.pid)
    t0 = time.monotonic()
    time.sleep(idle_s)
    idle_cpu = cpu_times(proc.pid) - idle_cpu0
    idle_wall = time.monotonic() - t0
    idle_rss = rss_kb(proc.pid)

    drain = Drainer(virt)
    drain.start()
    time.sleep(0.2)

    # --- phase A: latency. Every report moves, so output is 1:1 with input.
    lat_cpu0 = cpu_times(proc.pid)
    lat_inject, lat_events = replay(ui, lat_trace)
    time.sleep(0.5)
    lat_cpu = cpu_times(proc.pid) - lat_cpu0
    lat_reports = list(drain.reports)

    # --- phase B: parity. Full varied trace; compared across daemons by content.
    par_cpu0 = cpu_times(proc.pid)
    par_inject, par_events = replay(ui, par_trace)
    time.sleep(0.5)
    par_cpu = cpu_times(proc.pid) - par_cpu0
    par_reports = list(drain.reports)[len(lat_reports):]
    busy_rss = rss_kb(proc.pid)

    drain.stop.set()
    drain.join(timeout=2.0)
    virt.ungrab()
    virt.close()

    proc.terminate()
    try:
        proc.wait(timeout=3)
    except subprocess.TimeoutExpired:
        proc.kill()
    ui.close()
    _, stderr = proc.communicate()

    # Strict pairing; a count mismatch invalidates the latency numbers and is
    # reported rather than papered over with min().
    n = min(len(lat_reports), len(lat_inject))
    lat_us = [(lat_reports[i][0] - lat_inject[i]) * 1e6 for i in range(n)]

    return {
        "which": which,
        "latency": {
            "n_injected_reports": len(lat_inject),
            "n_injected_events": lat_events,
            "n_output_reports": len(lat_reports),
            "paired_1to1": len(lat_reports) == len(lat_inject),
            "us": lat_us,
            "cpu_s": lat_cpu,
        },
        "parity": {
            "n_injected_reports": len(par_inject),
            "n_injected_events": par_events,
            "n_output_reports": len(par_reports),
            "cpu_s": par_cpu,
            "reports": [r[1] for r in par_reports],
        },
        "syn_dropped": drain.dropped,
        "idle_cpu_s": idle_cpu,
        "idle_wall_s": idle_wall,
        "idle_rss_kb": idle_rss,
        "busy_rss_kb": busy_rss,
        "stderr": stderr,
    }


def main():
    which, outpath = sys.argv[1], sys.argv[2]
    home = os.environ["BENCH_HOME"]
    idle_s = float(os.environ.get("BENCH_IDLE_S", "30"))
    log(f"latency trace {len(build_latency_trace())} reports, "
        f"parity trace {len(build_parity_trace())} reports @ {RATE_HZ:.0f} Hz, "
        f"idle window {idle_s:.0f} s")
    res = run_one(which, home, idle_s)
    with open(outpath, "w") as f:
        json.dump(res, f)
    L = res["latency"]
    s = sorted(L["us"])
    log(f"{which}: in {L['n_injected_reports']} reports -> out "
        f"{L['n_output_reports']} (1:1 {L['paired_1to1']})")
    if s:
        log(f"{which}: latency median {statistics.median(s):.0f} us "
            f"p99 {s[int(len(s) * 0.99)]:.0f} us | idle cpu {res['idle_cpu_s']:.3f} s "
            f"/{res['idle_wall_s']:.0f} s | hot cpu {L['cpu_s']:.3f} s "
            f"for {L['n_injected_events']} ev | rss {res['idle_rss_kb']} kB")


if __name__ == "__main__":
    main()

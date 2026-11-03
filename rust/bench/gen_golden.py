#!/usr/bin/env python3
"""
JAN-65: generate exact golden vectors from the *real* Python daemon.

Imports src/shakefree-mouse-daemon as a module and records the output of
`derive()` and `OneEuro.filt()` bit-for-bit (repr() of a float round-trips
exactly). The Rust unit tests in rust/src/main.rs assert equality against these,
which is the part of the port that statistical end-to-end comparison cannot pin
down: the One Euro filter's dt comes from real kernel timestamps, so no two live
runs are identical.

Usage: gen_golden.py > rust/bench/golden.json
"""
import importlib.machinery, importlib.util, json, math, os, sys

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SRC = os.path.join(REPO, "src", "shakefree-mouse-daemon")

spec = importlib.util.spec_from_loader(
    "sfmd", importlib.machinery.SourceFileLoader("sfmd", SRC))
sfmd = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sfmd)

# ---- derive(): sweep the slider plus the out-of-range and y_smooth edges.
CFGS = []
for smooth in (-0.5, 0.0, 0.1, 0.35, 0.55, 0.7, 0.95, 1.0, 2.0):
    for y_smooth in (-1.0, -0.001, 0.0, 0.42, 0.95, 1.5):
        for beta in (-1.0, 0.0, 0.4, 0.5, 3.25):
            CFGS.append({"smooth": smooth, "y_smooth": y_smooth, "beta": beta,
                         "freeze": 30, "debounce": 90, "deadzone": 0.0,
                         "device": ""})
# integer/float coercion edges for freeze/debounce/deadzone
for freeze, debounce, deadzone in ((0, 0, 0.0), (90, 60, 1.5), (-5, -5, -2.0),
                                   (30.9, 90.9, 0.75), (1000, 1000, 12.0)):
    CFGS.append({"smooth": 0.35, "y_smooth": -1.0, "beta": 0.5,
                 "freeze": freeze, "debounce": debounce, "deadzone": deadzone,
                 "device": ""})

derive_cases = []
for cfg in CFGS:
    full = dict(sfmd.DEFAULTS)
    full.update(cfg)
    p = sfmd.derive(full)
    derive_cases.append({
        "cfg": cfg,
        "mincutoff": repr(p["mincutoff"]),
        "mincutoff_y": repr(p["mincutoff_y"]),
        "beta": repr(p["beta"]),
        "dcutoff": repr(p["dcutoff"]),
        "freeze_s": repr(p["freeze_s"]),
        "debounce_s": repr(p["debounce_s"]),
        "dz": repr(p["dz"]),
    })

# ---- OneEuro.filt(): a fixed (x, t) sequence with realistic epoch-scale
# timestamps and the dt jitter a 500 Hz device actually shows, plus the
# dt <= 0 guard and the reset_to path.
def euro_case(mincutoff, beta, dcutoff, ops):
    f = sfmd.OneEuro(mincutoff, beta, dcutoff)
    steps = []
    for op in ops:
        if op[0] == "filt":
            _, x, t = op
            steps.append(["filt", repr(x), repr(t), repr(f.filt(x, t))])
        else:
            _, x, t = op
            f.reset_to(x, t)
            steps.append(["reset_to", repr(x), repr(t), repr(f.x)])
    return {"mincutoff": repr(mincutoff), "beta": repr(beta),
            "dcutoff": repr(dcutoff), "steps": steps}


T0 = 1793729026.892304          # a real CLOCK_REALTIME stamp from this machine
euro_cases = []
for (mc, beta) in ((5.37, 0.5), (0.3, 0.0), (12.3, 3.25), (2.7, 0.4)):
    ops = []
    x = 0.0
    t = T0
    for i in range(400):
        # 500 Hz nominal with the jitter pattern a real receiver shows
        t += 0.002 + (0.00013 if i % 7 == 0 else 0.0) - (0.00009 if i % 11 == 0 else 0.0)
        x += 3.0 * math.sin(2 * math.pi * 9.0 * (i * 0.002)) + 0.4 * i
        ops.append(("filt", x, t))
        if i == 150:
            ops.append(("reset_to", x, t))
        if i == 200:
            ops.append(("filt", x, t))        # dt == 0 -> the 1e-3 guard
        if i == 250:
            ops.append(("filt", x, t - 0.01))  # dt < 0 -> the 1e-3 guard
    euro_cases.append(euro_case(mc, beta, 1.0, ops))

json.dump({"derive": derive_cases, "oneeuro": euro_cases}, sys.stdout, indent=0)

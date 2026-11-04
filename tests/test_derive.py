#!/usr/bin/env python3
"""
JAN-79: tests for derive()'s per-axis vertical smoothing (`y_smooth`).

Plain python3, no test framework — same idiom as the rust/bench/ scripts.
Run directly or via `make test`. Exits non-zero on the first failing group.

Two things are checked:

  1. `y_smooth` selection and clamping. The claim that matters is that an unset
     or negative `y_smooth` makes the Y axis *bit-identical* to X, because
     rust/src/main.rs asserts bit-for-bit equality of derive() against
     rust/bench/golden.json -- "close enough" is not good enough here.

  2. That rust/bench/golden.json still reproduces byte-for-byte from the daemon
     in the working tree. The committed golden vectors are generated *from this
     file*, so a change to derive() that is not reflected in them silently
     breaks `cargo test` for the Rust port. This is exactly how `y_smooth` came
     to sit uncommitted for two months while the committed Rust port and the
     committed golden vectors both already depended on it (JAN-79).

  3. That the Y filter in main() is actually *wired* to mincutoff_y. derive()
     can be perfectly correct while `fy` is still built from the X cutoff, in
     which case the feature computes a number nobody uses. That wiring lives
     inside main()'s event loop and needs a real evdev device to exercise, so it
     is checked statically over the AST instead.
"""
import ast, importlib.machinery, importlib.util, os, subprocess, sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(REPO, "src", "shakefree-mouse-daemon")

spec = importlib.util.spec_from_loader(
    "sfmd", importlib.machinery.SourceFileLoader("sfmd", SRC))
sfmd = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sfmd)

# Jan's live config, for the record: smooth 0.35 / beta 0.5 -> mincutoff 5.37 Hz.
LIVE = {"smooth": 0.35, "beta": 0.5, "freeze": 30, "debounce": 90,
        "deadzone": 0.0, "device": ""}

failures = []


def check(cond, what):
    if cond:
        print(f"  ok   {what}")
    else:
        print(f"  FAIL {what}")
        failures.append(what)


def p(**over):
    """derive() over DEFAULTS, with `over` applied. Pass y_smooth=None to drop
    the key entirely rather than set it."""
    cfg = dict(sfmd.DEFAULTS)
    cfg.update(over)
    if over.get("y_smooth", False) is None:
        del cfg["y_smooth"]
    return sfmd.derive(cfg)


def same_bits(a, b):
    """Floats must be *identical*, not merely close -- the Rust parity test
    compares f64::to_bits()."""
    return a.hex() == b.hex()


def close(a, b, tol=1e-12):
    return abs(a - b) <= tol


print("y_smooth unset / sentinel: Y must alias X bit-for-bit")
# The key missing from the config dict altogether -- derive() uses
# cfg.get("y_smooth", -1.0), so this is the upgrade path for an existing
# config.json written before the feature existed.
q = p(y_smooth=None)
check(same_bits(q["mincutoff_y"], q["mincutoff"]), "key absent -> y aliases x")
# The DEFAULTS value and documented sentinel.
q = p(y_smooth=-1.0)
check(same_bits(q["mincutoff_y"], q["mincutoff"]), "y_smooth = -1.0 -> y aliases x")
check(sfmd.DEFAULTS["y_smooth"] == -1.0, "DEFAULTS ships the -1.0 sentinel")
# *Any* negative value means "same as smooth", not just exactly -1.
for ys in (-0.001, -1.0, -50.0, -1e9):
    q = p(y_smooth=ys)
    check(same_bits(q["mincutoff_y"], q["mincutoff"]), f"y_smooth = {ys} -> y aliases x")
# Aliasing must hold across the whole smooth range, not just at Jan's setting.
for s in (-0.5, 0.0, 0.1, 0.35, 0.55, 0.7, 0.95, 1.0, 2.0):
    q = p(smooth=s, y_smooth=-1.0)
    check(same_bits(q["mincutoff_y"], q["mincutoff"]), f"smooth = {s}, y_smooth = -1 -> y aliases x")

print("\ny_smooth = 0.0 is minimum smoothing, NOT 'off'")
# Sharp edge worth pinning: 0.0 is a legal, *lighter-than-default* setting.
# Someone reaching for "0 means disabled" gets a barely-filtered Y axis.
q = p(smooth=0.35, y_smooth=0.0)
check(close(q["mincutoff_y"], 12.3), "y_smooth = 0.0 -> mincutoff_y 12.3 Hz")
check(close(q["mincutoff"], 5.37), "y_smooth = 0.0 leaves mincutoff_x at 5.37 Hz")
check(not same_bits(q["mincutoff_y"], q["mincutoff"]), "y_smooth = 0.0 does NOT alias x")
check(q["mincutoff_y"] > q["mincutoff"], "y_smooth = 0.0 is *less* smoothed than x")

print("\ny_smooth upper end and out-of-range clamping")
q = p(smooth=0.35, y_smooth=0.95)
check(close(q["mincutoff_y"], 0.33), "y_smooth = 0.95 -> mincutoff_y 0.33 Hz (heaviest)")
# Above the top of the range clamps to 0.95 rather than running away.
for ys in (0.95, 1.0, 1.5, 2.0, 1e9):
    q = p(smooth=0.35, y_smooth=ys)
    check(close(q["mincutoff_y"], 0.33), f"y_smooth = {ys} -> clamped to 0.33 Hz")
# Clamping is identical to what `smooth` itself does, so the two knobs agree.
for v in (0.0, 0.35, 0.55, 0.95, 1.5, -0.5):
    a = p(smooth=v, y_smooth=-1.0)["mincutoff"]
    b = p(smooth=0.35, y_smooth=v)["mincutoff_y"] if v >= 0 else None
    if b is not None:
        check(same_bits(a, b), f"y_smooth = {v} clamps exactly like smooth = {v}")

print("\nthe suggested starting value")
q = p(**LIVE, y_smooth=0.55)
check(close(q["mincutoff_y"], 2.73), "y_smooth = 0.55 -> mincutoff_y 2.73 Hz")
check(close(q["mincutoff"], 5.37), "y_smooth = 0.55 leaves mincutoff_x at 5.37 Hz")
check(q["mincutoff_y"] < q["mincutoff"], "y_smooth = 0.55 is heavier on Y than on X")

print("\nnumeric strings coerce, as everywhere else in derive()")
check(same_bits(p(smooth=0.35, y_smooth="0.55")["mincutoff_y"],
                p(smooth=0.35, y_smooth=0.55)["mincutoff_y"]),
      'y_smooth = "0.55" == y_smooth = 0.55')

print("\ny_smooth must not perturb any other derived parameter")
base = p(**LIVE, y_smooth=-1.0)
for ys in (None, -1.0, 0.0, 0.42, 0.55, 0.95, 1.5):
    q = p(**LIVE, y_smooth=ys)
    for k in ("mincutoff", "beta", "dcutoff", "freeze_s", "debounce_s", "dz"):
        check(same_bits(q[k], base[k]), f"y_smooth = {ys} leaves {k} untouched")

print("\nbehaviour-preserving for configs that never mention y_smooth")
# Jan's live config as it stood before the key was added to it.
q = sfmd.derive(dict(sfmd.DEFAULTS, **LIVE))
check(same_bits(q["mincutoff_y"], q["mincutoff"]), "live config (y_smooth unset) -> y aliases x")
check(close(q["mincutoff"], 5.37), "live config -> mincutoff 5.37 Hz")
check(close(q["freeze_s"], 0.030), "live config -> freeze_s 0.030 s")
check(close(q["debounce_s"], 0.090), "live config -> debounce_s 0.090 s")
check(q["beta"] == 0.5 and q["dz"] == 0.0, "live config -> beta 0.5, dz 0.0")

print("\nthe Y filter is wired to mincutoff_y, not to mincutoff")
# A correct derive() is useless if main() still builds fy from the X cutoff.
# Collect the param key behind every `fy = OneEuro(...)` construction and every
# `fy.mincutoff = ...` assignment, and likewise for fx, straight from the source.
tree = ast.parse(open(SRC).read())


def param_key(node):
    """`p["mincutoff_y"]` -> "mincutoff_y"; anything else -> None."""
    if (isinstance(node, ast.Subscript) and isinstance(node.value, ast.Name)
            and node.value.id == "p" and isinstance(node.slice, ast.Constant)):
        return node.slice.value
    return None


built, assigned = {}, {}
for node in ast.walk(tree):
    if not isinstance(node, ast.Assign):
        continue
    # fx = OneEuro(<key>, ...) / fy = OneEuro(<key>, ...)
    if (isinstance(node.value, ast.Call) and isinstance(node.value.func, ast.Name)
            and node.value.func.id == "OneEuro" and node.value.args):
        for t in node.targets:
            if isinstance(t, ast.Name) and t.id in ("fx", "fy"):
                built[t.id] = param_key(node.value.args[0])
    # fx.mincutoff = <key> / fy.mincutoff = <key>, including chained targets
    for t in node.targets:
        if (isinstance(t, ast.Attribute) and t.attr == "mincutoff"
                and isinstance(t.value, ast.Name) and t.value.id in ("fx", "fy")):
            assigned[t.value.id] = param_key(node.value)

check(built.get("fx") == "mincutoff", f'fx built from p["mincutoff"] (got {built.get("fx")!r})')
check(built.get("fy") == "mincutoff_y", f'fy built from p["mincutoff_y"] (got {built.get("fy")!r})')
# The SIGHUP reload path has to update them separately too, or live tuning
# silently snaps Y back onto the X cutoff on the first reload.
check(assigned.get("fx") == "mincutoff",
      f'SIGHUP sets fx.mincutoff from p["mincutoff"] (got {assigned.get("fx")!r})')
check(assigned.get("fy") == "mincutoff_y",
      f'SIGHUP sets fy.mincutoff from p["mincutoff_y"] (got {assigned.get("fy")!r})')

print("\nrust/bench/golden.json still reproduces from this daemon")
gen = os.path.join(REPO, "rust", "bench", "gen_golden.py")
committed = os.path.join(REPO, "rust", "bench", "golden.json")
if not os.path.exists(gen) or not os.path.exists(committed):
    # The Rust port lives on its own branch; absent rust/ is legitimate, not a
    # failure. Nothing to cross-check against here.
    print("  skip rust/bench/ not present on this branch")
else:
    r = subprocess.run([sys.executable, gen], capture_output=True)
    check(r.returncode == 0,
          f"gen_golden.py runs clean{'' if r.returncode == 0 else ': ' + r.stderr.decode()[-300:]}")
    if r.returncode == 0:
        with open(committed, "rb") as f:
            want = f.read()
        check(r.stdout == want,
              "regenerated golden vectors are byte-identical to the committed ones "
              "(if this fails, regenerate with: "
              "rust/bench/gen_golden.py > rust/bench/golden.json, and re-run cargo test)")

print()
if failures:
    print(f"FAILED: {len(failures)} check(s)")
    for f_ in failures:
        print(f"  - {f_}")
    sys.exit(1)
print("all checks passed")

#!/usr/bin/env python3
"""
JAN-66: tests for click freeze, i.e. for the clock the event timestamps use.

Plain python3, no test framework -- same idiom as tests/test_derive.py and the
rust/bench/ scripts. Run directly or via `make test`.

The bug was not in any function. `derive()` was right, `freeze_s` was right, the
comparison was right; the two sides of it were simply measured by different
clocks -- `freeze_until` from `time.monotonic()` (seconds since boot) against an
event timestamp the kernel stamps from CLOCK_REALTIME (seconds since 1970). So
`t < freeze_until` was false for every event ever read, and the feature was dead
on arrival. Nothing testable about `derive()` could have caught that, which is
why it survived in a shipped release.

So the checks here are about the clock, not about the arithmetic:

  1. The ioctl request number is right. EVIOCSCLOCKID is hand-coded in both
     daemons (python-evdev 2.0 has no wrapper, and the Rust crate declares it in
     a private module), so it is recomputed here from the kernel's _IOW macro
     and compared against both. A wrong request number fails silently at
     runtime, in exactly the direction of the original bug.

  2. It is actually applied, to the source device, before the read loop. Checked
     over the AST for Python and over the source text for Rust: the call sites
     live in main() and need a real device, and "both daemons or neither" is the
     rule for the Rust port's parity.

  3. End-to-end, on a real uinput device: a timestamp read back off a device
     that has had the ioctl applied must be on the same clock as
     time.monotonic(), and `t < freeze_until` must now be *true* for a fresh
     press. Run with a negative control -- the same sequence without the ioctl,
     which must reproduce the original bug -- because a test that only asserts
     the fixed case would also pass if timestamps were coming out of nowhere.

  4. freeze ships at 0 in all four places that carry a default. Click freeze has
     never run in anger: the first release where it can hold the pointer still
     should not be the one that starts doing it to everybody unasked. It is
     opt-in, and the four defaults have to agree or the GUI's "Reset to
     defaults" silently arms it.
"""
import ast, importlib.machinery, importlib.util, json, os, re, select, struct, sys, time

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(REPO, "src", "shakefree-mouse-daemon")
GUI = os.path.join(REPO, "src", "shakefree-mouse")
RUST = os.path.join(REPO, "rust", "src", "main.rs")

spec = importlib.util.spec_from_loader(
    "sfmd", importlib.machinery.SourceFileLoader("sfmd", SRC))
sfmd = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sfmd)

failures = []


def check(cond, what):
    if cond:
        print(f"  ok   {what}")
    else:
        print(f"  FAIL {what}")
        failures.append(what)


print("EVIOCSCLOCKID is the request number the kernel expects")
# include/uapi/asm-generic/ioctl.h, recomputed rather than copied:
#   _IOC(dir, type, nr, size) = dir<<30 | size<<16 | type<<8 | nr
# and EVIOCSCLOCKID = _IOW('E', 0xa0, int), so dir = write(1), size = 4.
WRITE = 1
expect = (WRITE << 30) | (struct.calcsize("i") << 16) | (ord("E") << 8) | 0xA0
check(sfmd.EVIOCSCLOCKID == expect,
      f"python EVIOCSCLOCKID == _IOW('E', 0xa0, int) == {expect:#010x} "
      f"(got {sfmd.EVIOCSCLOCKID:#010x})")

rust_src = open(RUST).read()
m = re.search(r"const EVIOCSCLOCKID:\s*libc::c_ulong\s*=\s*([0-9A-Fa-fx_]+);", rust_src)
check(m is not None, "rust declares a const EVIOCSCLOCKID")
if m:
    rust_val = int(m.group(1).replace("_", ""), 16)
    check(rust_val == expect,
          f"rust EVIOCSCLOCKID == {expect:#010x} (got {rust_val:#010x})")
    check(rust_val == sfmd.EVIOCSCLOCKID, "both daemons use the same request number")

print("\nCLOCK_MONOTONIC, not some other clock")
# Passed through struct.pack("i", ...) -- the ioctl takes an int by pointer.
check(time.CLOCK_MONOTONIC == 1, "CLOCK_MONOTONIC is 1 on this platform")
src_text = open(SRC).read()
check("time.CLOCK_MONOTONIC" in src_text,
      "python asks for time.CLOCK_MONOTONIC by name, not a bare 1")
check("libc::CLOCK_MONOTONIC" in rust_src,
      "rust asks for libc::CLOCK_MONOTONIC by name, not a bare 1")

print("\nthe ioctl is applied to the source device, before the read loop")
tree = ast.parse(src_text)
main_fn = next((n for n in ast.walk(tree)
                if isinstance(n, ast.FunctionDef) and n.name == "main"), None)
check(main_fn is not None, "main() found")

# set_monotonic_clock(dev) must be called in main(), and `dev` must be the
# grabbed source device -- applying it to the uinput device we *emit* would be
# both harmless and useless.
clock_calls = [n for n in ast.walk(main_fn or tree)
               if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
               and n.func.id == "set_monotonic_clock"]
check(len(clock_calls) == 1, f"main() calls set_monotonic_clock() once (got {len(clock_calls)})")
check(bool(clock_calls) and [a.id for a in clock_calls[0].args
                             if isinstance(a, ast.Name)] == ["dev"],
      "set_monotonic_clock() is applied to dev, the source device")

# Before the read loop, or the first events of the session are still on the
# wrong clock. Compare source line numbers: read_loop() drives everything.
read_loop = [n for n in ast.walk(main_fn or tree)
             if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
             and n.func.attr == "read_loop"]
check(len(read_loop) == 1, "main() has exactly one read_loop()")
check(bool(clock_calls) and bool(read_loop)
      and clock_calls[0].lineno < read_loop[0].lineno,
      "the clock is set before dev.read_loop() is entered")

# The ioctl itself goes to dev.fd -- the device, not the module-level anything.
helper = next((n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)
               and n.name == "set_monotonic_clock"), None)
check(helper is not None, "set_monotonic_clock() is defined")
ioctls = [n for n in ast.walk(helper or tree)
          if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
          and n.func.attr == "ioctl"]
check(len(ioctls) == 1, "set_monotonic_clock() issues exactly one ioctl")
check(bool(ioctls) and isinstance(ioctls[0].args[0], ast.Attribute)
      and ioctls[0].args[0].attr == "fd",
      "the ioctl is issued on dev.fd")

print("\nthe Rust port got the same fix (or the ports have diverged again)")
check("fn set_monotonic_clock(" in rust_src, "rust defines set_monotonic_clock()")
# Applied to the source device's fd, and before event_loop() -- same two claims
# as above, checked by position in the file because there is no Rust AST here.
call_at = rust_src.find("set_monotonic_clock(std::os::fd::AsRawFd::as_raw_fd(&dev))")
loop_at = rust_src.find("let err = event_loop(")
check(call_at != -1, "rust applies it to the source device's raw fd")
check(call_at != -1 and loop_at != -1 and call_at < loop_at,
      "rust sets the clock before entering event_loop()")

print("\nfreeze ships at 0 everywhere a default lives")
gui_src = open(GUI).read()
gui_defaults = next(
    (ast.literal_eval(n.value) for n in ast.walk(ast.parse(gui_src))
     if isinstance(n, ast.Assign)
     and any(isinstance(t, ast.Name) and t.id == "DEFAULTS" for t in n.targets)),
    None)
with open(os.path.join(REPO, "data", "config.json")) as f:
    shipped = json.load(f)
m = re.search(r"const DEF_FREEZE:\s*f64\s*=\s*([0-9.]+);", rust_src)
rust_freeze = float(m.group(1)) if m else None

check(sfmd.DEFAULTS["freeze"] == 0, "daemon DEFAULTS freeze == 0")
check(gui_defaults is not None and gui_defaults["freeze"] == 0, "GUI DEFAULTS freeze == 0")
check(shipped["freeze"] == 0, "data/config.json freeze == 0")
check(rust_freeze == 0.0, f"rust DEF_FREEZE == 0.0 (got {rust_freeze})")
# ... and the other defaults still agree between the three Python-side copies,
# since a drift there is the same class of bug as the one above.
if gui_defaults is not None:
    for k, v in gui_defaults.items():
        check(sfmd.DEFAULTS[k] == v, f"daemon and GUI agree on {k} ({v})")
    for k, v in shipped.items():
        check(sfmd.DEFAULTS[k] == v, f"daemon and data/config.json agree on {k} ({v})")
# freeze: 0 has to mean a disabled gate, not a zero-length one that still fires.
check(sfmd.derive(dict(sfmd.DEFAULTS))["freeze_s"] == 0.0,
      "freeze 0 -> freeze_s 0.0 s")

print("\nend-to-end on a real uinput device, with a negative control")


def press_timestamp(set_clock):
    """Emit a BTN_LEFT press through a throwaway uinput device, read it back,
    and return (event timestamp, monotonic now, realtime now)."""
    from evdev import UInput, InputDevice, ecodes as e
    caps = {e.EV_KEY: [e.BTN_LEFT], e.EV_REL: [e.REL_X, e.REL_Y]}
    ui = UInput(caps, name="shakefree-mouse clock test")
    try:
        dev = InputDevice(ui.device.path)
        if set_clock:
            if not sfmd.set_monotonic_clock(dev):
                return None
        # Drain anything the kernel announced on device creation.
        while select.select([dev.fd], [], [], 0.2)[0]:
            for _ in dev.read():
                pass
        ui.write(e.EV_KEY, e.BTN_LEFT, 1)
        ui.syn()
        got = None
        deadline = time.monotonic() + 1.0
        while got is None and time.monotonic() < deadline:
            if not select.select([dev.fd], [], [], 0.2)[0]:
                continue
            for ev in dev.read():
                if ev.type == e.EV_KEY and ev.code == e.BTN_LEFT and ev.value == 1:
                    got = ev.timestamp()
                    break
        if got is None:
            return None
        return got, time.monotonic(), time.time()
    finally:
        ui.close()


if not os.access("/dev/uinput", os.W_OK):
    # Legitimately unavailable in a container or without the input group; the
    # structural checks above still cover the wiring. Not a failure.
    print("  skip /dev/uinput not writable (need the 'input' group + uinput loaded)")
else:
    # Negative control first: the original bug, reproduced. If this does not
    # reproduce, the test below proves nothing about the fix.
    ctl = press_timestamp(set_clock=False)
    check(ctl is not None, "control: read a press back off an unmodified device")
    if ctl:
        t, mono, real = ctl
        freeze_until = mono + 0.030        # a press 0 ms ago, freeze = 30 ms
        check(abs(t - real) < 1.0, "control: timestamp is on CLOCK_REALTIME")
        check(abs(t - mono) > 1000.0, "control: timestamp is nowhere near monotonic")
        check(not (t < freeze_until),
              "control: t < freeze_until is FALSE -- the JAN-66 bug, reproduced")

    fixed = press_timestamp(set_clock=True)
    check(fixed is not None, "read a press back off a CLOCK_MONOTONIC device")
    if fixed:
        t, mono, real = fixed
        freeze_until = mono + 0.030
        check(abs(t - mono) < 1.0, "timestamp is on CLOCK_MONOTONIC")
        check(abs(t - real) > 1000.0, "timestamp is no longer on CLOCK_REALTIME")
        check(t < freeze_until,
              "t < freeze_until is TRUE -- click freeze engages at last")
        # And it is a window, not a latch. Both sides now being on one clock,
        # a freeze set by this press is open while it lasts and shut after.
        check(mono < t + 0.5, "a 500 ms window set by this press is still open")
        time.sleep(0.01)
        check(time.monotonic() > t + 0.001, "a 1 ms window has already shut")

print()
if failures:
    print(f"FAILED: {len(failures)} check(s)")
    for f_ in failures:
        print(f"  - {f_}")
    sys.exit(1)
print("all checks passed")

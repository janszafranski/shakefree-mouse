//! shakefree-mouse-daemon-rs: a Rust port of the Shakefree Mouse hand-tremor filter.
//!
//! Behaviour-for-behaviour port of `src/shakefree-mouse-daemon` (Python + python-evdev):
//! same CLI flags, same config file and JSON keys, same signals, same pidfile, same
//! UInput virtual device name. It is a *parallel* implementation for the JAN-65 spike —
//! the Python daemon stays in place and authoritative.
//!
//! Reads a physical mouse via evdev, grabs it, emits a *filtered* virtual mouse via
//! uinput. Runs in userspace (needs the 'input' group + a udev rule granting access
//! to /dev/uinput). No root.
//!
//! Motion filter = the One Euro Filter (Casiez et al.): an adaptive low-pass whose
//! cutoff rises with pointer speed. Plus click-steadying (freeze on press) and click
//! debounce.
//!
//! Config: `<config root>/config.json` (smooth, beta, freeze, debounce,
//! deadzone, device, y_smooth). The root is resolved from the desktop session's
//! own `$XDG_CONFIG_HOME` — see `paths`, and `--config-dir` to print it.
//! Live tuning: edit config + SIGHUP.
//! Signals: TERM/INT=exit, HUP=reload, USR1=toggle bypass.

mod paths;

use std::collections::{HashMap, HashSet};
use std::io::Write;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, AtomicI32, Ordering};
use std::sync::{Arc, Mutex};
use std::time::UNIX_EPOCH;

use evdev::uinput::VirtualDevice;
use evdev::{
    AttributeSet, Device, EventType, InputEvent, KeyCode, RelativeAxisCode, SynchronizationCode,
};

// ---------------------------------------------------------------- config

const DEF_SMOOTH: f64 = 0.70;
const DEF_BETA: f64 = 0.40;
// Click freeze ships off: it only started working in JAN-66, so it is opted
// into rather than discovered. Must match DEFAULTS in the Python daemon.
const DEF_FREEZE: f64 = 0.0;
const DEF_DEBOUNCE: f64 = 60.0;
const DEF_DEADZONE: f64 = 0.0;
const DEF_Y_SMOOTH: f64 = -1.0;

macro_rules! log {
    ($($arg:tt)*) => {{
        let mut err = std::io::stderr();
        let _ = writeln!(err, "[shakefree-mouse] {}", format_args!($($arg)*));
        let _ = err.flush();
    }};
}

struct Config {
    smooth: f64,
    beta: f64,
    freeze: f64,
    debounce: f64,
    deadzone: f64,
    device: String,
    y_smooth: f64,
}

impl Default for Config {
    fn default() -> Self {
        Config {
            smooth: DEF_SMOOTH,
            beta: DEF_BETA,
            freeze: DEF_FREEZE,
            debounce: DEF_DEBOUNCE,
            deadzone: DEF_DEADZONE,
            device: String::new(),
            y_smooth: DEF_Y_SMOOTH,
        }
    }
}

/// Mirrors Python's `float(cfg[k])`: accepts JSON numbers and numeric strings.
/// Anything else keeps the default (Python would raise; the daemon has never been
/// fed such a config, and defaulting is the safer behaviour for a resident daemon).
fn as_f64(v: &serde_json::Value, dflt: f64) -> f64 {
    match v {
        serde_json::Value::Number(n) => n.as_f64().unwrap_or(dflt),
        serde_json::Value::String(s) => s.trim().parse().unwrap_or(dflt),
        _ => dflt,
    }
}

fn load_config(path: &Path) -> Config {
    let mut cfg = Config::default();
    let Ok(text) = std::fs::read_to_string(path) else {
        return cfg;
    };
    let Ok(serde_json::Value::Object(map)) = serde_json::from_str::<serde_json::Value>(&text)
    else {
        return cfg;
    };
    // Unknown keys are ignored, exactly as the Python comprehension does.
    for (k, v) in &map {
        match k.as_str() {
            "smooth" => cfg.smooth = as_f64(v, DEF_SMOOTH),
            "beta" => cfg.beta = as_f64(v, DEF_BETA),
            "freeze" => cfg.freeze = as_f64(v, DEF_FREEZE),
            "debounce" => cfg.debounce = as_f64(v, DEF_DEBOUNCE),
            "deadzone" => cfg.deadzone = as_f64(v, DEF_DEADZONE),
            "y_smooth" => cfg.y_smooth = as_f64(v, DEF_Y_SMOOTH),
            "device" => cfg.device = v.as_str().unwrap_or("").to_string(),
            _ => {}
        }
    }
    cfg
}

#[derive(Clone, Copy)]
struct Params {
    mincutoff: f64,
    mincutoff_y: f64,
    beta: f64,
    dcutoff: f64,
    freeze_s: f64,
    debounce_s: f64,
    dz: f64,
}

fn derive(cfg: &Config) -> Params {
    let s = cfg.smooth.clamp(0.0, 0.95);
    // map the single "smooth" slider to One Euro params:
    //   smooth 0    -> mincutoff ~12 Hz  (barely smoothed, very responsive)
    //   smooth 0.55 -> mincutoff ~2.7 Hz (good tremor smoothing, low lag)
    //   smooth 0.95 -> mincutoff ~0.33 Hz (very heavy)
    // optional per-axis vertical smoothing: y_smooth < 0 means "same as smooth".
    let ys = if cfg.y_smooth < 0.0 {
        s
    } else {
        cfg.y_smooth.clamp(0.0, 0.95)
    };
    Params {
        mincutoff: 0.3 + 12.0 * (1.0 - s).powi(2),
        mincutoff_y: 0.3 + 12.0 * (1.0 - ys).powi(2),
        // beta = speed coefficient. LOWER = steadier, HIGHER = snappier but wobblier.
        beta: cfg.beta.max(0.0),
        dcutoff: 1.0,
        // `int(...)` in Python truncates toward zero.
        freeze_s: cfg.freeze.trunc().max(0.0) / 1000.0,
        debounce_s: cfg.debounce.trunc().max(0.0) / 1000.0,
        dz: cfg.deadzone.max(0.0),
    }
}

// ---------------------------------------------------------------- One Euro

struct OneEuro {
    mincutoff: f64,
    beta: f64,
    dcutoff: f64,
    x: Option<f64>,
    dx: f64,
    t: f64,
}

impl OneEuro {
    fn new(mincutoff: f64, beta: f64, dcutoff: f64) -> Self {
        OneEuro {
            mincutoff,
            beta,
            dcutoff,
            x: None,
            dx: 0.0,
            t: 0.0,
        }
    }

    fn alpha(cutoff: f64, dt: f64) -> f64 {
        let tau = 1.0 / (2.0 * std::f64::consts::PI * cutoff);
        1.0 / (1.0 + tau / dt)
    }

    fn reset_to(&mut self, x: f64, t: f64) {
        self.x = Some(x);
        self.dx = 0.0;
        self.t = t;
    }

    fn filt(&mut self, x: f64, t: f64) -> f64 {
        let Some(prev) = self.x else {
            self.x = Some(x);
            self.t = t;
            return x;
        };
        let mut dt = t - self.t;
        if dt <= 0.0 {
            dt = 1e-3;
        }
        self.t = t;
        let dxdt = (x - prev) / dt;
        let ad = Self::alpha(self.dcutoff, dt);
        self.dx = ad * dxdt + (1.0 - ad) * self.dx;
        let cutoff = self.mincutoff + self.beta * self.dx.abs();
        let a = Self::alpha(cutoff, dt);
        let nx = a * x + (1.0 - a) * prev;
        self.x = Some(nx);
        nx
    }
}

// ---------------------------------------------------------------- devices

/// `evdev::enumerate()` walks /dev/input with `read_dir`, i.e. the same unsorted
/// readdir order `python-evdev`'s `list_devices()` uses — so auto-detect picks the
/// same device as the Python daemon on the same machine.
fn candidates() -> Vec<(PathBuf, Device)> {
    evdev::enumerate().collect()
}

/// (looks like a mouse, has a scroll wheel)
fn is_mouse(d: &Device) -> (bool, bool) {
    let rel = d.supported_relative_axes();
    let keys = d.supported_keys();
    let has = rel.is_some_and(|r| {
        r.contains(RelativeAxisCode::REL_X) && r.contains(RelativeAxisCode::REL_Y)
    }) && keys.is_some_and(|k| k.contains(KeyCode::BTN_LEFT));
    let wheel = rel.is_some_and(|r| r.contains(RelativeAxisCode::REL_WHEEL));
    (has, wheel)
}

fn find_mouse(preferred: &str) -> Option<PathBuf> {
    if !preferred.is_empty() && Path::new(preferred).exists() {
        return Some(PathBuf::from(preferred));
    }
    let mut best: Option<PathBuf> = None;
    for (path, dev) in candidates() {
        let (has, wheel) = is_mouse(&dev);
        if has {
            if wheel {
                return Some(path);
            }
            best = best.or(Some(path));
        }
    }
    best
}

/// Copy the source device's REL and KEY capability sets, then make sure the basics
/// are present (REL_X/Y/WHEEL, BTN_LEFT/RIGHT/MIDDLE).
fn build_uinput(src: &Device) -> std::io::Result<VirtualDevice> {
    let mut rel: AttributeSet<RelativeAxisCode> = AttributeSet::new();
    if let Some(r) = src.supported_relative_axes() {
        for a in r.iter() {
            rel.insert(a);
        }
    }
    for a in [
        RelativeAxisCode::REL_X,
        RelativeAxisCode::REL_Y,
        RelativeAxisCode::REL_WHEEL,
    ] {
        rel.insert(a);
    }

    let mut keys: AttributeSet<KeyCode> = AttributeSet::new();
    if let Some(k) = src.supported_keys() {
        for b in k.iter() {
            keys.insert(b);
        }
    }
    for b in [KeyCode::BTN_LEFT, KeyCode::BTN_RIGHT, KeyCode::BTN_MIDDLE] {
        keys.insert(b);
    }

    VirtualDevice::builder()?
        .name("shakefree-mouse virtual mouse")
        .with_relative_axes(&rel)?
        .with_keys(&keys)?
        .build()
}

// ---------------------------------------------------------------- clocks

/// `time.monotonic()` as a float.
fn monotonic() -> f64 {
    let mut ts = libc::timespec {
        tv_sec: 0,
        tv_nsec: 0,
    };
    unsafe { libc::clock_gettime(libc::CLOCK_MONOTONIC, &mut ts) };
    ts.tv_sec as f64 + ts.tv_nsec as f64 * 1e-9
}

/// `InputEvent.timestamp()` as a float. Both daemons put the source device on
/// CLOCK_MONOTONIC with EVIOCSCLOCKID (JAN-66), so for events off that fd this is
/// seconds since boot and directly comparable with `monotonic()`. The crate hands
/// the raw timeval back as a `SystemTime` regardless of the device's clock, so the
/// arithmetic is against UNIX_EPOCH either way. Matches Python's `ev.timestamp()`.
fn event_time(ev: &InputEvent) -> f64 {
    match ev.timestamp().duration_since(UNIX_EPOCH) {
        Ok(d) => d.as_secs_f64(),
        Err(e) => -e.duration().as_secs_f64(),
    }
}

// ---------------------------------------------------------------- CLI

struct Args {
    device: Option<String>,
    no_grab: bool,
    list: bool,
    config_dir: bool,
}

const USAGE: &str = "usage: shakefree-mouse-daemon-rs [-h] [--device DEVICE] [--no-grab] [--list] [--config-dir]";

fn parse_args() -> Args {
    let mut a = Args {
        device: None,
        no_grab: false,
        list: false,
        config_dir: false,
    };
    let argv: Vec<String> = std::env::args().skip(1).collect();
    let mut i = 0;
    while i < argv.len() {
        let arg = argv[i].clone();
        let (flag, inline) = match arg.split_once('=') {
            Some((f, v)) => (f.to_string(), Some(v.to_string())),
            None => (arg.clone(), None),
        };
        match flag.as_str() {
            "-h" | "--help" => {
                println!("{USAGE}");
                std::process::exit(0);
            }
            "--no-grab" if inline.is_none() => a.no_grab = true,
            "--list" if inline.is_none() => a.list = true,
            "--config-dir" if inline.is_none() => a.config_dir = true,
            "--device" => {
                a.device = match inline {
                    Some(v) => Some(v),
                    None => {
                        i += 1;
                        match argv.get(i) {
                            Some(v) => Some(v.clone()),
                            None => {
                                eprintln!(
                                    "{USAGE}\nerror: argument --device: expected one argument"
                                );
                                std::process::exit(2);
                            }
                        }
                    }
                };
            }
            _ => {
                eprintln!("{USAGE}\nerror: unrecognized arguments: {arg}");
                std::process::exit(2);
            }
        }
        i += 1;
    }
    a
}

// ---------------------------------------------------------------- signals

/// The source device's fd, so the signal thread can release the grab before
/// `_exit(2)` the way Python's `stop()` handler does.
static SRC_FD: AtomicI32 = AtomicI32::new(-1);
static GRABBED: AtomicBool = AtomicBool::new(false);

/// `EVIOCGRAB` = `_IOW('E', 0x90, int)`.
const EVIOCGRAB: libc::c_ulong = 0x4004_4590;

/// `EVIOCSCLOCKID` = `_IOW('E', 0xa0, int)`. The evdev crate declares this ioctl
/// in a private module and never calls it, so go through libc as EVIOCGRAB does.
const EVIOCSCLOCKID: libc::c_ulong = 0x4004_45a0;

/// Put the source device's event timestamps on `CLOCK_MONOTONIC` (JAN-66). The
/// kernel stamps `CLOCK_REALTIME` by default, while `freeze_until` and the
/// debounce window come from `monotonic()` -- epoch seconds against seconds
/// since boot, so `t < freeze_until` could never be true and click freeze never
/// engaged. Same fix, same ioctl, same place as the Python daemon.
///
/// A failure is not fatal: the comparison simply never fires, which is the
/// pre-JAN-66 behaviour of no click freeze at all.
fn set_monotonic_clock(fd: libc::c_int) -> bool {
    let clk: libc::c_int = libc::CLOCK_MONOTONIC;
    let rc = unsafe { libc::ioctl(fd, EVIOCSCLOCKID, &clk) };
    if rc != 0 {
        let e = std::io::Error::last_os_error();
        log!("cannot put the device on CLOCK_MONOTONIC: {e}");
        log!("click freeze will not engage; the rest of the filter is unaffected");
    }
    rc == 0
}

fn fmt3(v: f64) -> String {
    // Python logs `round(x, 3)`; f64's Debug formatting matches repr() closely enough.
    format!("{:?}", (v * 1000.0).round() / 1000.0)
}

// ---------------------------------------------------------------- main

fn main() {
    let args = parse_args();

    if args.list {
        for (path, dev) in candidates() {
            println!("{}\t{}", path.display(), dev.name().unwrap_or(""));
        }
        return;
    }

    if args.config_dir {
        let (path, source) = paths::resolve();
        println!("{}", path.display());
        log!("config root from {source}");
        return;
    }

    // Rescue config orphaned in ~/.config by a version that did not ask where
    // the session reads. Before the config is read, and before the pidfile is
    // consulted: the single-instance guard is only a guard while both daemons
    // look at the same file.
    for note in paths::migrate() {
        log!("{note}");
    }

    let confdir = paths::config_dir();
    let config_path = confdir.join("config.json");
    let pidfile = confdir.join("pid");

    let cfg = load_config(&config_path);
    let params = Arc::new(Mutex::new(derive(&cfg)));

    // single instance: bow out if a live daemon already holds the pidfile.
    // Deliberately shares the pidfile with the Python daemon so the two can never
    // both own a virtual mouse.
    if let Some(old) = live_daemon_pid(&pidfile) {
        log!("already running (pid {old}); exiting");
        return;
    }

    // Python: `args.device or cfg.get("device")` -- an empty --device falls back
    // to the config value, not to auto-detect.
    let preferred = match args.device.as_deref() {
        Some(d) if !d.is_empty() => d,
        _ => &cfg.device,
    };
    let Some(path) = find_mouse(preferred) else {
        log!("no mouse found (try --list)");
        std::process::exit(1);
    };
    let mut dev = match Device::open(&path) {
        Ok(d) => d,
        Err(e) => {
            log!("cannot open {}: {e}", path.display());
            std::process::exit(1);
        }
    };
    log!("source: {} ({})", path.display(), dev.name().unwrap_or(""));
    SRC_FD.store(std::os::fd::AsRawFd::as_raw_fd(&dev), Ordering::SeqCst);
    // Must happen before the read loop: every timestamp compared against
    // freeze_until comes off this fd.
    set_monotonic_clock(std::os::fd::AsRawFd::as_raw_fd(&dev));

    let mut ui = match build_uinput(&dev) {
        Ok(u) => u,
        Err(e) => {
            log!("cannot open /dev/uinput: {e}");
            log!(
                "is the 'uinput' module loaded and are you in the 'input' group? \
                 (see: newgrp input, and reboot after first install)"
            );
            std::process::exit(1);
        }
    };

    let _ = std::fs::create_dir_all(&confdir);
    let _ = std::fs::write(&pidfile, std::process::id().to_string());

    let bypass = Arc::new(AtomicBool::new(false));
    // Set by the SIGHUP handler; picked up by the event loop before the next report.
    let pending: Arc<Mutex<Option<Params>>> = Arc::new(Mutex::new(None));
    spawn_signal_thread(
        config_path.clone(),
        params.clone(),
        pending.clone(),
        bypass.clone(),
    );

    if !args.no_grab {
        if let Err(e) = dev.grab() {
            log!("cannot grab {}: {e}", path.display());
            std::process::exit(1);
        }
        GRABBED.store(true, Ordering::SeqCst);
        log!("mouse grabbed");
    } else {
        log!("NO-GRAB test mode");
    }

    let err = event_loop(&mut dev, &mut ui, &params, &pending, &bypass);

    if let Some(e) = err {
        log!("device error: {e}");
    }
    if GRABBED.load(Ordering::SeqCst) {
        let _ = dev.ungrab();
    }
    drop(ui);
    log!("stopped, mouse restored");
}

/// Python: read PIDFILE, `os.kill(pid, 0)`, then confirm /proc/<pid>/cmdline names
/// the daemon. Any failure means "no live daemon".
fn live_daemon_pid(pidfile: &Path) -> Option<i32> {
    let pid: i32 = std::fs::read_to_string(pidfile).ok()?.trim().parse().ok()?;
    if unsafe { libc::kill(pid, 0) } != 0 {
        return None;
    }
    let cmdline = std::fs::read(format!("/proc/{pid}/cmdline")).ok()?;
    String::from_utf8_lossy(&cmdline)
        .contains("shakefree-mouse-daemon")
        .then_some(pid)
}

fn spawn_signal_thread(
    config_path: PathBuf,
    params: Arc<Mutex<Params>>,
    pending: Arc<Mutex<Option<Params>>>,
    bypass: Arc<AtomicBool>,
) {
    use signal_hook::consts::signal::{SIGHUP, SIGINT, SIGTERM, SIGUSR1};
    use signal_hook::iterator::Signals;

    // Signals are blocked process-wide and handled here, so the read loop is never
    // interrupted mid-report.
    let mut signals =
        Signals::new([SIGINT, SIGTERM, SIGHUP, SIGUSR1]).expect("cannot install signal handlers");
    std::thread::spawn(move || {
        for sig in signals.forever() {
            match sig {
                SIGINT | SIGTERM => {
                    if GRABBED.load(Ordering::SeqCst) {
                        let fd = SRC_FD.load(Ordering::SeqCst);
                        if fd >= 0 {
                            unsafe { libc::ioctl(fd, EVIOCGRAB, 0) };
                        }
                    }
                    // Closing the uinput fd on exit destroys the virtual device, so
                    // this matches Python's ungrab + close + os._exit(0).
                    unsafe { libc::_exit(0) };
                }
                SIGHUP => {
                    let p = derive(&load_config(&config_path));
                    *params.lock().unwrap() = p;
                    *pending.lock().unwrap() = Some(p);
                    log!(
                        "reloaded {{'mincutoff': {}, 'beta': {}, 'freeze_s': {}, \
                         'debounce_s': {}, 'dz': {}}}",
                        fmt3(p.mincutoff),
                        fmt3(p.beta),
                        fmt3(p.freeze_s),
                        fmt3(p.debounce_s),
                        fmt3(p.dz)
                    );
                }
                SIGUSR1 => {
                    let now = !bypass.fetch_xor(true, Ordering::SeqCst);
                    log!("{}", if now { "BYPASS" } else { "FILTERING" });
                }
                _ => {}
            }
        }
    });
}

fn event_loop(
    dev: &mut Device,
    ui: &mut VirtualDevice,
    params: &Arc<Mutex<Params>>,
    pending: &Arc<Mutex<Option<Params>>>,
    bypass: &Arc<AtomicBool>,
) -> Option<std::io::Error> {
    let mut p = *params.lock().unwrap();
    let mut fx = OneEuro::new(p.mincutoff, p.beta, p.dcutoff);
    let mut fy = OneEuro::new(p.mincutoff_y, p.beta, p.dcutoff);

    let (mut rx, mut ry) = (0.0f64, 0.0f64); // raw accumulated absolute position
    let (mut ex, mut ey) = (0i32, 0i32); // last emitted integer position
    let (mut dx, mut dy) = (0.0f64, 0.0f64); // per-report accumulators
    let mut freeze_until = 0.0f64;
    let mut last_press: HashMap<u16, f64> = HashMap::new();
    let mut drop_release: HashSet<u16> = HashSet::new();

    // Events for the current report, flushed on SYN_REPORT. The Python daemon
    // issues one write(2) per event; batching is the same thing to the kernel,
    // which only acts on a report once SYN_REPORT lands.
    let mut out: Vec<InputEvent> = Vec::with_capacity(8);

    loop {
        let events = match dev.fetch_events() {
            Ok(it) => it,
            Err(e) => {
                if e.kind() == std::io::ErrorKind::Interrupted {
                    continue;
                }
                return Some(e);
            }
        };
        for ev in events {
            match ev.event_type() {
                EventType::RELATIVE => {
                    if ev.code() == RelativeAxisCode::REL_X.0 {
                        dx += ev.value() as f64;
                    } else if ev.code() == RelativeAxisCode::REL_Y.0 {
                        dy += ev.value() as f64;
                    } else {
                        out.push(InputEvent::new(
                            EventType::RELATIVE.0,
                            ev.code(),
                            ev.value(),
                        ));
                    }
                }
                EventType::KEY => {
                    let (btn, val, now) = (ev.code(), ev.value(), monotonic());
                    if val == 1 {
                        if now - last_press.get(&btn).copied().unwrap_or(0.0) < p.debounce_s {
                            drop_release.insert(btn);
                            continue;
                        }
                        last_press.insert(btn, now);
                        freeze_until = now + p.freeze_s;
                        out.push(InputEvent::new(EventType::KEY.0, btn, 1));
                    } else if val == 0 {
                        if drop_release.remove(&btn) {
                            continue;
                        }
                        out.push(InputEvent::new(EventType::KEY.0, btn, 0));
                    } else {
                        out.push(InputEvent::new(EventType::KEY.0, btn, val));
                    }
                }
                EventType::SYNCHRONIZATION if ev.code() == SynchronizationCode::SYN_REPORT.0 => {
                    // Apply a pending SIGHUP reload before this report is filtered.
                    if let Some(np) = pending.lock().unwrap().take() {
                        p = np;
                        fx.mincutoff = p.mincutoff;
                        fy.mincutoff = p.mincutoff_y;
                        fx.beta = p.beta;
                        fy.beta = p.beta;
                    }

                    let t = event_time(&ev);
                    let (ox, oy);
                    if bypass.load(Ordering::Relaxed) {
                        // `int()` truncates toward zero.
                        ox = dx.trunc() as i32;
                        oy = dy.trunc() as i32;
                        rx += dx;
                        ry += dy;
                        ex += ox;
                        ey += oy;
                        fx.reset_to(rx, t);
                        fy.reset_to(ry, t);
                    } else {
                        if p.dz > 0.0 && dx.hypot(dy) < p.dz {
                            dx = 0.0;
                            dy = 0.0;
                        }
                        if t < freeze_until {
                            // hold the pointer still through the click; keep filter at rest
                            fx.reset_to(rx, t);
                            fy.reset_to(ry, t);
                            ox = 0;
                            oy = 0;
                        } else {
                            rx += dx;
                            ry += dy;
                            let sx = fx.filt(rx, t);
                            let sy = fy.filt(ry, t);
                            // Python's round() is round-half-to-even.
                            let nx = sx.round_ties_even() as i32;
                            let ny = sy.round_ties_even() as i32;
                            ox = nx - ex;
                            oy = ny - ey;
                            ex = nx;
                            ey = ny;
                        }
                    }
                    if ox != 0 {
                        out.push(InputEvent::new(
                            EventType::RELATIVE.0,
                            RelativeAxisCode::REL_X.0,
                            ox,
                        ));
                    }
                    if oy != 0 {
                        out.push(InputEvent::new(
                            EventType::RELATIVE.0,
                            RelativeAxisCode::REL_Y.0,
                            oy,
                        ));
                    }
                    // emit() appends the SYN_REPORT, matching Python's ui.syn().
                    if let Err(e) = ui.emit(&out) {
                        return Some(e);
                    }
                    out.clear();
                    dx = 0.0;
                    dy = 0.0;
                }
                _ => {}
            }
        }
    }
}

// ---------------------------------------------------------------- tests

/// Exact numerical parity against the Python daemon. The golden vectors in
/// bench/golden.json are produced by bench/gen_golden.py, which imports
/// src/shakefree-mouse-daemon itself and records `repr()` of every float — so
/// these assertions compare bit-for-bit, not approximately.
///
/// This covers what the end-to-end benchmark cannot: the One Euro filter's dt
/// comes from real kernel timestamps, so no two live runs are ever identical.
#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::Value;

    const GOLDEN: &str = include_str!("../bench/golden.json");

    fn num(v: &Value) -> f64 {
        v.as_str().unwrap().parse().unwrap()
    }

    fn golden() -> Value {
        serde_json::from_str(GOLDEN).unwrap()
    }

    #[test]
    fn derive_matches_python() {
        let g = golden();
        let cases = g["derive"].as_array().unwrap();
        assert!(cases.len() > 200, "golden file looks truncated");
        for (i, case) in cases.iter().enumerate() {
            let c = &case["cfg"];
            let cfg = Config {
                smooth: c["smooth"].as_f64().unwrap(),
                beta: c["beta"].as_f64().unwrap(),
                freeze: c["freeze"].as_f64().unwrap(),
                debounce: c["debounce"].as_f64().unwrap(),
                deadzone: c["deadzone"].as_f64().unwrap(),
                device: String::new(),
                y_smooth: c["y_smooth"].as_f64().unwrap(),
            };
            let p = derive(&cfg);
            for (name, got, want) in [
                ("mincutoff", p.mincutoff, num(&case["mincutoff"])),
                ("mincutoff_y", p.mincutoff_y, num(&case["mincutoff_y"])),
                ("beta", p.beta, num(&case["beta"])),
                ("dcutoff", p.dcutoff, num(&case["dcutoff"])),
                ("freeze_s", p.freeze_s, num(&case["freeze_s"])),
                ("debounce_s", p.debounce_s, num(&case["debounce_s"])),
                ("dz", p.dz, num(&case["dz"])),
            ] {
                assert_eq!(
                    got.to_bits(),
                    want.to_bits(),
                    "derive case {i} {name}: got {got} want {want} for cfg {c}"
                );
            }
        }
    }

    #[test]
    fn one_euro_matches_python() {
        let g = golden();
        let cases = g["oneeuro"].as_array().unwrap();
        assert!(!cases.is_empty());
        let mut checked = 0usize;
        for (ci, case) in cases.iter().enumerate() {
            let mut f = OneEuro::new(
                num(&case["mincutoff"]),
                num(&case["beta"]),
                num(&case["dcutoff"]),
            );
            for (si, step) in case["steps"].as_array().unwrap().iter().enumerate() {
                let s = step.as_array().unwrap();
                let (x, t, want) = (num(&s[1]), num(&s[2]), num(&s[3]));
                let got = match s[0].as_str().unwrap() {
                    "filt" => f.filt(x, t),
                    "reset_to" => {
                        f.reset_to(x, t);
                        f.x.unwrap()
                    }
                    other => panic!("unknown op {other}"),
                };
                assert_eq!(
                    got.to_bits(),
                    want.to_bits(),
                    "oneeuro case {ci} step {si} ({}): got {got} want {want}",
                    s[0]
                );
                checked += 1;
            }
        }
        assert!(checked > 1000, "only checked {checked} steps");
    }

    /// The config loader must ignore unknown keys and fall back to the Python
    /// defaults for a missing or unreadable file, exactly as `load_config` does.
    #[test]
    fn config_loading_matches_python() {
        let dir = std::env::temp_dir().join(format!("sfm-test-{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        let p = dir.join("config.json");

        // missing file -> defaults
        let c = load_config(&dir.join("does-not-exist.json"));
        assert_eq!(c.smooth, DEF_SMOOTH);
        assert_eq!(c.y_smooth, DEF_Y_SMOOTH);
        assert_eq!(c.device, "");

        // malformed JSON -> defaults (Python swallows the exception)
        std::fs::write(&p, "{not json").unwrap();
        assert_eq!(load_config(&p).smooth, DEF_SMOOTH);

        // unknown keys ignored, known keys applied
        std::fs::write(
            &p,
            r#"{"smooth":0.35,"beta":0.5,"freeze":30,"debounce":90,
                "deadzone":0.0,"device":"/dev/input/event4","y_smooth":-1.0,
                "totally_unknown":123}"#,
        )
        .unwrap();
        let c = load_config(&p);
        assert_eq!(c.smooth, 0.35);
        assert_eq!(c.beta, 0.5);
        assert_eq!(c.freeze, 30.0);
        assert_eq!(c.debounce, 90.0);
        assert_eq!(c.device, "/dev/input/event4");
        assert_eq!(c.y_smooth, -1.0);

        // a key present but absent from the file keeps its default
        std::fs::write(&p, r#"{"smooth":0.8}"#).unwrap();
        let c = load_config(&p);
        assert_eq!(c.smooth, 0.8);
        assert_eq!(c.beta, DEF_BETA);
        assert_eq!(c.freeze, DEF_FREEZE);

        std::fs::remove_dir_all(&dir).ok();
    }

    /// Jan's live config, for the record: smooth 0.35 / beta 0.5 => 5.37 Hz
    /// horizontal, with y_smooth 0.55 => 2.73 Hz vertical (JAN-79), and freeze
    /// held at 0 so the JAN-66 clock fix is inert until he asks for it.
    #[test]
    fn jans_live_config_derives_as_expected() {
        let cfg = Config {
            smooth: 0.35,
            beta: 0.5,
            freeze: 0.0,
            debounce: 90.0,
            deadzone: 0.0,
            device: String::new(),
            y_smooth: 0.55,
        };
        let p = derive(&cfg);
        assert!((p.mincutoff - 5.37).abs() < 1e-9);
        assert!((p.mincutoff_y - 2.73).abs() < 1e-9);
        assert!(p.mincutoff_y < p.mincutoff, "Y must be the steadier axis");
        assert_eq!(p.beta, 0.5);
        assert_eq!(p.freeze_s, 0.0);
        assert!((p.debounce_s - 0.090).abs() < 1e-12);
        assert_eq!(p.dz, 0.0);
    }
}

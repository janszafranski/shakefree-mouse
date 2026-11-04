# shakefree-mouse-daemon-rs — Rust port (JAN-65 spike)

A behaviour-for-behaviour Rust port of `src/shakefree-mouse-daemon`, built to answer
one question: **is Rust worth keeping for this class of work in Jan's stack?**

This is a **parallel implementation, not a replacement.** The Python daemon in
`src/` stays in place and remains the one the tray, toggle and systemd unit launch.
`shakefree-mouse-tray`, `-toggle` and `-autostart` are deliberately left in Python —
they are not hot paths.

## Build

```sh
cargo build --release      # -> target/release/shakefree-mouse-daemon-rs
cargo test  --release      # exact numerical parity vs the Python daemon
```

Needs a stable Rust toolchain (`rustup`, tested on 1.99.1). `target/` is gitignored
and is not inside any `pc_backup.sh` include root, so it never enters a backup.

## Compatibility with the Python daemon

Same in every externally visible respect:

| | |
|---|---|
| CLI | `--device PATH`, `--no-grab`, `--list`, `--config-dir`, `-h/--help` |
| config root | resolved from the desktop session, **not** from `$HOME` — see below |
| config | `<root>/config.json`, same keys, unknown keys ignored |
| pidfile | `<root>/pid` — **shared**, so the two can never both own a virtual mouse |
| signals | `TERM`/`INT` = exit + ungrab, `HUP` = reload, `USR1` = toggle bypass |
| uinput device | name `shakefree-mouse virtual mouse`, capabilities cloned from the source |
| log prefix | `[shakefree-mouse]` on stderr |

`--list` output is byte-identical to the Python daemon's on this machine.

### The config root is the one thing that must agree exactly (JAN-84)

Everything else in this table is "behaves the same". The config root is "resolves
to the same string", and the difference matters because of the pidfile: the two
daemons bow out to each other only because they read the same file. If they ever
disagreed about the directory, both would start, both would grab the mouse, and
each would emit a filtered virtual one — a pointer that moves twice as far as the
hand does.

So the rule lives in exactly two places, `src/shakefree_paths.py` and
`rust/src/paths.rs`, and `tests/test_paths.py` holds them together: it asks both
daemons where their config is (`--config-dir`) under ~19 environments and fails
if the answers differ, then plants a live pidfile in a throwaway root and
requires *both* to refuse to start. `cargo test` covers the Rust half's
migration branches. Neither is optional — change the rule on one side and the
other side's test is what tells you.

The rule, in order: `$SHAKEFREE_MOUSE_CONFIG_DIR`; else `$XDG_CONFIG_HOME` if it
is inside the passwd home; else the running compositor's own `XDG_CONFIG_HOME`
from `/proc/<pid>/environ`; else `<home>/.config`. `$HOME` is deliberately not
trusted — an agent run points it, and `XDG_CONFIG_HOME`, into a /tmp sandbox that
is deleted when the run ends, and a pidfile written there is a pidfile nothing
else looks at.

`make check` asserts the agreement against the *installed* binaries, which is a
different claim from `make test` and has been false while the repo was right.

### Deliberate internal differences

* **One `write(2)` per report instead of one per event.** Python calls
  `ui.write()` per event then `ui.syn()`; this port accumulates the report and
  emits it in a single write. The kernel does not act on a report until
  `SYN_REPORT` lands, so this is identical from the kernel's point of view — it is
  part of why the Rust version is cheaper.
* **Signals are handled on a dedicated thread** (`signal_hook`) rather than in
  an interrupt handler, so the read loop is never interrupted mid-report. A
  `SIGHUP` reload is logged immediately and applied before the next report is
  filtered.
* **Behaviour after `SYN_DROPPED` differs.** The Rust crate's `fetch_events()`
  resynchronises: it emits compensatory `EV_KEY` events for any button whose state
  changed while the kernel buffer was overflowing, then a synthetic `SYN_REPORT`.
  `python-evdev`'s `read_loop()` does not resync at all, so the Python daemon can
  leave a button stuck down after an overflow. The Rust behaviour is the safer of
  the two, but it is a genuine difference. It only triggers on buffer overflow —
  the benchmark runs recorded `syn_dropped = 0` throughout. Relative axes are not
  compensated in either case, which is correct: they carry no state.

### Bug-for-bug: the `freeze` / click-steadying feature is dead in both

`freeze_until` is computed from `time.monotonic()` but compared against the
event's `ev.timestamp()`, which the kernel stamps from `CLOCK_REALTIME`. On this
machine that is `988727` vs `1793729026` — so `t < freeze_until` is never true and
the click-steadying freeze **never engages**, in either implementation.

This port reproduces the behaviour exactly rather than silently changing how the
filter feels. See the JAN-65 thread for the one-line fix; it should be applied to
both daemons together so they stay comparable.

## Benchmarks

`bench/` holds the harness used for the JAN-65 numbers.

| file | what it does |
|---|---|
| `bench.py` | latency + CPU + parity, one daemon per run |
| `idle.py` | idle cost at nanosecond resolution (`/proc/<pid>/schedstat`) |
| `compare.py` | summarise and diff runs |
| `gen_golden.py` | golden vectors from the real Python daemon, for `cargo test` |
| `golden.json` | generated; checked in so `cargo test` needs no Python |

The harness clones the capability set **and report rate of Jan's real mouse**
(Compx 2.4G Receiver Mouse, `/dev/input/event4`, USB `bInterval=2ms` → 500 Hz)
onto a synthetic uinput source, and **grabs the daemon's virtual output device** so
no injected motion reaches the desktop. Latency is measured kernel-stamp to
kernel-stamp: `CLOCK_REALTIME` immediately before the source `write(2)`, against
the kernel timestamp on the daemon's output `SYN_REPORT`.

```sh
export BENCH_HOME=$(mktemp -d)
mkdir -p "$BENCH_HOME/.config/shakefree-mouse"
# ask for the real root rather than assuming ~/.config -- see JAN-84 above
cp "$(shakefree-mouse-daemon --config-dir)/config.json" \
   "$BENCH_HOME/.config/shakefree-mouse/"
python3 bench/bench.py py /tmp/py.json
python3 bench/bench.py rs /tmp/rs.json
python3 bench/compare.py py=/tmp/py.json rs=/tmp/rs.json
python3 bench/idle.py 60
```

`BENCH_HOME` keeps the runs out of the live config dir, so benchmarking never
touches Jan's real `config.json` or pidfile. Note that it is
`$SHAKEFREE_MOUSE_CONFIG_DIR`, derived from `BENCH_HOME` by `bench.bench_env`,
that does the redirecting: since JAN-84 overriding `$HOME` alone does *not* move
the config, because the resolver reads the session rather than the environment it
is handed. Copy the layout above verbatim and it works; roll your own harness
that only sets `HOME` and it will quietly use Jan's live pidfile.

### Why latency and parity use different traces

The One Euro filter's `alpha` depends on `dt` taken from real kernel timestamps,
so output is sensitive to scheduling jitter and **no two live runs are identical —
not even two runs of the same daemon.** Hence:

* **Latency** uses an always-moving trace where the filtered integer position
  changes on every report, so output is strictly 1:1 with input and report `N`
  pairs with injection `N`. Speed is swept 4–40 counts/report so it is not a
  single operating point.
* **Parity** uses a varied trace (tremor, flicks, clicks with chatter inside the
  debounce window, scroll) and compares the two daemons' *output streams* to each
  other, since indexed pairing is impossible there: smoothing often rounds to no
  integer change and debounce swallows chatter, and the daemon then emits a bare
  `SYN_REPORT` which the kernel suppresses.
* **Exact numerical parity** is covered separately by `cargo test`, which asserts
  bit-for-bit equality of `derive()` and `OneEuro::filt()` against golden vectors
  taken from the Python daemon itself.

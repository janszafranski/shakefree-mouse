#!/usr/bin/env python3
"""
JAN-65: summarise and compare bench.py runs.

Note on parity: the One Euro filter's alpha depends on dt taken from *kernel event
timestamps*, so the filtered float -- and therefore the rounded integer delta -- is
sensitive to real scheduling jitter. Two runs of the *same* daemon do not produce
identical output either. So this script reports:

  * exact comparison of the timestamp-independent behaviour (button and scroll
    event streams, which the debounce thresholds put robustly on one side);
  * total travel and report counts for the motion stream, where a run of the same
    daemon against itself gives the noise floor to judge py-vs-rs against.

Usage: compare.py <label>=<run.json> [<label>=<run.json> ...]
"""
import json, statistics, sys

EV_KEY, EV_REL = 1, 2
REL_X, REL_Y = 0, 1


def pct(sorted_vals, p):
    if not sorted_vals:
        return float("nan")
    i = min(len(sorted_vals) - 1, int(p * len(sorted_vals)))
    return sorted_vals[i]


def discrete_stream(reports):
    """Button presses/releases and scroll passthroughs, in order."""
    out = []
    for r in reports:
        for (t, c, v) in r:
            if t == EV_KEY or (t == EV_REL and c not in (REL_X, REL_Y)):
                out.append((t, c, v))
    return out


def motion_summary(reports):
    tx = ty = 0
    n = 0
    for r in reports:
        for (t, c, v) in r:
            if t == EV_REL and c == REL_X:
                tx += v
                n += 1
            elif t == EV_REL and c == REL_Y:
                ty += v
                n += 1
    return {"travel_x": tx, "travel_y": ty, "n_motion_events": n,
            "n_reports": len(reports)}


def main():
    runs = {}
    for a in sys.argv[1:]:
        label, path = a.split("=", 1)
        runs[label] = json.load(open(path))

    print("=" * 78)
    print("LATENCY  (source write(2) -> kernel stamp on the daemon's output SYN)")
    print("=" * 78)
    hdr = f"{'run':<10}{'reports':>9}{'1:1':>6}{'median':>9}{'p90':>8}{'p99':>8}{'max':>9}"
    print(hdr)
    for label, r in runs.items():
        L = r["latency"]
        s = sorted(L["us"])
        print(f"{label:<10}{L['n_output_reports']:>9}{str(L['paired_1to1']):>6}"
              f"{statistics.median(s):>8.0f}u{pct(s, .90):>7.0f}u{pct(s, .99):>7.0f}u"
              f"{s[-1]:>8.0f}u")

    print()
    print("=" * 78)
    print("CPU / MEMORY")
    print("=" * 78)
    print(f"{'run':<10}{'idle cpu':>22}{'hot cpu/event':>16}{'idle RSS':>12}{'hot RSS':>10}")
    for label, r in runs.items():
        L = r["latency"]
        per_ev = L["cpu_s"] / L["n_injected_events"] * 1e6
        idle_pct = r["idle_cpu_s"] / r["idle_wall_s"] * 100
        print(f"{label:<10}{r['idle_cpu_s']:>10.3f}s/{r['idle_wall_s']:>4.0f}s "
              f"({idle_pct:>4.1f}%){per_ev:>14.2f}us"
              f"{r['idle_rss_kb'] / 1024:>10.1f}MB{r['busy_rss_kb'] / 1024:>8.1f}MB")

    print()
    print("=" * 78)
    print("PARITY  (varied trace: tremor, flicks, clicks + chatter, scroll)")
    print("=" * 78)
    for label, r in runs.items():
        P = r["parity"]
        m = motion_summary(P["reports"])
        d = discrete_stream(P["reports"])
        print(f"{label:<10} in {P['n_injected_reports']:>5} reports / "
              f"{P['n_injected_events']:>5} events -> out {P['n_output_reports']:>5} reports, "
              f"motion ev {m['n_motion_events']:>5}, travel ({m['travel_x']:>6},{m['travel_y']:>6}), "
              f"discrete ev {len(d):>3}")

    labels = list(runs)
    print()
    print("pairwise:")
    for i in range(len(labels)):
        for j in range(i + 1, len(labels)):
            a, b = labels[i], labels[j]
            ra, rb = runs[a]["parity"]["reports"], runs[b]["parity"]["reports"]
            da, db = discrete_stream(ra), discrete_stream(rb)
            ma, mb = motion_summary(ra), motion_summary(rb)
            same = "IDENTICAL" if da == db else "DIFFER"
            dtx = ma["travel_x"] - mb["travel_x"]
            dty = ma["travel_y"] - mb["travel_y"]
            print(f"  {a:>4} vs {b:<4}  discrete stream: {same} ({len(da)} vs {len(db)} ev)"
                  f"   travel delta ({dtx:+d},{dty:+d})"
                  f"   reports {ma['n_reports']} vs {mb['n_reports']}")
            if da != db:
                for k, (x, y) in enumerate(zip(da, db)):
                    if x != y:
                        print(f"      first discrete divergence at {k}: {x} vs {y}")
                        break


if __name__ == "__main__":
    main()

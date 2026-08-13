"""Per-worker view of a running API, sampled over a window.

`/status` answers from whichever worker the request landed on, so a single
call describes one worker out of however many are running - and if one is
jammed while the rest are idle, a single call almost certainly lands on an
idle one and reports perfect health. That is the wrong picture in exactly
the case worth diagnosing.

This polls /status enough times to see every worker, waits, polls again,
and reports the difference. Rates and CPU per worker over the window say
far more than the totals since startup ever could.

Run it while the load test is running, from inside the container:

    docker exec -it propensity-api python workers.py        # 10s window
    docker exec -it propensity-api python workers.py 30     # 30s window
"""

from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.request
from typing import Dict

URL = os.getenv("STATUS_URL", f"http://127.0.0.1:{os.getenv('PORT', '8000')}/status")
# Enough to hit every worker with room to spare; /status skips admission
# control, so these probes do not consume a slot or shift `served`.
PROBES = int(os.getenv("PROBES", "150"))


def sample() -> Dict[int, dict]:
    seen: Dict[int, dict] = {}
    for _ in range(PROBES):
        try:
            with urllib.request.urlopen(URL, timeout=10) as r:
                d = json.loads(r.read())
        except (urllib.error.URLError, OSError, ValueError) as exc:
            print(f"  probe failed: {exc}", file=sys.stderr)
            continue
        seen[d["pid"]] = d
    return seen


def main() -> int:
    window = float(sys.argv[1]) if len(sys.argv) > 1 else 10.0

    a = sample()
    if not a:
        print(f"No answer from {URL}", file=sys.stderr)
        return 1
    t0 = time.time()
    time.sleep(window)
    b = sample()
    elapsed = time.time() - t0

    common = sorted(set(a) & set(b))
    print(f"\n{len(b)} worker(s) seen over {elapsed:.1f}s   "
          f"cpu_quota={b[common[0]]['cpu_quota'] if common else '?'}\n")
    print(f"{'pid':>8} {'req/s':>9} {'cpu%':>7} {'lag_win':>8} {'lag_max':>9} "
          f"{'app_p99':>8} {'majflt':>7}")

    tot_rps = 0.0
    tot_cpu = 0.0
    for pid in common:
        pa, pb = a[pid], b[pid]
        served = pb["admission"]["served"] - pa["admission"]["served"]
        cpu = (pb["process"].get("cpu_seconds", 0)
               - pa["process"].get("cpu_seconds", 0))
        flt = (pb["process"].get("major_faults", 0)
               - pa["process"].get("major_faults", 0))
        rps = served / elapsed
        cpu_pct = cpu / elapsed * 100
        tot_rps += rps
        tot_cpu += cpu_pct
        # Lag averaged over this window rather than since startup, so a
        # single stall while the snapshot loaded does not colour the run.
        la, lb = pa["event_loop"], pb["event_loop"]
        d_n = lb.get("samples", 0) - la.get("samples", 0)
        lag_win = ((lb.get("total_ms", 0) - la.get("total_ms", 0)) / d_n
                   if d_n else 0.0)
        print(f"{pid:>8} {rps:>9.1f} {cpu_pct:>7.1f} {lag_win:>8.1f} "
              f"{lb['max_ms']:>9} "
              f"{str(pb['latency'].get('p99_ms')):>8} {flt:>7}")

    print(f"{'total':>8} {tot_rps:>9.1f} {tot_cpu:>7.1f}")

    na, nb = a[common[0]]["net"], b[common[0]]["net"]
    deltas = {k: nb[k] - na.get(k, 0) for k in nb
              if k != "somaxconn" and isinstance(nb[k], int)}
    print("\nnetwork namespace over the window:")
    # Counter yang tidak bergerak tidak memberi informasi, dan daftarnya
    # panjang. Yang naik justru selalu berarti sesuatu.
    moved = {k: v for k, v in deltas.items() if v}
    if moved:
        for k, v in sorted(moved.items(), key=lambda kv: -kv[1]):
            print(f"  {k:<24} +{v}")
    else:
        print("  (tidak ada yang naik)")
    quiet = [k for k, v in deltas.items() if not v]
    if quiet:
        print(f"  nol: {', '.join(sorted(quiet))}")
    # urllib opens a fresh connection per probe, so this tool accounts for
    # PROBES of the passive_opens above. The other counters are untouched.
    print(f"  (passive_opens includes ~{PROBES} from this tool's own probes)")
    print(f"  somaxconn={nb.get('somaxconn')}  "
          f"accept_queue={b[common[0]].get('accept_queue')}")

    print("\nreading it (lag_win is this window, lag_max is since startup):")
    print("  lag high AND cpu% high     -> the worker is CPU bound; give it more")
    print("  lag high AND cpu% low      -> the worker is runnable but not being")
    print("                                scheduled. Nothing inside the container")
    print("                                can cause that: look at the host for CPU")
    print("                                contention or memory pressure")
    print("  lag high, same on every    -> independent processes do not stall")
    print("    worker at once              together by chance; the cause is shared")
    print("                                and outside them")
    print("  lag low everywhere         -> the bytes are not arriving; look at")
    print("                                the network, not at the workers")
    print("  one pid with most of req/s -> connections are not spread")
    print("  majflt rising              -> blocked reading snapshot pages")
    return 0


if __name__ == "__main__":
    sys.exit(main())

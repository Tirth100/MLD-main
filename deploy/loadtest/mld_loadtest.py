#!/usr/bin/env python3
"""
MLD cloud load test: simulates N desktop agents in one live meeting session.

It does exactly what the real agents and dashboards do:
  setup : create a throw-away organisation + manager, N employees, log everyone in,
          manager starts a session, every employee joins it
  run   : each simulated agent  -> GET /api/active-session every 8 s
                                   POST /api/track        every 8 s (window / webcam / idle)
                                   POST /api/heartbeat    every 16 s
          the manager dashboard -> GET /api/engagement + /api/alerts every 5 s
  end   : manager stops the session (the server writes N reports at once),
          optional --cleanup removes the test employees

Standard library only (Python 3.8+). Run it from a machine OTHER than the server,
e.g. a temporary DigitalOcean Droplet in the same region:

    python3 mld_loadtest.py --url https://app.example.com --agents 120 --minutes 10 --cleanup

Use a staging app/database if you can: the test org and its reports are real rows.
"""
import argparse
import json
import random
import string
import threading
import time
import urllib.error
import urllib.request
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor

PASSWORD = "LoadTest#2026a"
WINDOWS = [
    "Zoom Meeting", "Microsoft Teams - Weekly Sync", "Google Meet - Standup",
    "Visual Studio Code", "YouTube - Google Chrome", "Slack", "Outlook - Inbox",
]

stats_lock = threading.Lock()
latencies = defaultdict(list)   # endpoint -> [ms]
errors = defaultdict(int)       # endpoint -> count
error_samples = defaultdict(list)


def letters(n):
    """Names may only contain letters/spaces/hyphens/apostrophes (server validation)."""
    s = ""
    n += 1
    while n:
        n, r = divmod(n - 1, 26)
        s = chr(65 + r) + s
    return s


def call(base, method, path, body=None, token=None, label=None, timeout=30):
    label = label or path.split("?")[0]
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(base + path, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    req.add_header("User-Agent", "MLD-LoadTest/1.0")
    if token:
        req.add_header("Authorization", "Bearer " + token)
    t0 = time.perf_counter()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            text = resp.read().decode("utf-8", "replace")
            ok = 200 <= resp.status < 300
    except urllib.error.HTTPError as e:
        text, ok = f"HTTP {e.code}", False
    except Exception as e:  # timeouts, resets, DNS ...
        text, ok = f"{type(e).__name__}: {e}", False
    ms = (time.perf_counter() - t0) * 1000
    with stats_lock:
        latencies[label].append(ms)
        if not ok:
            errors[label] += 1
            if len(error_samples[label]) < 3:
                error_samples[label].append(text[:200])
    try:
        return ok, json.loads(text)
    except Exception:
        return ok, text


def pct(values, p):
    if not values:
        return 0.0
    v = sorted(values)
    return v[min(len(v) - 1, int(round(p / 100.0 * (len(v) - 1))))]


def report(title):
    print(f"\n==== {title} ====")
    print(f"{'endpoint':28} {'calls':>7} {'errors':>7} {'p50 ms':>8} {'p95 ms':>8} {'p99 ms':>8} {'max ms':>8}")
    with stats_lock:
        for ep in sorted(latencies):
            v = latencies[ep]
            print(f"{ep:28} {len(v):7d} {errors[ep]:7d} {pct(v,50):8.0f} {pct(v,95):8.0f} {pct(v,99):8.0f} {max(v):8.0f}")
        for ep, samples in error_samples.items():
            for s in samples:
                print(f"  ! {ep}: {s}")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--url", required=True, help="site root, e.g. https://app.example.com")
    ap.add_argument("--agents", type=int, default=100)
    ap.add_argument("--minutes", type=float, default=5)
    ap.add_argument("--setup-concurrency", type=int, default=10)
    ap.add_argument("--cleanup", action="store_true", help="remove the test employees afterwards")
    args = ap.parse_args()

    base = args.url.rstrip("/")
    run_id = "".join(random.choices(string.ascii_lowercase, k=6))
    domain = f"loadtest-{run_id}.example.com"
    print(f"Target {base}  agents={args.agents}  minutes={args.minutes}  run={run_id}")

    ok, r = call(base, "GET", "/api", label="GET /api (health)")
    if not ok:
        raise SystemExit(f"Server not reachable: {r}")

    # ---- setup: organisation + manager ----
    mgr_email = f"manager@{domain}"
    ok, r = call(base, "POST", "/api/signup-org", {
        "orgName": f"Load Test Org {letters(random.randint(0, 9999))}",
        "managerName": "Load Test Manager", "email": mgr_email, "password": PASSWORD})
    if not (ok and isinstance(r, dict) and r.get("success")):
        raise SystemExit(f"Org signup failed: {r}")
    org_code = r["orgCode"]
    ok, r = call(base, "POST", "/api/login", {"email": mgr_email, "password": PASSWORD})
    if not (isinstance(r, dict) and r.get("token")):
        raise SystemExit(f"Manager login failed: {r}")
    mgr_token = r["token"]
    print(f"Org {org_code} created, manager logged in")

    # ---- setup: employees ----
    def make_employee(i):
        email = f"agent{i}@{domain}"
        call(base, "POST", "/api/signup-emp", {
            "name": f"Agent {letters(i)}", "email": email, "password": PASSWORD, "orgCode": org_code})
        _, lr = call(base, "POST", "/api/login", {"email": email, "password": PASSWORD})
        return lr.get("token") if isinstance(lr, dict) else None

    with ThreadPoolExecutor(args.setup_concurrency) as pool:
        tokens = [t for t in pool.map(make_employee, range(args.agents)) if t]
    print(f"{len(tokens)}/{args.agents} employees registered and logged in")
    if not tokens:
        raise SystemExit("No employees could log in")

    ok, r = call(base, "POST", "/api/start", {}, mgr_token)
    session = r.get("sessionCode") if isinstance(r, dict) else None
    if not session:
        raise SystemExit(f"Could not start session: {r}")
    print(f"Session {session} started")

    with ThreadPoolExecutor(args.setup_concurrency) as pool:
        joined = sum(1 for ok_, jr in pool.map(
            lambda t: call(base, "POST", "/api/join", {"sessionCode": session, "uuid": t}, t), tokens)
            if isinstance(jr, dict) and jr.get("success"))
    print(f"{joined}/{len(tokens)} agents joined the session")
    report("setup")
    latencies.clear(); errors.clear(); error_samples.clear()

    # ---- run ----
    stop_at = time.time() + args.minutes * 60
    stop = threading.Event()

    def agent_loop(token):
        time.sleep(random.uniform(0, 8))  # spread agents out like real clients
        n = 0
        while not stop.is_set() and time.time() < stop_at:
            if n % 2 == 0:
                call(base, "POST", "/api/heartbeat", {"uuid": token}, token)
            _, st = call(base, "GET", f"/api/active-session?uuid={token}", token=None,
                         label="/api/active-session")
            if isinstance(st, dict) and st.get("active"):
                call(base, "POST", "/api/track", {
                    "uuid": token, "sessionCode": st.get("sessionCode") or session,
                    "window": random.choice(WINDOWS), "webcam": random.random() < 0.6,
                    "idle": random.choice([0, 0, 0, 5, 30, 120])}, token)
            n += 1
            stop.wait(8)

    def dashboard_loop():
        while not stop.is_set() and time.time() < stop_at:
            call(base, "GET", "/api/engagement", token=mgr_token)
            call(base, "GET", "/api/alerts", token=mgr_token)
            stop.wait(5)

    threads = [threading.Thread(target=agent_loop, args=(t,), daemon=True) for t in tokens]
    threads.append(threading.Thread(target=dashboard_loop, daemon=True))
    for t in threads:
        t.start()
    try:
        while time.time() < stop_at:
            time.sleep(30)
            with stats_lock:
                calls = sum(len(v) for v in latencies.values())
                errs = sum(errors.values())
            print(f"  ... {int(stop_at - time.time())} s left, {calls} calls, {errs} errors")
    except KeyboardInterrupt:
        print("Interrupted, stopping early")
    stop.set()
    for t in threads:
        t.join(timeout=40)
    report("steady state (live meeting)")

    # ---- end of meeting ----
    latencies.clear(); errors.clear(); error_samples.clear()
    ok, r = call(base, "POST", "/api/stop", {}, mgr_token, timeout=180)
    print(f"\nStop session -> {r}")
    call(base, "GET", "/api/engagement", token=mgr_token, label="/api/engagement (after stop)")

    if args.cleanup:
        _, emps = call(base, "GET", "/api/employees", token=mgr_token)
        ids = []
        if isinstance(emps, list):
            ids = [e.get("id") or e.get("userId") or e.get("user_id") for e in emps if isinstance(e, dict)]
        elif isinstance(emps, dict):
            for key in ("employees", "data", "participants"):
                if isinstance(emps.get(key), list):
                    ids = [e.get("id") or e.get("userId") or e.get("user_id") for e in emps[key]]
        ids = [i for i in ids if i]
        removed = sum(1 for i in ids
                      if (lambda res: isinstance(res, dict) and res.get("success"))(
                          call(base, "POST", "/api/employees/remove", {"id": i}, mgr_token)[1]))
        print(f"Cleanup: removed {removed}/{len(ids)} test employees "
              f"(the org '{org_code}' and manager {mgr_email} remain)")
    report("end of meeting")


if __name__ == "__main__":
    main()

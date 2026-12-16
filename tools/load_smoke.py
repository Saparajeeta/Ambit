"""Tiny dependency-light load smoke test for a *running* Ambit API.

    python tools/load_smoke.py --base http://127.0.0.1:8000 --workers 16 --requests 400

It hits read-only endpoints (health, merchant readiness and - if ADMIN_TOKEN is set - admin insights)
and reports throughput, p50/p95/p99 latency and the error rate. It is a smoke test for regressions such as
a missing index, NOT a capacity benchmark: it does not exercise /chat (which calls an LLM) and runs against
a single uvicorn worker on one machine.
"""
import argparse
import os
import statistics
import threading
import time

import requests


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default=os.environ.get("API_BASE_URL", "http://127.0.0.1:8000"))
    ap.add_argument("--workers", type=int, default=16)
    ap.add_argument("--requests", type=int, default=400, help="total requests per endpoint")
    a = ap.parse_args()

    admin = os.environ.get("ADMIN_TOKEN")
    targets = [("GET /health", "/health", {}), ("GET /merchant/merchant_a/readiness", "/merchant/merchant_a/readiness", {})]
    if admin:
        targets.append(("GET /admin/insights", "/admin/insights?merchant_id=merchant_a&days=30", {"X-Admin-Token": admin}))

    print(f"{'endpoint':38} {'rps':>7} {'p50ms':>7} {'p95ms':>7} {'p99ms':>7} {'errors':>7}")
    for name, path, headers in targets:
        lat, errs, lock = [], [0], threading.Lock()
        per = a.requests // a.workers

        def work():
            s = requests.Session()
            for _ in range(per):
                t = time.perf_counter()
                try:
                    ok = s.get(a.base + path, headers=headers, timeout=10).status_code == 200
                except requests.RequestException:
                    ok = False
                d = (time.perf_counter() - t) * 1000
                with lock:
                    lat.append(d)
                    if not ok:
                        errs[0] += 1

        t0 = time.perf_counter()
        ths = [threading.Thread(target=work) for _ in range(a.workers)]
        [t.start() for t in ths]
        [t.join() for t in ths]
        wall = time.perf_counter() - t0
        lat.sort()
        q = lambda p: lat[min(len(lat) - 1, int(len(lat) * p))]
        print(f"{name:38} {len(lat)/wall:7.0f} {statistics.median(lat):7.1f} {q(.95):7.1f} {q(.99):7.1f} {errs[0]:>7}")


if __name__ == "__main__":
    main()

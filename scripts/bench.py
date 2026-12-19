"""Rough latency check against a running server.

Load test data first (into a scratch database, never the real one):
    createdb frosty_bench; python -m app.migrate <url>
    DATABASE_URL=<url> python -m app.cli create-staff --name "Bench User" --username bench
    psql <url> -c "UPDATE staff SET id = 'stf_bench' WHERE username = 'bench'"
    psql <url> -f scripts/bench_seed.sql

    python scripts/bench.py http://localhost:8000/api/v1 <username> <password>

Prints p50 / p95 / max per endpoint over N sequential requests (client-side
wall time, so it includes HTTP overhead). Creates a few test orders.
"""

import statistics
import sys
import time

import httpx

BASE, USER, PW = sys.argv[1], sys.argv[2], sys.argv[3]
N = int(sys.argv[4]) if len(sys.argv) > 4 else 50


def timed(client: httpx.Client, method: str, url: str, **kw) -> tuple[float, httpx.Response]:
    t = time.perf_counter()
    r = client.request(method, url, **kw)
    return (time.perf_counter() - t) * 1000, r


def run(client, label, method, url, n=N, **kw):
    times, last = [], None
    for _ in range(n):
        ms, last = timed(client, method, url, **kw)
        assert last.status_code < 400, (label, last.status_code, last.text[:300])
        times.append(ms)
    times.sort()
    p95 = times[max(0, int(len(times) * 0.95) - 1)]
    size = len(last.content)
    print(f"{label:<34} p50 {statistics.median(times):7.2f} ms   p95 {p95:7.2f} ms   max {times[-1]:7.2f} ms   {size/1024:8.1f} KB")
    return last


with httpx.Client(base_url=BASE, timeout=60, headers={"Accept-Encoding": "gzip"}) as c:
    s = c.post("/auth/login", json={"username": USER, "password": PW}).json()
    c.headers["Authorization"] = f"Bearer {s['token']}"
    orders = c.get("/orders", params={"status": "running"}).json()
    today = c.get("/orders", params={"limit": 1}).json()[0]["businessDate"]
    menu = c.get("/menu/items").json()
    food = next(m for m in menu if m["categoryId"] == "food")
    flavors = [m["id"] for m in menu if m["categoryId"] == "shisha"][:2]

    print(f"{'endpoint':<34} {'':>8}")
    run(c, "GET /auth/me", "GET", "/auth/me")
    run(c, "GET /settings", "GET", "/settings")
    run(c, "GET /menu/items", "GET", "/menu/items")
    run(c, "GET /customers?search=custo", "GET", "/customers", params={"search": "custo"})
    run(c, "GET /customers (all)", "GET", "/customers", n=10)
    run(c, "GET /orders?status=running", "GET", "/orders", params={"status": "running"})
    run(c, "GET /orders today", "GET", "/orders", params={"from": today, "to": today}, n=10)
    run(c, "GET /orders?search=table 7", "GET", "/orders", params={"search": "table 7", "from": today, "to": today}, n=10)
    run(c, "GET /orders/:id", "GET", f"/orders/{orders[0]['id']}")
    run(c, "GET /audit (page)", "GET", "/audit", params={"limit": 60})
    run(c, "GET /audit?search=burger", "GET", "/audit", params={"limit": 60, "search": "burger"})
    run(c, "GET /reports/dashboard", "GET", "/reports/dashboard", params={"businessDate": today}, n=20)
    run(c, "GET /reports/closing", "GET", "/reports/closing", params={"businessDate": today}, n=10)
    run(c, "GET /reports/range (all days)", "GET", "/reports/range", params={"from": "2026-11-20", "to": today}, n=10)

    def write_cycle():
        o = c.post("/orders", json={"tableNumber": "9"}).json()
        c.post(f"/orders/{o['id']}/items", json={"kind": "menu", "menuItemId": food["id"], "quantity": 1})
        return o["id"]

    run(c, "POST /orders", "POST", "/orders", json={"tableNumber": "9"}, n=20)
    oid = write_cycle()
    run(c, "POST /orders/:id/items (merge)", "POST", f"/orders/{oid}/items",
        json={"kind": "menu", "menuItemId": food["id"], "quantity": 1}, n=20)
    run(c, "POST /orders/:id/items (shisha)", "POST", f"/orders/{oid}/items",
        json={"kind": "shisha", "flavorIds": flavors, "quantity": 1, "unitPrice": 2000}, n=20)
    times = []
    for _ in range(20):
        oid = write_cycle()
        ms, r = timed(c, "POST", f"/orders/{oid}/checkout", json={"method": "online", "amountReceived": 100000})
        assert r.status_code == 200, r.text
        times.append(ms)
    times.sort()
    print(f"{'POST /orders/:id/checkout':<34} p50 {statistics.median(times):7.2f} ms   p95 {times[18]:7.2f} ms   max {times[-1]:7.2f} ms")

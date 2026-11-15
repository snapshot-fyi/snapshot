#!/usr/bin/env python3
"""Load test (dev tool, not deployed): simulated viewers doing what the page does, against a local server or the live site.

Each viewer loads the page once, fetches the cloud, then checks `/api/cloud?since=<updated>` every 10 seconds like
`index.html`, fetching the full cloud whenever a new one is out (so every viewer pulls ~85KB within ~10s of each
poll: the real peak). Viewers are added at a steady rate up to --viewers, so the report shows where it starts to
hurt. Every --report seconds it prints viewers, requests/s, latency percentiles per kind of request, and errors.

Run: python3 loadtest.py --url http://127.0.0.1:8080 --viewers 2000 --ramp 120 --hold 60
Standard library only (asyncio, one keep-alive connection per viewer when the server allows it).
"""
import argparse, asyncio, json, random, ssl, statistics, time, urllib.parse
from collections import defaultdict

CHECK_EVERY = 10.0


class Stats:
    def __init__(self):
        self.lat: dict[str, list[float]] = defaultdict(list)
        self.errors: dict[str, int] = defaultdict(int)
        self.bytes = 0
        self.n = 0

    def reset(self):
        self.__init__()


async def fetch(url: urllib.parse.SplitResult, path: str, ctx, timeout: float) -> tuple[int, bytes]:
    """One GET on a fresh connection (the stdlib server speaks HTTP/1.0, so each request is its own connection)."""
    port = url.port or (443 if url.scheme == "https" else 80)
    r, w = await asyncio.wait_for(asyncio.open_connection(url.hostname, port, ssl=ctx,
                                                          server_hostname=url.hostname if ctx else None), timeout)
    try:
        w.write(f"GET {path} HTTP/1.0\r\nHost: {url.hostname}\r\nUser-Agent: snapshot-loadtest\r\n\r\n".encode())
        await w.drain()
        raw = await asyncio.wait_for(r.read(), timeout)
    finally:
        w.close()
        try:
            await w.wait_closed()
        except Exception:
            pass
    head, _, body = raw.partition(b"\r\n\r\n")
    status = int(head.split(b" ", 2)[1]) if head.startswith(b"HTTP/") else 0
    return status, body


async def viewer(url, ctx, stats: Stats, stop: float, timeout: float):
    async def get(kind, path):
        t = time.perf_counter()
        try:
            status, body = await fetch(url, path, ctx, timeout)
        except Exception as e:
            stats.errors[f"{kind}: {type(e).__name__}"] += 1
            return None, None
        stats.lat[kind].append(time.perf_counter() - t)
        stats.n += 1
        stats.bytes += len(body)
        if status not in (200, 204):
            stats.errors[f"{kind}: HTTP {status}"] += 1
        return status, body

    await get("page", "/")
    updated = None
    status, body = await get("cloud", "/api/cloud")
    if status == 200:
        updated = json.loads(body).get("updated")
    await asyncio.sleep(random.uniform(0, CHECK_EVERY))   # viewers arrive at different moments
    while time.time() < stop:
        status, body = await get("check", f"/api/cloud?since={updated}" if updated else "/api/cloud")
        if status == 200:
            try:
                updated = json.loads(body).get("updated")
            except ValueError:
                stats.errors["check: bad JSON"] += 1
            stats.lat["new cloud"].append(stats.lat["check"].pop())
        await asyncio.sleep(CHECK_EVERY)


def pct(xs, p):
    return 1000 * sorted(xs)[min(len(xs) - 1, int(p * len(xs)))] if xs else float("nan")


async def main(a):
    url = urllib.parse.urlsplit(a.url)
    ctx = ssl.create_default_context() if url.scheme == "https" else None
    stats, start = Stats(), time.time()
    stop = start + a.ramp + a.hold
    tasks: list[asyncio.Task] = []
    rows = []

    async def report():
        last = time.time()
        while time.time() < stop + 1:
            await asyncio.sleep(a.report)
            now, dt = time.time(), time.time() - last
            last = now
            row = {"t": round(now - start), "viewers": len(tasks), "rps": round(stats.n / dt, 1),
                   "MB/s": round(stats.bytes / dt / 1e6, 2), "errors": dict(stats.errors)}
            for k in ("check", "new cloud", "cloud", "page"):
                if stats.lat[k]:
                    row[k] = f"p50 {pct(stats.lat[k], .5):.0f} p95 {pct(stats.lat[k], .95):.0f} p99 {pct(stats.lat[k], .99):.0f} ms (n {len(stats.lat[k])})"
            rows.append(row)
            print(json.dumps(row), flush=True)
            stats.reset()

    rep = asyncio.create_task(report())
    for i in range(a.viewers):
        due = start + a.ramp * i / a.viewers
        if due > time.time():
            await asyncio.sleep(due - time.time())
        tasks.append(asyncio.create_task(viewer(url, ctx, stats, stop, a.timeout)))
    await asyncio.gather(*tasks, return_exceptions=True)
    await rep
    if a.json:
        with open(a.json, "w") as f:
            json.dump(rows, f, indent=1)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8080")
    ap.add_argument("--viewers", type=int, default=500)
    ap.add_argument("--ramp", type=float, default=60, help="seconds to add all viewers")
    ap.add_argument("--hold", type=float, default=60, help="seconds to keep them all after the ramp")
    ap.add_argument("--report", type=float, default=10)
    ap.add_argument("--timeout", type=float, default=20)
    ap.add_argument("--json", help="also save the report rows here")
    asyncio.run(main(ap.parse_args()))

#!/usr/bin/env python3
"""Tiny backend for Snapshot: serves index.html and proxies sources that
can't be called from the browser (Reddit, X, Google Trends, Google News,
YouTube). Stdlib only. The fetchers, and the credentials they read from the
environment, live in sources.py.
Run: python3 server.py   (PORT overrides 8765; HOST overrides 127.0.0.1, e.g. 0.0.0.0 in a container;
     SEEN_FILE overrides ./seen.json, e.g. a path on a persistent volume)
"""
import json, math, os, threading, time
from concurrent.futures import ThreadPoolExecutor
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from urllib.error import HTTPError, URLError

import cloud
from sources import SOURCES, NotConfigured, google_news, google_trends, reddit, x_trends, youtube

CACHE_TTL = 60  # seconds; also keeps us inside upstream rate limits
_cache, _lock = {}, threading.Lock()


ROUTES = {"/api/reddit": reddit, "/api/x": x_trends, "/api/gtrends": google_trends, "/api/gnews": google_news, "/api/youtube": youtube}

# ---- word memory, shared by every visitor (so "new" means new to the server, not to one page load):
# when each cloud word was first seen, and its usual level, a slow running average of its score.
SEEN_FILE = os.environ.get("SEEN_FILE") or os.path.join(os.path.dirname(os.path.abspath(__file__)), "seen.json")
SEEN_FORGET = 7 * 86400   # drop a word after a week of not being sent, so it counts as new if it ever returns
USUAL_TAU = 24 * 3600     # seconds; the usual level follows a word's score over about a day
RISE_K = 1.0              # damping, in score units: a brand-new word scoring s rises to (s + k) / k, not to infinity
_seen, _seen_lock = None, threading.Lock()   # key -> [first_seen_ms, last_seen_ms, usual]
_last_batch = 0           # ms of the previous batch, to tell "absent from the cloud" from "nobody was looking"


def mark_seen(keys, scores=None, now=None):
    """Record these words. Returns {key: ms since first seen}, or with scores ({key: score}) also each word's rise:
    {"age": {...}, "rise": {key: (score + k) / (usual + k)}}, against its usual level before this sample.

    The very first batch on an empty store is the baseline: those words count as first seen at time 0 and as at their
    usual level, otherwise a fresh install would paint the whole cloud as new and rising. A word that missed the
    previous batch was out of the cloud (score 0) since it was last seen, so its usual level decays for that time."""
    global _seen, _last_batch
    now = int(time.time() * 1000) if now is None else now
    scores = scores or {}
    with _seen_lock:
        if _seen is None:
            try:
                with open(SEEN_FILE) as f:
                    _seen = json.load(f)
            except (OSError, ValueError):
                _seen = {}
        baseline = not _seen
        rise = {}
        for k in keys:
            score = scores.get(k)
            v = _seen.get(k)
            if v is None:
                v = _seen[k] = [0 if baseline else now, now, score if baseline else 0.0]
            elif len(v) < 3:
                v.append(score)   # stored before usual levels existed: take today's score as usual, not as a spike
            if score is None:
                v[1] = now
                continue
            usual = v[2] if v[2] is not None else score
            if v[1] < _last_batch:
                usual *= math.exp(-(now - v[1]) / 1000 / USUAL_TAU)
            rise[k] = round((score + RISE_K) / (usual + RISE_K), 3)
            step = 1 - math.exp(-max(0, now - v[1]) / 1000 / USUAL_TAU)
            v[1], v[2] = now, round(usual + (score - usual) * step, 4)
        _last_batch = now
        for k in [k for k, v in _seen.items() if now - v[1] > SEEN_FORGET * 1000]:
            del _seen[k]
        try:
            with open(SEEN_FILE + ".tmp", "w") as f:
                json.dump(_seen, f)
            os.replace(SEEN_FILE + ".tmp", SEEN_FILE)
        except OSError:
            pass   # in-memory tracking still works if the disk doesn't
        ages = {k: now - _seen[k][0] for k in keys}   # ages, so browser clock skew can't matter
        return {"age": ages, "rise": rise} if scores else ages


# ---- the poller: every minute, fetch the sources that are due, score the cloud and remember it for /api/cloud.
# It runs whether or not anyone has the page open, so usual levels have no gaps.
POLL_EVERY = 60
EVERY = {"gh": 600}     # GitHub search is rate-limited, and repos of the week change slowly
STALE_AFTER = 1800      # keep a failing source's last items this long, then drop them
_feeds = {}             # source id -> {"items", "status": ok|setup|err, "why", "ok_at", "tried_at"}
_snapshot = None        # what /api/cloud serves


def fetch(fn):
    try:
        return "ok", fn(), ""
    except NotConfigured as e:
        return "setup", None, str(e)
    except HTTPError as e:
        return "err", None, f"upstream HTTP {e.code}"
    except Exception as e:   # one broken source must never stop the poller
        return "err", None, f"upstream failed: {type(e).__name__}"


def poll_once(now=None):
    global _snapshot
    now = time.time() if now is None else now
    due = [(sid, fn) for sid, _, fn in SOURCES
           if now - _feeds.get(sid, {}).get("tried_at", 0) >= EVERY.get(sid, POLL_EVERY) - 5]
    with ThreadPoolExecutor(max(1, len(due))) as pool:
        results = list(pool.map(lambda d: fetch(d[1]), due))
    for (sid, _), (status, items, why) in zip(due, results):
        f = _feeds.setdefault(sid, {"items": None, "ok_at": 0})
        f.update(status=status, why=why, tried_at=now)
        if status == "ok":
            f.update(items=items, ok_at=now)
        elif now - f["ok_at"] > STALE_AFTER:
            f["items"] = None
    words = cloud.build([(sid, _feeds[sid]["items"]) for sid, _, _ in SOURCES if _feeds.get(sid, {}).get("items")])
    stories, out = cloud.payload(words)
    if out:
        mem = mark_seen([w["key"] for w in out], {w["key"]: w["score"] for w in out}, now=int(now * 1000))
        for w in out:
            w["age"], w["rise"] = mem["age"][w["key"]], mem["rise"].get(w["key"], 1.0)
    _snapshot = {
        "updated": int(now * 1000),
        "sources": [{"id": sid, "name": name, "status": _feeds.get(sid, {}).get("status", "err"), "why": _feeds.get(sid, {}).get("why", "")}
                    for sid, name, _ in SOURCES],
        "stories": stories,
        "words": out,
    }
    return _snapshot


def poll_forever():
    while True:
        started = time.time()
        try:
            snap = poll_once()
            live = sum(s["status"] == "ok" for s in snap["sources"])
            print(f"polled: {live}/{len(snap['sources'])} sources, {len(snap['words'])} words in {time.time() - started:.1f}s", flush=True)
        except Exception as e:
            print(f"poll failed: {type(e).__name__}: {e}", flush=True)
        time.sleep(max(1, POLL_EVERY - (time.time() - started)))


def cached(path):
    with _lock:
        hit = _cache.get(path)
        if hit and time.time() - hit[0] < CACHE_TTL:
            return hit[1]
    items = ROUTES[path]()
    with _lock:
        _cache[path] = (time.time(), items)
    return items


class Handler(SimpleHTTPRequestHandler):
    def send_json(self, status, body):
        raw = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_POST(self):
        if self.path.split("?")[0] != "/api/seen":
            return self.send_error(404)
        try:
            n = int(self.headers.get("Content-Length", 0))
            body = json.loads(self.rfile.read(min(n, 100_000)))
            keys = list({k for k in body["keys"] if isinstance(k, str) and 0 < len(k) <= 60})[:500]
            raw = body.get("scores") or {}
            scores = {k: min(float(raw[k]), 1000.0) for k in keys
                      if isinstance(raw.get(k), (int, float)) and math.isfinite(raw[k]) and raw[k] >= 0}
        except (ValueError, KeyError, TypeError, AttributeError):
            return self.send_json(400, {"error": "expected {\"keys\": [strings], \"scores\"?: {key: number}}"})
        self.send_json(200, mark_seen(keys, scores))

    def do_GET(self):
        path = self.path.split("?")[0]
        if path == "/api/cloud":
            return self.send_json(200, _snapshot) if _snapshot else self.send_json(503, {"error": "warming up"})
        if path not in ROUTES:
            # static files only: index.html, nothing else (server.py would leak otherwise)
            if path not in ("/", "/index.html"):
                return self.send_error(404)
            self.path = "/index.html"
            return super().do_GET()
        try:
            self.send_json(200, cached(path))
        except NotConfigured as e:
            self.send_json(503, {"error": str(e)})
        except HTTPError as e:
            self.send_json(502, {"error": f"upstream HTTP {e.code}"})
        except (URLError, TimeoutError, KeyError, ValueError) as e:
            self.send_json(502, {"error": f"upstream failed: {type(e).__name__}"})


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8765"))
    host = os.environ.get("HOST", "127.0.0.1")
    print(f"Snapshot on http://{host}:{port}", flush=True)
    threading.Thread(target=poll_forever, daemon=True).start()
    ThreadingHTTPServer((host, port), Handler).serve_forever()

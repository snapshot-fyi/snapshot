#!/usr/bin/env python3
"""Tiny backend for Snapshot: serves index.html and proxies sources that
can't be called from the browser (Reddit, X, Google Trends, Google News,
YouTube). Stdlib only.

Credentials come from the environment, never from the page:
  REDDIT_CLIENT_ID, REDDIT_CLIENT_SECRET   (reddit.com/prefs/apps -> "script" or "web app")
  X_BEARER_TOKEN                           (X developer portal; paid API tier)
  YOUTUBE_API_KEY                          (Google Cloud console, YouTube Data API v3; free quota)
  GTRENDS_GEO                              (optional; country code for Google Trends, default US; no key needed)
Run: python3 server.py   (PORT overrides 8765; HOST overrides 127.0.0.1, e.g. 0.0.0.0 in a container;
     SEEN_FILE overrides ./seen.json, e.g. a path on a persistent volume)
"""
import base64, json, math, os, re, threading, time
import xml.etree.ElementTree as ET
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError

UA = "snapshot-prototype/0.1"
CACHE_TTL = 60  # seconds; also keeps us inside upstream rate limits
_cache, _lock = {}, threading.Lock()
_reddit_token = {"value": None, "expires": 0}


class NotConfigured(Exception):
    pass


def http_json(url, headers=None, data=None):
    req = Request(url, data=data, headers={"User-Agent": UA, **(headers or {})})
    with urlopen(req, timeout=10) as r:
        return json.load(r)


def reddit():
    cid, secret = os.environ.get("REDDIT_CLIENT_ID"), os.environ.get("REDDIT_CLIENT_SECRET")
    if not (cid and secret):
        raise NotConfigured("Set REDDIT_CLIENT_ID and REDDIT_CLIENT_SECRET to enable Reddit")
    if time.time() > _reddit_token["expires"] - 30:
        basic = base64.b64encode(f"{cid}:{secret}".encode()).decode()
        tok = http_json(
            "https://www.reddit.com/api/v1/access_token",
            headers={"Authorization": f"Basic {basic}"},
            data=urlencode({"grant_type": "client_credentials"}).encode(),
        )
        _reddit_token.update(value=tok["access_token"], expires=time.time() + tok.get("expires_in", 3600))
    d = http_json(
        "https://oauth.reddit.com/r/all/hot?limit=30&raw_json=1",
        headers={"Authorization": f"Bearer {_reddit_token['value']}"},
    )
    return [
        {"title": p["title"], "url": "https://reddit.com" + p["permalink"], "meta": f"r/{p['subreddit']} · {p['ups']}", "value": p["ups"]}
        for p in (c["data"] for c in d["data"]["children"])
    ]


def x_trends():
    token = os.environ.get("X_BEARER_TOKEN")
    if not token:
        raise NotConfigured("Set X_BEARER_TOKEN to enable X")
    d = http_json("https://api.x.com/2/trends/by/woeid/1", headers={"Authorization": f"Bearer {token}"})
    return [
        {
            "title": t["trend_name"],
            "url": "https://x.com/search?q=" + t["trend_name"].replace("#", "%23").replace(" ", "%20"),
            "meta": f"{t['tweet_count']} posts" if t.get("tweet_count") else "",
            "value": t.get("tweet_count") or 0,
        }
        for t in d.get("data", [])[:30]
    ]


_EN = re.compile(r"\b(the|and|of|to|in|is|for|on|with|as|at|by|says|after|over|from|about|are|was|has|how|why|new|its|his|her)\b", re.I)


def google_trends():
    # Google has no public Trends API; this is the "Daily Search Trends" RSS feed that powers trends.google.com/trending.
    # A trend is a bare search phrase ("microsoft ceo"), so each one also brings its top headlines: they carry the
    # names and context (who, what happened) that tie it to stories in the other feeds. The trend and its headlines
    # share a "story" id, so the page counts them as one story, not three.
    geo = re.sub(r"[^A-Za-z-]", "", os.environ.get("GTRENDS_GEO", "US")) or "US"
    req = Request(f"https://trends.google.com/trending/rss?geo={geo}", headers={"User-Agent": "Mozilla/5.0 " + UA})
    with urlopen(req, timeout=10) as r:
        root = ET.fromstring(r.read())
    ns = {"ht": "https://trends.google.com/trending/rss"}
    items = []
    for it in root.iterfind(".//item"):
        title = (it.findtext("title") or "").strip()
        if not title:
            continue
        raw = (it.findtext("ht:approx_traffic", namespaces=ns) or "").strip()
        m = re.match(r"(\d+)\s*([KM]?)", raw.replace(",", ""), re.I)
        n = int(m.group(1)) * {"": 1, "K": 1000, "M": 1000000}[m.group(2).upper()] if m else 0
        items.append({
            "title": title,
            "url": "https://www.google.com/search?q=" + quote(title),
            "meta": f"{raw} searches" if raw else "",
            "value": n,
            "story": title,
        })
        heads = 0
        for ni in it.findall("ht:news_item", ns):
            head = (ni.findtext("ht:news_item_title", namespaces=ns) or "").strip()
            link = (ni.findtext("ht:news_item_url", namespaces=ns) or "").strip()
            if not head or not link.startswith("http") or not _EN.search(head):
                continue   # skip headlines in other languages: their words would just be noise
            src = (ni.findtext("ht:news_item_source", namespaces=ns) or "").strip()
            items.append({"title": head, "url": link, "meta": f"{src} · trending: {title}" if src else f"trending: {title}", "value": n * 0.6, "story": title})
            heads += 1
            if heads == 2:
                break
    return items[:60]


def google_news():
    # Google News "Top stories" RSS: no key, but no CORS either. Titles end in " - <publisher>", which we strip
    # so publisher names don't pile up in the cloud. No popularity counts: feed order is the ranking.
    req = Request("https://news.google.com/rss?hl=en-US&gl=US&ceid=US:en", headers={"User-Agent": "Mozilla/5.0 " + UA})
    with urlopen(req, timeout=10) as r:
        root = ET.fromstring(r.read())
    items = []
    for it in root.iterfind(".//item"):
        title, link = (it.findtext("title") or "").strip(), (it.findtext("link") or "").strip()
        src = (it.findtext("source") or "").strip()
        if src and title.endswith(" - " + src):
            title = title[: -len(src) - 3].strip()
        if title and link.startswith("http"):
            items.append({"title": title, "url": link, "meta": src})
    return items[:30]


def youtube():
    # chart=mostPopular: since YouTube dropped its Trending page (July 2025) this is trending music, movies and gaming.
    # Bracketed bits ("(Official Video)", "[4K]") are dropped from titles: they'd only be noise in the cloud.
    key = os.environ.get("YOUTUBE_API_KEY")
    if not key:
        raise NotConfigured("Set YOUTUBE_API_KEY to enable YouTube")
    q = urlencode({"part": "snippet,statistics", "chart": "mostPopular", "regionCode": "US", "maxResults": 30, "key": key})
    d = http_json("https://www.googleapis.com/youtube/v3/videos?" + q)
    items = []
    for v in d.get("items", []):
        title = re.sub(r"\s*[(\[][^)\]]*[)\]]", "", v["snippet"]["title"]).strip()
        views = int(v.get("statistics", {}).get("viewCount", 0))
        items.append({
            "title": title or v["snippet"]["title"],
            "url": "https://www.youtube.com/watch?v=" + v["id"],
            "meta": f"{v['snippet']['channelTitle']} · {views:,} views",
            "value": views,
        })
    return items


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
    ThreadingHTTPServer((host, port), Handler).serve_forever()

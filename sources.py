"""Snapshot's sources: each fetcher returns [{title, url, meta, value?, story?, ts?, desc?}]. value (optional) is the
popularity count; items that share a story id (a Google trend and its headlines) count as one story; ts (optional) is
when the item was published or started trending, in unix seconds; desc (optional) is the source's own words about the
story (a link's summary, a trend's explanation, other publishers' headlines), kept where it tells what happened rather
than what the thing is, so headlines can be grouped into events (see embed.py). Stdlib only.

Credentials come from the environment:
  REDDIT_CLIENT_ID, REDDIT_CLIENT_SECRET   (reddit.com/prefs/apps -> "script" or "web app")
  X_BEARER_TOKEN                           (X developer portal; paid API tier)
  YOUTUBE_API_KEY                          (Google Cloud console, YouTube Data API v3; free quota)
  GTRENDS_GEO                              (optional; country code for Google Trends, default US; no key needed)
  GITHUB_TOKEN                             (optional; any token lifts GitHub search from 10 to 30 requests a minute)
"""
import base64, html, json, os, re, time
from email.utils import parsedate_to_datetime
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen

UA = "snapshot-prototype/0.1"
_reddit_token = {"value": None, "expires": 0}


def fmt(n):
    return f"{n / 1e6:.1f}M" if n >= 1e6 else f"{n / 1e3:.1f}k" if n >= 1e3 else str(n)


def rfc822(s):
    """An RSS pubDate ("Fri, 13 Nov 2026 07:50:00 -0800") as unix seconds, or None."""
    try:
        return parsedate_to_datetime(s).timestamp() if s else None
    except (TypeError, ValueError):
        return None


def iso(s):
    """An ISO 8601 time ("2026-11-13T12:34:22.114042+00:00", "...Z") as unix seconds, or None."""
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp() if s else None
    except ValueError:
        return None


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
        "https://oauth.reddit.com/r/all/hot?limit=60&raw_json=1",
        headers={"Authorization": f"Bearer {_reddit_token['value']}"},
    )
    return [
        {"title": p["title"], "url": "https://reddit.com" + p["permalink"], "meta": f"r/{p['subreddit']} · {p['ups']}", "value": p["ups"],
         "ts": p.get("created_utc")}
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
        for t in d.get("data", [])[:50]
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
        ts = rfc822(it.findtext("pubDate"))   # when the trend started; its headlines carry no date of their own
        heads = []
        for ni in it.findall("ht:news_item", ns):
            head = (ni.findtext("ht:news_item_title", namespaces=ns) or "").strip()
            link = (ni.findtext("ht:news_item_url", namespaces=ns) or "").strip()
            if not head or not link.startswith("http") or not _EN.search(head):
                continue   # skip headlines in other languages: their words would just be noise
            heads.append((head, link, (ni.findtext("ht:news_item_source", namespaces=ns) or "").strip()))
        # the trend is described by its headlines, and each headline by the trend it came with
        items.append({
            "title": title,
            "url": "https://www.google.com/search?q=" + quote(title),
            "meta": f"{raw} searches" if raw else "",
            "value": n,
            "story": title,
            "ts": ts,
            "desc": " ".join(head for head, _, _ in heads),
        })
        for head, link, src in heads[:2]:
            items.append({"title": head, "url": link, "meta": f"{src} · trending: {title}" if src else f"trending: {title}", "value": n * 0.6, "story": title,
                          "ts": ts, "desc": title})
    return items[:60]


def related_headlines(description, title):
    """Other publishers' headlines for a Google News top story: its description is an HTML list of links, the
    story's own headline among them."""
    heads = [html.unescape(re.sub(r"<[^>]+>", "", a)).strip() for a in re.findall(r"<a\b[^>]*>(.*?)</a>", description or "", re.S)]
    return [h for h in heads if h and h != title]


def google_news():
    # Google News "Top stories" RSS: no key, but no CORS either. Titles end in " - <publisher>", which we strip
    # so publisher names don't pile up in the cloud. No popularity counts: feed order is the ranking. Each story
    # lists the same story's headlines from other publishers: they are its description.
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
            items.append({"title": title, "url": link, "meta": src, "ts": rfc822(it.findtext("pubDate")),
                          "desc": " ".join(related_headlines(it.findtext("description"), title))})
    return items


def youtube():
    # chart=mostPopular: since YouTube dropped its Trending page (July 2025) this is trending music, movies and gaming.
    # Bracketed bits ("(Official Video)", "[4K]") are dropped from titles: they'd only be noise in the cloud.
    key = os.environ.get("YOUTUBE_API_KEY")
    if not key:
        raise NotConfigured("Set YOUTUBE_API_KEY to enable YouTube")
    q = urlencode({"part": "snippet,statistics", "chart": "mostPopular", "regionCode": "US", "maxResults": 50, "key": key})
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
            "ts": iso(v["snippet"].get("publishedAt")),
        })
    return items


def hacker_news():
    ids = http_json("https://hacker-news.firebaseio.com/v0/topstories.json")[:60]
    with ThreadPoolExecutor(8) as pool:
        stories = list(pool.map(lambda i: http_json(f"https://hacker-news.firebaseio.com/v0/item/{i}.json"), ids))
    return [
        {"title": s["title"], "url": s.get("url") or f"https://news.ycombinator.com/item?id={s['id']}",
         "meta": f"{s.get('score', 0)} pts", "value": s.get("score", 0), "ts": s.get("time")}
        for s in stories if s and s.get("title")
    ]


def github():
    # repos created in the last week, by stars: what developers are piling onto right now
    since = (datetime.now(timezone.utc) - timedelta(days=7)).strftime("%Y-%m-%d")
    headers = {"Accept": "application/vnd.github+json"}
    if os.environ.get("GITHUB_TOKEN"):
        headers["Authorization"] = "Bearer " + os.environ["GITHUB_TOKEN"]
    d = http_json(f"https://api.github.com/search/repositories?q=created:>{since}&sort=stars&order=desc&per_page=50",
                  headers=headers)
    return [
        {"title": r["full_name"] + (" — " + r["description"] if r.get("description") else ""), "url": r["html_url"],
         "meta": "★ " + fmt(r["stargazers_count"]), "value": r["stargazers_count"], "ts": iso(r.get("created_at"))}
        for r in d["items"]
    ]


def mastodon():
    out = []   # 20 is the API's page size: take two pages
    links = http_json("https://mastodon.social/api/v1/trends/links?limit=20")
    links += http_json("https://mastodon.social/api/v1/trends/links?limit=20&offset=20")
    for link in links:
        n = sum(int(h["uses"]) for h in link.get("history", [])[:2])
        out.append({"title": link.get("title") or link["url"], "url": link["url"], "meta": fmt(n) + " posts", "value": n,
                    "ts": iso(link.get("published_at")), "desc": (link.get("description") or "").strip()})
    return out


def bluesky():
    # getTrends: the same list as getTrendingTopics, plus when each trend started
    d = http_json("https://public.api.bsky.app/xrpc/app.bsky.unspecced.getTrends?limit=25")   # 25 is the API's max
    return [
        {"title": t["displayName"], "url": t["link"] if t["link"].startswith("http") else "https://bsky.app" + t["link"], "meta": "",
         "ts": iso(t.get("startedAt")), "desc": (t.get("description") or "").strip()}
        for t in d["trends"]
    ]


def wikipedia():
    day = datetime.now(timezone.utc) - timedelta(days=1)   # yesterday is the latest full day of page views
    d = http_json(f"https://wikimedia.org/api/rest_v1/metrics/pageviews/top/en.wikipedia/all-access/{day:%Y/%m/%d}")
    arts = [a for a in d["items"][0]["articles"] if not re.match(r"(Main_Page|Special:|Wikipedia:|Portal:|-)", a["article"])]
    return [
        {"title": a["article"].replace("_", " "), "url": "https://en.wikipedia.org/wiki/" + quote(a["article"], safe="-_.!~*'()"),
         "meta": fmt(a["views"]) + " views", "value": a["views"]}
        for a in arts[:60]
    ]


# (id, name, fetcher), in display order
SOURCES = [
    ("hn", "Hacker News", hacker_news),
    ("gh", "GitHub", github),
    ("reddit", "Reddit", reddit),
    ("x", "X", x_trends),
    ("gtrends", "Google Trends", google_trends),
    ("gnews", "Google News", google_news),
    ("yt", "YouTube", youtube),
    ("masto", "Mastodon", mastodon),
    ("bsky", "Bluesky", bluesky),
    ("wiki", "Wikipedia", wikipedia),
]

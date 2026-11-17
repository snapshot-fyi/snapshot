"""Snapshot's sources: each fetcher returns its list, in the source's own order, as item schema v1 (see schema.py):
[{url, title, value?, about?, since?, extra?}]. Fetchers record what the source said and nothing they concluded:
display text, weights and cleaned-up titles are made from these by schema.view(). They may choose which items to
keep (a language filter, a cap). about is kept where it tells what happened rather than what the thing is (a link's
summary, a trend's explanation, other publishers' headlines), so headlines can be grouped into events (see embed.py).

Credentials come from the environment:
  REDDIT_CLIENT_ID, REDDIT_CLIENT_SECRET   (reddit.com/prefs/apps -> "script" or "web app")
  X_BEARER_TOKEN                           (X developer portal; paid API tier)
  TWITCH_CLIENT_ID, TWITCH_CLIENT_SECRET   (dev.twitch.tv/console/apps: an app, Confidential; free)
  YOUTUBE_API_KEY                          (Google Cloud console, YouTube Data API v3; free quota)
  GTRENDS_GEO                              (optional; country code for Google Trends, default US; no key needed)
"""
import base64, contextvars, html, json, os, re, time
from contextlib import contextmanager
from typing import Any, Iterator
from email.utils import parsedate_to_datetime
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qsl, quote, urlencode, urlsplit, urlunsplit
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from schema import Item, item

UA = "snapshot-prototype/0.1"
_reddit_token: dict[str, Any] = {"value": None, "expires": 0}
_twitch_token: dict[str, Any] = {"value": None, "expires": 0}


def rfc822(s: str | None) -> float | None:
    """An RSS pubDate ("Fri, 13 Nov 2026 07:50:00 -0800") as unix seconds, or None."""
    try:
        return parsedate_to_datetime(s).timestamp() if s else None
    except (TypeError, ValueError):
        return None


def iso(s: str | None) -> float | None:
    """An ISO 8601 time ("2026-11-13T12:34:22.114042+00:00", "...Z") as unix seconds, or None."""
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp() if s else None
    except ValueError:
        return None


class NotConfigured(Exception):
    pass


# ---- what each source answered, byte for byte, so a change to a fetcher's parsing can be replayed (see server.py,
# which keeps these for BODY_DAYS). Recorded per fetch through a context variable, so threads a fetcher starts can
# record too if they run in a copy of its context (see hacker_news). Credentials never go in: query parameters that
# carry them are blanked, headers aren't kept, and a request marked secret (Reddit's token) isn't recorded at all.
_responses: contextvars.ContextVar[list[dict[str, Any]] | None] = contextvars.ContextVar("responses", default=None)
SECRET_PARAMS = {"key", "api_key", "apikey", "token", "access_token", "client_secret", "secret", "password"}


def redact(url: str) -> str:
    """The url with any credential in its query string blanked."""
    parts = urlsplit(url)
    if not parts.query:
        return url
    q = [(k, "REDACTED" if k.lower() in SECRET_PARAMS else v) for k, v in parse_qsl(parts.query, keep_blank_values=True)]
    return urlunsplit(parts._replace(query=urlencode(q, safe=":/,>")))


@contextmanager
def recording() -> Iterator[list[dict[str, Any]]]:
    """Collects every response the fetches inside it receive: [{url, status, body (text) or body64}], in order."""
    got: list[dict[str, Any]] = []
    token = _responses.set(got)
    try:
        yield got
    finally:
        _responses.reset(token)


CREDENTIALS = ("REDDIT_CLIENT_ID", "REDDIT_CLIENT_SECRET", "X_BEARER_TOKEN", "TWITCH_CLIENT_ID", "TWITCH_CLIENT_SECRET",
               "YOUTUBE_API_KEY")


def scrub(body: bytes) -> bytes:
    """The body with any of our credentials or tokens blanked, should a source ever echo one back (an error page
    quoting the request, say)."""
    for s in [os.environ.get(k) for k in CREDENTIALS] + [_reddit_token["value"], _twitch_token["value"]]:
        if s and len(s) >= 6:
            body = body.replace(s.encode(), b"REDACTED")
    return body


def _record(url: str, status: int, body: bytes | None, retry_after: str | None = None) -> None:
    got = _responses.get()
    if got is None:
        return
    r: dict[str, Any] = {"url": redact(url), "status": status}
    if retry_after:
        r["retry_after"] = retry_after
    if body is not None:
        body = scrub(body)
        try:
            r["body"] = body.decode("utf-8")
        except UnicodeDecodeError:
            r["body64"] = base64.b64encode(body).decode()
    got.append(r)


TIMEOUT = 10            # seconds for each connect or read
REQUEST_DEADLINE = 30   # for a whole response: a server trickling a byte every few seconds never trips TIMEOUT


def get(req: Request, secret: bool = False) -> bytes:
    """The body of a response, recorded unless the request is secret. An HTTP error is recorded (its body and any
    Retry-After too), then raised; so is a response that takes longer than REQUEST_DEADLINE (TimeoutError)."""
    deadline = time.monotonic() + REQUEST_DEADLINE
    try:
        with urlopen(req, timeout=TIMEOUT) as r:
            status, chunks = getattr(r, "status", 200), []
            while chunk := r.read1(1 << 16):
                chunks.append(chunk)
                if time.monotonic() > deadline:
                    raise TimeoutError(f"no full answer within {REQUEST_DEADLINE}s")
            body = b"".join(chunks)
    except HTTPError as e:
        if not secret:
            try:
                said = e.read() or None   # a 429's page, say: why it refused
            except Exception:
                said = None
            _record(req.full_url, e.code, said, e.headers.get("Retry-After") if e.headers else None)
        raise
    if not secret:
        _record(req.full_url, status, body)
    return body


def http_json(url: str, headers: dict[str, str] | None = None, data: bytes | None = None, secret: bool = False) -> Any:
    return json.loads(get(Request(url, data=data, headers={"User-Agent": UA, **(headers or {})}), secret))


def reddit() -> list[Item]:
    cid, secret = os.environ.get("REDDIT_CLIENT_ID"), os.environ.get("REDDIT_CLIENT_SECRET")
    if not (cid and secret):
        raise NotConfigured("Set REDDIT_CLIENT_ID and REDDIT_CLIENT_SECRET to enable Reddit")
    if time.time() > _reddit_token["expires"] - 30:
        basic = base64.b64encode(f"{cid}:{secret}".encode()).decode()
        tok = http_json(
            "https://www.reddit.com/api/v1/access_token",
            headers={"Authorization": f"Basic {basic}"},
            data=urlencode({"grant_type": "client_credentials"}).encode(),
            secret=True,   # its answer is the token
        )
        _reddit_token.update(value=tok["access_token"], expires=time.time() + tok.get("expires_in", 3600))
    d = http_json(
        "https://oauth.reddit.com/r/all/hot?limit=60&raw_json=1",
        headers={"Authorization": f"Bearer {_reddit_token['value']}"},
    )
    return [
        item("https://reddit.com" + p["permalink"], p["title"], value=p["ups"], since=p.get("created_utc"),
             extra={"subreddit": p["subreddit"]})
        for p in (c["data"] for c in d["data"]["children"])
    ]


def x_trends() -> list[Item]:
    token = os.environ.get("X_BEARER_TOKEN")
    if not token:
        raise NotConfigured("Set X_BEARER_TOKEN to enable X")
    d = http_json("https://api.x.com/2/trends/by/woeid/1", headers={"Authorization": f"Bearer {token}"})
    return [
        item("https://x.com/search?q=" + t["trend_name"].replace("#", "%23").replace(" ", "%20"), t["trend_name"],
             value=t.get("tweet_count"))
        for t in d.get("data", [])[:50]
    ]


_EN = re.compile(r"\b(the|and|of|to|in|is|for|on|with|as|at|by|says|after|over|from|about|are|was|has|how|why|new|its|his|her)\b", re.I)


def google_trends() -> list[Item]:
    # Google has no public Trends API; this is the "Daily Search Trends" RSS feed that powers trends.google.com/trending.
    # A trend is a bare search phrase ("microsoft ceo"), so each one also brings its top headlines: they carry the
    # names and context (who, what happened) that tie it to stories in the other feeds. The trend and its headlines
    # name the trend in extra.trend, so they count as one story, not three (see schema.view).
    geo = re.sub(r"[^A-Za-z-]", "", os.environ.get("GTRENDS_GEO", "US")) or "US"
    req = Request(f"https://trends.google.com/trending/rss?geo={geo}", headers={"User-Agent": "Mozilla/5.0 " + UA})
    root = ET.fromstring(get(req))
    ns = {"ht": "https://trends.google.com/trending/rss"}
    items = []
    for it in root.iterfind(".//item"):
        title = (it.findtext("title") or "").strip()
        if not title:
            continue
        raw = (it.findtext("ht:approx_traffic", namespaces=ns) or "").strip()
        m = re.match(r"(\d+)\s*([KM]?)", raw.replace(",", ""), re.I)
        n = int(m.group(1)) * {"": 1, "K": 1000, "M": 1000000}[m.group(2).upper()] if m else 0
        since = rfc822(it.findtext("pubDate"))   # when the trend started; its headlines carry no date of their own
        heads = []
        for ni in it.findall("ht:news_item", ns):
            head = (ni.findtext("ht:news_item_title", namespaces=ns) or "").strip()
            link = (ni.findtext("ht:news_item_url", namespaces=ns) or "").strip()
            if not head or not link.startswith("http") or not _EN.search(head):
                continue   # skip headlines in other languages: their words would just be noise
            heads.append((head, link, (ni.findtext("ht:news_item_source", namespaces=ns) or "").strip()))
        # a headline has no count of its own: it pulls with a share of its trend's searches (see schema.view)
        items.append(item("https://www.google.com/search?q=" + quote(title), title, value=n, since=since,
                          extra={"trend": title, "traffic": raw, "headlines": [head for head, _, _ in heads]}))
        for head, link, src in heads[:2]:
            items.append(item(link, head, since=since, extra={"trend": title, "publisher": src}))
    return items[:60]


def related_headlines(description: str | None, title: str) -> list[str]:
    """Other publishers' headlines for a Google News top story: its description is an HTML list of links, the
    story's own headline among them."""
    heads = [html.unescape(re.sub(r"<[^>]+>", "", a)).strip() for a in re.findall(r"<a\b[^>]*>(.*?)</a>", description or "", re.S)]
    return [h for h in heads if h and h != title]


def google_news() -> list[Item]:
    # Google News "Top stories" RSS: no key, but no CORS either. Titles end in " - <publisher>" (schema.view strips
    # it). No popularity counts: feed order is the ranking. Each story lists the same story's headlines from other
    # publishers: they are its about.
    req = Request("https://news.google.com/rss?hl=en-US&gl=US&ceid=US:en", headers={"User-Agent": "Mozilla/5.0 " + UA})
    root = ET.fromstring(get(req))
    items = []
    for it in root.iterfind(".//item"):
        title, link = (it.findtext("title") or "").strip(), (it.findtext("link") or "").strip()
        src = (it.findtext("source") or "").strip()
        own = title[: -len(src) - 3].strip() if src and title.endswith(" - " + src) else title
        if own and link.startswith("http"):
            items.append(item(link, title, since=rfc822(it.findtext("pubDate")),
                              about=" ".join(related_headlines(it.findtext("description"), own)), extra={"publisher": src}))
    return items


def twitch() -> list[Item]:
    """The 100 most-watched English live streams. Stored as Twitch gave them (the stream's title, its game or category,
    the streamer); schema.view() scores them as "Game · Streamer", since the titles are mostly noise ("!drops 24/7")."""
    cid, secret = os.environ.get("TWITCH_CLIENT_ID"), os.environ.get("TWITCH_CLIENT_SECRET")
    if not (cid and secret):
        raise NotConfigured("Set TWITCH_CLIENT_ID and TWITCH_CLIENT_SECRET to enable Twitch")
    if time.time() > _twitch_token["expires"] - 300:   # an app token lasts about 60 days
        tok = http_json("https://id.twitch.tv/oauth2/token",
                        data=urlencode({"client_id": cid, "client_secret": secret,
                                        "grant_type": "client_credentials"}).encode(),
                        secret=True)   # the secret goes in, the token comes back: neither is recorded
        _twitch_token.update(value=tok["access_token"], expires=time.time() + tok.get("expires_in", 3600))
    try:
        d = http_json("https://api.twitch.tv/helix/streams?first=100&language=en",
                      headers={"Client-Id": cid, "Authorization": f"Bearer {_twitch_token['value']}"})
    except HTTPError as e:
        if e.code == 401:   # revoked or expired early: get a new token next poll
            _twitch_token.update(value=None, expires=0)
        raise
    return [
        item("https://www.twitch.tv/" + s["user_login"], s.get("title") or s["user_name"], value=s.get("viewer_count", 0),
             since=iso(s.get("started_at")), extra={"game": s.get("game_name") or "", "streamer": s["user_name"]})
        for s in d.get("data", []) if s.get("user_login")
    ]


def youtube() -> list[Item]:
    # chart=mostPopular: since YouTube dropped its Trending page (July 2025) this is trending music, movies and gaming.
    key = os.environ.get("YOUTUBE_API_KEY")
    if not key:
        raise NotConfigured("Set YOUTUBE_API_KEY to enable YouTube")
    q = urlencode({"part": "snippet,statistics", "chart": "mostPopular", "regionCode": "US", "maxResults": 50, "key": key})
    d = http_json("https://www.googleapis.com/youtube/v3/videos?" + q)
    items = []
    for v in d.get("items", []):
        items.append(item("https://www.youtube.com/watch?v=" + v["id"], v["snippet"]["title"],
                          value=int(v.get("statistics", {}).get("viewCount", 0)), since=iso(v["snippet"].get("publishedAt")),
                          extra={"channel": v["snippet"]["channelTitle"]}))
    return items


def hacker_news() -> list[Item]:
    ids = http_json("https://hacker-news.firebaseio.com/v0/topstories.json")[:60]
    contexts = [contextvars.copy_context() for _ in ids]   # so each request is recorded with this fetch's responses

    def story(c: contextvars.Context, i: int) -> Any:   # one story that fails is left out, not the whole list
        try:
            return c.run(http_json, f"https://hacker-news.firebaseio.com/v0/item/{i}.json")
        except Exception:
            return None
    with ThreadPoolExecutor(8) as pool:
        stories = list(pool.map(story, contexts, ids))
    if ids and not any(stories):
        raise ConnectionError("no story answered")
    return [
        item(s.get("url") or f"https://news.ycombinator.com/item?id={s['id']}", s["title"], value=s.get("score", 0),
             since=s.get("time"))
        for s in stories if s and s.get("title")
    ]


def lemmy() -> list[Item]:
    """lemmy.world's hot list across every community it sees (its own and federated), memes and all: the nearest thing
    to Reddit's front page with an open API (Reddit stopped taking new API requests on 2026-10-31). Posts the instance
    flags NSFW are left out. The url is the post's page on lemmy.world (for a meme that is the thing itself); a link
    post's target goes in extra."""
    d = http_json("https://lemmy.world/api/v3/post/list?sort=Hot&type_=All&limit=50")
    out = []
    for p in d.get("posts", []):
        post, community, counts = p["post"], p.get("community") or {}, p.get("counts") or {}
        if post.get("nsfw") or community.get("nsfw") or post.get("removed") or post.get("deleted"):
            continue
        extra = {"community": community.get("name", ""), "comments": counts.get("comments", 0)}
        if post.get("url"):
            extra["link"] = post["url"]
        out.append(item(f"https://lemmy.world/post/{post['id']}", post["name"], value=counts.get("score", 0),
                        since=iso(post.get("published")), about=(post.get("body") or "").strip()[:500], extra=extra))
    return out


def mastodon() -> list[Item]:
    out = []   # 20 is the API's page size: take two pages
    links = http_json("https://mastodon.social/api/v1/trends/links?limit=20")
    links += http_json("https://mastodon.social/api/v1/trends/links?limit=20&offset=20")
    for link in links:
        n = sum(int(h["uses"]) for h in link.get("history", [])[:2])
        out.append(item(link["url"], link.get("title") or link["url"], value=n, since=iso(link.get("published_at")),
                        about=(link.get("description") or "").strip()))
    return out


def bluesky() -> list[Item]:
    # getTrends: the same list as getTrendingTopics, plus when each trend started
    d = http_json("https://public.api.bsky.app/xrpc/app.bsky.unspecced.getTrends?limit=25")   # 25 is the API's max
    return [
        item(t["link"] if t["link"].startswith("http") else "https://bsky.app" + t["link"], t["displayName"],
             since=iso(t.get("startedAt")), about=(t.get("description") or "").strip())
        for t in d["trends"]
    ]


# (id, name, fetcher), in display order
SOURCES = [
    ("hn", "Hacker News", hacker_news),
    ("lemmy", "Lemmy", lemmy),
    ("reddit", "Reddit", reddit),
    ("x", "X", x_trends),
    ("gtrends", "Google Trends", google_trends),
    ("gnews", "Google News", google_news),
    ("yt", "YouTube", youtube),
    ("twitch", "Twitch", twitch),
    ("masto", "Mastodon", mastodon),
    ("bsky", "Bluesky", bluesky),
]

"""Snapshot's item schema: what one observation of news is, and the working view scoring and the page draw from it.

Item schema v1 (what every fetcher in sources.py returns, and what the raw log stores). At time t, source s showed
text x, pointing to thing u, at position r, perhaps with a count v:
    url     always    identity: "the same thing again"
    title   always    the words a reader sees, exactly as the source gave them
    value   optional  attention as a count, in the source's own unit (position in the list is the other measure)
    about   optional  the source's own extra words about it
    since   optional  when it was published or started trending, unix seconds
    extra   optional  everything else worth keeping, raw, under the source's own names
A field joins the core only once the algorithm needs it from two or more sources; until then it lives in extra.
Nothing derived goes in: no display text, no weights, no cleaned-up titles. Those are conclusions, made by view().

view(sid, items) turns a fetch into the working items cloud.py and server.py score and the page shows:
{title, url, meta, value, ts, desc, story?}. Units never matter there: a count only counts as a share of the
biggest one in the same list. upgrade() reads raw-log lines written before v1, so old logs replay alike.
"""
import math, re
from urllib.parse import quote
from typing import Any, Callable, NotRequired, TypedDict, cast

SCHEMA = 1


class Item(TypedDict):
    """One observation of news, as item schema v1: what a fetcher returns and the stores keep."""
    url: str
    title: str
    value: NotRequired[float]
    about: NotRequired[str]
    since: NotRequired[float]
    extra: NotRequired[dict[str, Any]]


class Working(TypedDict):
    """An item as scoring and the page use it: view()'s conclusions drawn from an Item."""
    title: str
    url: str
    meta: str
    value: float | None
    ts: float | None
    desc: str
    story: NotRequired[str]


def item(url: str, title: str, *, value: float | None = None, about: str | None = None, since: float | None = None,
         extra: dict[str, Any] | None = None) -> Item:
    """An Item from what a source said: anything it didn't say (None, or no words) is left out, not stored empty."""
    it: Item = {"url": url, "title": title}
    if value is not None:
        it["value"] = value
    if about:
        it["about"] = about
    if since is not None:
        it["since"] = since
    if extra is not None:
        it["extra"] = extra
    return it


def _number(x: Any) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)


def valid(it: Any) -> bool:
    """Whether a fetcher's item has v1's shape: a web url, a title with words, and the optional fields of their types.
    The poller leaves out any item that doesn't, so one odd answer from a source (a trend with a null name, a count
    sent as text) costs that item, not every poll after it, and a javascript: link never reaches a card."""
    return (isinstance(it, dict) and isinstance(it.get("url"), str) and re.match(r"https?://", it["url"], re.I) is not None
            and isinstance(it.get("title"), str) and bool(it["title"].strip())
            and all(_number(it[k]) for k in ("value", "since") if k in it)
            and isinstance(it.get("about", ""), str) and isinstance(it.get("extra", {}), dict))


Upgrade = Callable[[str, list[Any], int | None], list[Item]]


def fmt(n: float) -> str:
    """A count for people: 1234 -> 1.2k."""
    return f"{n / 1e6:.1f}M" if n >= 1e6 else f"{n / 1e3:.1f}k" if n >= 1e3 else str(n)

_BRACKETS = re.compile(r"\s*[(\[][^)\]]*[)\]]")
HEADLINE_SHARE = 0.6   # a Google trend's headlines pull with this share of the trend's searches


def _meta(sid: str, it: Item, x: dict[str, Any]) -> str:
    v = it.get("value")
    if sid == "hn":
        return f"{v or 0} pts"
    if sid == "lemmy":
        return f"{x.get('community', '')} · {v or 0} pts"
    if sid == "reddit":
        return f"r/{x.get('subreddit', '')} · {v or 0}"
    if sid == "x":
        return f"{v} posts" if v else ""
    if sid == "gtrends":
        if "trend" in x and "headlines" not in x:   # one of a trend's headlines
            return f"{x['publisher']} · trending: {x['trend']}" if x.get("publisher") else f"trending: {x['trend']}"
        return f"{x['traffic']} searches" if x.get("traffic") else ""
    if sid == "gnews":
        return x.get("publisher", "")
    if sid == "yt":
        return f"{x.get('channel', '')} · {v or 0:,} views"
    if sid == "masto":
        return fmt(v or 0) + " posts"
    if sid == "wiki":
        return fmt(v or 0) + " views"
    return ""


def _title(sid: str, it: Item, x: dict[str, Any]) -> str:
    t = it["title"]
    if sid == "gnews" and x.get("publisher") and t.endswith(" - " + x["publisher"]):
        return t[: -len(x["publisher"]) - 3].strip()   # publisher names would pile up in the cloud
    if sid == "yt":
        return _BRACKETS.sub("", t).strip() or t      # "(Official Video)", "[4K]": noise in the cloud
    return t


def _twitch_games(items: list[Item]) -> list[Working]:
    """Twitch read one game at a time: each game or category its streams carry, in order of its top stream, valued at
    all their viewers and linking to the game's page, with its top streamers on the card. A game is one story, so it
    can't bring itself into the cloud however many people stream it (7 streams of World of Warcraft on an ordinary
    Sunday used to count as 7 stories); it adds Twitch to a game other sources are talking about."""
    games: dict[str, list[Item]] = {}
    for it in items:
        x = it.get("extra") or {}
        games.setdefault(x.get("game") or "", []).append(it)
    out: list[Working] = []
    for game, its in games.items():
        names = [(it.get("extra") or {}).get("streamer", "") for it in its]
        viewers = sum(it.get("value") or 0 for it in its)
        if not game:   # streams without a category: each as itself
            out += [{"title": n or it["title"], "url": it["url"], "meta": f"{fmt(it.get('value') or 0)} watching",
                     "value": it.get("value"), "ts": None, "desc": ""} for it, n in zip(its, names)]
            continue
        top = ", ".join(n for n in names[:3] if n) + (f" +{len(its) - 3}" if len(its) > 3 else "")
        out.append({"title": game, "url": "https://www.twitch.tv/directory/game/" + quote(game, safe=""),
                    "meta": f"{fmt(viewers)} watching · {top}", "value": viewers, "ts": None, "desc": ""})
    return out


def view(sid: str, items: list[Item]) -> list[Working]:
    """The working items for one fetch of source sid, in the same order (Twitch: one per game, see _twitch_games)."""
    if sid == "twitch":
        return _twitch_games(items)
    searches = {it["extra"]["trend"]: it.get("value") or 0 for it in items
                if sid == "gtrends" and "headlines" in (it.get("extra") or {})}   # each trend's own count
    out: list[Working] = []
    for it in items:
        x = it.get("extra") or {}
        w: Working = {"title": _title(sid, it, x), "url": it["url"], "meta": _meta(sid, it, x), "value": it.get("value"),
             "ts": it.get("since"), "desc": it.get("about") or ""}
        if sid == "lemmy" and x.get("link"):
            w["story"] = x["link"]   # one link cross-posted to several communities is one story, not several
        if sid == "gtrends" and "trend" in x:
            w["story"] = x["trend"]   # a trend and its headlines are one story
            if "headlines" in x:
                w["desc"] = " ".join(x.get("headlines", []))   # the trend is described by its headlines,
            else:
                w["desc"] = x["trend"]                          # and each headline by the trend it came with
                w["value"] = searches.get(x["trend"], 0) * HEADLINE_SHARE
        out.append(w)
    return out


def upgrade(sid: str, items: list[Any], v: int | None = None) -> list[Item]:
    """Raw-log items written under schema v (None: before schema v1) as v1 items."""
    if v == SCHEMA:
        return cast(list[Item], items)
    out: list[Item] = []
    for it in items:
        meta, x = it.get("meta") or "", {}
        n: Item = {"title": it["title"], "url": it["url"]}
        if it.get("value") is not None:
            n["value"] = it["value"]
        if it.get("ts") is not None:
            n["since"] = it["ts"]
        if it.get("desc"):
            n["about"] = it["desc"]
        if sid == "gh" and " — " in it["title"]:   # GitHub, dropped as a source on 2026-11-14: its facts stay
            n["title"], n["about"] = it["title"].split(" — ", 1)
        elif sid == "reddit" and meta.startswith("r/"):
            x["subreddit"] = meta[2:].rsplit(" · ", 1)[0]
        elif sid == "gnews" and meta:
            x["publisher"] = meta
        elif sid == "yt" and " · " in meta:
            x["channel"] = meta.rsplit(" · ", 1)[0]
        elif sid == "gtrends" and it.get("story"):
            x["trend"] = it["story"]
            n.pop("about", None)
            if it["story"] == it["title"]:
                x["headlines"] = [it["desc"]] if it.get("desc") else []
                if meta.endswith(" searches"):
                    x["traffic"] = meta[: -len(" searches")]
            else:
                n.pop("value", None)   # a headline's count was the trend's, scaled: view() makes it again
                if " · trending: " in meta:
                    x["publisher"] = meta.split(" · trending: ", 1)[0]
        if x:
            n["extra"] = x
        out.append(n)
    return out

#!/usr/bin/env python3
"""Snapshot's server: polls every source each minute, scores the cloud, remembers
each word (memory.py), and serves the result at /api/cloud next to index.html. It runs
whether or not anyone has the page open. The fetchers, and the
credentials they read from the environment, live in sources.py; the scoring
lives in cloud.py, and the optional headline relatedness test in embed.py.
Run: python3 server.py   (PORT overrides 8765; HOST overrides 127.0.0.1, e.g. 0.0.0.0 in a container;
     SEEN_FILE overrides ./seen.json, e.g. a path on a persistent volume; RAW_DIR overrides the raw log's folder,
     by default raw/ next to SEEN_FILE; DB_FILE overrides the fact store, by default snapshot.db next to SEEN_FILE;
     BODIES_DIR overrides where each source's raw responses go, by default bodies/ next to SEEN_FILE)
"""
import hmac, json, os, threading, time, urllib.parse
from typing import Any, Callable, Iterator
from concurrent.futures import ThreadPoolExecutor, wait
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from urllib.error import HTTPError

import analytics, blocklist, cloud, embed, memory, offsite, preview, rawlog, schema, signature, sources, store, tracker
from sources import SOURCES, NotConfigured

# ---- where runtime data goes: next to the word memory (memory.SEEN_FILE) unless set
RAW_DIR = os.environ.get("RAW_DIR") or os.path.join(os.path.dirname(memory.SEEN_FILE), "raw")   # every fetch, unscored
BODIES_DIR = os.environ.get("BODIES_DIR") or os.path.join(os.path.dirname(memory.SEEN_FILE), "bodies")   # raw responses
BODY_DAYS = 14   # of raw responses: enough to replay a parsing change over two weeks (measured ~30MB a day)
ANALYTICS_FILE = os.environ.get("ANALYTICS_FILE") or os.path.join(os.path.dirname(memory.SEEN_FILE), "analytics.db")   # visits, cookie-free
DB_FILE = os.environ.get("DB_FILE") or os.path.join(os.path.dirname(memory.SEEN_FILE), "snapshot.db")   # every fetch, as facts
SNAPSHOT_FILE = os.path.join(os.path.dirname(memory.SEEN_FILE), "snapshot.json")   # the last cloud, for a restart to serve


# ---- the poller: every minute, fetch the sources that are due, score the cloud and remember it for /api/cloud.
# It runs whether or not anyone has the page open, so usual levels have no gaps.
POLL_EVERY = 60
EVERY: dict[str, int] = {}   # source id -> seconds between its fetches, for a slow or rate-limited source (none now)
# sources no longer fetched, whose stored facts restarts and replays leave out. GitHub (2026-11-14): its headlines were
# repo names, mostly spam forks sharing one description, which the cloud read as one huge story (63% of its size).
# Wikipedia (2026-11-16): its page views come out a day late, and joined no cloud word in a replay of production's
# 13-14 Nov; its live edits (3+ editors on an article in the hour) found about 6 articles on a Sunday evening and
# joined one story.
RETIRED = {"gh", "wiki"}
_feeds: dict[str, dict[str, Any]] = {}   # source id -> {"status": ok|setup|err, "why", "tried_at"}
_snapshot: dict[str, Any] | None = None   # what /api/cloud serves
_embedder = None        # embed.load()'s Embedder, once loaded; None keeps the rules without embeddings


def seed_stories(now: float | None = None) -> None:
    """Rebuild the headline memory from the raw log's last day, so a restart doesn't forget what is new, when a
    headline without a publish time arrived, how each one's pull has been moving, or which ones were updated or came
    back (memory.track_feed), and refill the window from it.
    Each source's first logged fetch in that span is its baseline (old and steady); anything it fetched later is
    dated and tracked from then."""
    now = time.time() if now is None else now
    started = set()
    for t, sid, items in logged(since=now - memory.STORY_FORGET):
        memory.track_feed(sid, items, t, sid not in started)
        _window.add(sid, items, t)
        started.add(sid)
    with memory.lock:   # and what the page last showed: the words sent in the word memory's latest batch
        memory.load_seen()
        latest = max((v[1] for v in memory.seen.values() if len(v) > 1), default=None)
        _window.shown = {k for k, v in memory.seen.items() if len(v) > 1 and v[1] == latest}


# ---- the window: the cloud is scored from the last hour of our own fetches, not just this minute's. Google News and
# Google Trends swap out most of their top headlines within half an hour, so a breaking story's words used to vanish at
# full size the minute two of its headlines rotated out (about 100 words an hour blinked out like that, half of them
# back within 30 minutes). In the window a headline counts in full while its source still carries it, then fades to
# nothing over the hour after we last saw it; so do a failing source's. Only live headlines can bring a word in; fading
# ones can keep a word that was in the last cloud. On the morning's log that left about 50 blink-outs an hour instead of 128, and
# about 138 words instead of 102 (letting fading headlines bring words in too left 71 and 173).
WINDOW = 3600


class Window:
    """Every headline fetched in the last WINDOW seconds, by source, as we last saw it. Fed every successful fetch in
    order: by the poller, and from the raw log on a restart (seed_stories) or a replay, so all three score alike."""

    def __init__(self) -> None:
        self.seen: dict[str, dict[str, tuple[schema.Working, float, float]]] = {}   # sid -> {url: (item, pull, t)}: each headline at its last sighting
        self.latest: dict[str, tuple[float, list[schema.Working]]] = {}   # sid -> (t, items) of its last fetch
        self.shown: set[str] = set()  # the words of the last cloud scored from this window
        self.tracker = tracker.Tracker()   # its events, kept from poll to poll (the poller's is loaded and saved)

    def add(self, sid: str, items: list[schema.Working], t: float) -> None:
        heads = self.seen.setdefault(sid, {})
        for it, w in zip(items, cloud.pulls(items)):
            heads[it["url"]] = (it, w, t)
        self.latest[sid] = (t, items)

    def headlines(self, now: float) -> tuple[dict[str, list[schema.Working]], dict[int, float],
                                             dict[str, list[schema.Working]]]:
        """({source id: headlines}, {id(item): pull}, {source id: live headlines}). Live: its source's last fetch, if
        that missed at most one poll, at its pulls there. The rest: each at its last pull, fading to nothing over the
        WINDOW after we last saw it."""
        feeds: dict[str, list[schema.Working]] = {}
        pull: dict[int, float] = {}
        live: dict[str, list[schema.Working]] = {}
        for sid, heads in self.seen.items():
            last, items = self.latest[sid]
            on = now - last <= EVERY.get(sid, POLL_EVERY) + POLL_EVERY
            if on:
                live[sid] = items
                pull.update((id(it), w) for it, w in zip(items, cloud.pulls(items)))
            for url in [u for u, (_, _, t) in heads.items() if now - t >= WINDOW]:
                del heads[url]
            fading = [(it, w * (1 - (now - t) / WINDOW)) for it, w, t in heads.values() if not (on and t == last)]
            pull.update((id(it), w) for it, w in fading)
            feeds[sid] = (list(items) if on else []) + [it for it, _ in fading]
        return feeds, pull, live


_window = Window()


def logged(since: float, raw_dir: str | None = None, db: str | None = None
           ) -> "Iterator[tuple[float, str, list[schema.Working]]]":
    """Every successful fetch from `since` on, oldest first, as (t, source id, working items): read as item schema v1,
    whatever it was written under, then through schema.view(), as the poller does with each fetch. From the fact
    store (db: another store file than DB_FILE), or from a raw log folder when raw_dir is given or the store can't
    be opened. A RETIRED source's facts stay stored but are left out, so they never come back into the cloud."""
    if raw_dir is None:
        try:
            facts = store.Store(db) if db else _open_store()
        except Exception as e:   # restarts and replays still work, from the raw log
            print(f"fact store unreadable, reading the raw log: {type(e).__name__}: {e}", flush=True)
        else:
            try:
                for t, sid, items, v in facts.read(since):
                    if sid not in RETIRED:
                        yield t, sid, schema.view(sid, schema.upgrade(sid, items, v))
            finally:
                if db:
                    facts.close()
            return
    for t, sid, items in rawlog.read(raw_dir or RAW_DIR, since=since, upgrade=schema.upgrade):
        if sid not in RETIRED:
            yield t, sid, schema.view(sid, items)


def rules_version() -> str:
    """The rules the usual levels are learned under: scoring, the window they follow, and the relatedness test."""
    windows = (f"+usual{memory.USUAL_TAU // 60}m+recent{memory.RECENT_TAU // 60}m+quick{memory.QUICK_TAU // 60}m"
               f"+window{WINDOW // 60}m")
    return f"{cloud.RULES_VERSION}{windows}" + (f"+{embed.NAME}+events{embed.EVENT_SIMILARITY}+{tracker.RULES}"
                                                if _embedder else "")


Fetched = tuple[str, list[schema.Item] | None, str, list[Any], float]


def fetch(fn: Callable[[], list[schema.Item]]) -> Fetched:
    """(status, items, why, responses, retry_after): how the fetch went, every response it received (see
    sources.recording), and how many seconds the source asked us to wait before asking again (0 if it didn't)."""
    with sources.recording() as responses:
        try:
            return "ok", fn(), "", responses, 0
        except NotConfigured as e:
            return "setup", None, str(e), responses, 0
        except HTTPError as e:
            return "err", None, f"upstream HTTP {e.code}", responses, retry_after(e)
        except Exception as e:   # one broken source must never stop the poller
            return "err", None, f"upstream failed: {type(e).__name__}", responses, 0


RETRY_AFTER_MAX = 3600   # a source asking for more than an hour is taken as an hour, so a bad header can't silence it


def retry_after(e: HTTPError) -> float:
    """The seconds an HTTP error's Retry-After header asks for (a number or an HTTP date), 0 without one."""
    v = str((e.headers.get("Retry-After") if e.headers else None) or "").strip()
    if v.isascii() and v.isdigit():
        secs = float(v)
    else:
        at = sources.rfc822(v)   # None for neither
        secs = at - time.time() if at is not None else 0.0
    return min(RETRY_AFTER_MAX, max(0.0, secs))


def events(items: dict[str, list[schema.Working]], tk: tracker.Tracker | None = None, now: float | None = None
           ) -> dict[int, int]:
    """{id(item): event id} for every headline in {source id: items}, grouped on the headline plus what its source says
    about the story (which the cloud itself never shows or scores). Given a Tracker, ids are its persistent events
    (see tracker.py), and a headline no event owns has a negative id of its own; without one, this poll's clusters,
    numbered from 0. Empty without the embedder."""
    if not _embedder:
        return {}
    texts = {id(it): embed.text(it["title"], it.get("desc")) for its in items.values() for it in its}
    ids = _embedder.events(texts.values())
    clusters = {k: ids[t] for k, t in texts.items()}
    if tk is None:
        return clusters
    groups: dict[int, list[tuple[str, str]]] = {}
    for its in items.values():
        for it in its:
            groups.setdefault(clusters[id(it)], []).append((it["url"], tracker.event_text(it)))
    of = tk.step(time.time() if now is None else now, groups, getattr(_embedder, "vec", None))
    return {id(it): of[it["url"]] for its in items.values() for it in its}


def score(window: Window, now: float, save: bool = True) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Score the cloud from a Window's headlines and remember its words: live ones can bring a word in, fading ones
    only keep a word that was in the window's last cloud. Returns (stories, words) for /api/cloud; with the embedder, words count only
    within the events they repeat in, and each story carries its event so the page can place its words together."""
    items, pull, live = window.headlines(now)
    # a headline with a blocked word (slurs, crude words, porn) never reaches the cloud or a card
    items = {sid: [it for it in its if not blocklist.headline_blocked(it["title"])] for sid, its in items.items()}
    live = {sid: [it for it in its if not blocklist.headline_blocked(it["title"])] for sid, its in live.items()}
    ev = events(items, window.tracker, now)
    event = (lambda it: ev[id(it)]) if ev else None
    if ev:   # each event's score, recorded with the events (nothing below reads it yet)
        window.tracker.measure(now, ((ev[id(it)], sid, pull[id(it)]) for sid, its in items.items() for it in its))
    feeds = [(sid, items[sid]) for sid, _, _ in SOURCES if items.get(sid)]
    keys = cloud.story_keys(feeds, event)   # one headline on two sources is one story, here as in build
    words = cloud.build(feeds, event=event, pull=lambda it: pull[id(it)], keys=keys)
    live_ids = {id(it) for its in live.values() for it in its}
    words = [w for w in words if w["key"] in window.shown or
             len({keys[id(it)] for it, sid, _ in w["items"] if id(it) in live_ids}) >= 2]
    window.shown = {w["key"] for w in words}
    stories, out = cloud.payload(words, event)
    out = [w for w in out if not blocklist.blocked(w["key"]) and not blocklist.blocked(w["label"])]   # and to be sure
    if out:
        mem = memory.mark_seen([w["key"] for w in out], {w["key"]: w["score"] for w in out}, now=int(now * 1000),
                        rules=rules_version(), save=save)
        for w in out:
            w["age"], w["rise"] = mem["age"][w["key"]], mem["rise"].get(w["key"], 1.0)
            w["surge"], w["recent"] = mem["surge"].get(w["key"], 0.0), mem["recent"].get(w["key"], 0.0)
        # orange: each word's growth in the last ~15 minutes against the biggest mover's, squared, so only the few real
        # movers glow (half the top growth tints a quarter) and a small word that just entered the cloud barely does.
        # On a replay of production's log this leaves 2-12 orange words a minute, not 19-29.
        top = max(mem["growth"].values(), default=0) or 1
        for w in out:
            w["fresh"] = round((mem["growth"].get(w["key"], 0.0) / top) ** 2, 3)
    return stories, out


REPLAY_SPAN = 4 * memory.USUAL_TAU   # by then a usual level keeps only e^-4 (2%) of where it started. The machine is a shared
                              # CPU throttled to a few CPU-seconds a minute, and no new cloud comes out while this runs
                              # (the last run's stays up: load_snapshot)
REPLAY_STEP = 300    # one batch per 5 minutes of log, not per minute: much the same levels, a fifth of the work


def replay(now: float | None = None) -> int:
    """If the scoring rules changed since seen.json was written (a deploy with new rules), relearn every usual level
    by running the last REPLAY_SPAN of the raw log through the current rules, so rises don't all restart from zero.
    Returns how many batches it replayed: 0 when the rules are unchanged or there is no log yet."""
    now = time.time() if now is None else now
    with memory.lock:
        memory.load_seen()
        if memory.learned == rules_version() and memory.seen:
            return 0
    window, at, last, n = Window(), None, None, 0   # its own: the poller's is refilled by seed_stories()
    for t, sid, items in logged(since=now - REPLAY_SPAN):
        if at is None:
            at = t
        elif last is not None and t - at >= REPLAY_STEP and t != last:   # a new poll past the step: score up to the last one
            score(window, last, save=False)
            n, at = n + 1, t
        window.add(sid, items, t)
        last = t
    if last is not None:
        score(window, last, save=False)
        n += 1
        with memory.lock:
            memory.save_seen()
    return n


_store: store.Store | None = None   # the fact store on DB_FILE, opened on first use (_open_store)


def backfill() -> int:
    """Before the first poll: add to the fact store every raw-log fetch newer than the store's latest for its source,
    oldest first. On the first start with a store that is the whole log; after a crash part way, the rest; after the
    store failed for a while but the log didn't, the fetches it missed. Facts stay in time order, so nothing already
    stored is touched. Returns how many fetches it added. (The raw log has no failed fetches, so none are added.)"""
    facts = _open_store()
    # compared to the millisecond, as both keep times now: a store row from before that, kept to the microsecond,
    # must not make the raw log's copy of the same fetch look newer
    newest = {sid: round(t, store.TIME_DIGITS) for sid, t in facts.newest().items()}
    # read from the oldest of the sources still polled: every attempt is stored, failures too, so that is a poll or two
    # back. A retired source's latest (GitHub's, 2026-11-14) made every restart read the whole log, up to 30 days
    polled = [t for sid, t in newest.items() if sid in {s for s, _, _ in SOURCES}]
    n = 0
    for t, sid, items in rawlog.read(RAW_DIR, since=min(polled, default=0), upgrade=schema.upgrade):
        if round(t, store.TIME_DIGITS) > newest.get(sid, float("-inf")):
            facts.add(t, sid, "ok", items=items, schema=schema.SCHEMA)
            n += 1
    return n


def _open_store() -> store.Store:
    """The server's fact store on DB_FILE, opened on first use."""
    global _store
    if _store is None:
        _store = store.Store(DB_FILE)
    return _store


def record(t: float, sid: str, status: str, why: str, items: list[schema.Item] | None) -> None:
    """Add one fetch to the fact store. A store that can't open or write is reported and retried next time: the
    cloud never waits on it."""
    global _store
    try:
        _open_store().add(t, sid, status, why, items, schema.SCHEMA if status == "ok" else None)
    except Exception as e:   # whatever went wrong, this poll's cloud still goes out
        print(f"fact store failed: {type(e).__name__}: {e}", flush=True)
        if _store is not None:
            try:
                _store.close()
            except Exception:
                pass
        _store = None


EVENTS_SHOWN = 10   # events listed above the cloud


def top_events(window: Window, stories: list[dict[str, Any]], now: float) -> list[dict[str, Any]]:
    """The events behind the cloud's stories, biggest surge first, up to EVENTS_SHOWN, each with its signature (the
    words that set it apart from the window's other events; see signature.py) for the page to list above the cloud.
    Its stories carry its id, which is how the page ties an event to its words. Every SCORE_EVERY it also names every
    event of 2+ headlines, so the tracker keeps each one's signatures over time."""
    tk = window.tracker
    heads: dict[int, list[str]] = {}   # event -> its headlines in the window
    for its in window.headlines(now)[0].values():
        for it in its:
            if blocklist.headline_blocked(it["title"]):   # as in score(): its words never name an event either
                continue
            k = tk.owner.get(it["url"])
            if k is not None and it["title"] not in heads.setdefault(k, []):
                heads[k].append(it["title"])
    shown = {s["event"] for s in stories if s.get("event", -1) > 0 and s["event"] in tk.alive}
    ranked = sorted(shown, key=lambda k: (-tk.alive[k].surge, -tk.alive[k].pull, k))[:EVENTS_SHOWN]
    df = signature.background(heads)
    if tk.naming_due(now):   # every event of 2+ headlines, for its history (tracker.Tracker.name)
        tk.name(now, {k: signature.signature(hs, df, len(heads)) for k, hs in heads.items() if k in tk.alive and len(hs) >= 2})
    # shaded as words are: recent, the share of its surge from the last hour (dark while climbing, light once it
    # stops), and fresh, its growth in the last ~15 minutes against the fastest-growing event's, squared
    top = max((e.growth for e in tk.alive.values() if e.at == now), default=0.0) or 1.0
    return [{"id": k, "signature": signature.signature(heads.get(k, []), df, len(heads)),
             "surge": round(tk.alive[k].surge, 3), "recent": round(tk.alive[k].rising, 3),
             "fresh": round((tk.alive[k].growth / top) ** 2, 3), "sources": tk.alive[k].sources,
             "headlines": tk.alive[k].heads}
            for k in ranked]


def load_events(now: float | None = None) -> None:
    """Before the first poll: pick up the events the last run was following, so their ids carry on."""
    _window.tracker = tracker.load(_open_store().db, tracker.rules(), time.time() if now is None else now)


def save_events() -> None:
    """Write this poll's event changes next to the facts. Like the facts, never at the cloud's expense: on failure
    they are kept and written with the next poll's."""
    if not _window.tracker.keep:
        return
    try:
        tracker.save(_open_store().db, _window.tracker, tracker.rules())
    except Exception as e:
        print(f"saving events failed: {type(e).__name__}: {e}", flush=True)


# Each poll waits at most FETCH_DEADLINE for its sources; one still going is marked failed for this poll and left to
# finish on its own (sources.get gives up on a response after sources.REQUEST_DEADLINE). urlopen's timeout is per socket
# read, so a server trickling a byte every few seconds used to hold the whole cloud: 80s in a test.
FETCH_DEADLINE = 40
# A failing source is asked again after 1, 2, 4, 8 minutes, then every BACKOFF_MAX, or later if it said so (Retry-After),
# instead of every minute: Google News answered 429 for three minutes after a restart on 2026-11-16 while we kept asking.
BACKOFF_MAX = 900


def due(sid: str, now: float) -> bool:
    f = _feeds.get(sid, {})
    return now - f.get("tried_at", 0) >= max(EVERY.get(sid, POLL_EVERY), f.get("wait", 0)) - 5


def poll_once(now: float | None = None) -> dict[str, Any]:
    global _snapshot
    now = time.time() if now is None else now
    todo = [(sid, fn) for sid, _, fn in SOURCES if due(sid, now)]
    pool = ThreadPoolExecutor(max(1, len(todo)))
    futures = [pool.submit(fetch, fn) for _, fn in todo]
    wait(futures, timeout=FETCH_DEADLINE)
    pool.shutdown(wait=False, cancel_futures=True)   # a late one finishes in the background; its answer is dropped
    late: Fetched = ("err", None, "upstream too slow", [], 0)
    results = [f.result() if f.done() else late for f in futures]
    for (sid, _), (status, items, why, responses, asked) in zip(todo, results):
        if status == "ok" and items is not None:   # an ok fetch always has its list
            kept = [it for it in items if schema.valid(it)]
            if len(kept) < len(items):
                print(f"{sid}: left out {len(items) - len(kept)} malformed items", flush=True)
            items = kept
        fails = _feeds.get(sid, {}).get("fails", 0) + 1 if status == "err" else 0
        backoff = min(BACKOFF_MAX, POLL_EVERY * 2 ** (fails - 1)) if fails else 0
        _feeds.setdefault(sid, {}).update(status=status, why=why, tried_at=now, fails=fails, wait=max(backoff, asked))
        if status == "ok" and items is not None:
            try:
                rawlog.append(RAW_DIR, now, sid, items, v=schema.SCHEMA)   # the facts, not the view
            except Exception as e:
                print(f"raw log failed: {e}", flush=True)   # the cloud still works if the disk doesn't
        record(now, sid, status, why, items)
        if responses:   # failures too: what a source said when it broke is worth keeping
            try:
                rawlog.write(BODIES_DIR, now, {"src": sid, "responses": responses}, BODY_DAYS)
            except Exception as e:
                print(f"raw responses failed: {e}", flush=True)
        if status == "ok" and items is not None:   # facts first, then the conclusions, which one source can't break
            try:
                _window.add(sid, schema.view(sid, items), now)
            except Exception as e:
                print(f"{sid}: its items couldn't be read: {type(e).__name__}: {e}", flush=True)
                _feeds[sid].update(status="err", why=f"unreadable: {type(e).__name__}")
    memory.mark_stories(_window.headlines(now)[2], now)
    stories, out = score(_window, now)
    for s in stories:
        fetched = memory.story_seen.get(s["url"], [0])[0]
        oldest, newest, _, back = memory.story_times.get((s["source"], s["url"]), [0.0, 0.0, 0.0, 0.0])
        # its newest publish time, or with none from its source (X) when we first fetched it. Google News moves an
        # article's time as its outlet updates it, and serves the old time and the new by turns: on 13-14 Nov 27 of the
        # 77 articles it moved went back and forth, so their cards read "7h" one minute and "20m ago" the next
        s["ts"] = max(s["ts"] or 0, newest) or fetched or None
        # and for a story updated since, or back on its source's list after an hour away, when it first appeared: the
        # card leads with the later of the two and adds that ("back 12m ago · first 9h ago"), so it doesn't read as
        # old news, nor as new
        first = oldest or fetched
        if first and s["ts"] and first < s["ts"]:
            s["first"] = first
        if back:
            s["back"] = back
        # new: published (or first fetched) within the last hour, not just new to a feed: a 16-hour-old
        # article that only now reached Google News's top stories isn't news you haven't seen
        s["new"] = bool(s["ts"]) and now - s["ts"] < memory.RECENT_TAU
    # each story's marker, in the cloud's own terms: pull (how near the top of its feed), recent (still climbing this
    # hour) and fresh (its pull's growth in the last ~15 minutes against the fastest climber's among these, squared)
    mem = [memory.story_seen.get(s["url"]) for s in stories]
    top = max((v[5] for v in mem if v and len(v) > 7), default=0) or 1
    for s, v in zip(stories, mem):
        if v is not None and len(v) > 7:
            s["pull"], s["recent"], s["fresh"] = v[7], v[6], round((v[5] / top) ** 2, 3)
        else:
            s["pull"], s["recent"], s["fresh"] = None, 0.0, 0.0
    listed: list[dict[str, Any]] = []
    try:
        listed = top_events(_window, stories, now) if _embedder else []
    except Exception as e:   # the cloud goes out without its list
        print(f"listing events failed: {type(e).__name__}: {e}", flush=True)
        listed = []
    save_events()   # after the list, which names the events
    _snapshot = {
        "updated": int(now * 1000),
        # a source without its credentials isn't listed: visitors can't set it up, and its note names our settings
        # (Reddit closed new API access on 2026-10-31; X's costs money)
        "sources": [{"id": sid, "name": name, "status": _feeds.get(sid, {}).get("status", "err"), "why": _feeds.get(sid, {}).get("why", "")}
                    for sid, name, _ in SOURCES if _feeds.get(sid, {}).get("status") != "setup"],
        "stories": stories,
        "words": out,
        "events": listed,
    }
    save_snapshot(_snapshot)
    return _snapshot


# ---- the last cloud, kept on disk so a restart serves it until its own first poll is out, instead of a blank page.
# A deploy's first poll came about 12s after the old server stopped (2026-11-17), and under new rules it waits for
# replay() too: 13.5s on one laptop core for production's 23h log, a minute or more on Fly's shared CPU. The saved
# cloud is what visitors saw a minute before, under the old rules if they changed; the page reads it as any other
# (an open tab already reads one run's clouds with another run's page) and says it is from before a restart.
RESTORE_MAX = WINDOW   # older than this, a saved cloud was scored from another hour of news: not served


def save_snapshot(snap: dict[str, Any]) -> None:
    """Write the cloud to SNAPSHOT_FILE whole or not at all (a stop mid-write leaves the one before). Never at the cloud's
    expense: a disk that fails is reported and tried again next poll."""
    try:
        with open(SNAPSHOT_FILE + ".tmp", "w") as f:
            json.dump(snap, f)
        os.replace(SNAPSHOT_FILE + ".tmp", SNAPSHOT_FILE)
    except (OSError, TypeError, ValueError) as e:
        print(f"saving the cloud failed: {type(e).__name__}: {e}", flush=True)


def load_snapshot(now: float | None = None) -> bool:
    """Before serving: the cloud the last run saved, marked "restored", unless it is older than RESTORE_MAX. Returns
    whether there was one; without it /api/cloud answers 503 until the first poll, as on a first start."""
    global _snapshot
    now = time.time() if now is None else now
    try:
        with open(SNAPSHOT_FILE) as f:
            snap = json.load(f)
        if now - snap["updated"] / 1000 > RESTORE_MAX:
            return False
    except (OSError, ValueError, TypeError, KeyError):   # none yet, or not one of ours
        return False
    _snapshot = {**snap, "restored": True}
    return True


def poll_forever() -> None:
    try:
        started = time.time()
        n = backfill()
        if n:
            print(f"added {n} fetches from the raw log to the fact store in {time.time() - started:.1f}s", flush=True)
    except Exception as e:   # the poller runs without it; the next start tries again
        print(f"fact store backfill failed: {type(e).__name__}: {e}", flush=True)
    try:
        seed_stories()
    except Exception as e:   # without it the first poll is the baseline, as on a fresh start
        print(f"seeding headlines failed: {type(e).__name__}: {e}", flush=True)
    try:
        load_events()
    except Exception as e:   # events start afresh: new ids, nothing else lost
        print(f"loading events failed: {type(e).__name__}: {e}", flush=True)
    try:
        started = time.time()
        n = replay()
        if n:
            print(f"replayed {n} batches of the raw log under the new rules in {time.time() - started:.1f}s", flush=True)
    except Exception as e:   # a bad replay must not stop polling: the usual levels just restart as before
        print(f"replay failed: {type(e).__name__}: {e}", flush=True)
    while True:
        started = time.time()
        try:
            snap = poll_once()
            live = sum(s["status"] == "ok" for s in snap["sources"])
            print(f"polled: {live}/{len(snap['sources'])} sources, {len(snap['words'])} words in {time.time() - started:.1f}s", flush=True)
        except Exception as e:
            print(f"poll failed: {type(e).__name__}: {e}", flush=True)
        time.sleep(max(1, POLL_EVERY - (time.time() - started)))


def start_polling() -> None:
    """The poller's thread: the embedding model, then poll_forever(). The model loads here, after the server is already
    answering with its saved cloud: it took about 3s of a deploy's 12s on the production machine (2026-11-17)."""
    global _embedder
    try:
        _embedder, why = embed.load()
    except Exception as e:   # a damaged model must not keep the poller from starting: in this thread that would leave
        # the saved cloud up, "Restarting", for good; without the model the cloud goes on without events
        _embedder, why = None, f"the model failed to load: {type(e).__name__}: {e}"
    print(f"related stories: {embed.NAME}" if _embedder else f"related stories: off, {why}", flush=True)
    poll_forever()


# the files the page may fetch, by path: the page, and what installing it as an app needs (manifest and icons). Nothing
# else is served, so the .py files and runtime data never leak.
STATIC = {"/": "index.html", "/index.html": "index.html", "/manifest.webmanifest": "manifest.webmanifest",
          "/icon.svg": "icons/icon.svg"} | {
    f"/icons/{n}": f"icons/{n}" for n in [f"icon-{t}-{s}.png" for t in ("light", "dark") for s in (192, 512)]
    + ["apple-touch-icon-light.png", "apple-touch-icon-dark.png"]}


# ---- the link preview (/og.png): the live cloud as a picture, redrawn at most every PREVIEW_EVERY seconds. The page's
# og:image link carries the same 5-minute stamp (?t=), so a link shared now gets today's picture, not one a platform
# cached last week.
PREVIEW_EVERY = 300
_preview: dict[str, Any] = {"at": 0.0, "png": None}
_preview_lock = threading.Lock()


def preview_png(now: float | None = None) -> bytes | None:
    now = time.time() if now is None else now
    with _preview_lock:
        if _preview["png"] is None or now - _preview["at"] >= PREVIEW_EVERY:
            try:
                png = preview.render(_snapshot)
            except Exception as e:   # a bad picture must never break the page
                print(f"preview failed: {type(e).__name__}: {e}", flush=True)
                png = None
            if png:
                _preview.update(at=now, png=png)
        return _preview["png"]


# ---- visit counting (analytics.py): opened on first use; if it fails, the page and the cloud carry on uncounted
_analytics: analytics.Analytics | None = None
_analytics_lock = threading.Lock()


def _counter() -> analytics.Analytics | None:
    global _analytics
    with _analytics_lock:
        if _analytics is None:
            try:
                _analytics = analytics.Analytics(ANALYTICS_FILE)
            except Exception as e:
                print(f"analytics unavailable: {type(e).__name__}: {e}", flush=True)
        return _analytics


class Server(ThreadingHTTPServer):
    # the stdlib's backlog of 5 waiting connections overflowed when every open page fetched a new cloud at once: in a
    # load test (loadtest.py, 3,000 viewers on one CPU, 2026-11-15) 1% of those fetches waited a full second for a
    # dropped connection to be retried
    request_queue_size = 512


class Handler(SimpleHTTPRequestHandler):
    extensions_map = {**SimpleHTTPRequestHandler.extensions_map, ".webmanifest": "application/manifest+json"}

    def log_request(self, code: int | str = "-", size: int | str = "-") -> None:
        # the 10-second "nothing new" checks would be one log line per open page every 10 seconds
        if code != 204:
            super().log_request(code, size)

    def end_headers(self) -> None:
        # the page, its app files and the cloud are always checked with the server, so an installed app or a reopened
        # tab never shows a stale page or cloud (an unchanged file still comes back as a small 304)
        self.send_header("Cache-Control", "no-cache")
        super().end_headers()

    def send_json(self, status: int, body: Any) -> None:
        raw = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def client(self) -> tuple[str, str]:
        """The visitor's IP (Fly's proxy passes it on) and browser string, only ever hashed by analytics.py."""
        return self.headers.get("Fly-Client-IP") or self.client_address[0], self.headers.get("User-Agent", "")

    def send_html(self, status: int, page: str) -> None:
        raw = page.encode()
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def small_body(self, cap: int = 2048) -> bytes:
        """A request's body if it is at most cap bytes (a beacon, a sign-in), else nothing. A negative length used to
        read to the end of the connection, past the cap."""
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return b""
        return self.rfile.read(n) if 0 <= n <= cap else b""

    def do_POST(self) -> None:
        if self.path == "/stats":
            return self.sign_in()
        if self.path != "/api/hit":
            return self.send_error(404)
        try:
            body = json.loads(self.small_body() or b"{}")
            counter = _counter()
            if counter and isinstance(body, dict):
                counter.hit(*self.client(), body)
        except Exception as e:   # a bad beacon is dropped; counting never breaks the page
            print(f"analytics hit failed: {type(e).__name__}: {e}", flush=True)
        self.send_response(204)
        self.end_headers()

    # The private /stats page, with STATS_PASSWORD (a Fly secret; no page at all without it): a sign-in form a password
    # manager can fill (the browser's own basic-auth box was one they skip), then 30 days of a cookie for /stats only.
    # /stats.json is the same report for a script holding STATS_KEY (stats.py), and nothing else opens with that key.
    def stats(self) -> None:
        password, counter = os.environ.get("STATS_PASSWORD", ""), _counter()
        if not password or not counter:
            return self.send_error(404)
        if not analytics.signed_in(self.headers.get("Cookie"), password):
            return self.send_html(200, analytics.sign_in_page())
        self.send_html(200, analytics.page(counter.report()))

    def sign_in(self) -> None:
        password, counter = os.environ.get("STATS_PASSWORD", ""), _counter()
        if not password or not counter:
            return self.send_error(404)
        if not hmac.compare_digest(analytics.password_given(self.small_body()).encode(), password.encode()):
            print("stats: sign-in with a wrong password", flush=True)
            time.sleep(1)   # a guess a second per connection, and a strong password: guessing it isn't a plan
            return self.send_html(401, analytics.sign_in_page(wrong=True))
        self.send_response(303)   # back to the page by GET, which a password manager takes as signed in
        self.send_header("Location", "/stats")
        self.send_header("Set-Cookie", analytics.set_cookie(password))
        self.send_header("Content-Length", "0")
        self.end_headers()

    def stats_json(self) -> None:
        key, counter = os.environ.get("STATS_KEY", ""), _counter()
        if not key or not counter:
            return self.send_error(404)
        if not analytics.key_ok(self.headers.get("Authorization"), key):
            return self.send_json(401, {"error": "needs the stats key"})
        self.send_json(200, counter.report())

    def do_GET(self) -> None:
        path, _, query = self.path.partition("?")
        if path == "/stats":
            return self.stats()
        if path == "/stats.json":
            return self.stats_json()
        if path == "/api/cloud":
            if not _snapshot:
                return self.send_json(503, {"error": "warming up"})
            # ?since=<updated> from a page that already has that cloud: 204, nothing to send. Lets the page check every
            # few seconds and pick up each new cloud as soon as it is out, for a few bytes when nothing changed.
            since = urllib.parse.parse_qs(query).get("since", [""])[0]
            if since:   # an open page checking in: counts it as watching now
                try:
                    counter = _counter()
                    if counter:
                        counter.check(*self.client())
                except Exception:
                    pass
            if since.isdigit() and int(since) >= _snapshot["updated"]:
                self.send_response(204)
                self.end_headers()
                return
            return self.send_json(200, _snapshot)
        if path == "/og.png":
            png = preview_png()
            if not png:
                return self.send_error(404)
            self.send_response(200)
            self.send_header("Content-Type", "image/png")
            self.send_header("Content-Length", str(len(png)))
            self.end_headers()
            self.wfile.write(png)
            return
        if STATIC.get(path) == "index.html":
            # the preview link gets the current 5-minute stamp, so platforms that cache by URL fetch a fresh picture
            with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "index.html"), "rb") as f:
                page = f.read().replace(b"/og.png\"", f"/og.png?t={int(time.time() // PREVIEW_EVERY)}\"".encode())
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(page)))
            self.end_headers()
            self.wfile.write(page)
            return
        if path not in STATIC:
            return self.send_error(404)
        self.path = "/" + STATIC[path]
        return super().do_GET()


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8765"))
    host = os.environ.get("HOST", "127.0.0.1")
    # the last run's cloud first, then listening, and only then the model and the poller: a restart answers with that
    # cloud within a second of starting, and the health check finds the server up
    restored = load_snapshot()
    httpd = Server((host, port), Handler)
    print(f"Snapshot on http://{host}:{port}, " + ("serving the last run's cloud until the first poll" if restored
                                                   else "no recent saved cloud: warming up until the first poll"), flush=True)
    threading.Thread(target=start_polling, daemon=True).start()
    bucket = offsite.from_env()   # off-site copies of the raw log and the fact store (R2_* secrets), in their own thread
    print(f"off-site copies: {bucket!r}" if bucket else "off-site copies: off, R2_* not set", flush=True)
    if bucket:
        threading.Thread(target=offsite.run, args=(bucket, RAW_DIR, DB_FILE), daemon=True).start()
    httpd.serve_forever()

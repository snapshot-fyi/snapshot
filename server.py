#!/usr/bin/env python3
"""Snapshot's server: polls every source each minute, scores the cloud, remembers
each word, and serves the result at /api/cloud next to index.html. It runs
whether or not anyone has the page open. The fetchers, and the
credentials they read from the environment, live in sources.py; the scoring
lives in cloud.py, and the optional headline relatedness test in embed.py.
Run: python3 server.py   (PORT overrides 8765; HOST overrides 127.0.0.1, e.g. 0.0.0.0 in a container;
     SEEN_FILE overrides ./seen.json, e.g. a path on a persistent volume; RAW_DIR overrides the raw log's folder,
     by default raw/ next to SEEN_FILE; DB_FILE overrides the fact store, by default snapshot.db next to SEEN_FILE;
     BODIES_DIR overrides where each source's raw responses go, by default bodies/ next to SEEN_FILE)
"""
import json, math, os, threading, time, urllib.parse
from typing import Any, Iterator
from concurrent.futures import ThreadPoolExecutor
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from urllib.error import HTTPError

import cloud, embed, rawlog, schema, signature, sources, store, tracker
from sources import SOURCES, NotConfigured

# ---- word memory, shared by every visitor (so "new" means new to the server, not to one page load):
# when each cloud word was first seen, and its usual level, a slow running average of its score.
SEEN_FILE = os.environ.get("SEEN_FILE") or os.path.join(os.path.dirname(os.path.abspath(__file__)), "seen.json")
RAW_DIR = os.environ.get("RAW_DIR") or os.path.join(os.path.dirname(SEEN_FILE), "raw")   # every fetch, unscored
BODIES_DIR = os.environ.get("BODIES_DIR") or os.path.join(os.path.dirname(SEEN_FILE), "bodies")   # raw responses
BODY_DAYS = 14   # of raw responses: enough to replay a parsing change over two weeks (measured ~30MB a day)
DB_FILE = os.environ.get("DB_FILE") or os.path.join(os.path.dirname(SEEN_FILE), "snapshot.db")   # every fetch, as facts
SEEN_FORGET = 7 * 86400   # drop a word after a week of not being sent, so it counts as new if it ever returns
# Three running averages of each word's score, one per question the page answers (all in seconds):
USUAL_TAU = 6 * 3600      # size: how far above its last ~6 hours, so a big story stays big for the day
RECENT_TAU = 3600         # gray: how much of that growth came in the last hour; a story that stopped growing goes light
QUICK_TAU = 15 * 60       # orange: how much it grew in the last ~15 minutes, against the cloud's biggest mover
RISE_K = 1.0              # damping, in score units: a brand-new word scoring s rises to (s + k) / k, not to infinity
_seen: Any = None        # key -> [first_seen_ms, last_seen_ms, usual, quick, recent], loaded lazily by _load_seen()
_seen_lock = threading.Lock()
_rules = None             # the cloud.RULES_VERSION the usual levels were learned under
_last_batch = 0           # ms of the previous batch, to tell "absent from the cloud" from "nobody was looking"


def _load_seen():
    global _seen, _rules
    if _seen is not None:
        return
    try:
        with open(SEEN_FILE) as f:
            stored = json.load(f)
    except (OSError, ValueError):
        stored = {}
    if "words" in stored:
        _seen, _rules = stored["words"], stored.get("rules")
    else:                 # the older file was just the words, before usual levels were versioned
        _seen, _rules = stored, None


def _save_seen():
    try:
        with open(SEEN_FILE + ".tmp", "w") as f:
            json.dump({"rules": _rules, "words": _seen}, f)
        os.replace(SEEN_FILE + ".tmp", SEEN_FILE)
    except OSError:
        pass   # in-memory tracking still works if the disk doesn't


def _follow(level, score, gap, absent, tau):
    """A running average over about tau seconds, `gap` ms after it was last updated: decayed for time the word spent out
    of the cloud (score 0), then stepped toward score. Returns (level before this sample, level after)."""
    level = score if level is None else level
    if absent:
        level *= math.exp(-gap / 1000 / tau)
    return level, round(level + (score - level) * (1 - math.exp(-max(0, gap) / 1000 / tau)), 4)


def mark_seen(keys, scores=None, now=None, rules=None, save=True):
    """Record these words. Returns {key: ms since first seen}, or with scores ({key: score}) also, against each word's
    levels before this sample: {"age": {...}, "rise": {key: (score + k) / (usual + k)},
    "surge": {key: how far score is above usual (6h), 0 if not},
    "growth": {key: how far score is above quick (15m), 0 if not: a brand-new word's whole score},
    "recent": {key: the share of its surge that came in the last hour (score above recent, over score above usual),
               0-1: 1 while it is still climbing, falling toward 0 once it stops, 0 with no surge}}.

    The very first batch on an empty store is the baseline: those words count as first seen at time 0 and as at their
    usual level, otherwise a fresh install would paint the whole cloud as new and rising. A word that missed the
    previous batch was out of the cloud (score 0) since it was last seen, so its usual level decays for that time.
    When the scoring rules change, every usual level restarts from the word's next score; first-seen times stay
    (replay() then relearns them from the raw log). save=False keeps it in memory, for replays."""
    global _seen, _last_batch, _rules
    now = int(time.time() * 1000) if now is None else now
    rules = cloud.RULES_VERSION if rules is None else rules
    scores = scores or {}
    with _seen_lock:
        _load_seen()
        if scores and _rules != rules:
            for v in _seen.values():
                del v[2:]         # no usual level: the next score becomes it
            _rules = rules
        baseline = not _seen
        rise, surge, growth, recent = {}, {}, {}, {}
        for k in keys:
            score = scores.get(k)
            v = _seen.get(k)
            if v is None:
                v = _seen[k] = [0 if baseline else now, now] + [score if baseline else 0.0] * 3
            while len(v) < 5:
                v.append(score)   # stored before this level existed: take today's score as it, not as a spike
            if score is None:
                v[1] = now
                continue
            gap, absent = now - v[1], v[1] < _last_batch
            usual, v[2] = _follow(v[2], score, gap, absent, USUAL_TAU)
            quick, v[3] = _follow(v[3], score, gap, absent, QUICK_TAU)
            hour, v[4] = _follow(v[4], score, gap, absent, RECENT_TAU)
            v[1] = now
            rise[k] = round((score + RISE_K) / (usual + RISE_K), 3)
            surge[k] = round(max(0.0, score - usual), 3)
            growth[k] = round(max(0.0, score - quick), 3)
            recent[k] = round(min(1.0, max(0.0, (score - hour) / (score - usual))), 3) if score > usual else 0.0
        _last_batch = now
        for k in [k for k, v in _seen.items() if now - v[1] > SEEN_FORGET * 1000]:
            del _seen[k]
        if save:
            _save_seen()
        ages = {k: now - _seen[k][0] for k in keys}   # ages, so browser clock skew can't matter
        return {"age": ages, "rise": rise, "surge": surge, "growth": growth, "recent": recent} if scores else ages


# ---- the poller: every minute, fetch the sources that are due, score the cloud and remember it for /api/cloud.
# It runs whether or not anyone has the page open, so usual levels have no gaps.
POLL_EVERY = 60
EVERY: dict[str, int] = {}   # source id -> seconds between its fetches, for a slow or rate-limited source (none now)
# sources no longer fetched, whose stored facts restarts and replays leave out. GitHub (2026-11-14): its headlines were
# repo names, mostly spam forks sharing one description, which the cloud read as one huge story (63% of its size).
RETIRED = {"gh"}
_feeds: dict[str, dict[str, Any]] = {}   # source id -> {"status": ok|setup|err, "why", "tried_at"}
_snapshot = None        # what /api/cloud serves
_embedder = None        # embed.load()'s Embedder, once loaded; None keeps the rules without embeddings


# ---- headline memory, from every source whether or not a headline reaches the cloud: when each one (by URL) was
# first fetched, so headlines whose source gives no publish time can still be dated and marked new, and the same three
# running averages a word has, of its pull (how near the top of its feed it is), so the card can show which of a
# word's stories are climbing even when they aren't new.
_story_seen: dict[str, list[float]] = {}   # url -> [first_seen_s, last_seen_s, usual, quick, recent, growth, recent_share, pull]
STORY_FORGET = 86400    # drop a headline a day after it was last fetched


def _track_story(it, pull, t, base):
    """One fetch of a headline at time t (s) with this pull. base: it was in its source's baseline fetch, so it counts
    as old and steady rather than new and climbing."""
    v = _story_seen.get(it["url"])
    if v is None:
        v = _story_seen[it["url"]] = [0 if base else t, t] + [pull if base else 0.0] * 3
    while len(v) < 5:
        v.append(pull)    # remembered from before pull levels: steady at today's pull
    gap = max(0, t - v[1]) * 1000
    usual, v[2] = _follow(v[2], pull, gap, False, USUAL_TAU)
    quick, v[3] = _follow(v[3], pull, gap, False, QUICK_TAU)
    hour, v[4] = _follow(v[4], pull, gap, False, RECENT_TAU)
    growth = max(0.0, pull - quick)
    share = min(1.0, max(0.0, (pull - hour) / (pull - usual))) if pull > usual else 0.0
    v[1:] = [max(v[1], t)] + v[2:5] + [round(growth, 4), round(share, 3), round(pull, 3)]


def mark_stories(feeds, now):
    """Record every headline in {source id: items}. The first call on an empty memory is the baseline: those
    headlines count as old, so a fresh start doesn't mark everything new."""
    baseline = not _story_seen
    for items in feeds.values():
        for it, pull in zip(items, cloud.pulls(items)):
            _track_story(it, pull, now, baseline)
    for u in [u for u, v in _story_seen.items() if now - v[1] > STORY_FORGET]:
        del _story_seen[u]


def seed_stories(now=None):
    """Rebuild the headline memory from the raw log's last day, so a restart doesn't forget what is new, when a
    headline without a publish time arrived, or how each one's pull has been moving, and refill the window from it.
    Each source's first logged fetch in that span is its baseline (old and steady); anything it fetched later is
    dated and tracked from then."""
    now = time.time() if now is None else now
    started = set()
    for t, sid, items in logged(since=now - STORY_FORGET):
        for it, pull in zip(items, cloud.pulls(items)):
            _track_story(it, pull, t, sid not in started)
        _window.add(sid, items, t)
        started.add(sid)
    with _seen_lock:   # and what the page last showed: the words sent in the word memory's latest batch
        _load_seen()
        latest = max((v[1] for v in _seen.values() if len(v) > 1), default=None)
        _window.shown = {k for k, v in _seen.items() if len(v) > 1 and v[1] == latest}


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

    def __init__(self):
        self.seen = {}     # sid -> {url: (item, pull, t)}: each headline at its last sighting
        self.latest = {}   # sid -> (t, items) of its last fetch
        self.shown = set()  # the words of the last cloud scored from this window
        self.tracker = tracker.Tracker()   # its events, kept from poll to poll (the poller's is loaded and saved)

    def add(self, sid, items, t):
        heads = self.seen.setdefault(sid, {})
        for it, w in zip(items, cloud.pulls(items)):
            heads[it["url"]] = (it, w, t)
        self.latest[sid] = (t, items)

    def headlines(self, now):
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


def rules_version():
    """The rules the usual levels are learned under: scoring, the window they follow, and the relatedness test."""
    windows = f"+usual{USUAL_TAU // 60}m+recent{RECENT_TAU // 60}m+quick{QUICK_TAU // 60}m+window{WINDOW // 60}m"
    return f"{cloud.RULES_VERSION}{windows}" + (f"+{embed.NAME}+events{embed.EVENT_SIMILARITY}+{tracker.RULES}"
                                                if _embedder else "")


def fetch(fn):
    """(status, items, why, responses): how the fetch went, and every response it received (see sources.recording)."""
    with sources.recording() as responses:
        try:
            return "ok", fn(), "", responses
        except NotConfigured as e:
            return "setup", None, str(e), responses
        except HTTPError as e:
            return "err", None, f"upstream HTTP {e.code}", responses
        except Exception as e:   # one broken source must never stop the poller
            return "err", None, f"upstream failed: {type(e).__name__}", responses


def events(items, tk: tracker.Tracker | None = None, now: float | None = None):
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


def score(window, now, save=True):
    """Score the cloud from a Window's headlines and remember its words: live ones can bring a word in, fading ones
    only keep a word that was in the window's last cloud. Returns (stories, words) for /api/cloud; with the embedder, words count only
    within the events they repeat in, and each story carries its event so the page can place its words together."""
    items, pull, live = window.headlines(now)
    ev = events(items, window.tracker, now)
    event = (lambda it: ev[id(it)]) if ev else None
    if ev:   # each event's score, recorded with the events (nothing below reads it yet)
        window.tracker.measure(now, ((ev[id(it)], sid, pull[id(it)]) for sid, its in items.items() for it in its))
    words = cloud.build([(sid, items[sid]) for sid, _, _ in SOURCES if items.get(sid)], event=event,
                        pull=lambda it: pull[id(it)])
    live_ids = {id(it) for its in live.values() for it in its}
    words = [w for w in words if w["key"] in window.shown or
             len({(sid, it.get("story", id(it))) for it, sid, _ in w["items"] if id(it) in live_ids}) >= 2]
    window.shown = {w["key"] for w in words}
    stories, out = cloud.payload(words, event)
    if out:
        mem = mark_seen([w["key"] for w in out], {w["key"]: w["score"] for w in out}, now=int(now * 1000),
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


REPLAY_SPAN = 4 * USUAL_TAU   # by then a usual level keeps only e^-4 (2%) of where it started. The machine is a shared
                              # CPU throttled to a few CPU-seconds a minute, and the cloud is down while this runs
REPLAY_STEP = 300    # one batch per 5 minutes of log, not per minute: much the same levels, a fifth of the work


def replay(now=None):
    """If the scoring rules changed since seen.json was written (a deploy with new rules), relearn every usual level
    by running the last REPLAY_SPAN of the raw log through the current rules, so rises don't all restart from zero.
    Returns how many batches it replayed: 0 when the rules are unchanged or there is no log yet."""
    now = time.time() if now is None else now
    with _seen_lock:
        _load_seen()
        if _rules == rules_version() and _seen:
            return 0
    window, at, last, n = Window(), None, None, 0   # its own: the poller's is refilled by seed_stories()
    for t, sid, items in logged(since=now - REPLAY_SPAN):
        if at is None:
            at = t
        elif t - at >= REPLAY_STEP and t != last:   # a new poll past the step: score the state up to the last one
            score(window, last, save=False)
            n, at = n + 1, t
        window.add(sid, items, t)
        last = t
    if last is not None:
        score(window, last, save=False)
        n += 1
        with _seen_lock:
            _save_seen()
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
    n = 0
    for t, sid, items in rawlog.read(RAW_DIR, since=min(newest.values(), default=0), upgrade=schema.upgrade):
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


def poll_once(now=None):
    global _snapshot
    now = time.time() if now is None else now
    due = [(sid, fn) for sid, _, fn in SOURCES
           if now - _feeds.get(sid, {}).get("tried_at", 0) >= EVERY.get(sid, POLL_EVERY) - 5]
    with ThreadPoolExecutor(max(1, len(due))) as pool:
        results = list(pool.map(lambda d: fetch(d[1]), due))
    for (sid, _), (status, items, why, responses) in zip(due, results):
        _feeds.setdefault(sid, {}).update(status=status, why=why, tried_at=now)
        if status == "ok":
            _window.add(sid, schema.view(sid, items), now)
            try:
                rawlog.append(RAW_DIR, now, sid, items, v=schema.SCHEMA)   # the facts, not the view
            except OSError as e:
                print(f"raw log failed: {e}", flush=True)   # the cloud still works if the disk doesn't
        record(now, sid, status, why, items)
        if responses:   # failures too: what a source said when it broke is worth keeping
            try:
                rawlog.write(BODIES_DIR, now, {"src": sid, "responses": responses}, BODY_DAYS)
            except OSError as e:
                print(f"raw responses failed: {e}", flush=True)
    mark_stories(_window.headlines(now)[2], now)
    stories, out = score(_window, now)
    for s in stories:
        first = _story_seen.get(s["url"], [0])[0]
        if not s["ts"] and first:   # no publish time from its source (Wikipedia, X): when we first fetched it
            s["ts"] = first
        # new: published (or first fetched) within the last hour, not just new to a feed: a 16-hour-old
        # article that only now reached Google News's top stories isn't news you haven't seen
        s["new"] = bool(s["ts"]) and now - s["ts"] < RECENT_TAU
    # each story's marker, in the cloud's own terms: pull (how near the top of its feed), recent (still climbing this
    # hour) and fresh (its pull's growth in the last ~15 minutes against the fastest climber's among these, squared)
    mem = [_story_seen.get(s["url"]) for s in stories]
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
        "sources": [{"id": sid, "name": name, "status": _feeds.get(sid, {}).get("status", "err"), "why": _feeds.get(sid, {}).get("why", "")}
                    for sid, name, _ in SOURCES],
        "stories": stories,
        "words": out,
        "events": listed,
    }
    return _snapshot


def poll_forever():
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


# the files the page may fetch, by path: the page, and what installing it as an app needs (manifest and icons). Nothing
# else is served, so the .py files and runtime data never leak.
STATIC = {"/": "index.html", "/index.html": "index.html", "/manifest.webmanifest": "manifest.webmanifest",
          "/icon.svg": "icons/icon.svg"} | {
    f"/icons/{n}": f"icons/{n}" for n in [f"icon-{t}-{s}.png" for t in ("light", "dark") for s in (192, 512)]
    + ["apple-touch-icon-light.png", "apple-touch-icon-dark.png"]}


class Handler(SimpleHTTPRequestHandler):
    extensions_map = {**SimpleHTTPRequestHandler.extensions_map, ".webmanifest": "application/manifest+json"}

    def end_headers(self):
        # the page, its app files and the cloud are always checked with the server, so an installed app or a reopened
        # tab never shows a stale page or cloud (an unchanged file still comes back as a small 304)
        self.send_header("Cache-Control", "no-cache")
        super().end_headers()

    def send_json(self, status, body):
        raw = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        path, _, query = self.path.partition("?")
        if path == "/api/cloud":
            if not _snapshot:
                return self.send_json(503, {"error": "warming up"})
            # ?since=<updated> from a page that already has that cloud: 204, nothing to send. Lets the page check every
            # few seconds and pick up each new cloud as soon as it is out, for a few bytes when nothing changed.
            since = urllib.parse.parse_qs(query).get("since", [""])[0]
            if since.isdigit() and int(since) >= _snapshot["updated"]:
                self.send_response(204)
                self.end_headers()
                return
            return self.send_json(200, _snapshot)
        if path not in STATIC:
            return self.send_error(404)
        self.path = "/" + STATIC[path]
        return super().do_GET()


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8765"))
    host = os.environ.get("HOST", "127.0.0.1")
    _embedder, why = embed.load()
    print(f"related stories: {embed.NAME}" if _embedder else f"related stories: off, {why}", flush=True)
    print(f"Snapshot on http://{host}:{port}", flush=True)
    threading.Thread(target=poll_forever, daemon=True).start()
    ThreadingHTTPServer((host, port), Handler).serve_forever()

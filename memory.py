"""Snapshot's memory of words and headlines, shared by every visitor (so "new" means new to the server, not to one page
load). Words: when each cloud word was first and last seen, and three running averages of its score, kept in
SEEN_FILE across restarts. Headlines: the same for each headline's pull, by URL, and each one's publish times and
comebacks, by source and URL, in memory only (server.seed_stories rebuilds them from the fact store on a restart).

Both follow the poller's batches through server.score() and server.poll_once(); replays (server.replay, metrics.py)
reset it and run with save=False, so a replay never writes SEEN_FILE.
"""
import json, math, os, threading, time
from typing import Any, Iterable

import cloud, schema

SEEN_FILE = os.environ.get("SEEN_FILE") or os.path.join(os.path.dirname(os.path.abspath(__file__)), "seen.json")
SEEN_FORGET = 7 * 86400   # drop a word after a week of not being sent, so it counts as new if it ever returns
# Three running averages of each word's score, one per question the page answers (all in seconds):
USUAL_TAU = 6 * 3600      # size: how far above its last ~6 hours, so a big story stays big for the day
RECENT_TAU = 3600         # gray: how much of that growth came in the last hour; a story that stopped growing goes light
QUICK_TAU = 15 * 60       # orange: how much it grew in the last ~15 minutes, against the cloud's biggest mover
# surge is scaled by how noisy a word's level is, as burst detectors treat counts (Kleinberg; Poisson): a word going
# from 1 to 5 stands out more than one going from 40 to 44. On a replay of production's 13-14 Nov (15h after warm-up)
# this brought 19 of the 53 words that reached the top 5 into the top 10 sooner (5 later, Jensen Huang by 5 hours),
# by 28 minutes on average, and let a story that stopped growing step down sooner: the top five's median age went
# from about 6 hours to about 3. SURGE_K damps it for words with almost no level: 1 let filler words ("allowed",
# "buy", "double") into the top five, 4 gave back most of the gain.
SURGE_K = 2.0
RISE_K = 1.0              # damping, in score units: a brand-new word scoring s rises to (s + k) / k, not to infinity
seen: Any = None          # key -> [first_seen_ms, last_seen_ms, usual, quick, recent], loaded lazily by load_seen()
lock = threading.Lock()   # around seen, learned and last_batch: the poller and a restart's seeding both use them
learned: Any = None       # the rules version the usual levels were learned under (server.rules_version())
last_batch = 0            # ms of the previous batch, to tell "absent from the cloud" from "nobody was looking"


def reset() -> None:
    """Empty word memory, in this process only: a replay's own, learned from scratch and never saved."""
    global seen, learned, last_batch
    seen, learned, last_batch = {}, None, 0


def load_seen() -> None:
    global seen, learned
    if seen is not None:
        return
    try:
        with open(SEEN_FILE) as f:
            stored = json.load(f)
    except (OSError, ValueError):
        stored = {}
    if "words" in stored:
        seen, learned = stored["words"], stored.get("rules")
    else:                 # the older file was just the words, before usual levels were versioned
        seen, learned = stored, None


def save_seen() -> None:
    try:
        with open(SEEN_FILE + ".tmp", "w") as f:
            json.dump({"rules": learned, "words": seen}, f)
        os.replace(SEEN_FILE + ".tmp", SEEN_FILE)
    except OSError:
        pass   # in-memory tracking still works if the disk doesn't


def follow(level: float | None, score: float, gap: float, absent: bool, tau: float) -> tuple[float, float]:
    """A running average over about tau seconds, `gap` ms after it was last updated: decayed for time the word spent out
    of the cloud (score 0), then stepped toward score. Returns (level before this sample, level after)."""
    level = score if level is None else level
    if absent:
        level *= math.exp(-gap / 1000 / tau)
    return level, round(level + (score - level) * (1 - math.exp(-max(0, gap) / 1000 / tau)), 4)


def mark_seen(keys: Iterable[str], scores: dict[str, float] | None = None, now: int | None = None,
              rules: Any = None, save: bool = True) -> dict[str, Any]:
    """Record these words. Returns {key: ms since first seen}, or with scores ({key: score}) also, against each word's
    levels before this sample: {"age": {...}, "rise": {key: (score + k) / (usual + k)},
    "surge": {key: how far score is above usual (6h), over sqrt(usual + SURGE_K): 0 if not above},
    "growth": {key: how far score is above quick (15m), 0 if not: a brand-new word's whole score},
    "recent": {key: the share of its surge that came in the last hour (score above recent, over score above usual),
               0-1: 1 while it is still climbing, falling toward 0 once it stops, 0 with no surge}}.

    The very first batch on an empty store is the baseline: those words count as first seen at time 0 and as at their
    usual level, otherwise a fresh install would paint the whole cloud as new and rising. A word that missed the
    previous batch was out of the cloud (score 0) since it was last seen, so its usual level decays for that time.
    When the scoring rules change, every usual level restarts from the word's next score; first-seen times
    stay (server.replay() then relearns them from the log). save=False keeps it in memory, for replays."""
    global last_batch, learned
    keys = list(keys)
    now = int(time.time() * 1000) if now is None else now
    rules = cloud.RULES_VERSION if rules is None else rules
    scores = scores or {}
    with lock:
        load_seen()
        if scores and learned != rules:
            for v in seen.values():
                del v[2:]         # no usual level: the next score becomes it
            learned = rules
        baseline = not seen
        rise, surge, growth, recent = {}, {}, {}, {}
        for k in keys:
            score = scores.get(k)
            v = seen.get(k)
            if v is None:
                v = seen[k] = [0 if baseline else now, now] + [score if baseline else 0.0] * 3
            while len(v) < 5:
                v.append(score)   # stored before this level existed: take today's score as it, not as a spike
            if score is None:
                v[1] = now
                continue
            gap, absent = now - v[1], v[1] < last_batch
            usual, v[2] = follow(v[2], score, gap, absent, USUAL_TAU)
            quick, v[3] = follow(v[3], score, gap, absent, QUICK_TAU)
            hour, v[4] = follow(v[4], score, gap, absent, RECENT_TAU)
            v[1] = now
            rise[k] = round((score + RISE_K) / (usual + RISE_K), 3)
            surge[k] = round(max(0.0, score - usual) / math.sqrt(max(0.0, usual) + SURGE_K), 3)
            growth[k] = round(max(0.0, score - quick), 3)
            recent[k] = round(min(1.0, max(0.0, (score - hour) / (score - usual))), 3) if score > usual else 0.0
        last_batch = now
        for k in [k for k, v in seen.items() if now - v[1] > SEEN_FORGET * 1000]:
            del seen[k]
        if save:
            save_seen()
        ages = {k: now - seen[k][0] for k in keys}   # ages, so browser clock skew can't matter
        return {"age": ages, "rise": rise, "surge": surge, "growth": growth, "recent": recent} if scores else ages


# ---- headline memory, from every source whether or not a headline reaches the cloud: when each one (by URL) was
# first fetched, so headlines whose source gives no publish time can still be dated and marked new, and the same three
# running averages a word has, of its pull (how near the top of its feed it is), so the card can show which of a
# word's stories are climbing even when they aren't new.
story_seen: dict[str, list[float]] = {}   # url -> [first_seen_s, last_seen_s, usual, quick, recent, growth, recent_share, pull]
STORY_FORGET = 86400    # drop a headline a day after it was last fetched


def track_story(it: schema.Working, pull: float, t: float, base: bool) -> None:
    """One fetch of a headline at time t (s) with this pull. base: it was in its source's baseline fetch, so it counts
    as old and steady rather than new and climbing."""
    v = story_seen.get(it["url"])
    if v is None:
        v = story_seen[it["url"]] = [0 if base else t, t] + [pull if base else 0.0] * 3
    while len(v) < 5:
        v.append(pull)    # remembered from before pull levels: steady at today's pull
    gap = max(0, t - v[1]) * 1000
    usual, v[2] = follow(v[2], pull, gap, False, USUAL_TAU)
    quick, v[3] = follow(v[3], pull, gap, False, QUICK_TAU)
    hour, v[4] = follow(v[4], pull, gap, False, RECENT_TAU)
    growth = max(0.0, pull - quick)
    share = min(1.0, max(0.0, (pull - hour) / (pull - usual))) if pull > usual else 0.0
    v[1:] = [max(v[1], t)] + v[2:5] + [round(growth, 4), round(share, 3), round(pull, 3)]


# ---- each headline's times as its own source tells them (by source and URL, since two sources linking one article
# date it differently: 13 URLs on 13-14 Nov), so a card can show a story that came back as current, not as old news.
# Production's 21 hours on 13-14 Nov, 2,359 headlines: 259 came back to their source's list after an hour or more away
# (136 Google News, 77 Bluesky), and sources moved the publish time of 141 later (77 Google News articles as their
# outlets updated them, 59 Google Trends headlines as their trend started again).
story_times: dict[tuple[str, str], list[float]] = {}   # (source id, url) -> [oldest_ts, newest_ts, last_seen_s, back_s], 0 for none
story_fetched: dict[str, float] = {}   # source id -> when its last fetch was tracked
# A headline its source drops stays on cards for server.WINDOW (an hour), fading; one gone longer had left them all, so
# when its source brings it back it is back. Shorter gaps are mostly a list's edge flickering (on 13-14 Nov, 1,559 of
# Google News's 2,326 gaps were under 10 minutes).
BACK_AFTER = 3600


def reset_stories() -> None:
    """Empty headline memory, as on a first start."""
    story_seen.clear()
    story_times.clear()
    story_fetched.clear()


def track_feed(sid: str, items: list[schema.Working], t: float, base: bool) -> None:
    """One fetch of source sid at time t (s): each headline's pull (track_story) and times. base: as track_story's.
    Its publish times are kept as the oldest and newest its source gave; its comeback is when the source brought it
    back after BACK_AFTER or more without it while we kept reading that source (a source that failed, or a server that
    was down, missed nothing: the headline was in its last fetch before the gap)."""
    prev = story_fetched.get(sid, 0.0)
    for it, pull in zip(items, cloud.pulls(items)):
        track_story(it, pull, t, base)
        ts = it["ts"] or 0.0
        v = story_times.setdefault((sid, it["url"]), [ts, ts, t, 0.0])
        if ts:
            v[0], v[1] = min(v[0] or ts, ts), max(v[1], ts)
        if v[2] < prev and t - v[2] >= BACK_AFTER:
            v[3] = t
        v[2] = t
    story_fetched[sid] = t


def mark_stories(feeds: dict[str, list[schema.Working]], now: float) -> None:
    """Record every headline in {source id: items}. The first call on an empty memory is the baseline: those
    headlines count as old, so a fresh start doesn't mark everything new."""
    baseline = not story_seen
    for sid, items in feeds.items():
        track_feed(sid, items, now, baseline)
    for u in [u for u, v in story_seen.items() if now - v[1] > STORY_FORGET]:
        del story_seen[u]
    for k in [k for k, v in story_times.items() if now - v[2] > STORY_FORGET]:
        del story_times[k]

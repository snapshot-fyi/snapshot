#!/usr/bin/env python3
"""Snapshot's measurement (Phase 0 of PLAN.md): replay the raw log through the current rules, one cloud per logged poll,
and report how steady the result is, so every change to the rules is judged on real data rather than on one look at
the live page. Nothing is written: word memory is kept in this process only.

What it reports, per hour of log replayed:
  events      how many events (2+ headlines) carry on from one poll to the next, and how many of those keep their id.
              Same story = the best-overlapping event a poll earlier shares at least half its headlines (Jaccard of
              URLs >= SAME_STORY). Today ids are renumbered every poll, so most continuing events change id; Phase 2's
              persistent events should drive that to near zero.
  blink-outs  words that leave the cloud and come back within BLINK seconds: the flicker the window was built to cut.
  visibility  how long a word that reaches the top TOP stays in the cloud without a break.
  titles      not measured until events have titles (Phase 2).

Run: python3 metrics.py [--hours 24] [--until UNIX_S] [--db FILE | --raw DIR] [--step 60] [--top 10] [--no-embed] [--json]
It replays the fact store (DB_FILE, as the server finds it) unless given a raw log folder. SEEN_FILE and MODEL_DIR
are read as the server reads them. Replaying a day with embeddings takes about a minute.
"""
import argparse, calendar, glob, json, os, statistics, sys, time
from typing import Any

import embed, rawlog, server, store

SAME_STORY = 0.5   # Jaccard of two events' headline URLs at which they count as one story told a poll apart
BLINK = 3600       # a word back within this many seconds of leaving was a blink, not a story ending
TOP = 10           # visibility is measured for words that reach this rank


def latest(raw_dir=None, db=None):
    """Unix seconds of the last successful fetch in a raw log folder or a fact store file, or None if it is empty."""
    if db:
        facts = store.Store(db)
        try:
            row = facts.db.execute("SELECT MAX(t) FROM fetches WHERE status = 'ok'").fetchone()
        finally:
            facts.close()
        return row[0]
    names = sorted({os.path.basename(p)[:13] for p in glob.glob(os.path.join(raw_dir, "*.jsonl*"))})
    if not names:
        return None
    since = calendar.timegm(time.strptime(names[-1], "%Y-%m-%dT%H"))
    return max((t for t, _, _ in rawlog.read(raw_dir, since=since)), default=None)


def frames(since, until, step=60, embedder=None, raw_dir=None, db=None, track=True):
    """Replays the log as the server would have scored it: yields (t, {word: score}, {event id: frozenset(urls)}) for
    one poll every `step` seconds from since to until. The window is filled from WINDOW seconds before `since`, so the
    first frame already sees an hour of headlines. Events are those with 2+ headlines, from every headline in the
    window (not only those behind cloud words)."""
    for t, _, words, events in polls(since, until, step, embedder, raw_dir, db, track):
        yield t, {w["key"]: w["score"] for w in words}, \
            {e: frozenset(it["url"] for _, it, _ in heads) for e, heads in events.items()}


def polls(since, until, step=60, embedder=None, raw_dir=None, db=None, track=True):
    """frames() in full: yields (t, stories, words, events) per scored poll, where stories and words are what
    /api/cloud would have served, and events is {event id: [(source id, item, pull), ...]} for each event of 2+
    headlines (by URL), every headline in the window with its pull at that moment. Events are the server's persistent
    ones (tracker.py), followed in memory from the start of the replay; with track=False, each poll's own clusters,
    as before Phase 2 (what experiment E1 was measured on)."""
    server._seen, server._rules, server._last_batch, server._embedder = {}, None, 0, embedder   # memory: this run only
    seen_events: dict[int, list[tuple[str, Any, float]]] = {}
    pulls: dict[int, float] = {}
    real = server.events

    def events(items, tk=None, now=None):   # the server's own grouping, kept so the poll can report it
        ev = real(items, tk if track else None, now)
        seen_events.clear()
        for sid, its in items.items():
            for it in its:
                if id(it) in ev:
                    seen_events.setdefault(ev[id(it)], []).append((sid, it, pulls.get(id(it), 0.0)))
        return ev

    def frame(t):
        stories, words = server.score(window, t, save=False)
        return t, stories, words, {e: hs for e, hs in seen_events.items() if len({it["url"] for _, it, _ in hs}) >= 2}

    window, last, at = server.Window(), None, None
    headlines = window.headlines

    def capture(now):   # the window's pulls at this moment, which score() doesn't hand back
        feeds, pull, live = headlines(now)
        pulls.clear()
        pulls.update(pull)
        return feeds, pull, live

    window.headlines = capture  # type: ignore[method-assign]
    server.events = events
    try:
        for t, sid, items in server.logged(since - server.WINDOW, raw_dir, db):
            if t > until:
                break
            if last is not None and t != last and last >= since and (at is None or last - at >= step - 5):
                yield frame(last)   # every fetch of the poll at `last` is in: score it
                at = last
            window.add(sid, items, t)
            last = t
        if last is not None and last >= since and (at is None or last - at >= step - 5):
            yield frame(last)
    finally:
        server.events = real


def event_stability(frames):
    """How events carry on from one frame to the next: continued (matched a previous event), kept_id (and kept its
    id), born, ended, and overlap (median Jaccard of continued events with their match)."""
    out: dict[str, Any] = {"continued": 0, "kept_id": 0, "born": 0, "ended": 0}
    overlaps, prev = [], None
    for _, _, evs in frames:
        if prev is not None:
            matched = set()
            for e, urls in evs.items():
                best, j = None, 0.0
                for p, purls in prev.items():
                    jj = len(urls & purls) / len(urls | purls)
                    if jj > j:
                        best, j = p, jj
                if j >= SAME_STORY:
                    out["continued"] += 1
                    out["kept_id"] += best == e
                    overlaps.append(j)
                    matched.add(best)
                else:
                    out["born"] += 1
            out["ended"] += len(set(prev) - matched)
        prev = evs
    out["overlap"] = round(statistics.median(overlaps), 3) if overlaps else None
    return out


def blinkouts(frames, blink=BLINK):
    """Words that left the cloud and came back within `blink` seconds of last being in it: count, and the median
    seconds they were gone. exits counts every time a word left, blink or not."""
    last_in: dict[str, float] = {}
    gone: set[str] = set()
    gaps: list[float] = []
    exits = 0
    for t, words, _ in frames:
        for k in words:
            if k in gone:
                gone.discard(k)
                if t - last_in[k] <= blink:
                    gaps.append(t - last_in[k])
        for k in set(last_in) - set(words) - gone:
            gone.add(k)
            exits += 1
        for k in words:
            last_in[k] = t
    return {"blinks": len(gaps), "exits": exits, "gone": round(statistics.median(gaps)) if gaps else None}


def visibility(frames, top=TOP):
    """Unbroken stretches in the cloud of words that reached the top `top` during the stretch: how many, their median
    length in seconds, and the share shorter than 15 minutes. A stretch still running at either end of the replay is
    left out (its length is unknown) and counted as cut."""
    frames = list(frames)
    runs: list[float] = []
    open_: dict[str, list[Any]] = {}   # word -> [start t, last t, reached top, open at the start]
    cut = 0
    for i, (t, words, _) in enumerate(frames):
        ranked = sorted(words, key=lambda k: -words[k])[:top]
        for k in words:
            r = open_.setdefault(k, [t, t, False, i == 0])
            r[1], r[2] = t, r[2] or k in ranked
        for k in set(open_) - set(words):
            start, end, reached, at_start = open_.pop(k)
            if reached:
                if at_start:
                    cut += 1
                else:
                    runs.append(end - start)
    cut += sum(r[2] for r in open_.values())
    return {"runs": len(runs), "cut": cut, "median": round(statistics.median(runs)) if runs else None,
            "short": round(sum(r < 900 for r in runs) / len(runs), 3) if runs else None}


def measure(frames, top=TOP):
    frames = list(frames)
    if not frames:
        return None
    hours = max(frames[-1][0] - frames[0][0], 60) / 3600
    ev = event_stability(frames)
    return {
        "from": frames[0][0], "to": frames[-1][0], "hours": round(hours, 2), "frames": len(frames),
        "words": round(statistics.mean(len(w) for _, w, _ in frames), 1),
        "events": round(statistics.mean(len(e) for _, _, e in frames), 1),
        "event_stability": ev,
        "id_churn": round(1 - ev["kept_id"] / ev["continued"], 3) if ev["continued"] else None,
        "blinkouts": blinkouts(frames),
        "visibility": visibility(frames, top),
        "top": top,
        "title_churn": None,   # Phase 2: titles don't exist yet
    }


def per_hour(n, hours):
    return f"{n / hours:.1f}/h"


def mins(s):
    return "-" if s is None else f"{s / 60:.0f}m"


def text(m, rules):
    if not m:
        return "nothing to replay in that span"
    ev, bl, vis, h = m["event_stability"], m["blinkouts"], m["visibility"], m["hours"]
    stamp = lambda t: time.strftime("%Y-%m-%d %H:%M", time.gmtime(t))
    return "\n".join([
        f"rules     {rules}",
        f"replayed  {stamp(m['from'])} to {stamp(m['to'])} UTC: {h}h, {m['frames']} polls, "
        f"{m['words']} words and {m['events']} events a poll",
        "",
        f"events    id churn {'-' if m['id_churn'] is None else f'{m['id_churn']:.0%}'} of continuing events change id "
        f"({per_hour(ev['continued'] - ev['kept_id'], h)} of {per_hour(ev['continued'], h)}); "
        f"born {per_hour(ev['born'], h)}, ended {per_hour(ev['ended'], h)}; overlap {ev['overlap']}",
        f"blinks    {per_hour(bl['blinks'], h)} back within {BLINK // 60}m (median gone {mins(bl['gone'])}); "
        f"exits {per_hour(bl['exits'], h)}",
        f"visible   top-{m['top']} words stay {mins(vis['median'])} (median of {vis['runs']}, {vis['cut']} cut by the span); "
        f"{'-' if vis['short'] is None else f'{vis['short']:.0%}'} under 15m",
        "titles    n/a until events have titles (Phase 2)",
    ])


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--hours", type=float, default=24, help="how much log to replay, ending at --until (default 24)")
    p.add_argument("--until", type=float, help="unix seconds to end at (default: the log's last fetch)")
    p.add_argument("--db", default=server.DB_FILE, help=f"fact store to replay (default {server.DB_FILE})")
    p.add_argument("--raw", help="replay this raw log folder instead of the fact store")
    p.add_argument("--step", type=int, default=60, help="seconds between scored polls (default 60: every poll)")
    p.add_argument("--top", type=int, default=TOP, help=f"rank a word must reach to count for visibility (default {TOP})")
    p.add_argument("--no-embed", action="store_true", help="score without embeddings even if the model is there")
    p.add_argument("--no-track", action="store_true",
                   help="events as each poll's clusters, not persistent ones (the rules before Phase 2)")
    p.add_argument("--json", action="store_true", help="print the numbers as JSON, to save and compare")
    a = p.parse_args(argv)
    db = None if a.raw else a.db
    if db and not os.path.exists(db):
        sys.exit(f"no fact store at {db} (or replay a raw log with --raw DIR)")
    until = a.until or latest(a.raw, db)
    if until is None:
        sys.exit(f"nothing to replay in {a.raw or db}")
    embedder, why = (None, "--no-embed") if a.no_embed else embed.load()
    if not embedder:
        print(f"embeddings off ({why}): no events to measure", file=sys.stderr)
    m = measure(frames(until - a.hours * 3600, until, a.step, embedder, a.raw, db, not a.no_track), a.top)
    rules = server.rules_version()
    print(json.dumps({"rules": rules, **(m or {})}, indent=1) if a.json else text(m, rules))


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""E1 in EXPERIMENTS.md, the harness: can we tell, while an event is young, that it is about to blow up? Replays the
fact store (or a raw log) poll by poll through the current rules (metrics.polls(), memory in this process only), follows each event
from poll to poll, scores it at 15, 30 and 60 minutes old using only what was known by then, and labels whether it
went on to blow up. Nothing is written and nothing here changes the cloud. Dev tool, not deployed.

  track     an event followed across polls. Tracks own headlines (by URL): a headline stays with the track that first
            took it, so a cluster that grows, splits or merges never makes an old story look newly born. A new headline
            joins the track owning most of its cluster only if it is at least JOIN alike to that track's headlines;
            two or more new ones that aren't (or a cluster no track owns) are born as a new track, with the cluster's
            track as its parent. That is how a new instance of a familiar event gets its own birth: the nationwide FAA
            ground stop sat in one cluster with a regional NYC ground stop born an hour earlier. A far headline left
            alone stays unowned until a second arrives. A track ends GRACE seconds after it was last seen, and lets go
            of its headlines.
  signals   pull (the event's size: its headlines' summed pull), sources (distinct, now), second (minutes from birth
            until a second source carried it), accel (slope of pull over the last 15 minutes, per 15 minutes), surprise
            (1 minus its attention-weighted similarity to the nearest event of the 6 hours before it was born), path
            (the source that carried it first), surge and rank (its best word in the cloud, by surge: B1).
  jump      a track that is already going suddenly takes in JUMP_MIN+ new headlines in JUMP_SPAN, JUMP_RATIO times
            its usual rate: a new development inside an old event, scored like a birth from that moment.
  label     blew up: in the LABEL_SPAN after the moment scored (birth or jump), one of its words entered the cloud's
            top TOP by surge (the page's size) when none was there in the hour before, or SOURCES_MORE more sources
            carried it. Moments less than LABEL_SPAN before the replay ends get no label unless already hit.

Run: python3 early.py [--hours 24] [--until UNIX_S] [--db FILE | --raw DIR] [--json] [--trace "ground stop"]
(needs the embedding model: without events there is nothing to track.)
"""
import argparse, json, sys, time
from dataclasses import dataclass, field
from typing import Any, Iterable

import embed, metrics, server

AGES = (15 * 60, 30 * 60, 60 * 60)   # scoring moments, seconds after birth
GRACE = 5 * 60          # a track missing from the polls this long has ended: clusters flicker for a minute or two
JOIN = 0.4              # a new headline joins its cluster's track only this alike to the track's centroid. On
                        # production's first 13 hours, of 751 join tests the bottom decile sat under 0.35 and a sample
                        # under 0.4 was mostly strays ("Fantasy Football Start 'Em" into "troy aikman", "airline" into
                        # the FAA ground stop); 0.4-0.5 still held real ones (Bessent/Lutnick, Alice/Jensen Huang).
ACCEL_SPAN = 15 * 60    # acceleration: slope of pull over this much of the track's past
MEMORY = 6 * 3600       # surprise: what was expected is the events of the last 6 hours before birth
ATTN_FULL = 3.0         # an earlier event with this much pull (about four headlines near the top) counts fully as
                        # expected; a smaller one in proportion. Untuned: a first guess for the sanity case.
LABEL_SPAN = 6 * 3600   # how long after birth an event has to blow up
TOP = 10                # blew up: one of its words reached this rank by surge
SOURCES_MORE = 2        # or this many more sources carried it than at the moment scored
FRESH = 3600            # a word back in the top within this long of being there isn't a new arrival. Without these
                        # two, a story flickering in and out of the top 10, or one already on 3 sources reaching 4,
                        # "blew up" almost surely: flagging the most-sourced tracks scored 100%.
JUMP_SPAN = 15 * 60     # a jump: in this long, a track that is already going takes in
JUMP_MIN = 3            # at least this many new headlines,
JUMP_RATIO = 3.0        # and this many times its usual rate over the hour before. A new instance of a familiar event
                        # that the embeddings fold into the old one (the nationwide FAA ground stop inside a regional
                        # NYC one: 6 Hacker News posts in 13 minutes) shows here even though no new track is born.
JUMP_GAP = 15 * 60      # no jump within this long of the track's birth or its last jump: that is still the same rise.
                        # On production's first 14 hours, 15m and 3x gave 49 jumps, 15 of 22 labelled ones blowing up
                        # (68%; births 24%) and the FAA jump at 21:15; 30m held it to 21:25 for no gain (65%), and
                        # 2x added repeat jumps on the same story (7 on the FAA track instead of 2).
WARMUP = server.WINDOW  # tracks born in the replay's first hour may just be the window filling up: not scored


@dataclass
class Track:
    id: int
    born: float
    parent: int | None = None                                  # forked from: the track its cluster belonged to
    urls: frozenset[str] = frozenset()
    last: float = 0.0
    sources: dict[str, float] = field(default_factory=dict)   # sid -> first t it carried the event
    first: str = ""                                            # path: the source that carried it first
    pulls: list[tuple[float, float]] = field(default_factory=list)   # (t, pull) every poll it was seen
    vec: Any = None                                            # its embedding at its last sighting
    title: str = ""                                            # its strongest headline at its last sighting
    titles: set[str] = field(default_factory=set)              # every headline it ever had, for --trace
    peak: float = 0.0                                          # highest pull
    joins: list[float] = field(default_factory=list)           # when each headline after its birth's joined it
    jumps: list[float] = field(default_factory=list)           # when it jumped (see JUMP_*)
    hist: list[tuple[float, int, bool]] = field(default_factory=list)   # (t, sources, a word in the top TOP), each poll
    best: tuple[float, int | None] = (0.0, None)               # (surge, rank) of its best word, this poll


def event_text(it: Any) -> str:
    """What a headline is matched to an event on: embed.text(), except that a search term names a topic, not an event.
    A Google trend ("ground stop") is matched on its headlines alone, and each of those headlines without the term
    the source tags it with, so two different ground stops aren't glued together by the words they were searched
    under. On the FAA case this took the national headlines from 0.61 to 0.55 alike to the regional NYC event."""
    desc = it.get("desc")
    if it.get("story") and it.get("url", "").startswith("https://www.google.com/search"):
        return desc or it["title"]          # the trend itself: its headlines
    if it.get("story") and desc == it["story"]:
        return it["title"]                  # one of its headlines: without the search term
    return embed.text(it["title"], desc)


def slope(points: list[tuple[float, float]]) -> float | None:
    """Least-squares slope of (t, y), per ACCEL_SPAN seconds; None with fewer than two points."""
    if len(points) < 2:
        return None
    n = len(points)
    mt, my = sum(t for t, _ in points) / n, sum(y for _, y in points) / n
    var = sum((t - mt) ** 2 for t, _ in points)
    return sum((t - mt) * (y - my) for t, y in points) / var * ACCEL_SPAN if var else None


def jumped(tr: Track, t: float) -> bool:
    """Has tr just jumped: at least JUMP_MIN new headlines in the last JUMP_SPAN, JUMP_RATIO times its rate over the
    hour before (counted from its birth if younger), and no birth or jump in the JUMP_GAP before?"""
    if t - max([tr.born] + tr.jumps) < JUMP_GAP:
        return False
    cut = t - JUMP_SPAN
    recent = sum(1 for j in tr.joins if j > cut)
    since = max(tr.born, cut - 3600)
    before = sum(1 for j in tr.joins if since < j <= cut) * JUMP_SPAN / max(cut - since, JUMP_SPAN)
    return recent >= JUMP_MIN and recent >= JUMP_RATIO * before


class Tracker:
    """Follows events across polls (see the module's notes) and keeps what the signals and labels need."""

    def __init__(self, embedder: Any = None):
        self.embedder = embedder
        self.tracks: dict[int, Track] = {}
        self.alive: dict[int, Track] = {}
        self.owner: dict[str, int] = {}   # url -> the track it belongs to
        self.sims: list[float] = []       # every join test's similarity, to tune JOIN by

    def vec(self, heads):
        if not self.embedder or not hasattr(self.embedder, "vec"):
            return None
        vs = [self.embedder.vec(event_text(it)) for _, it, _ in heads]
        v = sum(vs[1:], vs[0])
        n = float((v @ v) ** 0.5) or 1.0
        return v / n

    def step(self, t: float, events: dict[int, list[tuple[str, Any, float]]],
             stories: list[dict[str, Any]], words: list[dict[str, Any]]) -> dict[int, Track]:
        """One poll: give each cluster's headlines to tracks (see the module's notes), update the tracks seen, note
        which reached the top. Returns {track id: track} for the tracks seen this poll."""
        for k in [k for k, tr in self.alive.items() if t - tr.last > GRACE]:
            del self.alive[k]
        self.owner = {u: k for u, k in self.owner.items() if k in self.alive}   # an ended track lets go of its headlines
        heads: dict[int, dict[str, tuple[str, Any, float]]] = {}   # track id -> {url: head} this poll
        for e in sorted(events):
            byurl = {it["url"]: (sid, it, p) for sid, it, p in events[e]}
            mine: dict[int, int] = {}
            for u in byurl:
                if u in self.owner:
                    mine[self.owner[u]] = mine.get(self.owner[u], 0) + 1
            main = self.alive[max(mine, key=lambda k: (mine[k], -k))] if mine else None
            far = []
            for u, h in byurl.items():
                if u in self.owner:
                    continue
                sim = self.close(h, main) if main else None
                if main and (sim is None or sim >= JOIN):
                    self.owner[u] = main.id
                    main.joins.append(t)
                else:
                    far.append(u)
            if len(far) >= 2:   # two or more new headlines that aren't about any event here: a new one is born
                tr = Track(id=len(self.tracks), born=t, parent=main.id if main else None)
                self.tracks[tr.id] = self.alive[tr.id] = tr
                for u in far:
                    self.owner[u] = tr.id
            for u, h in byurl.items():
                if u in self.owner:
                    heads.setdefault(self.owner[u], {})[u] = h
        seen = {k: self.alive[k] for k in heads}
        for k, tr in seen.items():
            hs = list(heads[k].values())
            tr.urls, tr.last = frozenset(heads[k]), t
            pull = sum(p for _, _, p in hs)
            tr.pulls.append((t, pull))
            tr.peak = max(tr.peak, pull)
            for sid, it, p in sorted(hs, key=lambda h: -h[2]):
                if sid not in tr.sources:
                    tr.sources[sid] = t
                    tr.first = tr.first or sid
                tr.titles.add(it["title"])
            tr.title = max(hs, key=lambda h: h[2])[1]["title"]
            tr.vec = self.vec(hs)
            tr.best = (0.0, None)
        url = {n: s["url"] for n, s in enumerate(stories)}
        for rank, w in enumerate(sorted(words, key=lambda w: -w.get("surge", 0.0))):
            for k in {self.owner[url[n]] for n, _ in w["items"] if url[n] in self.owner} & set(seen):
                tr = seen[k]
                if tr.best[1] is None or rank < tr.best[1]:
                    tr.best = (w.get("surge", 0.0), rank)
        for tr in seen.values():
            top = tr.best[1] is not None and tr.best[1] < TOP and tr.best[0] > 0
            tr.hist.append((t, len(tr.sources), top))
            if jumped(tr, t):
                tr.jumps.append(t)
        return seen

    def close(self, head: tuple[str, Any, float], tr: Track) -> float | None:
        """How alike a new headline is to a track's headlines (cosine to their centroid); None without vectors."""
        if tr.vec is None or not self.embedder or not hasattr(self.embedder, "vec"):
            return None
        _, it, _ = head
        sim = float(self.embedder.vec(event_text(it)) @ tr.vec)
        self.sims.append(sim)
        return sim

    def surprise(self, tr: Track) -> tuple[float | None, str]:
        """(1 - the most similar earlier event's similarity times its attention weight, that event's title), against
        events seen in the MEMORY before tr was born. (None, "") with nothing to compare."""
        if tr.vec is None:
            return None, ""
        best, near = None, ""
        for o in self.tracks.values():
            if o.id == tr.id or o.vec is None or o.born >= tr.born or o.last < tr.born - MEMORY:
                continue
            s = float(tr.vec @ o.vec) * min(1.0, o.peak / ATTN_FULL)
            if best is None or s > best:
                best, near = s, o.title
        return (None, "") if best is None else (round(1 - best, 3), near)

    def signals(self, tr: Track, t: float) -> dict[str, Any]:
        """Everything known about tr at time t, as one row."""
        pull = tr.pulls[-1][1] if tr.pulls else 0.0
        second = sorted(tr.sources.values())[1] if len(tr.sources) >= 2 else None
        surprise, near = self.surprise(tr)
        accel = slope([p for p in tr.pulls if p[0] >= t - ACCEL_SPAN])
        return {"track": tr.id, "parent": tr.parent, "born": tr.born, "t": t, "age": round((t - tr.born) / 60), "title": tr.title,
                "path": tr.first, "pull": round(pull, 3), "sources": len(tr.sources),
                "second": None if second is None else round((second - tr.born) / 60, 1),
                "accel": None if accel is None else round(accel, 3), "surprise": surprise, "nearest": near,
                "surge": tr.best[0], "rank": tr.best[1], "headlines": len(tr.urls),
                "new": sum(1 for j in tr.joins if j > t - JUMP_SPAN), "jumps": len([j for j in tr.jumps if j <= t])}


def label(tr: Track, since: float, end: float) -> dict[str, Any]:
    """Did tr blow up in the LABEL_SPAN after `since` (a birth, a jump, any moment)? Only what happens after counts:
    one of its words entering the top TOP when none was there in the FRESH before, or SOURCES_MORE more sources
    than it had. None when the replay ends before the span is over and it hasn't blown up yet."""
    by = since + LABEL_SPAN
    then = [h for h in tr.hist if h[0] <= since]
    n0 = then[-1][1] if then else 0
    top0 = any(h[2] for h in then if h[0] > since - FRESH)
    after = [h for h in tr.hist if since < h[0] <= by]
    top = None if top0 else next((h[0] for h in after if h[2]), None)
    big = next((h[0] for h in after if h[1] >= n0 + SOURCES_MORE), None)
    hit = top is not None or big is not None
    return {"blew_up": True if hit else (None if end < by else False), "top_at": top, "big_at": big}


def recent(points: list[tuple[float, float]], since: float) -> list[tuple[float, float]]:
    """The tail of time-ordered points from `since` on."""
    i = len(points)
    while i and points[i - 1][0] >= since:
        i -= 1
    return points[i:]


BASELINES = {   # moment -> score: how each simple rule would pick which tracks to flag
    "jump": lambda m: m["new"] if m["jump"] else None,
    "B1 cloud rank": lambda m: None if m["rank"] is None else -m["rank"],
    "B2 sources": lambda m: m["sources"] + m["pull"] / 100,
    "B3 accel": lambda m: m["accel"],
    "size": lambda m: m["pull"],
    "new headlines": lambda m: m["new"],
}


def compare(moments: list[dict[str, Any]], tracks: dict[int, Track], end: float, draws: int = 200) -> dict[str, Any]:
    """Jumps against simple rules flagging as many tracks: each hour, as many as jumped that hour, each rule taking the
    tracks it scores highest at any moment in the hour (once each, at that moment). Every flag is labelled as a jump
    is (label() from that moment). Random: the same counts drawn at random, averaged over `draws`."""
    import random
    hours: dict[int, list[dict[str, Any]]] = {}
    for m in moments:
        hours.setdefault(int(m["t"] // 3600), []).append(m)
    out: dict[str, Any] = {}
    picks: dict[str, list[dict[str, Any]]] = {k: [] for k in BASELINES}
    for ms in hours.values():
        n = len({m["track"] for m in ms if m["jump"]})
        for name, score in BASELINES.items():
            best: dict[int, tuple[float, dict[str, Any]]] = {}
            for m in ms:
                v = score(m)
                if v is not None and (m["track"] not in best or v > best[m["track"]][0]):
                    best[m["track"]] = (v, m)
            picks[name] += [m for _, m in sorted(best.values(), key=lambda x: -x[0])[:n]]
    for name, ms in picks.items():
        known = [lb for lb in (label(tracks[m["track"]], m["t"], end)["blew_up"] for m in ms) if lb is not None]
        out[name] = {"flags": len(ms), "labelled": len(known), "blew_up": sum(known),
                     "precision": round(sum(known) / len(known), 3) if known else None}
    rng, rates = random.Random(0), []
    for _ in range(draws):
        known = []
        for ms in hours.values():
            n = len({m["track"] for m in ms if m["jump"]})
            pool = list({m["track"]: m for m in ms}.values())
            for m in rng.sample(pool, min(n, len(pool))):
                lb = label(tracks[m["track"]], m["t"], end)["blew_up"]
                if lb is not None:
                    known.append(lb)
        if known:
            rates.append(sum(known) / len(known))
    out["B0 random"] = {"precision": round(sum(rates) / len(rates), 3) if rates else None}
    return out


def run(polls: Iterable[tuple[float, list, list, dict]], embedder: Any = None, trace: str | None = None,
        baselines: bool = False) -> dict[str, Any]:
    """Replays polls (metrics.polls()) through a Tracker. Returns {"rows": one per scored track and age, labelled,
    "trace": {track id: [signals every poll]} for tracks with a headline containing `trace`, "tracks", "from", "to"},
    and with baselines, "compare": compare() over every moment a track could have been flagged (after the warm-up,
    at least JUMP_GAP after its birth)."""
    tk = Tracker(embedder)
    rows: list[dict[str, Any]] = []
    moments: list[dict[str, Any]] = []
    traced: dict[int, list[dict[str, Any]]] = {}
    start = end = None
    due: dict[tuple[int, float, str], list[int]] = {}   # (track id, since, birth|jump) -> ages still to score
    q = trace.lower() if trace else None
    for t, stories, words, events in polls:
        start = t if start is None else start
        end = t
        of = tk.step(t, events, stories, words)
        if t >= start + WARMUP:
            for tr in of.values():
                if tr.born == t:
                    due[(tr.id, t, "birth")] = list(AGES)
                if tr.jumps and tr.jumps[-1] == t:
                    due[(tr.id, t, "jump")] = list(AGES)
        for key in list(due):
            k, since, kind = key
            tr = tk.tracks[k]
            if k not in tk.alive:
                del due[key]
                continue
            while due[key] and t >= since + due[key][0]:
                due[key].pop(0)
                rows.append({**tk.signals(tr, t), "kind": kind, "since": since, "age": round((t - since) / 60)})
            if not due[key]:
                del due[key]
        if baselines and t >= start + WARMUP:
            for tr in of.values():
                _, n, _ = tr.hist[-1]
                if t - tr.born < JUMP_GAP:
                    continue
                accel = slope(recent(tr.pulls, t - ACCEL_SPAN))
                moments.append({"t": t, "track": tr.id, "rank": tr.best[1], "sources": n, "pull": tr.pulls[-1][1],
                                "accel": accel, "new": sum(1 for j in recent([(j, 0) for j in tr.joins[-50:]], t - JUMP_SPAN)),
                                "jump": bool(tr.jumps) and tr.jumps[-1] == t})
        if q:
            for tr in of.values():
                if tr.id in traced or any(q in s.lower() for s in tr.titles):
                    traced.setdefault(tr.id, []).append(tk.signals(tr, t))
    for r in rows:
        tr = tk.tracks[r["track"]]
        r.update(label(tr, r["since"], end or 0))
        r["lead"] = None if r["top_at"] is None else round((r["top_at"] - r["t"]) / 60)
    out: dict[str, Any] = {"from": start, "to": end, "tracks": len(tk.tracks), "rows": rows, "trace": traced}
    if baselines:
        out["compare"] = compare(moments, tk.tracks, end or 0)
    return out


def summary(out: dict[str, Any]) -> str:
    rows = out["rows"]
    if out["from"] is None:
        return "nothing to replay in that span"
    stamp = lambda t: time.strftime("%Y-%m-%d %H:%M", time.gmtime(t))
    lines = [f"replayed  {stamp(out['from'])} to {stamp(out['to'])} UTC: {out['tracks']} tracks, {len(rows)} rows"]
    for kind in ("birth", "jump"):
        first = [r for r in rows if r["kind"] == kind and r["age"] <= AGES[0] // 60 + 1]   # one row per moment
        known = [r for r in first if r["blew_up"] is not None]
        hits = sum(r["blew_up"] for r in known)
        lines.append(f"{kind + 's':9s} {len(first)} scored, {len(known)} labelled, {hits} blew up after"
                     + (f" ({hits / len(known):.0%})" if known else ""))
    if out.get("compare"):
        lines.append("compare   flags  labelled  blew up  precision   (as many flags an hour as there were jumps)")
        for name, c in out["compare"].items():
            p = "-" if c["precision"] is None else f"{c['precision']:.0%}"
            lines.append(f"  {name:14s} {c.get('flags', ''):>5} {c.get('labelled', ''):>9} {c.get('blew_up', ''):>8} {p:>10}")
    for k, series in out["trace"].items():
        lines += ["", f"trace     track {k}: {series[0]['title']}",
                  "  time   age  pull  src  accel  surprise  rank  heads  new  jump"]
        prev = 0
        for s in series:
            lines.append(f"  {time.strftime('%H:%M', time.gmtime(s['t']))} {s['age']:4d} {s['pull']:5.1f} {s['sources']:4d} "
                         f"{'-' if s['accel'] is None else f'{s['accel']:+.2f}':>6} "
                         f"{'-' if s['surprise'] is None else f'{s['surprise']:.2f}':>9} "
                         f"{'-' if s['rank'] is None else s['rank']:>5} {s['headlines']:6d} {s['new']:4d}  "
                         f"{'*' if s['jumps'] > prev else ''}")
            prev = s["jumps"]
    return "\n".join(lines)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--hours", type=float, default=24, help="how much log to replay, ending at --until (default 24)")
    p.add_argument("--until", type=float, help="unix seconds to end at (default: the log's last fetch)")
    p.add_argument("--db", default=server.DB_FILE, help=f"fact store to replay (default {server.DB_FILE})")
    p.add_argument("--raw", help="replay this raw log folder instead of the fact store")
    p.add_argument("--trace", help="also follow every track with a headline containing this text, poll by poll")
    p.add_argument("--json", action="store_true", help="print rows (and traces) as JSON")
    p.add_argument("--baselines", action="store_true", help="also compare jumps with simple rules flagging as many")
    a = p.parse_args(argv)
    db = None if a.raw else a.db
    until = a.until or metrics.latest(a.raw, db)
    if until is None:
        sys.exit(f"nothing logged in {a.raw or db}")
    embedder, why = embed.load()
    if not embedder:
        sys.exit(f"embeddings off ({why}): no events to track")
    out = run(metrics.polls(until - a.hours * 3600, until, 60, embedder, a.raw, db), embedder, a.trace, a.baselines)
    print(json.dumps({"rules": server.rules_version(), **out}, indent=1) if a.json else summary(out))


if __name__ == "__main__":
    main()

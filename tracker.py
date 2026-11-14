"""Snapshot's persistent events (Phase 2 of PLAN.md): which story each headline belongs to, kept from one poll to the
next and across restarts, so an event has an identity instead of being renumbered every minute.

Clustering (embed.py) still regroups the window's headlines every poll; this layer sits on top of it. The rules were
worked out offline in experiment E1 (EXPERIMENTS.md, early.Tracker) on production's first 14 hours:

  ownership  an event owns its headlines by URL. A headline stays with the event that first took it for as long as
             that event lives, so a cluster that splits or merges never moves old headlines between events and never
             makes an old story look new. Events rarely need to merge: the clusters do the merging, ownership
             absorbs it.
  joining    a new headline joins the event owning most of its cluster only if it is at least JOIN alike to that
             event's headlines (cosine to their centroid).
  forking    two or more new headlines in one cluster that no event takes are born as a new event, with the cluster's
             event as its parent (a `related` link). A single far headline waits, unowned, until a second arrives.
  ending     an event is seen while any of its headlines is in the window (live, or fading for the hour after its
             source dropped it), so a story that dips out of a feed for under an hour keeps its id. It ends GRACE
             after it was last seen and lets go of its headlines.

Events are conclusions, not facts: each row is tagged with rules() and can be dropped and rebuilt. They live in the
fact store's file (the poller is the only writer of both) in their own tables:

    events         id, rules, born, last (seen), parent
    event_members  (event, url, joined): every headline an event ever took, and when
"""
import sqlite3
from dataclasses import dataclass
from typing import Any, Callable

import embed

JOIN = 0.4        # On production's first 13 hours, of 751 join tests the median sat at 0.57 and a sample under 0.4
                  # was mostly strays ("airline" into the FAA ground stop); a 0.55 bar wrongly refused 16% of
                  # hand-labelled same-event joins (0.4: 6%), and each wrong refusal is a false new event.
GRACE = 5 * 60    # an event unseen this long has ended. Its headlines already linger in the window for an hour after
                  # their source drops them, so this only has to cover a poll or two of nothing (an outage).
DOWNTIME = 15 * 60   # on a restart, events last seen this much before GRACE are picked up again: a deploy's downtime
                     # doesn't count against them
RULES = f"own{JOIN}+grace{GRACE // 60}m"


def rules() -> str:
    """What events are built under: these rules and the clustering they sit on. Rows under other rules are history."""
    return f"{RULES}+{embed.NAME}+events{embed.EVENT_SIMILARITY}"


def event_text(it: Any) -> str:
    """What a headline is matched to an event on: embed.text(), except that a search term names a topic, not an event.
    A Google trend ("ground stop") is matched on its headlines alone, and each of those headlines without the term
    the source tags it with, so two different ground stops aren't glued together by the words they were searched
    under. On E1's FAA case this took the national headlines from 0.61 to 0.55 alike to the regional NYC event."""
    desc = it.get("desc")
    if it.get("story") and it.get("url", "").startswith("https://www.google.com/search"):
        return desc or it["title"]          # the trend itself: its headlines
    if it.get("story") and desc == it["story"]:
        return it["title"]                  # one of its headlines: without the search term
    return embed.text(it["title"], desc)


@dataclass
class Event:
    id: int
    born: float
    last: float
    parent: int | None = None


Vec = Callable[[str], Any]   # text -> unit vector (numpy), as embed.Embedder.vec


class Tracker:
    """Follows events across polls (see the module's notes). In memory it serves a replay; load() gives the poller one
    that picks up where the last run left off and remembers its changes until save() writes them."""

    def __init__(self, next_id: int = 1, keep: bool = False) -> None:
        self.alive: dict[int, Event] = {}
        self.owner: dict[str, int] = {}     # url -> the event it belongs to
        self.next_id = next_id
        self.keep = keep                    # remember changes for save()
        self.born: list[Event] = []
        self.joined: list[tuple[int, str, float]] = []   # (event, url, t)
        self.seen: dict[int, float] = {}    # event -> last seen, since the last save

    def step(self, t: float, clusters: dict[int, list[tuple[str, str]]], vec: Vec | None = None) -> dict[str, int]:
        """One poll. clusters: {cluster id: [(url, event_text), ...]} for every headline in the window. Returns
        {url: event id}; a headline no event owns gets a negative id of its own. Without vec every new headline in an
        owned cluster joins it."""
        for k in [k for k, e in self.alive.items() if t - e.last > GRACE]:
            del self.alive[k]
        self.owner = {u: k for u, k in self.owner.items() if k in self.alive}   # an ended event lets go
        present: dict[int, dict[str, str]] = {}   # event -> {url: text} of its headlines in this window
        for heads in clusters.values():
            for u, x in heads:
                if u in self.owner:
                    present.setdefault(self.owner[u], {})[u] = x
        centroids: dict[int, Any] = {}

        def centroid(k: int) -> Any:   # of the event's headlines as they stand before this poll's joins
            if k not in centroids:
                assert vec is not None
                v = sum(vec(x) for x in present[k].values())
                centroids[k] = v / (float((v @ v) ** 0.5) or 1.0)
            return centroids[k]

        for c in sorted(clusters):
            byurl = dict(clusters[c])
            mine: dict[int, int] = {}
            for u in byurl:
                if u in self.owner:
                    mine[self.owner[u]] = mine.get(self.owner[u], 0) + 1
            main = max(mine, key=lambda k: (mine[k], -k)) if mine else None
            far = []
            for u, x in byurl.items():
                if u in self.owner:
                    continue
                if main is not None and (vec is None or float(vec(x) @ centroid(main)) >= JOIN):
                    self._own(u, main, t)
                else:
                    far.append(u)
            if len(far) >= 2:   # new headlines that aren't about any event here: a new one is born
                e = Event(self.next_id, t, t, main)
                self.next_id += 1
                self.alive[e.id] = e
                if self.keep:
                    self.born.append(e)
                for u in far:
                    self._own(u, e.id, t)
        out: dict[str, int] = {}
        for heads in clusters.values():
            for u, _ in heads:
                if u in out:
                    continue
                owned = self.owner.get(u)
                if owned is None:
                    out[u] = -1 - len(out)
                else:
                    out[u] = owned
                    self.alive[owned].last = t
                    if self.keep:
                        self.seen[owned] = t
        return out

    def _own(self, url: str, k: int, t: float) -> None:
        self.owner[url] = k
        if self.keep:
            self.joined.append((k, url, t))


TABLES = """
CREATE TABLE IF NOT EXISTS events (
    id      INTEGER PRIMARY KEY,
    rules   TEXT NOT NULL,          -- rules() it was built under
    born    REAL NOT NULL,          -- unix seconds
    last    REAL NOT NULL,          -- last seen
    parent  INTEGER REFERENCES events (id)   -- forked from
);
CREATE INDEX IF NOT EXISTS events_last ON events (last);
CREATE TABLE IF NOT EXISTS event_members (
    event   INTEGER NOT NULL REFERENCES events (id),
    url     TEXT NOT NULL,
    joined  REAL NOT NULL,
    PRIMARY KEY (event, url)
) WITHOUT ROWID;                    -- urls stored once, in the key
"""


def load(db: sqlite3.Connection, rule: str, now: float) -> Tracker:
    """A Tracker for the poller: events under these rules seen recently enough are alive again, with their headlines,
    and new ids carry on from the file's. Its changes are kept for save()."""
    db.executescript(TABLES)
    top = db.execute("SELECT MAX(id) FROM events").fetchone()[0]
    tk = Tracker(next_id=(top or 0) + 1, keep=True)
    since = now - GRACE - DOWNTIME
    for k, born, parent in db.execute("SELECT id, born, parent FROM events WHERE rules = ? AND last >= ?", (rule, since)):
        tk.alive[k] = Event(k, born, now, parent)
    for k, u in db.execute("SELECT m.event, m.url FROM event_members m JOIN events e ON e.id = m.event "
                           "WHERE e.rules = ? AND e.last >= ? ORDER BY m.joined", (rule, since)):
        tk.owner[u] = k   # a headline let go by one event and taken by a later one: the later one has it
    return tk


def save(db: sqlite3.Connection, tk: Tracker, rule: str) -> None:
    """Write the Tracker's changes since the last save in one transaction; on failure they stay for the next."""
    db.executescript(TABLES)
    with db:
        db.executemany("INSERT INTO events (id, rules, born, last, parent) VALUES (?,?,?,?,?)",
                       [(e.id, rule, e.born, e.last, e.parent) for e in tk.born])
        db.executemany("INSERT OR IGNORE INTO event_members (event, url, joined) VALUES (?,?,?)", tk.joined)
        db.executemany("UPDATE events SET last = ? WHERE id = ?", [(t, k) for k, t in tk.seen.items()])
    tk.born, tk.joined, tk.seen = [], [], {}

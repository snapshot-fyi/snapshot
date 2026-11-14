"""Snapshot's persistent events (Phase 2 of PLAN.md): which story each headline belongs to, kept from one poll to the
next and across restarts, so an event has an identity instead of being renumbered every minute.

Clustering (embed.py) still regroups the window's headlines every poll; this layer sits on top of it. The rules were
worked out offline in experiment E1 (EXPERIMENTS.md, early.Tracker) on production's first 14 hours:

  ownership  an event owns its headlines by URL. A headline stays with the event that first took it for as long as
             that event lives, so a cluster that splits or merges never moves old headlines between events and never
             makes an old story look new. Events rarely need to merge: the clusters do the merging, ownership
             absorbs it.
  joining    a new headline joins the event owning most of its cluster only if it is at least JOIN alike to that
             event's headlines (cosine to their centroid) and shares enough of their rare words (SIG_JOIN), so
             another event of the same kind (a second ground stop) isn't swallowed by the first.
  forking    two or more new headlines in one cluster that no event takes are born as a new event, with the cluster's
             event as its parent (a `related` link). A single far headline waits, unowned, until a second arrives.
  ending     an event is seen while any of its headlines is in the window (live, or fading for the hour after its
             source dropped it), so a story that dips out of a feed for under an hour keeps its id. It ends GRACE
             after it was last seen and lets go of its headlines.
  reviving   for REVIVE after it ended, an event can come back: new headlines that would be born a new event are
             that event again, with its id, if their signature and embedding both match it (REVIVE_SIG, REVIVE_EMB).
             A game's preview and its result hours later are one event. After a restart, only events that end
             from then on can come back (headline texts aren't stored).
  scoring    every poll, an event's pull is the sum of its headlines' pulls in the window, followed by the same three
             running averages words have (usual 6h, recent 1h, quick 15m); its surge is how far pull is above usual.
             It also counts its new headlines in the last JUMP_SPAN, and notes a jump (E1's best early signal) when
             that rate leaps. Recorded only: nothing on the page uses event scores yet.

Events are conclusions, not facts: each row is tagged with rules() and can be dropped and rebuilt. They live in the
fact store's file (the poller is the only writer of both) in their own tables:

    events         id, rules, born, last (seen), parent
    event_members  (event, url, joined): every headline an event ever took, and when
    event_scores   (event, t): its score every SCORE_EVERY while it lives
    event_signatures  (event, t): its signature (signature.py) each time it changed, checked every SCORE_EVERY
"""
import json, math, sqlite3
from collections import ChainMap
from dataclasses import dataclass, field
from typing import Any, Callable

import embed, signature

JOIN = 0.4        # On production's first 13 hours, of 751 join tests the median sat at 0.57 and a sample under 0.4
                  # was mostly strays ("airline" into the FAA ground stop); a 0.55 bar wrongly refused 16% of
                  # hand-labelled same-event joins (0.4: 6%), and each wrong refusal is a false new event.
SIG_JOIN = 0.1    # ...and shares enough of its rare words (signature.similarity against the event's headlines, rarity
                  # over the window's events). Experiment E3 on E1's 137 labelled join tests: with the embedding alone
                  # at 0.4, 54% of same-kind-but-different headlines (another ground stop, another outage) joined;
                  # with this too, 24-33% (by background size), and no more same-event joins refused (4 of 64).
                  # Names, places and teams are exact words, where embeddings blur them.
GRACE = 5 * 60    # an event unseen this long has ended. Its headlines already linger in the window for an hour after
                  # their source drops them, so this only has to cover a poll or two of nothing (an outage).
DOWNTIME = 15 * 60   # on a restart, events last seen this much before GRACE are picked up again: a deploy's downtime
                     # doesn't count against them
REVIVE = 24 * 3600  # an ended event can come back for this long: two or more new headlines that would be born a new
REVIVE_SIG = 0.4    # event are that event again if their signature is at least this alike to its headlines' (rarity
REVIVE_EMB = 0.7    # over the window's and the ended events), and their embedding this alike (centroids). E3 on
                    # production's 30 hours to 2026-11-14 21:35 UTC (EXPERIMENTS.md): of 149 births labelled by hand
                    # against the ended event most alike by signature, 67 were the same story coming back (a game's
                    # preview, then its result); this pair took 43, none wrongly, where signature alone at 0.3 was 19%
                    # wrong. Of the 66 revivals looser bars made with SIG_JOIN on (12 wrong: another Nations League
                    # match, another week's picks), it keeps 44, none wrongly. A wrong revival hands a different story an old event's history,
                    # so the bar favours being right over finding them all.
RULES = f"own{JOIN}+sig{SIG_JOIN}+grace{GRACE // 60}m+revive{REVIVE_SIG}/{REVIVE_EMB}@{REVIVE // 3600}h"   # what decides membership, and so the cloud (in server.rules_version())

USUAL_TAU, RECENT_TAU, QUICK_TAU = 6 * 3600, 3600, 15 * 60   # the spans words' running averages use (server.py)
JUMP_SPAN = 15 * 60     # a jump: in this long, an event that is already going takes in
JUMP_MIN = 3            # at least this many new headlines,
JUMP_RATIO = 3.0        # this many times its rate over the hour before (since birth, if younger),
JUMP_GAP = 15 * 60      # and at least this long after its birth or last jump. E1 on production's first 14 hours: 56%
                        # of jumps blew up within 6 hours, against 22% at random and 14% for the cloud's own ranking,
                        # and the FAA ground stop jumped 12 minutes before its word topped the cloud. Unproven on
                        # held-out hours, so it is recorded, not used.
SCORE_EVERY = 300       # an event's score is stored this often. Replaying production's 24 hours to 2026-11-14 15:40 UTC:
                        # about 120 live events, 34,000 rows and 2.4MB a day (the facts take 7MB); every poll would
                        # be 12MB. Raise it if storage gets tight: a day's timeline needs no more than every 15m.
SCORING = f"usual{USUAL_TAU // 60}m+recent{RECENT_TAU // 60}m+quick{QUICK_TAU // 60}m" \
          f"+jump{JUMP_MIN}in{JUMP_SPAN // 60}m@{JUMP_RATIO:g}x"


def rules() -> str:
    """What events are built under: these rules and the clustering they sit on. Rows under other rules are history."""
    return f"{RULES}+{SCORING}+{embed.NAME}+events{embed.EVENT_SIMILARITY}"


def follow(level: float | None, value: float, gap: float, tau: float) -> float:
    """A running average over about tau seconds, stepped toward value after gap seconds. None: value is the level."""
    return value if level is None else level + (value - level) * (1 - math.exp(-max(0.0, gap) / tau))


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
    # its score, as of `at` (see Tracker.measure). Levels of None are unknown: its next pull becomes them, as for a
    # baseline event (born on a fresh start) or one picked up after a restart with no stored score.
    at: float | None = None
    pull: float = 0.0
    surge: float = 0.0
    usual: float | None = None
    recent: float | None = None
    quick: float | None = None
    heads: int = 0
    sources: int = 0
    rising: float = 0.0            # the share of its surge that came in the last hour, 0-1, as words' "recent"
    growth: float = 0.0            # how far pull is above its 15-minute level: how much it grew just now
    new: int = 0                   # headlines it took in the last JUMP_SPAN
    jumped: float | None = None    # when it last jumped
    joins: list[float] = field(default_factory=list)   # when each headline after its birth's joined, the last ~75m
    signature: str | None = None   # its latest signature (JSON list of terms), as last named


def jumped(e: Event, t: float) -> bool:
    """Has e just jumped: JUMP_MIN+ new headlines in the last JUMP_SPAN, JUMP_RATIO times its rate over the hour
    before (counted from its birth if younger), and no birth or jump in the JUMP_GAP before? (E1's rule.)"""
    if t - max(e.born, e.jumped or e.born) < JUMP_GAP:
        return False
    cut = t - JUMP_SPAN
    recent = sum(1 for j in e.joins if j > cut)
    since = max(e.born, cut - 3600)
    before = sum(1 for j in e.joins if since < j <= cut) * JUMP_SPAN / max(cut - since, JUMP_SPAN)
    return recent >= JUMP_MIN and recent >= JUMP_RATIO * before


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
        self.fresh = True                   # nothing followed yet: the first events born are the baseline
        self.scores: dict[int, tuple] = {}  # event -> its latest score row, since the last stored
        self.scored_at: float | None = None   # when scores were last stored
        self.t: float | None = None           # the last poll measured
        self.texts: dict[int, dict[str, str]] = {}   # event -> {url: text} of every headline it was seen with
        self.ended: dict[int, Event] = {}   # events that ended in the last REVIVE, which a newborn may turn out to be
        self.named: list[tuple[int, float, str]] = []   # (event, t, signature) changed since the last save
        self.named_at: float | None = None    # when signatures were last given

    def step(self, t: float, clusters: dict[int, list[tuple[str, str]]], vec: Vec | None = None) -> dict[str, int]:
        """One poll. clusters: {cluster id: [(url, event_text), ...]} for every headline in the window. Returns
        {url: event id}; a headline no event owns gets a negative id of its own. Without vec every new headline in an
        owned cluster joins it."""
        for k in [k for k, e in self.alive.items() if t - e.last > GRACE]:
            self.ended[k] = self.alive.pop(k)
        for k in [k for k, e in self.ended.items() if t - e.last > REVIVE]:
            del self.ended[k]
            self.texts.pop(k, None)
        self.owner = {u: k for u, k in self.owner.items() if k in self.alive}   # an ended event lets go
        present: dict[int, dict[str, str]] = {}   # event -> {url: text} of its headlines in this window
        for heads in clusters.values():
            for u, x in heads:
                if u in self.owner:
                    present.setdefault(self.owner[u], {})[u] = x
        pool: dict[str, Any] = {}   # what _revive() works out once a poll
        centroids: dict[int, Any] = {}
        weights: dict[int, dict[str, float]] = {}
        df: dict[str, int] = {}

        def alike(x: str, k: int) -> bool:   # JOIN by embedding, and SIG_JOIN by the words rare among the window's events
            assert vec is not None
            if float(vec(x) @ centroid(k)) < JOIN:
                return False
            if not df:
                df.update(signature.background({j: list(h.values()) for j, h in present.items()}))
            if k not in weights:
                weights[k] = signature.weights(list(present[k].values()), df, len(present))
            return signature.similarity(signature.weights([x], df, len(present)), weights[k]) >= SIG_JOIN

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
                if main is not None and (vec is None or alike(x, main)):
                    self._own(u, main, t)
                else:
                    far.append(u)
            back = self._revive([byurl[u] for u in far], present, pool, vec) if len(far) >= 2 and vec else None
            if back is not None:   # an ended event coming back: it lives again, with its id and history
                self.alive[back] = self.ended.pop(back)
                for u in far:
                    self._own(u, back, t)
            elif len(far) >= 2:   # new headlines that aren't about any event here: a new one is born
                e = Event(self.next_id, t, t, main)
                if not self.fresh:   # a new event starts from nothing, so all its pull is surge
                    e.usual = e.recent = e.quick = 0.0
                self.next_id += 1
                self.alive[e.id] = e
                if self.keep:
                    self.born.append(e)
                for u in far:
                    self._own(u, e.id, t)
        out: dict[str, int] = {}
        for heads in clusters.values():
            for u, x in heads:
                if u in out:
                    continue
                owned = self.owner.get(u)
                if owned is None:
                    out[u] = -1 - len(out)
                else:
                    out[u] = owned
                    self.alive[owned].last = t
                    self.texts.setdefault(owned, {})[u] = x
                    if self.keep:
                        self.seen[owned] = t
        self.fresh = self.fresh and not self.alive
        return out

    def _revive(self, said: list[str], present: dict[int, dict[str, str]], pool: dict[str, Any], vec: Vec) -> int | None:
        """The ended event these new headlines are, if any (REVIVE_SIG and REVIVE_EMB): the one most alike by
        signature, if its embedding agrees. pool: this poll's term counts over the window's and the ended events, and
        each ended event's weights, worked out on first use and shared by the poll's births (a startup replay, where
        every headline is new, has thousands)."""
        if not self.ended:
            return None
        if not pool:
            docs = {k: list(h.values()) for k, h in present.items()}
            docs.update({k: list(self.texts.get(k, {}).values()) for k in self.ended})
            df, n = signature.background(docs), len(docs) + 1   # + the newborn
            pool.update(df=df, n=n, docs=docs, weights={k: signature.weights(docs[k], df, n) for k in self.ended if docs[k]})
        df, n = pool["df"], pool["n"]
        mine = set().union(*(signature.terms(x) for x in said))
        me = signature.weights(said, ChainMap({w: df.get(w, 0) + 1 for w in mine}, df), n)   # counted as one more event
        sims = {k: signature.similarity(me, w) for k, w in pool["weights"].items() if k in self.ended}
        best = max(sims, key=lambda k: (sims[k], k), default=None)
        if best is None or sims[best] < REVIVE_SIG:
            return None
        a, b = sum(vec(x) for x in said), sum(vec(x) for x in pool["docs"][best])
        alike = float(a @ b) / ((float(a @ a) * float(b @ b)) ** 0.5 or 1.0)
        return best if alike >= REVIVE_EMB else None

    def _own(self, url: str, k: int, t: float) -> None:
        self.owner[url] = k
        e = self.alive[k]
        if t > e.born:
            e.joins.append(t)
        if self.keep:
            self.joined.append((k, url, t))

    def measure(self, t: float, heads: Any) -> None:
        """Score the events seen this poll. heads: (event id, source id, pull) for every headline in the window, as
        step() numbered them; unowned ones (negative ids) are skipped."""
        sums: dict[int, list[Any]] = {}   # event -> [pull, sources, headlines]
        for k, sid, p in heads:
            if k in self.alive:
                v = sums.setdefault(k, [0.0, set(), 0])
                v[0] += p
                v[1].add(sid)
                v[2] += 1
        for k, (pull, srcs, n) in sums.items():
            e = self.alive[k]
            gap = 0.0 if e.at is None else t - e.at
            usual = pull if e.usual is None else e.usual   # its levels before this poll, as words' are read
            e.surge = max(0.0, pull - usual)
            e.rising = min(1.0, max(0.0, (pull - (pull if e.recent is None else e.recent)) / (pull - usual))) \
                if pull > usual else 0.0
            e.growth = max(0.0, pull - (pull if e.quick is None else e.quick))
            e.usual = follow(e.usual, pull, gap, USUAL_TAU)
            e.recent = follow(e.recent, pull, gap, RECENT_TAU)
            e.quick = follow(e.quick, pull, gap, QUICK_TAU)
            e.at, e.pull, e.heads, e.sources = t, pull, n, len(srcs)
            e.joins = [j for j in e.joins if j > t - JUMP_SPAN - 3600]
            e.new = sum(1 for j in e.joins if j > t - JUMP_SPAN)
            if jumped(e, t):
                e.jumped = t
            if self.keep:
                self.scores[k] = (k, t, round(pull, 4), round(e.surge, 4), round(e.usual, 4), round(e.recent, 4),
                                  round(e.quick, 4), n, len(srcs), e.new, e.jumped)
        self.t = t

    def naming_due(self, t: float) -> bool:
        """Is it time to name the events again? As often as scores are stored (SCORE_EVERY)."""
        return self.named_at is None or t - self.named_at >= SCORE_EVERY - 5

    def name(self, t: float, sigs: dict[int, list[str]]) -> None:
        """Give events their signatures as they stand ({event id: terms}); those that changed are kept for save(),
        so an event's signatures over time are a free history of how its story went."""
        for k, terms in sigs.items():
            e = self.alive.get(k)
            js = json.dumps(terms, ensure_ascii=False)
            if e is None or not terms or e.signature == js:
                continue
            e.signature = js
            if self.keep:
                self.named.append((k, t, js))
        self.named_at = t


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
CREATE TABLE IF NOT EXISTS event_scores (
    event   INTEGER NOT NULL REFERENCES events (id),
    t       REAL NOT NULL,
    pull    REAL NOT NULL,          -- its headlines' summed pull in the window
    surge   REAL NOT NULL,          -- how far pull is above usual, as it stood before this poll
    usual   REAL NOT NULL,          -- running averages of pull over about 6h, 1h and 15m, after this poll
    recent  REAL NOT NULL,
    quick   REAL NOT NULL,
    heads   INTEGER NOT NULL,       -- its headlines in the window
    sources INTEGER NOT NULL,       -- distinct sources among them
    new     INTEGER NOT NULL,       -- headlines it took in the last 15 minutes
    jumped  REAL,                   -- when it last jumped
    PRIMARY KEY (event, t)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS event_signatures (
    event     INTEGER NOT NULL REFERENCES events (id),
    t         REAL NOT NULL,        -- when it changed to this
    signature TEXT NOT NULL,        -- JSON list of terms, as on the page
    PRIMARY KEY (event, t)
) WITHOUT ROWID;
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
    for k, j in db.execute("SELECT m.event, m.joined FROM event_members m JOIN events e ON e.id = m.event "
                           "WHERE e.rules = ? AND e.last >= ? AND m.joined > e.born AND m.joined > ?",
                           (rule, since, now - JUMP_SPAN - 3600 - DOWNTIME)):
        tk.alive[k].joins.append(j)
    for k, at, pull, usual, recent, quick, new, jump in db.execute(
            "SELECT s.event, s.t, s.pull, s.usual, s.recent, s.quick, s.new, s.jumped FROM event_scores s "
            "JOIN (SELECT event, MAX(t) AS t FROM event_scores GROUP BY event) l ON l.event = s.event AND l.t = s.t "
            "JOIN events e ON e.id = s.event WHERE e.rules = ? AND e.last >= ?", (rule, since)):
        e = tk.alive[k]
        e.at, e.pull, e.usual, e.recent, e.quick, e.new, e.jumped = now, pull, usual, recent, quick, new, jump
    for k, js in db.execute(
            "SELECT s.event, s.signature FROM event_signatures s "
            "JOIN (SELECT event, MAX(t) AS t FROM event_signatures GROUP BY event) l ON l.event = s.event AND l.t = s.t "
            "JOIN events e ON e.id = s.event WHERE e.rules = ? AND e.last >= ?", (rule, since)):
        tk.alive[k].signature = js
    for e in tk.alive.values():
        e.joins.sort()
    tk.fresh = not tk.alive
    return tk


def save(db: sqlite3.Connection, tk: Tracker, rule: str) -> None:
    """Write the Tracker's changes since the last save in one transaction; on failure they stay for the next."""
    db.executescript(TABLES)
    with db:
        db.executemany("INSERT INTO events (id, rules, born, last, parent) VALUES (?,?,?,?,?)",
                       [(e.id, rule, e.born, e.last, e.parent) for e in tk.born])
        db.executemany("INSERT OR IGNORE INTO event_members (event, url, joined) VALUES (?,?,?)", tk.joined)
        db.executemany("UPDATE events SET last = ? WHERE id = ?", [(t, k) for k, t in tk.seen.items()])
        db.executemany("INSERT OR REPLACE INTO event_signatures (event, t, signature) VALUES (?,?,?)", tk.named)
        due = tk.t is not None and (tk.scored_at is None or tk.t - tk.scored_at >= SCORE_EVERY - 5)
        if due:
            db.executemany("INSERT OR REPLACE INTO event_scores VALUES (?,?,?,?,?,?,?,?,?,?,?)", list(tk.scores.values()))
    tk.born, tk.joined, tk.seen, tk.named = [], [], {}, []
    if due:
        tk.scores, tk.scored_at = {}, tk.t

"""Snapshot's fact store: every fetch, as the source returned it, in one SQLite file. Facts only, appended and never
edited (see PLAN.md): conclusions (events, scores, titles) are built from these and can be thrown away.

    items    what a source said about a headline, stored once: (source, url, title, about, since, extra) as item
             schema v1 has them (see schema.py). A reworded headline is a new item with the same url, so a replay
             sees exactly the text each fetch had.
    fetches  one row per source per poll, failures included: when, which source, how it went, and the list the
             source returned, in its order, as JSON [[item id, value], ...] (value null when the source has none).
             A list identical to the source's previous one stores same_as (that list's fetch) instead: about 43%
             of fetches in production's first day.

The poller is the only writer. Production's first ten hours, loaded in: 7MB a day (2.6GB a year). Half is items:
a URL averages four versions a day, mostly Google News, whose other-publishers list (about) and publish times move.
"""
import hashlib, json, os, sqlite3
from typing import Iterator

from schema import Item

VERSION = 1   # of these tables; PRAGMA user_version
TIME_DIGITS = 3      # fetch times are kept to the millisecond, as the raw log keeps them, so the two agree exactly
CACHE_MAX = 50_000   # item ids kept in memory by their hash; a day brings a few thousand

TABLES = """
CREATE TABLE IF NOT EXISTS items (
    id          INTEGER PRIMARY KEY,
    source      TEXT NOT NULL,
    url         TEXT NOT NULL,
    title       TEXT NOT NULL,
    about       TEXT,
    since       NUMERIC,            -- unix seconds, int or float as the source gave it
    extra       TEXT,               -- JSON object, or null
    first_seen  REAL NOT NULL,      -- unix seconds of the first fetch that had it
    hash        BLOB NOT NULL UNIQUE
);
-- no index on url yet: it would be a sixth of the file (Google News urls run to 300 characters), and nothing
-- looks items up by url until Phase 2 matches events across polls
CREATE TABLE IF NOT EXISTS fetches (
    id       INTEGER PRIMARY KEY,
    t        REAL NOT NULL,         -- unix seconds of the poll
    source   TEXT NOT NULL,
    status   TEXT NOT NULL,         -- ok | setup | err
    error    TEXT,
    schema   INTEGER,               -- item schema version of the list
    items    TEXT,                  -- JSON [[item id, value], ...]; null if failed or same_as
    same_as  INTEGER REFERENCES fetches (id)
);
CREATE INDEX IF NOT EXISTS fetches_t ON fetches (t);
CREATE INDEX IF NOT EXISTS fetches_source_t ON fetches (source, t);
"""


def _key(source: str, it: Item) -> bytes:
    fact = [source, it["url"], it["title"], it.get("about"), it.get("since"), it.get("extra")]
    return hashlib.sha1(json.dumps(fact, sort_keys=True, ensure_ascii=False).encode()).digest()


class Store:
    def __init__(self, path: str) -> None:
        d = os.path.dirname(path)
        if d:
            os.makedirs(d, exist_ok=True)
        self.db = sqlite3.connect(path, check_same_thread=False)   # one writer, the poller; reads come from it too
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=NORMAL")   # WAL keeps the file consistent; a crash loses at most a poll
        with self.db:
            self.db.executescript(TABLES)
            if self.db.execute("PRAGMA user_version").fetchone()[0] == 0:
                self.db.execute(f"PRAGMA user_version = {VERSION}")
        self.ids: dict[bytes, int] = {}                          # item hash -> id
        self.last: dict[str, tuple[int | None, str | None]] = {}   # source -> (fetch id holding its last list, its JSON)

    def _insert(self, sql: str, args: tuple) -> int:
        row = self.db.execute(sql, args).lastrowid
        assert row is not None   # an INSERT always has one
        return row

    def close(self) -> None:
        self.db.close()

    def _item_id(self, source: str, it: Item, t: float) -> int:
        h = _key(source, it)
        i = self.ids.get(h)
        if i is None:
            row = self.db.execute("SELECT id FROM items WHERE hash = ?", (h,)).fetchone()
            if row:
                i = row[0]
            else:
                extra = json.dumps(it["extra"], ensure_ascii=False) if it.get("extra") is not None else None
                i = self._insert(
                    "INSERT INTO items (source, url, title, about, since, extra, first_seen, hash) VALUES (?,?,?,?,?,?,?,?)",
                    (source, it["url"], it["title"], it.get("about"), it.get("since"), extra, t, h))
            if len(self.ids) >= CACHE_MAX:
                self.ids.clear()
            self.ids[h] = i
        return i

    def _previous(self, source: str) -> tuple[int | None, str | None]:
        """(fetch id, list JSON) of the source's last list, from memory or, after a restart, the file."""
        if source not in self.last:
            row = self.db.execute("SELECT id, items, same_as FROM fetches WHERE source = ? AND status = 'ok' "
                                  "ORDER BY t DESC, id DESC LIMIT 1", (source,)).fetchone()
            if row and row[2] is not None:
                row = self.db.execute("SELECT id, items, same_as FROM fetches WHERE id = ?", (row[2],)).fetchone()
            self.last[source] = (row[0], row[1]) if row else (None, None)
        return self.last[source]

    def add(self, t: float, source: str, status: str, error: str | None = None, items: list[Item] | None = None,
            schema: int | None = None) -> int:
        """Record one fetch: its items (v1, as the fetcher returned them) when status is ok. Returns its id. A field
        that is None is the same as one left out."""
        try:
            return self._add(round(t, TIME_DIGITS), source, status, error, items, schema)
        except BaseException:
            # the transaction rolled back, so ids cached during it may now be free, and SQLite hands freed ids to
            # the next insert: forget them all rather than point a later list at the wrong headline
            self.ids.clear()
            self.last.clear()
            raise

    def _add(self, t: float, source: str, status: str, error: str | None, items: list[Item] | None,
             schema: int | None) -> int:
        with self.db:
            if status != "ok":
                return self._insert("INSERT INTO fetches (t, source, status, error) VALUES (?,?,?,?)",
                                       (t, source, status, error or None))
            assert items is not None, "an ok fetch has its items"
            listed = json.dumps([[self._item_id(source, it, t), it.get("value")] for it in items], separators=(",", ":"))
            prev_id, prev = self._previous(source)
            if prev is not None and listed == prev:
                return self._insert("INSERT INTO fetches (t, source, status, schema, same_as) VALUES (?,?,?,?,?)",
                                       (t, source, status, schema, prev_id))
            fid = self._insert("INSERT INTO fetches (t, source, status, schema, items) VALUES (?,?,?,?,?)",
                                  (t, source, status, schema, listed))
            self.last[source] = (fid, listed)
            return fid

    def newest(self) -> dict[str, float]:
        """{source: unix seconds of its latest fetch} for every source the store has seen."""
        return dict(self.db.execute("SELECT source, MAX(t) FROM fetches GROUP BY source").fetchall())

    def read(self, since: float = 0, until: float | None = None) -> Iterator[tuple[float, str, list[Item], int | None]]:
        """Yields (t, source, items, schema) for successful fetches from `since` to `until`, oldest first, with each
        list exactly as its fetcher returned it."""
        cache: dict[int, Item] = {}   # item id -> item
        rows = self.db.execute(
            "SELECT f.t, f.source, f.schema, COALESCE(f.items, o.items) FROM fetches f "
            "LEFT JOIN fetches o ON o.id = f.same_as WHERE f.status = 'ok' AND f.t >= ? AND f.t <= ? ORDER BY f.t, f.id",
            (since, float("inf") if until is None else until))
        for t, source, schema, listed in rows:
            entries = json.loads(listed)
            need = [i for i, _ in entries if i not in cache]
            for k in range(0, len(need), 500):
                chunk = need[k:k + 500]
                for row in self.db.execute(f"SELECT id, url, title, about, since, extra FROM items WHERE id IN "
                                           f"({','.join('?' * len(chunk))})", chunk):
                    it: Item = {"title": row[2], "url": row[1]}
                    if row[3] is not None:
                        it["about"] = row[3]
                    if row[4] is not None:
                        it["since"] = row[4]
                    if row[5] is not None:
                        it["extra"] = json.loads(row[5])
                    cache[row[0]] = it
            items: list[Item] = []
            for i, value in entries:
                it = cache[i].copy()
                if value is not None:
                    it["value"] = value
                items.append(it)
            yield t, source, items, schema
            if len(cache) > CACHE_MAX:
                cache.clear()

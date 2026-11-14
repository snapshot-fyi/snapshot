"""The fact store: fetches read back exactly as fetched, each item stored once, repeated lists stored once, failures
kept, and all of it surviving a restart. Run: python3 -m unittest discover tests"""
import os, sys, tempfile, unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import store

T0 = 1794528000


def hn(*pairs):
    """An HN-like fetch: (title, points) pairs."""
    return [{"title": t, "url": "https://n.example/" + t.replace(" ", "-"), "value": v, "since": T0 - 3600} for t, v in pairs]


class Store(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "data", "snapshot.db")
        self.s = store.Store(self.path)

    def tearDown(self):
        self.s.close()
        self.tmp.cleanup()

    def count(self, table, where="1"):
        return self.s.db.execute(f"SELECT COUNT(*) FROM {table} WHERE {where}").fetchone()[0]

    def test_a_fetch_reads_back_exactly_as_it_was_fetched(self):
        items = [{"title": "Volcano erupts - The Post", "url": "https://n.example/1", "since": 1794600000.5,
                  "about": "Lava reaches the coast", "extra": {"publisher": "The Post", "n": [1, 2]}},
                 {"title": "Quiet", "url": "https://n.example/2", "about": ""},          # an empty about stays empty
                 {"title": "Counted", "url": "https://n.example/3", "value": 12.5, "since": 1794600000}]
        self.s.add(T0, "gnews", "ok", items=items, schema=1)
        [(t, src, got, v)] = list(self.s.read())
        self.assertEqual((t, src, got, v), (T0, "gnews", items, 1))
        self.assertIsInstance(got[2]["since"], int)   # an int stays an int

    def test_each_item_is_stored_once_and_a_reworded_one_is_new(self):
        self.s.add(T0, "hn", "ok", items=hn(("Volcano erupts", 10), ("Ash", 5)))
        self.s.add(T0 + 60, "hn", "ok", items=hn(("Volcano erupts", 20), ("Ash", 5)))   # counts move: same items
        self.assertEqual(self.count("items"), 2)
        moved = hn(("Volcano erupts", 20))
        moved[0]["title"] = "Volcano erupts again"   # same url, new words
        self.s.add(T0 + 120, "hn", "ok", items=moved)
        self.assertEqual(self.count("items"), 3)
        self.assertEqual(self.count("items", "url = 'https://n.example/Volcano-erupts'"), 2)

    def test_an_item_remembers_the_first_fetch_that_had_it(self):
        self.s.add(T0, "hn", "ok", items=hn(("Volcano erupts", 10)))
        self.s.add(T0 + 60, "hn", "ok", items=hn(("Volcano erupts", 11), ("Ash", 1)))
        self.assertEqual(self.s.db.execute("SELECT title, first_seen FROM items ORDER BY id").fetchall(),
                         [("Volcano erupts", T0), ("Ash", T0 + 60)])

    def test_the_same_item_from_two_sources_is_two_items(self):
        self.s.add(T0, "hn", "ok", items=hn(("Volcano erupts", 10)))
        self.s.add(T0, "masto", "ok", items=hn(("Volcano erupts", 3)))
        self.assertEqual(self.count("items"), 2)

    def test_an_unchanged_list_points_at_the_one_before(self):
        first = self.s.add(T0, "hn", "ok", items=hn(("Volcano erupts", 10)))
        again = self.s.add(T0 + 60, "hn", "ok", items=hn(("Volcano erupts", 10)))
        third = self.s.add(T0 + 120, "hn", "ok", items=hn(("Volcano erupts", 10)))
        moved = self.s.add(T0 + 180, "hn", "ok", items=hn(("Volcano erupts", 11)))
        rows = dict(self.s.db.execute("SELECT id, same_as FROM fetches").fetchall())
        self.assertEqual((rows[again], rows[third], rows[moved]), (first, first, None))   # always the original: one hop
        self.assertEqual([items[0]["value"] for _, _, items, _ in self.s.read()], [10, 10, 10, 11])

    def test_failures_are_kept_but_not_read_as_lists(self):
        self.s.add(T0, "reddit", "setup", "Set REDDIT_CLIENT_ID")
        self.s.add(T0, "hn", "err", "upstream HTTP 500")
        self.s.add(T0 + 60, "hn", "ok", items=hn(("Volcano erupts", 10)))
        self.assertEqual(self.s.db.execute("SELECT source, status, error FROM fetches ORDER BY id").fetchall(),
                         [("reddit", "setup", "Set REDDIT_CLIENT_ID"), ("hn", "err", "upstream HTTP 500"), ("hn", "ok", None)])
        self.assertEqual([(t, src) for t, src, _, _ in self.s.read()], [(T0 + 60, "hn")])

    def test_a_failure_between_two_equal_lists_still_dedupes_them(self):
        first = self.s.add(T0, "hn", "ok", items=hn(("Volcano erupts", 10)))
        self.s.add(T0 + 60, "hn", "err", "timeout")
        again = self.s.add(T0 + 120, "hn", "ok", items=hn(("Volcano erupts", 10)))
        self.assertEqual(self.s.db.execute("SELECT same_as FROM fetches WHERE id = ?", (again,)).fetchone()[0], first)

    def test_read_takes_a_span(self):
        for i in range(5):
            self.s.add(T0 + 60 * i, "hn", "ok", items=hn(("Volcano erupts", i)))
        self.assertEqual([t - T0 for t, _, _, _ in self.s.read(since=T0 + 60, until=T0 + 180)], [60, 120, 180])

    def test_a_restart_carries_on_without_duplicating(self):
        first = self.s.add(T0, "hn", "ok", items=hn(("Volcano erupts", 10)))
        self.s.add(T0 + 60, "hn", "ok", items=hn(("Volcano erupts", 10)))
        self.s.close()
        self.s = store.Store(self.path)
        again = self.s.add(T0 + 120, "hn", "ok", items=hn(("Volcano erupts", 10)))
        self.assertEqual(self.s.db.execute("SELECT same_as FROM fetches WHERE id = ?", (again,)).fetchone()[0], first)
        self.assertEqual(self.count("items"), 1)
        self.assertEqual(len(list(self.s.read())), 3)

    def test_a_forgotten_cache_still_finds_items(self):
        self.s.add(T0, "hn", "ok", items=hn(("Volcano erupts", 10)))
        self.s.ids.clear()
        self.s.add(T0 + 60, "hn", "ok", items=hn(("Volcano erupts", 11)))
        self.assertEqual(self.count("items"), 1)

    def test_a_fetch_that_fails_half_way_leaves_nothing_behind(self):
        bad = hn(("Volcano erupts", 10), ("Ash", 5)) + [{"title": "no url"}]   # the third item breaks the write
        with self.assertRaises(KeyError):
            self.s.add(T0, "hn", "ok", items=bad)
        self.assertEqual((self.count("items"), self.count("fetches")), (0, 0))
        # a different item now takes the freed row id; the half-written ones must not be remembered under it
        self.s.add(T0 + 60, "hn", "ok", items=hn(("Budget passes", 1)))
        self.s.add(T0 + 120, "hn", "ok", items=hn(("Volcano erupts", 10), ("Ash", 5)))
        self.assertEqual([[it["title"] for it in items] for _, _, items, _ in self.s.read()],
                         [["Budget passes"], ["Volcano erupts", "Ash"]])

    def test_big_fetches_and_full_caches_read_back_whole(self):
        many = [{"title": f"Story {i}", "url": f"https://n.example/{i}", "value": i} for i in range(1200)]
        with mock.patch.object(store, "CACHE_MAX", 100):
            self.s.add(T0, "hn", "ok", items=many)
            self.s.add(T0 + 60, "hn", "ok", items=many[::-1])   # reordered: a new list, the same items
            self.assertEqual(self.count("items"), 1200)
            got = [items for _, _, items, _ in self.s.read()]
            # compared whole, not with assertEqual: a diff of 2,400 items takes minutes to print
            self.assertTrue(got == [many, many[::-1]], "the big fetches did not read back exactly")

    def test_the_file_is_versioned_and_in_wal_mode(self):
        self.assertEqual(self.s.db.execute("PRAGMA user_version").fetchone()[0], store.VERSION)
        self.assertEqual(self.s.db.execute("PRAGMA journal_mode").fetchone()[0], "wal")

    def test_facts_are_only_appended(self):
        self.s.add(T0, "hn", "ok", items=hn(("Volcano erupts", 10)))
        before = self.s.db.execute("SELECT * FROM items").fetchall() + self.s.db.execute("SELECT * FROM fetches").fetchall()
        self.s.add(T0 + 60, "hn", "ok", items=hn(("Volcano erupts", 99), ("Ash", 1)))
        after = self.s.db.execute("SELECT * FROM items").fetchall() + self.s.db.execute("SELECT * FROM fetches").fetchall()
        self.assertTrue(all(row in after for row in before))   # nothing earlier was changed


if __name__ == "__main__":
    unittest.main()

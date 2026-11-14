"""Persistent events: headlines owned by URL, joins gated by similarity, forks, endings, and ids that survive a restart.
Run: python3 -m unittest discover tests"""
import os, sqlite3, sys, tempfile, unittest

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import tracker

T0 = 1794528000


def vecs(**axes):
    """vec(text) for texts named by their first word: each name a unit vector along its axis, or between two."""
    def vec(text):
        v = np.array(axes[text.split()[0]], float)
        return v / np.linalg.norm(v)
    return vec


def heads(*urls):
    return [(u, u) for u in urls]   # the url is its own text: vecs() reads its first word


class Ownership(unittest.TestCase):
    def setUp(self):
        self.tk = tracker.Tracker()

    def test_two_new_headlines_are_born_an_event_and_keep_it(self):
        a = self.tk.step(T0, {0: heads("a1", "a2")})
        self.assertEqual(a, {"a1": 1, "a2": 1})
        self.assertEqual(self.tk.step(T0 + 60, {7: heads("a2", "a1")}), a)   # renumbered cluster: same event

    def test_a_lone_new_headline_waits_unowned(self):
        out = self.tk.step(T0, {0: heads("x"), 1: heads("y")})
        self.assertTrue(out["x"] < 0 and out["y"] < 0 and out["x"] != out["y"])
        self.assertEqual(self.tk.alive, {})

    def test_clusters_that_merge_keep_each_headline_with_its_event(self):
        self.tk.step(T0, {0: heads("a1", "a2"), 1: heads("b1", "b2")})
        out = self.tk.step(T0 + 60, {0: heads("a1", "a2", "b1", "b2")})
        self.assertEqual(out, {"a1": 1, "a2": 1, "b1": 2, "b2": 2})

    def test_a_cluster_that_splits_keeps_its_id_on_both_sides(self):
        self.tk.step(T0, {0: heads("a1", "a2", "a3")})
        out = self.tk.step(T0 + 60, {0: heads("a1"), 1: heads("a2", "a3")})
        self.assertEqual(set(out.values()), {1})

    def test_a_new_headline_joins_the_event_owning_most_of_its_cluster(self):
        self.tk.step(T0, {0: heads("a1", "a2", "a3"), 1: heads("b1", "b2")})
        out = self.tk.step(T0 + 60, {0: heads("a1", "a2", "b1", "n")})
        self.assertEqual(out["n"], 1)
        self.assertEqual(self.tk.owner["n"], 1)

    def test_an_event_ends_after_the_grace_and_lets_go(self):
        self.tk.step(T0, {0: heads("a1", "a2")})
        self.tk.step(T0 + 60 + tracker.GRACE, {0: heads("b1", "b2")})   # a unseen for longer than GRACE
        self.assertEqual(set(self.tk.alive), {2})
        out = self.tk.step(T0 + 120 + tracker.GRACE, {0: heads("a1", "a2")})
        self.assertEqual(out, {"a1": 3, "a2": 3})   # back after it ended: a new event

    def test_an_event_seen_within_the_grace_lives_on(self):
        self.tk.step(T0, {0: heads("a1", "a2")})
        out = self.tk.step(T0 + tracker.GRACE, {0: heads("a1", "a2")})
        self.assertEqual(out, {"a1": 1, "a2": 1})

    def test_one_owned_headline_keeps_its_event_alive(self):
        self.tk.step(T0, {0: heads("a1", "a2")})
        for m in range(1, 30):
            self.tk.step(T0 + 60 * m, {0: heads("a1")})
        self.assertEqual(self.tk.step(T0 + 1800, {0: heads("a1", "a2")}), {"a1": 1, "a2": 1})


class Joining(unittest.TestCase):
    vec = staticmethod(vecs(a1=[1, 0], a2=[1, 0], near=[1, 1], far=[0, 1], far2=[0.05, 1]))

    def test_a_headline_alike_enough_joins(self):
        tk = tracker.Tracker()
        tk.step(T0, {0: heads("a1", "a2")}, self.vec)
        self.assertEqual(tk.step(T0 + 60, {0: heads("a1", "a2", "near")}, self.vec)["near"], 1)   # 0.71 alike

    def test_a_far_headline_waits_and_two_fork_a_child(self):
        tk = tracker.Tracker()
        tk.step(T0, {0: heads("a1", "a2")}, self.vec)
        out = tk.step(T0 + 60, {0: heads("a1", "a2", "far")}, self.vec)
        self.assertLess(out["far"], 0)
        out = tk.step(T0 + 120, {0: heads("a1", "a2", "far", "far2")}, self.vec)
        self.assertEqual((out["far"], out["far2"]), (2, 2))
        self.assertEqual(tk.alive[2].parent, 1)

    def test_the_bar_is_join(self):
        j = tracker.JOIN + 1e-9
        just = [j, (1 - j ** 2) ** 0.5]   # just JOIN alike to [1, 0]
        tk = tracker.Tracker()
        tk.step(T0, {0: heads("a1", "a2")}, self.vec)
        vec = vecs(a1=[1, 0], a2=[1, 0], just=just)
        self.assertEqual(tk.step(T0 + 60, {0: heads("a1", "a2", "just")}, vec)["just"], 1)

    def test_a_new_cluster_of_far_headlines_has_no_parent(self):
        tk = tracker.Tracker()
        tk.step(T0, {0: heads("far", "far2")}, self.vec)
        self.assertIsNone(tk.alive[1].parent)

    def test_search_terms_are_left_out_of_what_is_matched(self):
        trend = {"title": "ground stop", "url": "https://www.google.com/search?q=ground+stop", "story": "ground stop",
                 "desc": "Ground stop at NYC airports"}
        article = {"title": "Ground stop at NYC airports", "url": "https://n.example/1", "story": "ground stop",
                   "desc": "ground stop"}
        self.assertEqual(tracker.event_text(trend), "Ground stop at NYC airports")
        self.assertEqual(tracker.event_text(article), "Ground stop at NYC airports")
        self.assertEqual(tracker.event_text({"title": "Quake hits", "url": "u", "desc": "A big one"}), "Quake hits. A big one")


class Saved(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "snapshot.db")
        self.db = sqlite3.connect(self.path)

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def restart(self, now, rules="r1"):
        self.db.close()
        self.db = sqlite3.connect(self.path)
        return tracker.load(self.db, rules, now)

    def test_a_restart_carries_on_with_the_same_ids(self):
        tk = tracker.load(self.db, "r1", T0)
        tk.step(T0, {0: heads("a1", "a2"), 1: heads("b1", "b2")})
        tracker.save(self.db, tk, "r1")
        tk = self.restart(T0 + 600)   # ten minutes down: longer than GRACE, but downtime doesn't count
        out = tk.step(T0 + 660, {0: heads("a1", "a2", "b1", "n1", "n2"), 1: heads("c1", "c2")})
        self.assertEqual((out["a1"], out["b1"], out["n1"], out["c1"]), (1, 2, 1, 3))   # new ids carry on from 3
        tracker.save(self.db, tk, "r1")
        self.assertEqual(self.db.execute("SELECT id, born, last, parent FROM events ORDER BY id").fetchall(),
                         [(1, T0, T0 + 660, None), (2, T0, T0 + 660, None), (3, T0 + 660, T0 + 660, None)])
        self.assertEqual(self.db.execute("SELECT url, joined FROM event_members WHERE event = 1 ORDER BY url").fetchall(),
                         [("a1", T0), ("a2", T0), ("n1", T0 + 660), ("n2", T0 + 660)])

    def test_events_long_gone_or_under_other_rules_start_afresh(self):
        tk = tracker.load(self.db, "r1", T0)
        tk.step(T0, {0: heads("a1", "a2")})
        tracker.save(self.db, tk, "r1")
        gone = self.restart(T0 + tracker.GRACE + tracker.DOWNTIME + 1)
        self.assertEqual((gone.alive, gone.owner, gone.next_id), ({}, {}, 2))
        other = self.restart(T0 + 60, rules="r2")
        self.assertEqual((other.alive, other.next_id), ({}, 2))   # ids stay unique across rules

    def test_a_headline_let_go_goes_to_its_later_event(self):
        tk = tracker.load(self.db, "r1", T0)
        tk.step(T0, {0: heads("a1", "a2")})
        tk.step(T0 + tracker.GRACE + 60, {0: heads("a1", "a2")})   # event 1 ended; 2 took its headlines
        tracker.save(self.db, tk, "r1")
        self.db.execute("UPDATE events SET last = ? WHERE id = 1", (T0 + tracker.GRACE + 60,))   # both look recent
        tk = self.restart(T0 + tracker.GRACE + 120)
        self.assertEqual(tk.owner, {"a1": 2, "a2": 2})

    def test_a_failed_save_keeps_the_changes_for_the_next(self):
        tk = tracker.load(self.db, "r1", T0)
        tk.step(T0, {0: heads("a1", "a2")})
        self.db.close()
        with self.assertRaises(sqlite3.ProgrammingError):
            tracker.save(self.db, tk, "r1")
        self.db = sqlite3.connect(self.path)
        tracker.save(self.db, tk, "r1")
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM event_members").fetchone()[0], 2)
        self.assertEqual((tk.born, tk.joined, tk.seen), ([], [], {}))

    def test_a_replays_tracker_keeps_nothing(self):
        tk = tracker.Tracker()
        tk.step(T0, {0: heads("a1", "a2")})
        self.assertEqual((tk.born, tk.joined, tk.seen), ([], [], {}))


if __name__ == "__main__":
    unittest.main()

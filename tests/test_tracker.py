"""Persistent events: headlines owned by URL, joins gated by similarity, forks, endings, and ids that survive a restart.
Run: python3 -m unittest discover tests"""
import math, os, sqlite3, sys, tempfile, unittest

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
    vec = staticmethod(vecs(a1=[1, 0], a2=[1, 0], near=[1, 1], far=[0, 1], far2=[0.05, 1], b1=[0, 1], b2=[0, 1]))
    # what they say, past the first word (which picks the vector): the a's and "near" share rare words
    # (another event in the window, so words can be rare: one used by every event weighs nothing)
    A1, A2, NEAR = "a1 Kyiv drone strike", "a2 drone strike on Kyiv", "near Kyiv drone strike overnight"
    B = heads("b1 Tokyo baseball final", "b2 Tokyo baseball")

    def window(self, *more):
        return {0: heads(self.A1, self.A2, *more), 1: self.B}

    def test_a_headline_alike_enough_joins(self):
        tk = tracker.Tracker()
        tk.step(T0, self.window(), self.vec)
        self.assertEqual(tk.step(T0 + 60, self.window(self.NEAR), self.vec)[self.NEAR], 1)   # 0.71 alike

    def test_alike_by_embedding_but_without_its_words_waits(self):
        tk = tracker.Tracker()   # another event of the same kind: close in meaning, none of the names
        tk.step(T0, self.window(), self.vec)
        other = "near Lviv power station hit"
        self.assertLess(tk.step(T0 + 60, self.window(other), self.vec)[other], 0)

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
        tk.step(T0, self.window(), self.vec)
        vec = vecs(a1=[1, 0], a2=[1, 0], b1=[0, 1], b2=[0, 1], just=just, under=[j - 2e-9, (1 - (j - 2e-9) ** 2) ** 0.5])
        out = tk.step(T0 + 60, self.window("just Kyiv drone strike", "under Kyiv drone strike"), vec)
        self.assertEqual(out["just Kyiv drone strike"], 1)
        self.assertLess(out["under Kyiv drone strike"], 0)

    def ended(self):
        """A tracker whose Kyiv event (1) ended 20 minutes ago, with the Tokyo one (2) still going."""
        tk = tracker.Tracker()
        tk.step(T0, self.window(), self.vec)
        for m in range(4, 21, 4):
            tk.step(T0 + 60 * m, {1: self.B}, self.vec)
        self.assertEqual(set(tk.alive), {2})
        return tk

    def test_an_ended_story_coming_back_is_the_same_event(self):
        tk = self.ended()
        back = heads("a1 Kyiv drone strike: the aftermath", "a2 Kyiv drone strike toll rises")
        out = tk.step(T0 + 1260, {0: back, 1: self.B}, self.vec)
        self.assertEqual({out[u] for u, _ in back}, {1})
        self.assertEqual(set(tk.alive), {1, 2})
        self.assertEqual(tk.next_id, 3)   # no new event

    def test_another_story_alike_only_in_meaning_is_born_new(self):
        tk = self.ended()   # same vectors (a1, a2), none of the words
        other = heads("a1 Lviv power station hit", "a2 Lviv power station blackout")
        out = tk.step(T0 + 1260, {0: other, 1: self.B}, self.vec)
        self.assertEqual({out[u] for u, _ in other}, {3})

    def test_another_story_alike_only_in_its_words_is_born_new(self):
        tk = self.ended()   # the Kyiv event's names, far from it in meaning (another week's match between two teams)
        other = heads("far Kyiv drone strike: the aftermath", "far2 Kyiv drone strike toll rises")
        out = tk.step(T0 + 1260, {0: other, 1: self.B}, self.vec)
        self.assertEqual({out[u] for u, _ in other}, {3})

    def test_an_event_ended_too_long_ago_stays_ended(self):
        tk = self.ended()
        tk.step(T0 + tracker.REVIVE + 600, {1: self.B}, self.vec)
        back = heads("a1 Kyiv drone strike: the aftermath", "a2 Kyiv drone strike toll rises")
        out = tk.step(T0 + tracker.REVIVE + 660, {0: back, 1: self.B}, self.vec)
        (k,) = {out[u] for u, _ in back}
        self.assertGreater(k, 2)   # a new event, not the Kyiv one (1)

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


def scored(tk, t, clusters, pulls=None, sources=None):
    """step() then measure() as the server does: every headline at pull 1 from source "s" unless given."""
    out = tk.step(t, clusters)
    tk.measure(t, [(k, (sources or {}).get(u, "s"), (pulls or {}).get(u, 1.0)) for u, k in out.items()])
    return out


class Scoring(unittest.TestCase):
    def test_pull_is_summed_over_its_headlines_and_sources_counted(self):
        tk = tracker.Tracker()
        scored(tk, T0, {0: heads("a1", "a2", "a3"), 1: heads("x")}, pulls={"a1": 0.5, "a2": 0.25},
               sources={"a2": "hn"})
        e = tk.alive[1]
        self.assertEqual((e.pull, e.heads, e.sources), (1.75, 3, 2))   # the unowned "x" counts for nothing

    def test_events_on_a_fresh_start_are_the_baseline_and_later_ones_all_surge(self):
        tk = tracker.Tracker()
        scored(tk, T0, {0: heads("a1", "a2")})
        scored(tk, T0 + 60, {0: heads("a1", "a2"), 1: heads("b1", "b2", "b3")})
        a, b = tk.alive[1], tk.alive[2]
        self.assertEqual((a.surge, a.usual), (0.0, 2.0))   # as if it had always been there
        self.assertEqual(b.surge, 3.0)                     # from nothing
        self.assertAlmostEqual(b.quick, 3 * (1 - math.exp(-0 / tracker.QUICK_TAU)))   # first sample: no time passed

    def test_levels_follow_pull_over_their_spans(self):
        tk = tracker.Tracker()
        scored(tk, T0, {0: heads("a1", "a2")})
        scored(tk, T0 + 240, {0: heads("a1", "a2")}, pulls={"a1": 3.0, "a2": 3.0})
        e = tk.alive[1]
        self.assertAlmostEqual(e.quick, 2 + 4 * (1 - math.exp(-240 / tracker.QUICK_TAU)))
        self.assertAlmostEqual(e.recent, 2 + 4 * (1 - math.exp(-240 / tracker.RECENT_TAU)))
        self.assertAlmostEqual(e.usual, 2 + 4 * (1 - math.exp(-240 / tracker.USUAL_TAU)))
        self.assertEqual(e.surge, 4.0)   # against its usual before this poll

    def test_rising_and_growth_shade_it_as_words_are(self):
        tk = tracker.Tracker()
        scored(tk, T0, {0: heads("a1", "a2")})
        e = tk.alive[1]
        self.assertEqual((e.rising, e.growth), (0.0, 0.0))   # the baseline: not climbing
        scored(tk, T0 + 240, {0: heads("a1", "a2")}, pulls={"a1": 3.0, "a2": 3.0})
        self.assertAlmostEqual(e.growth, 4.0)                 # above its 15-minute level as it stood
        self.assertEqual(e.rising, 1.0)                       # all its surge came in the last hour
        for m in range(5, 120):                               # then it holds steady for two hours
            scored(tk, T0 + 60 * m, {0: heads("a1", "a2")}, pulls={"a1": 3.0, "a2": 3.0})
        self.assertLess(e.growth, 0.01)
        self.assertLess(e.rising, 0.5)                        # still above its 6h level, but no longer climbing

    def test_new_counts_headlines_joined_in_the_last_span(self):
        tk = tracker.Tracker()
        scored(tk, T0, {0: heads("a1", "a2")})
        scored(tk, T0 + 60, {0: heads("a1", "a2", "a3")})
        self.assertEqual(tk.alive[1].new, 1)   # the two it was born with aren't new headlines
        for m in range(2, tracker.JUMP_SPAN // 60 + 2):
            scored(tk, T0 + 60 * m, {0: heads("a1", "a2", "a3")})
            self.assertEqual(tk.alive[1].new, 1 if m <= tracker.JUMP_SPAN // 60 else 0, m)

    def jumping(self, quiet_minutes):
        """An event born at T0, polled every minute, that takes one headline every 10 minutes, then three in one poll."""
        tk = tracker.Tracker()
        urls = ["a1", "a2"]
        scored(tk, T0, {0: heads(*urls)})
        for m in range(1, quiet_minutes + 1):
            if m % 10 == 0:
                urls.append(f"a{len(urls) + 1}")
            scored(tk, T0 + 60 * m, {0: heads(*urls)})
        t = T0 + 60 * (quiet_minutes + 1)
        urls += ["b1", "b2", "b3"]
        scored(tk, t, {0: heads(*urls)})
        return tk.alive[1], t

    def test_a_leap_in_new_headlines_is_a_jump(self):
        e, t = self.jumping(60)
        self.assertEqual(e.jumped, t)

    def test_no_jump_too_soon_after_birth(self):
        e, _ = self.jumping(10)
        self.assertIsNone(e.jumped)

    def test_a_steady_flow_is_not_a_jump(self):
        self.assertFalse(tracker.jumped(tracker.Event(1, T0, T0, joins=[T0 + 60 * m for m in range(5, 120, 5)]),
                                        T0 + 6960))   # 3 in the last 15 minutes, as in every 15 before
        self.assertTrue(tracker.jumped(tracker.Event(1, T0, T0, joins=[T0 + 6400, T0 + 6600, T0 + 7000]), T0 + 7200))
        self.assertFalse(tracker.jumped(tracker.Event(1, T0, T0, joins=[T0 + 6400, T0 + 6600, T0 + 7000],
                                                      jumped=T0 + 6500), T0 + 7200))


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

    def test_scores_are_stored_every_few_minutes_and_picked_up_after_a_restart(self):
        tk = tracker.load(self.db, "r1", T0)
        for m in range(0, 7):   # a poll a minute: stored at 0 and 5
            scored(tk, T0 + 60 * m, {0: heads("a1", "a2")}, pulls={"a1": 1.0 + m})
            tracker.save(self.db, tk, "r1")
        rows = self.db.execute("SELECT t, pull, heads, sources, new FROM event_scores ORDER BY t").fetchall()
        self.assertEqual(rows, [(T0, 2.0, 2, 1, 0), (T0 + 300, 7.0, 2, 1, 0)])
        tk = self.restart(T0 + 420)
        e = tk.alive[1]
        self.assertEqual(e.at, T0 + 420)   # downtime doesn't age its levels
        stored = self.db.execute("SELECT usual, recent, quick FROM event_scores WHERE t = ?", (T0 + 300,)).fetchone()
        self.assertEqual((e.usual, e.recent, e.quick), stored)
        self.assertFalse(tk.fresh)

    def test_a_restart_remembers_recent_joins_and_the_last_jump(self):
        tk = tracker.load(self.db, "r1", T0)
        urls = ["a1", "a2"]
        scored(tk, T0, {0: heads(*urls)})
        for m in range(1, 61):
            if m % 10 == 0:
                urls.append(f"a{len(urls) + 1}")
            scored(tk, T0 + 60 * m, {0: heads(*urls)})
        urls += ["b1", "b2", "b3"]
        scored(tk, T0 + 3660, {0: heads(*urls)})
        tk.scored_at = None   # store now, whatever the time
        tracker.save(self.db, tk, "r1")
        again = self.restart(T0 + 3700).alive[1]
        self.assertEqual(again.jumped, T0 + 3660)
        self.assertEqual(again.joins, tk.alive[1].joins)

    def test_an_event_picked_up_without_a_score_takes_its_next_pull_as_its_level(self):
        tk = tracker.load(self.db, "r1", T0)
        tk.step(T0, {0: heads("a1", "a2")})   # stepped, never measured: no score stored
        tracker.save(self.db, tk, "r1")
        tk = self.restart(T0 + 60)
        scored(tk, T0 + 60, {0: heads("a1", "a2")})
        self.assertEqual((tk.alive[1].surge, tk.alive[1].usual), (0.0, 2.0))

    def test_signatures_are_kept_when_they_change_and_picked_up_after_a_restart(self):
        tk = tracker.load(self.db, "r1", T0)
        tk.step(T0, {0: heads("a1", "a2")})
        self.assertTrue(tk.naming_due(T0))
        tk.name(T0, {1: ["Kyiv", "drone"]})
        self.assertFalse(tk.naming_due(T0 + 60))
        tk.name(T0 + 300, {1: ["Kyiv", "drone"], 99: ["not", "alive"]})   # unchanged, and an unknown event: nothing
        tracker.save(self.db, tk, "r1")
        tk.name(T0 + 600, {1: ["Kyiv", "drone", "strike"]})
        tracker.save(self.db, tk, "r1")
        rows = self.db.execute("SELECT event, t, signature FROM event_signatures ORDER BY t").fetchall()
        self.assertEqual(rows, [(1, T0, '["Kyiv", "drone"]'), (1, T0 + 600, '["Kyiv", "drone", "strike"]')])
        tk = self.restart(T0 + 660)
        tk.name(T0 + 660, {1: ["Kyiv", "drone", "strike"]})   # as it was before the restart: not a change
        self.assertEqual(tk.named, [])

    def test_a_replays_tracker_keeps_nothing(self):
        tk = tracker.Tracker()
        tk.step(T0, {0: heads("a1", "a2")})
        self.assertEqual((tk.born, tk.joined, tk.seen), ([], [], {}))


if __name__ == "__main__":
    unittest.main()

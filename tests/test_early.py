"""E1's harness: following events across polls, the signals at each scoring moment, and the blew-up label.
Run: python3 -m unittest discover tests"""
import os, sys, tempfile, unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import early, memory, metrics, rawlog, server

try:
    import numpy as np
except ImportError:   # the surprise tests need vectors
    np = None

T0 = 1794528000   # 2026-11-13T00:00 UTC


def head(url, sid="hn", pull=1.0, title=None):
    return sid, {"title": title or f"story {url}", "url": url}, pull


def poll(t, events=None, words=()):
    """A poll as metrics.polls() yields it. events: {event id: [head(...)]}; words: [(key, surge, url of its story)]."""
    stories = [{"title": k, "url": u} for k, _, u in words]
    ws = [{"key": k, "score": s, "surge": s, "items": [[i, 1.0]]} for i, (k, s, _) in enumerate(words)]
    return t, stories, ws, events or {}


class EventText(unittest.TestCase):
    def test_a_search_term_is_left_out(self):
        trend = {"title": "ground stop", "url": "https://www.google.com/search?q=ground%20stop", "story": "ground stop",
                 "desc": "Ground stop at NYC airports"}
        article = {"title": "Ground stop at NYC airports", "url": "https://pix11.com/a", "story": "ground stop",
                   "desc": "ground stop"}
        self.assertEqual(early.event_text(trend), "Ground stop at NYC airports")
        self.assertEqual(early.event_text(article), "Ground stop at NYC airports")

    def test_other_headlines_keep_their_description(self):
        it = {"title": "Quake hits", "url": "u", "desc": "A big one"}
        self.assertEqual(early.event_text(it), "Quake hits. A big one")


class Slope(unittest.TestCase):
    def test_slope_is_per_quarter_hour(self):
        self.assertEqual(early.slope([(0, 1.0), (900, 2.0)]), 1.0)
        self.assertIsNone(early.slope([(0, 1.0)]))


class Tracking(unittest.TestCase):
    def setUp(self):
        self.tk = early.Tracker()

    def test_a_growing_event_keeps_its_track_under_a_new_event_id(self):
        (a,) = self.tk.step(T0, {0: [head("a"), head("b")]}, [], []).values()
        (b,) = self.tk.step(T0 + 60, {7: [head("a"), head("b"), head("c"), head("d"), head("e")]}, [], []).values()
        self.assertIs(a, b)
        self.assertEqual((b.born, len(b.urls)), (T0, 5))   # 2 -> 5 headlines, Jaccard 0.4: still one story

    def test_a_track_survives_a_short_gap_but_not_a_long_one(self):
        (a,) = self.tk.step(T0, {0: [head("a"), head("b")]}, [], []).values()
        self.tk.step(T0 + 60, {}, [], [])
        (b,) = self.tk.step(T0 + 120, {0: [head("a"), head("b")]}, [], []).values()
        self.assertIs(a, b)
        (c,) = self.tk.step(T0 + 120 + early.GRACE + 60, {0: [head("a"), head("b")]}, [], []).values()
        self.assertIsNot(a, c)   # it ended and let go of its headlines: they make a new track

    def test_a_split_or_merge_makes_no_new_track(self):
        (a,) = self.tk.step(T0, {0: [head(u) for u in "abcd"]}, [], []).values()
        b = self.tk.step(T0 + 60, {0: [head("a"), head("b")], 1: [head("c"), head("d"), head("e")]}, [], [])
        self.assertEqual(list(b.values()), [a])
        self.assertEqual(a.urls, frozenset("abcde"))
        (z,) = self.tk.step(T0 + 120, {0: [head("x"), head("y")]}, [], []).values()
        c = self.tk.step(T0 + 180, {0: [head(u) for u in "abcdxy"]}, [], [])   # one cluster, two stories in it
        self.assertEqual(set(c), {a.id, z.id})
        self.assertEqual(z.urls, frozenset("xy"))

    def test_records_sources_path_and_pull(self):
        self.tk.step(T0, {0: [head("a", "hn", 0.9), head("b", "hn", 0.5)]}, [], [])
        (tr,) = self.tk.step(T0 + 120, {0: [head("a", "hn", 0.9), head("b", "hn", 0.5), head("c", "gnews", 0.4)]},
                             [], []).values()
        self.assertEqual(tr.first, "hn")
        s = self.tk.signals(tr, T0 + 120)
        self.assertEqual((s["sources"], s["second"], s["pull"], s["headlines"]), (2, 2.0, 1.8, 3))
        self.assertAlmostEqual(s["accel"], 0.4 / 120 * 900, places=3)

    def test_notes_each_poll_whether_its_words_are_in_the_top(self):
        evs = {0: [head("a"), head("b")]}
        (tr,) = self.tk.step(T0, evs, *poll(T0, words=[("x", 5, "z")] * early.TOP + [("volcano", 1, "a")])[1:3]).values()
        self.assertEqual(tr.best, (1, early.TOP))
        self.tk.step(T0 + 60, evs, *poll(T0 + 60, words=[("volcano", 9, "b")])[1:3])
        self.assertEqual(tr.hist, [(T0, 1, False), (T0 + 60, 1, True)])

    def test_a_burst_of_new_headlines_after_a_quiet_spell_is_a_jump(self):
        heads = [head("a"), head("b")]
        for m in range(0, 20):   # born, then quiet past the gap
            (tr,) = self.tk.step(T0 + 60 * m, {0: heads}, [], []).values()
        for m in range(20, 23):  # three new headlines in three minutes
            heads = heads + [head(f"n{m}")]
            self.tk.step(T0 + 60 * m, {0: heads}, [], [])
        self.assertEqual(tr.jumps, [T0 + 60 * 22])
        self.assertEqual(self.tk.signals(tr, T0 + 60 * 22)["new"], 3)

    def test_no_jump_while_still_rising_from_birth_or_at_its_usual_rate(self):
        self.assertFalse(early.jumped(early.Track(id=0, born=T0, joins=[T0 + 60, T0 + 120, T0 + 180]), T0 + 180))
        steady = early.Track(id=0, born=T0, joins=[T0 + 60 * m for m in range(0, 60, 5)])   # one every 5 minutes
        self.assertFalse(early.jumped(steady, T0 + 3600))


class Label(unittest.TestCase):
    def track(self, *hist):
        return early.Track(id=0, born=T0, hist=[(T0 + 60 * m, n, top) for m, n, top in hist])

    def test_entering_the_top_or_two_more_sources_after_the_moment_blew_up(self):
        r = early.label(self.track((0, 1, False), (60, 1, True)), T0, T0 + early.LABEL_SPAN)
        self.assertEqual((r["blew_up"], r["top_at"]), (True, T0 + 3600))
        r = early.label(self.track((0, 3, True), (1, 5, True)), T0, T0 + 60)   # known before the span ends
        self.assertEqual((r["blew_up"], r["big_at"]), (True, T0 + 60))

    def test_a_word_flickering_back_into_the_top_or_one_more_source_does_not_count(self):
        tr = self.track((0, 3, True), (30, 3, False), (31, 4, True))
        self.assertEqual(early.label(tr, T0 + 1800, T0 + 2 * early.LABEL_SPAN)["blew_up"], False)
        tr = self.track((0, 3, True), (90, 3, False), (91, 3, True))   # out for more than an hour: a new arrival
        self.assertEqual(early.label(tr, T0 + 90 * 60, T0 + 2 * early.LABEL_SPAN)["blew_up"], True)

    def test_too_late_or_too_soon_to_tell(self):
        tr = self.track((0, 1, False), (early.LABEL_SPAN // 60 + 1, 1, True))
        self.assertEqual(early.label(tr, T0, T0 + 2 * early.LABEL_SPAN)["blew_up"], False)
        self.assertIsNone(early.label(self.track((0, 1, False)), T0, T0 + 3600)["blew_up"])


class Baselines(unittest.TestCase):
    def test_rules_flag_as_many_tracks_an_hour_as_jumped(self):
        tracks = {k: early.Track(id=k, born=T0, hist=[(T0, 1, False), (T0 + 600, 1, k == 0)]) for k in range(3)}
        m = lambda k, **kw: {"t": T0 + 60, "track": k, "rank": 20 - k, "sources": 1, "pull": float(k), "accel": 0.0,
                             "new": 0, "jump": False, **kw}
        moments = [m(0, jump=True, new=3), m(1), m(2)]
        out = early.compare(moments, tracks, T0 + 2 * early.LABEL_SPAN, draws=10)
        self.assertEqual((out["jump"]["flags"], out["jump"]["precision"]), (1, 1.0))
        self.assertEqual((out["size"]["flags"], out["size"]["precision"]), (1, 0.0))   # picks track 2, which didn't
        self.assertIsNotNone(out["B0 random"]["precision"])


class Run(unittest.TestCase):
    def polls(self, born, minutes, words_at=None):
        """A quiet event from the start, and a volcano born at `born` minutes that spreads to a second source."""
        for m in range(minutes):
            t = T0 + 60 * m
            evs = {0: [head("q1"), head("q2")]}
            if m >= born:
                evs[1] = [head("v1", "hn", 0.5 + 0.01 * (m - born), "Volcano erupts"), head("v2")]
                if m >= born + 10:
                    evs[1].append(head("v3", "gnews"))
            yield poll(t, evs, words_at(m) if words_at else ())

    def test_scores_births_after_the_warm_up_at_each_age_and_labels_them(self):
        out = early.run(self.polls(born=70, minutes=150), trace="volcano")
        rows = out["rows"]   # the quiet event was there from the start: only the volcano is a scored birth
        self.assertEqual([r["age"] for r in rows], [15, 30, 60])
        self.assertEqual(len({r["track"] for r in rows}), 1)
        self.assertEqual(rows[0]["second"], 10.0)
        self.assertGreater(rows[0]["accel"], 0)
        self.assertIsNone(rows[0]["blew_up"])   # 80 minutes of replay after birth: too soon to tell
        self.assertEqual(len(out["trace"][rows[0]["track"]]), 80)
        self.assertIn("trace", early.summary(out))

    def test_lead_is_minutes_from_scoring_to_the_top(self):
        words = lambda m: [("volcano", 3.0, "v1")] if m >= 120 else []
        out = early.run(self.polls(born=70, minutes=70 + early.LABEL_SPAN // 60 + 1, words_at=words))
        r = next(r for r in out["rows"] if r["age"] == 15)
        self.assertEqual((r["blew_up"], r["lead"]), (True, 35))   # top at 120, scored at 85
        self.assertIn("blew up", early.summary(out))

    def test_an_empty_replay(self):
        self.assertIn("nothing", early.summary(early.run([])))


@unittest.skipIf(np is None, "numpy not installed")
class Surprise(unittest.TestCase):
    class Vecs:
        """Headlines starting with the same word share a direction."""
        def vec(self, s):
            v = np.zeros(8)
            v[["Quake", "Novel"].index(s.split()[0])] = 1
            return v

    def test_a_familiar_kind_of_event_is_less_surprising_than_a_new_one(self):
        tk = early.Tracker(self.Vecs())
        big = [head(f"o{i}", title="Quake hits") for i in range(4)]
        tk.step(T0, {0: big}, [], [])
        of = tk.step(T0 + 60, {0: big, 1: [head("n1", title="Quake again"), head("n2", title="Quake again")],
                               2: [head("x1", title="Novel thing"), head("x2", title="Novel thing")]}, [], [])
        same, near = tk.surprise(of[1])
        new, _ = tk.surprise(of[2])   # track ids: 0 the big quake, 1 and 2 born in the second poll
        self.assertEqual((same, near), (0.0, "Quake hits"))
        self.assertGreater(new, same)

    def test_new_headlines_far_from_their_clusters_event_are_born_as_its_fork(self):
        tk = early.Tracker(self.Vecs())
        (old,) = tk.step(T0, {0: [head("q1", title="Quake hits"), head("q2", title="Quake hits")]}, [], []).values()
        stray = [head("q1", title="Quake hits"), head("q2", title="Quake hits"), head("n1", title="Novel thing")]
        self.assertEqual(list(tk.step(T0 + 60, {0: stray}, [], [])), [old.id])   # one far headline: left out
        self.assertEqual(old.urls, frozenset({"q1", "q2"}))
        of = tk.step(T0 + 120, {0: stray + [head("n2", title="Novel thing"), head("q3", title="Quake again")]}, [], [])
        new = of[max(of)]
        self.assertEqual((new.urls, new.parent, new.born), (frozenset({"n1", "n2"}), old.id, T0 + 120))
        self.assertEqual(old.urls, frozenset({"q1", "q2", "q3"}))

    def test_a_small_earlier_event_counts_only_in_part(self):
        tk = early.Tracker(self.Vecs())
        tk.step(T0, {0: [head("o1", pull=0.5, title="Quake hits"), head("o2", pull=0.5, title="Quake hits")]}, [], [])
        (tr,) = tk.step(T0 + 60, {1: [head("n1", title="Quake again"), head("n2", title="Quake again")]}, [], []).values()
        self.assertAlmostEqual(tk.surprise(tr)[0], 1 - 1 / early.ATTN_FULL, places=3)


class Replay(unittest.TestCase):
    """metrics.polls(), which early.py reads: each event's headlines come with their pulls."""
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        rawlog._hour.clear()
        self._seen_file = memory.SEEN_FILE
        memory.SEEN_FILE = os.path.join(self.tmp.name, "seen.json")

    def tearDown(self):
        memory.SEEN_FILE = self._seen_file
        server._embedder = None
        self.tmp.cleanup()

    def test_events_carry_each_headlines_source_and_pull(self):
        from tests.test_metrics import Fake, its
        for i in range(2):
            rawlog.append(self.tmp.name, T0 + 60 * i, "hn", its("Volcano erupts", "Volcano ash spreads", "Quiet day"))
            rawlog.append(self.tmp.name, T0 + 60 * i, "gnews", its("Volcano lava", "Other news"))
        (t, stories, words, events), = list(metrics.polls(T0 + 60, T0 + 60, embedder=Fake(), raw_dir=self.tmp.name))
        (heads,) = events.values()
        self.assertEqual(sorted((sid, it["title"]) for sid, it, _ in heads),
                         [("gnews", "Volcano lava"), ("hn", "Volcano ash spreads"), ("hn", "Volcano erupts")])
        self.assertTrue(all(0.35 <= p <= 1 for _, _, p in heads))
        self.assertTrue(any(w["key"] == "volcano" for w in words))


if __name__ == "__main__":
    unittest.main()

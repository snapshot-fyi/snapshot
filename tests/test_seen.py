"""Word memory: first-seen ages, usual levels and rise. Run: python3 -m unittest discover tests"""
import math, os, sys, tempfile, unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import memory, server

H = 3600 * 1000   # one hour in ms
TAU = memory.USUAL_TAU * 1000   # the usual level's window in ms


def it(t, ts=None):
    return {"title": t, "url": "https://n.example/" + t, "meta": "", "value": 5, "ts": ts, "desc": ""}


class HeadlineMemory(unittest.TestCase):
    def setUp(self):
        memory.reset_stories()
        self.addCleanup(memory.reset_stories)

    def test_a_headline_is_forgotten_a_day_after_it_was_last_fetched(self):
        # the machine is always on: without forgetting, every headline ever fetched would stay in memory
        memory.mark_stories({"hn": [it("gone"), it("kept")]}, 1000)
        memory.mark_stories({"hn": [it("kept")]}, 1000 + memory.STORY_FORGET)
        self.assertIn("https://n.example/gone", memory.story_seen)       # a day to the second: not yet
        memory.mark_stories({"hn": [it("kept")]}, 1000 + memory.STORY_FORGET + 60)
        self.assertNotIn("https://n.example/gone", memory.story_seen)
        self.assertIn("https://n.example/kept", memory.story_seen)
        self.assertEqual(list(memory.story_times), [("hn", "https://n.example/kept")])   # and its times with it

    def times(self, sid, title):
        return memory.story_times[(sid, "https://n.example/" + title)]

    def test_a_headline_back_after_an_hour_away_is_marked_back(self):
        t = 10_000
        memory.mark_stories({"gnews": [it("ash"), it("vote")]}, t)
        for m in range(1, 90):   # its source drops ash for an hour and a half, read every minute
            memory.mark_stories({"gnews": [it("vote")]}, t + m * 60)
        memory.mark_stories({"gnews": [it("ash"), it("vote")]}, t + 90 * 60)
        self.assertEqual(self.times("gnews", "ash")[3], t + 90 * 60)
        self.assertEqual(self.times("gnews", "vote")[3], 0)   # always there

    def test_a_short_absence_is_not_a_comeback(self):
        # within the hour a dropped headline was still on cards, fading in the window: it never left
        memory.mark_stories({"gnews": [it("ash"), it("vote")]}, 10_000)
        memory.mark_stories({"gnews": [it("vote")]}, 10_060)
        memory.mark_stories({"gnews": [it("ash"), it("vote")]}, 10_000 + memory.BACK_AFTER - 60)
        self.assertEqual(self.times("gnews", "ash")[3], 0)

    def test_a_source_nobody_read_for_hours_brings_nothing_back(self):
        # a source that failed for two hours (or a server that was down) missed nothing: its headlines never left
        memory.mark_stories({"gnews": [it("ash")], "hn": [it("vote")]}, 10_000)
        for m in range(1, 120):
            memory.mark_stories({"hn": [it("vote")]}, 10_000 + m * 60)
        memory.mark_stories({"gnews": [it("ash")], "hn": [it("vote")]}, 10_000 + 7200)
        self.assertEqual(self.times("gnews", "ash")[3], 0)

    def test_publish_times_keep_the_oldest_and_newest_the_source_gave(self):
        # Google News serves an updated article's old time and new by turns: the newest stays the newest
        for t, ts in ((10_000, 5000), (10_060, 9000), (10_120, 5000)):
            memory.mark_stories({"gnews": [it("ash", ts)]}, t)
        self.assertEqual(self.times("gnews", "ash")[:2], [5000, 9000])
        # met with its newer time first (a restart's seeding can start mid-flip): the older is still when it first appeared
        for t, ts in ((10_180, 9000), (10_240, 5000)):
            memory.mark_stories({"gnews": [it("vote", ts)]}, t)
        self.assertEqual(self.times("gnews", "vote")[:2], [5000, 9000])

    def test_each_source_dates_a_shared_link_its_own_way(self):
        memory.mark_stories({"hn": [it("ash", 5000)], "masto": [it("ash", 9000)]}, 10_000)
        self.assertEqual(self.times("hn", "ash")[:2], [5000, 5000])
        self.assertEqual(self.times("masto", "ash")[:2], [9000, 9000])


class WordMemory(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        memory.SEEN_FILE = os.path.join(self.dir.name, "seen.json")
        memory.seen, memory.last_batch, memory.learned = None, 0, None

    def tearDown(self):
        self.dir.cleanup()

    def batch(self, scores, t, rules=1):
        return memory.mark_seen(list(scores), scores, now=t, rules=rules)

    def test_keys_only_returns_plain_ages(self):
        memory.mark_seen(["a"], now=1000)
        self.assertEqual(memory.mark_seen(["a", "b"], now=5000), {"a": 5000, "b": 0})

    def test_first_batch_is_baseline_not_rising(self):
        r = self.batch({"a": 3.0, "b": 1.0}, 0)
        self.assertEqual(r["rise"], {"a": 1.0, "b": 1.0})

    def test_surge_is_how_far_a_word_is_above_its_usual_level(self):
        self.batch({"a": 2.0}, 0)                      # baseline: usual 2
        r = self.batch({"a": 2.0, "b": 3.0}, H)
        self.assertEqual(r["surge"]["a"], 0.0)          # steady: nothing new
        self.assertEqual(r["surge"]["b"], round(3.0 / memory.SURGE_K ** 0.5, 3))   # brand new: all of it is surge
        r = self.batch({"a": 5.0, "b": 3.0}, 2 * H)
        self.assertGreater(r["surge"]["a"], 1.0)        # a spikes past its usual 2
        r = self.batch({"a": 0.5, "b": 3.0}, 3 * H)
        self.assertEqual(r["surge"]["a"], 0.0)          # below usual is no surge, not a negative one

    def test_the_same_gain_surges_more_from_a_lower_level(self):
        self.batch({"low": 1.0, "high": 20.0}, 0)
        r = self.batch({"low": 5.0, "high": 24.0}, 60 * 1000)   # both up by 4, a minute later
        self.assertGreater(r["surge"]["low"], 2 * r["surge"]["high"])

    def test_growth_is_how_far_a_word_is_above_its_last_quarter_hour(self):
        M = 60 * 1000
        Q = memory.QUICK_TAU // 60                     # the quick window in minutes
        self.batch({"a": 2.0}, 0)                      # baseline: steady
        r = self.batch({"a": 2.0, "b": 3.0}, M)
        self.assertEqual(r["growth"]["a"], 0.0)         # steady word: not growing
        self.assertEqual(r["growth"]["b"], 3.0)         # brand new: all of it is growth
        for i in range(2, Q + 3):                       # b holds steady: at (Q+2)M its quick level is Q minutes old
            r = self.batch({"a": 2.0, "b": 3.0}, i * M)
        self.assertAlmostEqual(r["growth"]["b"], 3.0 * math.exp(-1), delta=0.1)
        for i in range(Q + 3, 8 * Q):
            self.batch({"a": 2.0, "b": 3.0}, i * M)
        r = self.batch({"a": 4.0, "b": 3.0}, 8 * Q * M)   # a doubles in a minute
        self.assertAlmostEqual(r["growth"]["a"], 2.0, delta=0.02)
        self.assertLess(r["growth"]["b"], 0.01)

    def test_recent_is_the_share_of_the_surge_from_the_last_hour(self):
        M = 60 * 1000
        self.batch({"a": 1.0, "b": 1.0}, 0)            # baseline: both steady at 1
        for i in range(1, 181):                        # a jumps to 5 and holds for 3 hours
            r = self.batch({"a": 5.0, "b": 1.0}, i * M)
        self.assertGreater(r["surge"]["a"], 1.0)        # still big for the day
        self.assertLess(r["recent"]["a"], 0.1)          # but it stopped growing long ago: light gray
        for i in range(181, 191):                      # b jumps to 5 in the last 10 minutes
            r = self.batch({"a": 5.0, "b": 5.0}, i * M)
        self.assertGreater(r["recent"]["b"], 0.8)       # still climbing: dark
        r = self.batch({"a": 2.0, "b": 5.0}, 191 * M)  # a falls back below its last hour
        self.assertEqual(r["recent"]["a"], 0.0)

    def test_entries_from_before_newer_levels_start_steady(self):
        memory.seen = {"a": [0, 0, 2.0]}               # stored with a usual level only
        r = self.batch({"a": 3.0}, H)
        self.assertEqual(r["growth"]["a"], 0.0)
        self.assertEqual(len(memory.seen["a"]), 5)

    def test_new_word_rises_by_score_over_k(self):
        self.batch({"a": 2.0}, 0)
        r = self.batch({"a": 2.0, "b": 3.0}, H)
        self.assertEqual(r["rise"]["b"], round((3.0 + memory.RISE_K) / memory.RISE_K, 3))
        self.assertEqual(r["rise"]["a"], 1.0)   # steady word stays at 1

    def test_usual_level_follows_score_over_its_window(self):
        self.batch({"a": 1.0}, 0)
        self.batch({"a": 1.0, "b": 5.0}, 1)            # b appears with usual 0
        for i in range(1, 25):                         # one window's worth of batches at 5
            self.batch({"a": 1.0, "b": 5.0}, i * TAU // 24)
        usual = memory.seen["b"][2]
        self.assertAlmostEqual(usual, 5.0 * (1 - math.exp(-1)), delta=0.05)   # ~63% of the way after one tau
        r = self.batch({"a": 1.0, "b": 5.0}, 25 * TAU // 24)
        self.assertGreater(r["rise"]["b"], 1.0)
        self.assertLess(r["rise"]["b"], 2.0)

    def test_absent_word_decays_and_rises_again_on_return(self):
        self.batch({"a": 4.0, "b": 1.0}, 0)            # baseline: a usual 4
        self.batch({"b": 1.0}, TAU)                    # a drops out of the cloud for one window
        r = self.batch({"a": 4.0, "b": 1.0}, 2 * TAU)  # ...and comes back
        decayed = 4.0 * math.exp(-2)                   # two windows out of the cloud
        self.assertAlmostEqual(r["rise"]["a"], (4.0 + 1) / (decayed + 1), places=2)

    def test_quiet_server_is_not_absence(self):
        self.batch({"a": 4.0}, 0)
        r = self.batch({"a": 4.0}, 48 * H)             # nobody looked for two days; a was in both batches
        self.assertEqual(r["rise"]["a"], 1.0)

    def test_a_word_is_forgotten_a_week_after_it_was_last_sent_and_is_new_if_it_returns(self):
        # the cloud sends thousands of different words a week: without forgetting, seen.json would only grow
        week = memory.SEEN_FORGET * 1000
        self.batch({"a": 1.0, "b": 1.0}, 0)
        self.batch({"b": 1.0}, week)
        self.assertIn("a", memory.seen)                # a week to the millisecond: not yet
        self.batch({"b": 1.0}, week + 60_000)
        self.assertNotIn("a", memory.seen)
        self.assertEqual(self.batch({"a": 1.0, "b": 1.0}, week + H)["age"]["a"], 0)   # back: new, not from the baseline

    def test_entries_from_before_usual_levels_start_steady(self):
        memory.seen = {"a": [0, 0]}                   # old two-field format
        r = self.batch({"a": 3.0}, H)
        self.assertEqual(r["rise"]["a"], 1.0)
        self.assertEqual(len(memory.seen["a"]), 5)   # first, last, usual, quick, recent

    def test_new_scoring_rules_restart_usual_levels(self):
        self.batch({"a": 1.0, "b": 1.0}, 0)
        self.batch({"a": 1.0, "b": 1.0}, H)
        r = self.batch({"a": 5.0, "b": 1.0}, 2 * H, rules=2)   # rules changed: a's jump is the new normal
        self.assertEqual(r["rise"], {"a": 1.0, "b": 1.0})
        self.assertEqual(r["age"]["a"], 2 * H)                   # first-seen times survive
        r = self.batch({"a": 5.0, "b": 3.0}, 3 * H, rules=2)
        self.assertEqual(r["rise"]["a"], 1.0)
        self.assertGreater(r["rise"]["b"], 1.5)                  # and real changes still show

    def test_file_round_trip_keeps_rules_and_reads_the_old_format(self):
        with open(memory.SEEN_FILE, "w") as f:
            f.write('{"a": [0, 0, 2.0]}')                       # old format: words only
        r = self.batch({"a": 4.0}, H, rules=2)
        self.assertEqual(r["rise"]["a"], 1.0)                    # unversioned levels restart
        memory.seen = None
        r = self.batch({"a": 4.0}, 2 * H, rules=2)               # reload from disk: same rules, no restart
        self.assertEqual(memory.learned, 2)
        self.assertEqual(r["rise"]["a"], 1.0)
        self.assertEqual(r["age"]["a"], 2 * H)


if __name__ == "__main__":
    unittest.main()

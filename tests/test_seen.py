"""Word memory: first-seen ages, usual levels and rise. Run: python3 -m unittest discover tests"""
import math, os, sys, tempfile, unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import server

H = 3600 * 1000   # one hour in ms
TAU = server.USUAL_TAU * 1000   # the usual level's window in ms


class WordMemory(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        server.SEEN_FILE = os.path.join(self.dir.name, "seen.json")
        server._seen, server._last_batch, server._rules = None, 0, None

    def tearDown(self):
        self.dir.cleanup()

    def batch(self, scores, t, rules=1):
        return server.mark_seen(list(scores), scores, now=t, rules=rules)

    def test_keys_only_returns_plain_ages(self):
        server.mark_seen(["a"], now=1000)
        self.assertEqual(server.mark_seen(["a", "b"], now=5000), {"a": 5000, "b": 0})

    def test_first_batch_is_baseline_not_rising(self):
        r = self.batch({"a": 3.0, "b": 1.0}, 0)
        self.assertEqual(r["rise"], {"a": 1.0, "b": 1.0})

    def test_surge_is_how_far_a_word_is_above_its_usual_level(self):
        self.batch({"a": 2.0}, 0)                      # baseline: usual 2
        r = self.batch({"a": 2.0, "b": 3.0}, H)
        self.assertEqual(r["surge"]["a"], 0.0)          # steady: nothing new
        self.assertEqual(r["surge"]["b"], 3.0)          # brand new: all of it is surge
        r = self.batch({"a": 5.0, "b": 3.0}, 2 * H)
        self.assertGreater(r["surge"]["a"], 2.0)        # a spikes past its usual 2
        r = self.batch({"a": 0.5, "b": 3.0}, 3 * H)
        self.assertEqual(r["surge"]["a"], 0.0)          # below usual is no surge, not a negative one

    def test_fresh_is_the_share_of_score_that_arrived_in_the_last_few_minutes(self):
        M = 60 * 1000
        self.batch({"a": 2.0}, 0)                      # baseline: steady
        r = self.batch({"a": 2.0, "b": 3.0}, M)
        self.assertEqual(r["fresh"]["a"], 0.0)          # steady word: no tint
        self.assertEqual(r["fresh"]["b"], 1.0)          # brand new: all of it just arrived
        for i in range(2, 8):                            # b holds steady: at 7M its quick level is 5 minutes old
            r = self.batch({"a": 2.0, "b": 3.0}, i * M)
        self.assertAlmostEqual(r["fresh"]["b"], math.exp(-1), delta=0.03)   # ~37% left after one quick window
        for i in range(8, 60):
            self.batch({"a": 2.0, "b": 3.0}, i * M)
        r = self.batch({"a": 4.0, "b": 3.0}, 60 * M)    # a doubles in a minute: half of it is fresh
        self.assertAlmostEqual(r["fresh"]["a"], 0.5, delta=0.01)
        self.assertLess(r["fresh"]["b"], 0.01)

    def test_entries_from_before_quick_levels_start_untinted(self):
        server._seen = {"a": [0, 0, 2.0]}               # stored with a usual level but no quick one
        self.assertEqual(self.batch({"a": 3.0}, H)["fresh"]["a"], 0.0)

    def test_new_word_rises_by_score_over_k(self):
        self.batch({"a": 2.0}, 0)
        r = self.batch({"a": 2.0, "b": 3.0}, H)
        self.assertEqual(r["rise"]["b"], round((3.0 + server.RISE_K) / server.RISE_K, 3))
        self.assertEqual(r["rise"]["a"], 1.0)   # steady word stays at 1

    def test_usual_level_follows_score_over_its_window(self):
        self.batch({"a": 1.0}, 0)
        self.batch({"a": 1.0, "b": 5.0}, 1)            # b appears with usual 0
        for i in range(1, 25):                         # one window's worth of batches at 5
            self.batch({"a": 1.0, "b": 5.0}, i * TAU // 24)
        usual = server._seen["b"][2]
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

    def test_entries_from_before_usual_levels_start_steady(self):
        server._seen = {"a": [0, 0]}                   # old two-field format
        r = self.batch({"a": 3.0}, H)
        self.assertEqual(r["rise"]["a"], 1.0)
        self.assertEqual(len(server._seen["a"]), 4)   # first, last, usual, quick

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
        with open(server.SEEN_FILE, "w") as f:
            f.write('{"a": [0, 0, 2.0]}')                       # old format: words only
        r = self.batch({"a": 4.0}, H, rules=2)
        self.assertEqual(r["rise"]["a"], 1.0)                    # unversioned levels restart
        server._seen = None
        r = self.batch({"a": 4.0}, 2 * H, rules=2)               # reload from disk: same rules, no restart
        self.assertEqual(server._rules, 2)
        self.assertEqual(r["rise"]["a"], 1.0)
        self.assertEqual(r["age"]["a"], 2 * H)


if __name__ == "__main__":
    unittest.main()

"""Word memory: first-seen ages, usual levels and rise. Run: python3 -m unittest discover tests"""
import math, os, sys, tempfile, unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import server

H = 3600 * 1000   # one hour in ms


class WordMemory(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        server.SEEN_FILE = os.path.join(self.dir.name, "seen.json")
        server._seen, server._last_batch = None, 0

    def tearDown(self):
        self.dir.cleanup()

    def batch(self, scores, t):
        return server.mark_seen(list(scores), scores, now=t)

    def test_keys_only_returns_plain_ages(self):
        server.mark_seen(["a"], now=1000)
        self.assertEqual(server.mark_seen(["a", "b"], now=5000), {"a": 5000, "b": 0})

    def test_first_batch_is_baseline_not_rising(self):
        r = self.batch({"a": 3.0, "b": 1.0}, 0)
        self.assertEqual(r["rise"], {"a": 1.0, "b": 1.0})

    def test_new_word_rises_by_score_over_k(self):
        self.batch({"a": 2.0}, 0)
        r = self.batch({"a": 2.0, "b": 3.0}, H)
        self.assertEqual(r["rise"]["b"], round((3.0 + server.RISE_K) / server.RISE_K, 3))
        self.assertEqual(r["rise"]["a"], 1.0)   # steady word stays at 1

    def test_usual_level_follows_score_over_a_day(self):
        self.batch({"a": 1.0}, 0)
        self.batch({"a": 1.0, "b": 5.0}, 1)            # b appears with usual 0
        for i in range(1, 25):                         # a full day of hourly batches at 5
            self.batch({"a": 1.0, "b": 5.0}, i * H)
        usual = server._seen["b"][2]
        self.assertAlmostEqual(usual, 5.0 * (1 - math.exp(-1)), delta=0.05)   # ~63% of the way after one tau
        r = self.batch({"a": 1.0, "b": 5.0}, 25 * H)
        self.assertGreater(r["rise"]["b"], 1.0)
        self.assertLess(r["rise"]["b"], 2.0)

    def test_absent_word_decays_and_rises_again_on_return(self):
        self.batch({"a": 4.0, "b": 1.0}, 0)            # baseline: a usual 4
        self.batch({"b": 1.0}, 24 * H)                 # a drops out of the cloud for a day
        r = self.batch({"a": 4.0, "b": 1.0}, 48 * H)   # ...and comes back
        decayed = 4.0 * math.exp(-2)                   # two days out of the cloud
        self.assertAlmostEqual(r["rise"]["a"], (4.0 + 1) / (decayed + 1), places=2)

    def test_quiet_server_is_not_absence(self):
        self.batch({"a": 4.0}, 0)
        r = self.batch({"a": 4.0}, 48 * H)             # nobody looked for two days; a was in both batches
        self.assertEqual(r["rise"]["a"], 1.0)

    def test_entries_from_before_usual_levels_start_steady(self):
        server._seen = {"a": [0, 0]}                   # old two-field format
        r = self.batch({"a": 3.0}, H)
        self.assertEqual(r["rise"]["a"], 1.0)
        self.assertEqual(len(server._seen["a"]), 3)


if __name__ == "__main__":
    unittest.main()

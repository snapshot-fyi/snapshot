"""The optional relatedness test: it loads only when its model and libraries are there. Run: python3 -m unittest discover tests"""
import os, sys, tempfile, unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import embed

EMBEDDER, WHY = embed.load()   # loaded once: None (and the tests that need it skip) without the model or its libraries


class Load(unittest.TestCase):
    def test_missing_model_turns_the_test_off_with_a_reason(self):
        with tempfile.TemporaryDirectory() as d:
            e, why = embed.load(os.path.join(d, "nope"))
        self.assertIsNone(e)
        self.assertIn("--fetch", why)

    @unittest.skipUnless(EMBEDDER, WHY)
    def test_model_tells_related_headlines_from_chance_overlaps(self):
        related = EMBEDDER.related
        self.assertTrue(related("Jensen Huang resigns as Nvidia CEO", "Nvidia CEO Jensen Huang quits amid spy scandal"))
        self.assertFalse(related("CDC reports six measles deaths", "Films watched more than six times"))
        self.assertTrue(related("Same headline", "Same headline"))


    @unittest.skipUnless(EMBEDDER, WHY)
    def test_events_group_one_story_across_feeds(self):
        ev = EMBEDDER.events(["Jensen Huang resigns as Nvidia CEO", "Nvidia CEO Jensen Huang quits amid spy scandal",
                       "Global Microsoft outage hits Outlook", "Microsoft 365 outage continues", "Rust 1.100 released"])
        self.assertEqual(len(set(ev.values())), 3)
        self.assertEqual(ev["Jensen Huang resigns as Nvidia CEO"], 0)    # ids follow first appearance
        self.assertEqual(ev["Global Microsoft outage hits Outlook"], ev["Microsoft 365 outage continues"])


try:
    import numpy as np
except ImportError:
    np = None


@unittest.skipUnless(np, "numpy not installed")
class Cluster(unittest.TestCase):
    def unit(self, *rows):
        v = np.array(rows, float)
        return v / np.linalg.norm(v, axis=1, keepdims=True)

    def test_close_vectors_merge_and_far_ones_stay_apart(self):
        g = embed.cluster(self.unit([1, 0.1], [1, 0], [0, 1]), 0.9, np)
        self.assertEqual(g[0], g[1])
        self.assertNotEqual(g[0], g[2])

    def test_average_linkage_stops_a_chain(self):
        # a~b and b~c, but a and c are unrelated: on average c is too far from {a, b} to join
        g = embed.cluster(self.unit([1, 0, 0], [1, 1, 0], [0, 1, 0]), 0.6, np)
        self.assertEqual(len(set(g)), 2)

    def test_merged_groups_stay_merged(self):
        # three tight pairs: once a pair merges, its absorbed half must not be merged into again
        g = embed.cluster(self.unit([1, 0, 0], [1, 0.05, 0], [0, 1, 0], [0.05, 1, 0], [0, 0, 1], [0, 0.05, 1]), 0.9, np)
        self.assertEqual(g[0], g[1]); self.assertEqual(g[2], g[3]); self.assertEqual(g[4], g[5])
        self.assertEqual(len(set(g)), 3)

    def test_one_vector_is_its_own_group(self):
        self.assertEqual(embed.cluster(self.unit([1, 0]), 0.5, np), [0])


if __name__ == "__main__":
    unittest.main()

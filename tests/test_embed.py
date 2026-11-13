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

    @unittest.skipUnless(EMBEDDER, WHY)
    def test_descriptions_join_one_story_told_in_different_words(self):
        kyiv = ("Russia strikes hospital in central Kyiv after SpaceX system falters again",
                "Volodymyr Zelenskyy says speed restrictions on Starshield made it harder for Ukraine to shoot down drones")
        shield = ("Starshield speed restrictions return, hampering efforts to intercept Russian drones",
                  "This is helping the Russians carry out more accurate strikes against Ukraine, President Volodymyr Zelensky said")
        apart = EMBEDDER.events([kyiv[0], shield[0]])
        self.assertNotEqual(apart[kyiv[0]], apart[shield[0]])           # the headlines alone: two stories
        a, b = embed.text(*kyiv), embed.text(*shield)
        joined = EMBEDDER.events([a, b, "Rust 1.100 released"])
        self.assertEqual(joined[a], joined[b])
        self.assertEqual(len(set(joined.values())), 2)

    @unittest.skipUnless(EMBEDDER, WHY)
    def test_descriptions_split_headlines_that_only_share_a_piece_of_a_word(self):
        wm, ice = "IceWM", "Congress debates ICE overhaul"
        together = EMBEDDER.events([wm, ice])
        self.assertEqual(together[wm], together[ice])                   # the headlines alone: wrongly one story
        b = embed.text(ice, "Lawmakers in both chambers split on overhauling or abolishing the immigration agency.")
        apart = EMBEDDER.events([wm, b])
        self.assertNotEqual(apart[wm], apart[b])


class Text(unittest.TestCase):
    def test_a_headline_without_a_description_is_just_the_headline(self):
        for none in (None, ""):
            self.assertEqual(embed.text("Volcano erupts", none), "Volcano erupts")

    def test_a_description_follows_the_headline(self):
        self.assertEqual(embed.text("Volcano erupts", "Lava reached the coast."), "Volcano erupts. Lava reached the coast.")

    def test_a_long_description_is_cut_so_it_cannot_drown_the_headline(self):
        t = embed.text("Volcano erupts", "lava " * 500)
        self.assertEqual(len(t), len("Volcano erupts. ") + embed.DESC_MAX)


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

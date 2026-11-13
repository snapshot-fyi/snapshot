"""Scoring: tokenizing, story counting, the 2+ stories rule, spread boost, fusing. Run: python3 -m unittest discover tests"""
import os, sys, unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import cloud


def item(title, value=None, story=None):
    it = {"title": title, "url": "https://example.com/" + title.replace(" ", "-"), "meta": ""}
    if value is not None:
        it["value"] = value
    if story is not None:
        it["story"] = story
    return it


def words(feeds):
    return {t["key"]: t for t in cloud.build(feeds)}


class Tokenize(unittest.TestCase):
    def test_strips_possessives_and_trailing_dashes(self):
        self.assertEqual(cloud.tokenize("Huang’s state-of-the-art- GPUs"), ["Huang", "state-of-the-art", "GPUs"])

    def test_skips_japanese_and_chinese_runs(self):
        self.assertEqual(cloud.tokenize("Tokyo 東京 news"), ["Tokyo", "news"])

    def test_term_rules(self):
        self.assertFalse(cloud.term_ok("the", "the"))      # stop word
        self.assertFalse(cloud.term_ok("2026", "2026"))    # bare number
        self.assertFalse(cloud.term_ok("Ox", "ox"))        # too short
        self.assertTrue(cloud.term_ok("AI", "ai"))         # known acronym


class Build(unittest.TestCase):
    def test_word_in_one_story_is_dropped(self):
        w = words([("hn", [item("Volcano erupts", 10), item("Budget passes", 5)])])
        self.assertEqual(w, {})

    def test_word_in_two_stories_is_kept(self):
        w = words([("hn", [item("Volcano erupts", 10), item("Volcano ash spreads", 5)])])
        self.assertIn("volcano", w)
        self.assertEqual(len(w["volcano"]["stories"]), 2)

    def test_items_sharing_a_story_count_once(self):
        trend = [item("volcano", 1000, story="volcano"), item("Volcano erupts in Iceland", 600, story="volcano")]
        self.assertNotIn("volcano", words([("gtrends", trend)]))

    def test_pull_follows_value_share(self):
        w = words([("hn", [item("Volcano erupts", 100), item("Volcano ash", 50)])])
        # 0.35 + 0.65 * 1 for the top story, 0.35 + 0.65 * 0.5 for the other
        self.assertAlmostEqual(w["volcano"]["score"], 1.0 + 0.675, places=6)

    def test_pulls_are_shares_of_the_top_count_or_ranks(self):
        self.assertEqual(cloud.pulls([item("a", 100), item("b", 50)]), [1.0, 0.675])
        self.assertEqual(cloud.pulls([item("a"), item("b")]), [1.0, 0.675])   # no counts: ranks 0 and 1 of 2
        self.assertEqual(cloud.pulls([]), [])

    def test_rank_stands_in_when_a_feed_has_no_counts(self):
        w = words([("bsky", [item("Volcano erupts"), item("Volcano ash")])])
        self.assertAlmostEqual(w["volcano"]["score"], 1.0 + 0.675, places=6)   # ranks 0 and 1 of 2

    def test_spread_boosts_words_carried_by_more_sources(self):
        one = words([("hn", [item("Volcano erupts", 1), item("Volcano ash", 1)])])["volcano"]["score"]
        two = words([("hn", [item("Volcano erupts", 1)]), ("wiki", [item("Volcano", 1)])])["volcano"]["score"]
        self.assertAlmostEqual(two, one * 1.5, places=6)

    def test_words_that_always_appear_together_stay_separate(self):
        w = words([("hn", [item("Jensen Huang resigns", 2), item("Who replaces Jensen Huang", 1)])])
        self.assertIn("jensen", w)
        self.assertIn("huang", w)
        self.assertNotIn("jensen huang", w)

    def test_prefers_a_capitalised_label(self):
        w = words([("hn", [item("volcano erupts", 2), item("Volcano ash", 1)])])
        self.assertEqual(w["volcano"]["label"], "Volcano")


class Related(unittest.TestCase):
    # a stand-in for embeddings: headlines are related when they share a word other than the one being tested
    @staticmethod
    def related(a, b):
        return len(set(a.lower().split()) & set(b.lower().split())) >= 2

    def test_word_in_unrelated_stories_is_dropped(self):
        feeds = [("gnews", [item("Six measles deaths reported", 2), item("Films watched six times", 1)])]
        self.assertNotIn("six", {t["key"] for t in cloud.build(feeds, self.related)})

    def test_word_in_related_stories_is_kept(self):
        feeds = [("gnews", [item("Volcano erupts in Iceland", 2)]), ("bsky", [item("Iceland volcano erupts", 1)])]
        self.assertIn("volcano", {t["key"] for t in cloud.build(feeds, self.related)})

    def test_one_related_pair_is_enough(self):
        feeds = [("gnews", [item("Volcano erupts in Iceland", 3), item("Volcano cake recipe", 2), item("Iceland volcano erupts", 1)])]
        self.assertIn("volcano", {t["key"] for t in cloud.build(feeds, self.related)})

    def test_headlines_within_one_story_are_not_compared(self):
        # a Google trend and its headline are one story: their being related doesn't make a repeat
        trend = [item("volcano erupts", 1000, story="v"), item("Volcano erupts in Iceland", 600, story="v"), item("Volcano cake", 5)]
        self.assertNotIn("volcano", {t["key"] for t in cloud.build([("gtrends", trend)], self.related)})

    def test_no_test_keeps_the_old_rule(self):
        feeds = [("gnews", [item("Six measles deaths reported", 2), item("Films watched six times", 1)])]
        self.assertIn("six", {t["key"] for t in cloud.build(feeds)})


class Payload(unittest.TestCase):
    def test_stories_keep_their_publish_time(self):
        it = item("Volcano erupts Iceland", 2); it["ts"] = 1794585000
        stories, _ = cloud.payload(cloud.build([("hn", [it, item("Volcano Iceland ash", 1)])]))
        self.assertEqual(sorted(s["ts"] or 0 for s in stories), [0, 1794585000])

    def test_shared_stories_are_listed_once(self):
        ws = cloud.build([("hn", [item("Volcano erupts Iceland", 2), item("Volcano Iceland ash", 1)])])
        stories, out = cloud.payload(ws)
        self.assertEqual(len(stories), 2)
        refs = {o["key"]: [r[0] for r in o["items"]] for o in out}
        self.assertEqual(sorted(refs["volcano"]), sorted(refs["iceland"]))   # same story indexes, so the page can relate them


if __name__ == "__main__":
    unittest.main()

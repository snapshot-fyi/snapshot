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


class CommonWords(unittest.TestCase):
    def test_common_word_in_unrelated_stories_is_dropped(self):
        w = words([("gnews", [item("A police beating that opened America's eyes"), item("Acme rises 13% after beating forecasts")])])
        self.assertNotIn("beating", w)

    def test_common_word_kept_when_its_stories_share_another_word(self):
        w = words([("gnews", [item("Beating video sparks Denver protests"), item("Denver officers suspended over beating")])])
        self.assertIn("beating", w)

    def test_names_need_no_extra_context(self):
        w = words([("wiki", [item("Kylian Mbappé")]), ("gnews", [item("Mbappé scores twice for Madrid")])])
        self.assertIn("mbappé", w)

    def test_all_lowercase_headlines_say_nothing(self):
        self.assertEqual(cloud.case_evidence("mark zuckerberg"), (set(), set()))
        self.assertEqual(cloud.case_evidence("huamidev/region-code"), (set(), set()))

    def test_title_case_headlines_say_nothing(self):
        self.assertEqual(cloud.case_evidence("Making Of The Avengers Doomsday Official Trailer"), (set(), set()))

    def test_sentence_case_capitals_and_lowercase(self):
        names, common = cloud.case_evidence("Beating odds, iPhone sales Surge in Denver")
        self.assertEqual(names, {"beating", "iphone", "surge", "denver"})
        self.assertEqual(common, {"odds", "sales", "in"})

    def test_word_seen_only_in_title_case_is_common(self):
        w = words([("yt", [item("Making Of The Avengers Doomsday Trailer"), item("Making Pasta With Gordon Ramsay Tonight")])])
        self.assertNotIn("making", w)                       # no sentence-case headline vouches for it as a name


class Payload(unittest.TestCase):
    def test_shared_stories_are_listed_once(self):
        ws = cloud.build([("hn", [item("Volcano erupts Iceland", 2), item("Volcano Iceland ash", 1)])])
        stories, out = cloud.payload(ws)
        self.assertEqual(len(stories), 2)
        refs = {o["key"]: [r[0] for r in o["items"]] for o in out}
        self.assertEqual(sorted(refs["volcano"]), sorted(refs["iceland"]))   # same story indexes, so the page can relate them


if __name__ == "__main__":
    unittest.main()

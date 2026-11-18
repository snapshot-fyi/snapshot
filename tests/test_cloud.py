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

    def test_given_pulls_replace_the_feeds_own(self):
        a, b = item("Volcano erupts", 100), item("Volcano ash", 50)
        given = {id(a): 0.5, id(b): 0.25}
        w = {t["key"]: t for t in cloud.build([("hn", [a, b])], pull=lambda it: given[id(it)])}
        self.assertAlmostEqual(w["volcano"]["score"], 0.75, places=6)
        self.assertEqual([p for _, _, p in w["volcano"]["items"]], [0.5, 0.25])

    def test_spread_boosts_words_carried_by_more_sources(self):
        one = words([("hn", [item("Volcano erupts", 1), item("Volcano ash", 1)])])["volcano"]["score"]
        two = words([("hn", [item("Volcano erupts", 1)]), ("wiki", [item("Volcano", 1)])])["volcano"]["score"]
        self.assertAlmostEqual(two, one * 2, places=6)                  # a second source doubles a word

    def test_each_further_source_adds_half_what_the_last_did(self):
        self.assertEqual([cloud.spread(n) for n in (1, 2, 3, 4)], [1, 2, 2.5, 2.75])

    def test_words_that_always_appear_together_stay_separate(self):
        w = words([("hn", [item("Jensen Huang resigns", 2), item("Who replaces Jensen Huang", 1)])])
        self.assertIn("jensen", w)
        self.assertIn("huang", w)
        self.assertNotIn("jensen huang", w)

    def test_prefers_a_capitalised_label(self):
        w = words([("hn", [item("volcano erupts", 2), item("Volcano ash", 1)])])
        self.assertEqual(w["volcano"]["label"], "Volcano")


class OneHeadline(unittest.TestCase):
    # the cloud keeps the words different headlines share; the same headline seen twice shares all of them, filler too
    NVIDIA = "Nvidia Allegedly Engineered Scarcity by Funding AI Startups to Buy Its GPUs"

    def test_one_headline_on_two_sources_is_one_story(self):
        self.assertEqual(words([("hn", [item(self.NVIDIA, 10)]), ("masto", [item(self.NVIDIA.upper(), 3)])]), {})

    def test_with_another_wording_only_the_shared_words_show_and_every_source_counts(self):
        w = words([("hn", [item(self.NVIDIA, 10)]), ("masto", [item(self.NVIDIA, 3)]),
                   ("gnews", [item("Nvidia accused of funding startups to buy its GPUs", 5)])])
        self.assertEqual(set(w), {"nvidia", "funding", "startups", "buy", "gpus"})   # no allegedly, scarcity, ai
        self.assertEqual(w["nvidia"]["sources"], ["hn", "masto", "gnews"])           # spread still counts masto

    def test_a_trimmed_copy_is_the_same_headline(self):
        trend = [item("Trump arrives in Philippines to kick off Asia trip with economic deals", 100, story="trump")]
        self.assertEqual(words([("gnews", [item("Trump arrives in Philippines to kick off Asia trip", 5)]),
                                ("gtrends", trend)]), {})

    def test_a_short_label_inside_a_headline_still_confirms_it(self):
        # a Bluesky trend or a Twitch game is a few words any headline about it contains: another crowd, not a copy
        w = words([("bsky", [item("Voyager 1 nears one light-day", 9)]),
                   ("gnews", [item("Voyager 1 spacecraft nears historic one light-day from Earth", 5)])])
        self.assertIn("voyager", w)

    def test_only_within_one_event(self):
        a, b = item(self.NVIDIA, 10), item(self.NVIDIA, 3)
        feeds = [("hn", [a]), ("masto", [b])]
        keys = cloud.story_keys(feeds, event=lambda it: 1)
        self.assertEqual(keys[id(a)], keys[id(b)])
        keys = cloud.story_keys(feeds, event=lambda it: 1 if it is a else 2)
        self.assertNotEqual(keys[id(a)], keys[id(b)])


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


class Events(unittest.TestCase):
    """Given each item's event, a word counts only the stories of events it repeats in."""
    # a stand-in for embeddings: an item's event is the tag after the "|" in its url
    @staticmethod
    def event(it):
        return it["url"].rsplit("|", 1)[-1]

    @staticmethod
    def item(title, ev, value=None):
        it = item(title, value)
        it["url"] += "|" + ev
        return it

    def build(self, feeds):
        return {t["key"]: t for t in cloud.build(feeds, event=self.event)}

    def test_a_word_once_in_each_of_several_events_is_dropped(self):
        w = self.build([("gnews", [self.item("Trump approval hits low", "poll"), self.item("Trump names chief of staff", "staff")]),
                        ("masto", [self.item("Trump urged Huang to stay", "huang")])])
        self.assertNotIn("trump", w)

    def test_a_word_twice_in_one_event_is_kept(self):
        w = self.build([("hn", [self.item("Jensen Huang resigns", "huang")]), ("bsky", [self.item("Huang resigns from Nvidia", "huang")])])
        self.assertIn("huang", w)
        self.assertIn("resigns", w)

    def test_only_the_events_a_word_repeats_in_count_toward_it(self):
        w = self.build([("hn", [self.item("Jensen Huang resigns", "huang", 10), self.item("Huang petition grows", "huang", 10),
                                self.item("Trump urged Huang to stay", "trump", 10)]),
                        ("wiki", [self.item("Huang family", "other", 10)])])["huang"]
        self.assertEqual(len(w["stories"]), 2)
        self.assertEqual(w["sources"], ["hn"])                    # wiki's lone Huang is another event: no spread boost
        self.assertAlmostEqual(w["score"], 2.0, places=6)         # two top stories at pull 1, one source
        self.assertEqual(sorted(it["title"] for it, _, _ in w["items"]), ["Huang petition grows", "Jensen Huang resigns"])

    def test_a_word_sums_every_event_it_repeats_in(self):
        w = self.build([("hn", [self.item("Microsoft outage spreads", "outage", 1), self.item("Microsoft outage day two", "outage", 1),
                                self.item("Microsoft buyouts planned", "jobs", 1), self.item("Microsoft cuts 60,000 jobs", "jobs", 1)])])
        self.assertEqual(len(w["microsoft"]["stories"]), 4)
        self.assertIn("outage", w)

    def test_items_sharing_a_story_still_count_once(self):
        trend = [self.item("volcano", "v", 1000), self.item("Volcano erupts in Iceland", "v", 600)]
        for it in trend:
            it["story"] = "volcano"
        self.assertNotIn("volcano", self.build([("gtrends", trend)]))

    def test_events_replace_the_related_test(self):
        never = lambda a, b: False
        feeds = [("hn", [self.item("Jensen Huang resigns", "huang")]), ("bsky", [self.item("Huang resigns from Nvidia", "huang")])]
        self.assertIn("huang", {t["key"] for t in cloud.build(feeds, never, self.event)})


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

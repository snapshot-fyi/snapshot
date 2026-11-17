"""Item schema v1: the working view made from it, and raw-log lines from before v1 read back alike.
Run: python3 -m unittest discover tests"""
import os, sys, unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import schema

# Fetches as the fetchers returned them before v1: what the old raw log holds, and so what view() must rebuild.
RETIRED = {"gh", "wiki"}   # as server.RETIRED: GitHub, dropped on 2026-11-14; Wikipedia, on 2026-11-16

OLD = {
    "hn": [{"title": "FAA issues ground stop", "url": "https://n.example/1", "meta": "1089 pts", "value": 1089, "ts": 1794603953}],
    "gh": [{"title": "a/sim — Volcano simulator", "url": "https://github.com/a/sim", "meta": "★ 1.2k", "value": 1234, "ts": 1794600000},
           {"title": "b/bare", "url": "https://github.com/b/bare", "meta": "★ 12", "value": 12, "ts": None}],
    "reddit": [{"title": "Volcano!", "url": "https://reddit.com/r/news/1", "meta": "r/news · 5000", "value": 5000, "ts": 1794600000}],
    "x": [{"title": "#Volcano", "url": "https://x.com/search?q=%23Volcano", "meta": "", "value": 0},
          {"title": "Lava", "url": "https://x.com/search?q=Lava", "meta": "1200 posts", "value": 1200}],
    "gtrends": [
        {"title": "volcano", "url": "https://www.google.com/search?q=volcano", "meta": "2000+ searches", "value": 2000,
         "story": "volcano", "ts": 1794600000, "desc": "Volcano erupts in Iceland Lava reaches the coast"},
        {"title": "Volcano erupts in Iceland", "url": "https://n.example/2", "meta": "The Post · trending: volcano",
         "value": 2000 * 0.6, "story": "volcano", "ts": 1794600000, "desc": "volcano"},
        {"title": "Lava reaches the coast", "url": "https://n.example/3", "meta": "trending: volcano",
         "value": 2000 * 0.6, "story": "volcano", "ts": 1794600000, "desc": "volcano"},
        {"title": "quiet", "url": "https://www.google.com/search?q=quiet", "meta": "", "value": 0, "story": "quiet",
         "ts": None, "desc": ""}],
    "gnews": [{"title": "Volcano erupts", "url": "https://n.example/4", "meta": "The Post", "ts": 1794600000,
               "desc": "Lava reaches the coast"}],
    "yt": [{"title": "Song", "url": "https://www.youtube.com/watch?v=1", "meta": "Band · 1,234,567 views",
            "value": 1234567, "ts": 1794600000}],
    "masto": [{"title": "Volcano erupts", "url": "https://n.example/5", "meta": "7 posts", "value": 7, "ts": None, "desc": ""}],
    "bsky": [{"title": "Volcano", "url": "https://bsky.app/x", "meta": "", "ts": 1794600000, "desc": "Posts about it."}],
    "wiki": [{"title": "Volcano", "url": "https://en.wikipedia.org/wiki/Volcano", "meta": "12.3k views", "value": 12345}],
}

FIELDS = ("title", "url", "meta", "value", "ts", "desc", "story")


def working(it):
    """An old item as the scorer read it: missing fields as the scorer defaulted them."""
    return {"title": it["title"], "url": it["url"], "meta": it.get("meta", ""), "value": it.get("value") or 0,
            "ts": it.get("ts"), "desc": it.get("desc") or "", "story": it.get("story")}


class Upgrade(unittest.TestCase):
    def test_old_lines_read_back_as_the_scorer_saw_them(self):
        for sid, old in OLD.items():
            if sid in RETIRED:
                continue   # never scored again (server.RETIRED); test_upgraded_items_hold_only_facts reads its facts
            with self.subTest(sid):
                got = [working(w) for w in schema.view(sid, schema.upgrade(sid, old))]
                self.assertEqual(got, [working(it) for it in old])

    def test_v1_lines_are_left_alone(self):
        items = [{"title": "a", "url": "u"}]
        self.assertIs(schema.upgrade("hn", items, schema.SCHEMA), items)

    def test_upgraded_items_hold_only_facts(self):
        for sid, old in OLD.items():
            for it in schema.upgrade(sid, old):
                self.assertLessEqual(set(it), {"title", "url", "value", "about", "since", "extra"}, sid)
        trend, head, *_ = schema.upgrade("gtrends", OLD["gtrends"])
        self.assertNotIn("value", head)   # its count was the trend's, scaled
        gh = schema.upgrade("gh", OLD["gh"])[0]
        self.assertEqual((gh["title"], gh["about"]), ("a/sim", "Volcano simulator"))


class Valid(unittest.TestCase):
    def test_items_of_v1s_shape_pass_and_odd_ones_dont(self):
        ok = {"url": "https://a.example/1", "title": "Volcano", "value": 5, "about": "lava", "since": 1.5, "extra": {}}
        self.assertTrue(schema.valid(ok))
        self.assertTrue(schema.valid({"url": "HTTP://a.example", "title": "Volcano"}))
        for odd in [{**ok, "title": None}, {**ok, "title": "  "}, {**ok, "url": None}, {**ok, "url": "javascript:alert(1)"},
                    {**ok, "url": "/relative"}, {**ok, "value": "1,204"}, {**ok, "value": True},
                    {**ok, "value": float("nan")}, {**ok, "since": "yesterday"}, {**ok, "about": None},
                    {**ok, "extra": []}, ["not", "a", "dict"]]:
            with self.subTest(odd):
                self.assertFalse(schema.valid(odd))

    def test_every_canned_old_fetch_upgrades_to_valid_items(self):
        for sid, old in OLD.items():
            for it in schema.upgrade(sid, old):
                self.assertTrue(schema.valid(it), (sid, it))


class View(unittest.TestCase):
    def test_a_new_source_needs_only_url_and_title(self):
        w = schema.view("new", [{"url": "u", "title": "Volcano erupts"}])[0]
        self.assertEqual(w, {"title": "Volcano erupts", "url": "u", "meta": "", "value": None, "ts": None, "desc": ""})

    def test_youtube_titles_lose_their_brackets_in_the_view_only(self):
        it = {"url": "u", "title": "Song (Official Video) [4K]", "value": 5, "extra": {"channel": "Band"}}
        self.assertEqual(schema.view("yt", [it])[0]["title"], "Song")
        self.assertEqual(schema.view("yt", [{**it, "title": "(Live)"}])[0]["title"], "(Live)")   # nothing left: keep it

    def test_a_headline_pulls_with_a_share_of_its_own_trends_searches(self):
        items = [{"url": "a", "title": "volcano", "value": 1000, "extra": {"trend": "volcano", "headlines": []}},
                 {"url": "b", "title": "storm", "value": 50, "extra": {"trend": "storm", "headlines": []}},
                 {"url": "c", "title": "Volcano erupts", "extra": {"trend": "volcano"}}]
        self.assertEqual(schema.view("gtrends", items)[2]["value"], 1000 * schema.HEADLINE_SHARE)


    def test_the_view_keeps_every_item_in_order(self):
        for sid, old in OLD.items():
            v1 = schema.upgrade(sid, old)
            self.assertEqual([w["url"] for w in schema.view(sid, v1)], [it["url"] for it in v1], sid)


class Twitch(unittest.TestCase):
    def stream(self, login, game, viewers, name=None):
        return {"url": "https://www.twitch.tv/" + login, "title": "!drops 24/7 GRIND", "value": viewers,
                "extra": {"game": game, "streamer": name or login}}

    def test_each_game_is_one_item_linking_to_its_page(self):
        from schema import view
        w = view("twitch", [self.stream("a", "World of Warcraft", 40000, "zackrawrr"), self.stream("b", "Minecraft", 20000),
                            self.stream("c", "World of Warcraft", 9000), self.stream("d", "World of Warcraft", 800),
                            self.stream("e", "World of Warcraft", 500), self.stream("f", "", 300, "NoCategory")])
        self.assertEqual([x["title"] for x in w], ["World of Warcraft", "Minecraft", "NoCategory"])
        self.assertEqual(w[0]["url"], "https://www.twitch.tv/directory/game/World%20of%20Warcraft")
        self.assertEqual(w[0]["value"], 50300)
        self.assertEqual(w[0]["meta"], "50.3k watching · zackrawrr, c, d +1")
        self.assertEqual(w[2]["url"], "https://www.twitch.tv/f")   # no category: the stream itself
        self.assertNotIn("drops", " ".join(x["title"] + x["desc"] for x in w))   # stream titles stay in the facts

    def test_a_game_only_twitch_streams_never_makes_the_cloud_alone(self):
        import cloud
        from schema import view
        feed = view("twitch", [self.stream(c, "World of Warcraft", 1000 - i) for i, c in enumerate("abcdefg")])
        self.assertEqual(cloud.build([("twitch", feed)]), [])   # seven streams, one story
        yt = [{"title": "World of Warcraft Midnight launch trailer", "url": "https://y/1", "meta": "", "value": 9,
               "ts": None, "desc": ""}]
        self.assertEqual([w["key"] for w in cloud.build([("twitch", feed), ("yt", yt)])][:2], ["world", "warcraft"])


class Lemmy(unittest.TestCase):
    def test_cross_posts_of_one_link_are_one_story(self):
        from schema import view
        items = [{"url": "https://lemmy.world/post/1", "title": "MediEvil is back", "value": 21,
                  "extra": {"community": "games", "link": "https://n.example/medievil"}},
                 {"url": "https://lemmy.world/post/2", "title": "MediEvil is back", "value": 23,
                  "extra": {"community": "retrogaming", "link": "https://n.example/medievil"}},
                 {"url": "https://lemmy.world/post/3", "title": "Me irl", "value": 30, "extra": {"community": "memes"}}]
        w = view("lemmy", items)
        self.assertEqual(w[0]["story"], w[1]["story"])
        self.assertNotIn("story", w[2])
        self.assertEqual(w[0]["meta"], "games · 21 pts")


if __name__ == "__main__":
    unittest.main()

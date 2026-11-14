"""Sources without the network: publish-time parsing, and the story descriptions fetchers keep, from canned
responses. Run: python3 -m unittest discover tests"""
import html, io, os, sys, unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import schema, sources

T = 1794585000   # 2026-11-13T15:50:00Z


def gnews_rss(*stories):
    """A Google News feed: each story is (headline, publisher, [other publishers' headlines])."""
    out = ""
    for title, src, others in stories:
        links = [f'<a href="https://news.example/a">{html.escape(h)}</a>&nbsp;&nbsp;<font color="#6f6f6f">Pub</font>' for h in [title] + others]
        desc = "<ol>" + "".join(f"<li>{a}</li>" for a in links) + "</ol>" if others else links[0]
        out += (f"<item><title>{html.escape(title)} - {src}</title><link>https://news.example/{len(out)}</link>"
                f"<source>{src}</source><description>{html.escape(desc)}</description></item>")
    return f"<rss><channel>{out}</channel></rss>".encode()


def trends_rss(trend, *heads):
    news = "".join(f"<ht:news_item><ht:news_item_title>{h}</ht:news_item_title><ht:news_item_url>https://news.example/{i}</ht:news_item_url>"
                   f"<ht:news_item_source>Pub</ht:news_item_source></ht:news_item>" for i, h in enumerate(heads))
    return (f'<rss xmlns:ht="https://trends.google.com/trending/rss"><channel><item><title>{trend}</title>'
            f"<ht:approx_traffic>2000+</ht:approx_traffic>{news}</item></channel></rss>").encode()


class Descriptions(unittest.TestCase):
    """Fetchers keep what a source says about a story as about (or, for a trend, its headlines in extra), so
    headlines can be grouped into events; schema.view() turns that into the desc events are grouped on."""

    def test_google_news_story_is_described_by_other_publishers_headlines(self):
        rss = gnews_rss(("Volcano erupts in Iceland", "The Post", ["Lava reaches the coast & the town", "Ash closes airports"]),
                        ("Only one paper has this", "The Post", []))
        with mock.patch.object(sources, "urlopen", return_value=io.BytesIO(rss)):
            a, b = sources.google_news()
        self.assertEqual(a["title"], "Volcano erupts in Iceland - The Post")   # as the source gave it
        self.assertEqual(a["extra"], {"publisher": "The Post"})
        self.assertEqual(a["about"], "Lava reaches the coast & the town Ash closes airports")   # not its own headline again
        self.assertEqual(b["about"], "")
        w = schema.view("gnews", [a])[0]
        self.assertEqual((w["title"], w["meta"]), ("Volcano erupts in Iceland", "The Post"))   # the view strips it

    def test_google_trend_is_described_by_its_headlines_and_each_headline_by_the_trend(self):
        rss = trends_rss("volcano", "Volcano erupts in Iceland", "Vulkanausbruch auf Island", "Lava reaches the coast",
                         "Ash closes airports for a third day")
        with mock.patch.object(sources, "urlopen", return_value=io.BytesIO(rss)):
            items = sources.google_trends()
        trend, *heads = items
        # every English headline describes the trend, though only two become items of their own
        self.assertEqual(trend["extra"]["headlines"], ["Volcano erupts in Iceland", "Lava reaches the coast", "Ash closes airports for a third day"])
        self.assertEqual([h["title"] for h in heads], ["Volcano erupts in Iceland", "Lava reaches the coast"])
        self.assertTrue(all("value" not in h for h in heads))   # a headline has no count of its own
        wt, *wh = schema.view("gtrends", items)
        self.assertEqual(wt["desc"], "Volcano erupts in Iceland Lava reaches the coast Ash closes airports for a third day")
        self.assertEqual([h["desc"] for h in wh], ["volcano", "volcano"])
        self.assertEqual({h["story"] for h in wh}, {wt["story"]})
        self.assertEqual([h["value"] for h in wh], [2000 * schema.HEADLINE_SHARE] * 2)
        self.assertEqual((wt["meta"], wh[0]["meta"]), ("2000+ searches", "Pub · trending: volcano"))

    def test_a_trend_without_headlines_has_no_description(self):
        with mock.patch.object(sources, "urlopen", return_value=io.BytesIO(trends_rss("volcano"))):
            self.assertEqual([t["desc"] for t in schema.view("gtrends", sources.google_trends())], [""])

    def test_mastodon_link_keeps_its_summary(self):
        link = {"title": "Volcano erupts", "url": "https://news.example/1", "history": [{"uses": "5"}, {"uses": "2"}]}
        pages = [[{**link, "description": " Lava reached the coast overnight. "}, link], []]
        with mock.patch.object(sources, "http_json", side_effect=pages):
            self.assertEqual([it["about"] for it in sources.mastodon()], ["Lava reached the coast overnight.", ""])

    def test_bluesky_trend_keeps_its_explanation(self):
        trends = {"trends": [{"displayName": "Volcano", "link": "/x", "description": "Posts about the eruption in Iceland."},
                             {"displayName": "Quiet one", "link": "/y"}]}
        with mock.patch.object(sources, "http_json", return_value=trends):
            self.assertEqual([it["about"] for it in sources.bluesky()], ["Posts about the eruption in Iceland.", ""])


class Times(unittest.TestCase):
    def test_rss_pubdates_in_any_zone(self):
        self.assertEqual(sources.rfc822("Fri, 13 Nov 2026 15:50:00 GMT"), T)
        self.assertEqual(sources.rfc822("Fri, 13 Nov 2026 07:50:00 -0800"), T)

    def test_iso_times_with_z_or_offset_and_fractions(self):
        self.assertEqual(sources.iso("2026-11-13T15:50:00Z"), T)
        self.assertEqual(sources.iso("2026-11-13T15:50:00.000Z"), T)
        self.assertAlmostEqual(sources.iso("2026-11-13T15:50:00.114042+00:00"), T + 0.114042, places=5)

    def test_missing_or_broken_times_are_none(self):
        for bad in (None, "", "yesterday"):
            self.assertIsNone(sources.rfc822(bad))
            self.assertIsNone(sources.iso(bad))


if __name__ == "__main__":
    unittest.main()

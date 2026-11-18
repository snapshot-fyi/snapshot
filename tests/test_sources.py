"""Sources without the network: publish-time parsing, and the story descriptions fetchers keep, from canned
responses. Run: python3 -m unittest discover tests"""
import html, io, json, os, sys, time, unittest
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
        self.assertNotIn("about", b)   # no words: left out, not stored empty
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
            self.assertEqual([it.get("about") for it in sources.mastodon()], ["Lava reached the coast overnight.", None])

    def test_bluesky_trend_keeps_its_explanation(self):
        trends = {"trends": [{"displayName": "Volcano", "link": "/x", "description": "Posts about the eruption in Iceland."},
                             {"displayName": "Quiet one", "link": "/y"}]}
        with mock.patch.object(sources, "http_json", return_value=trends):
            self.assertEqual([it.get("about") for it in sources.bluesky()], ["Posts about the eruption in Iceland.", None])


def v1_problems(items):
    """What is wrong with a fetch as item schema v1: [] when every item holds only facts in the agreed shape."""
    out = []
    for i, it in enumerate(items):
        if set(it) - {"url", "title", "value", "about", "since", "extra"}:
            out.append(f"{i}: unknown fields {set(it) - {'url', 'title', 'value', 'about', 'since', 'extra'}}")
        if not (isinstance(it.get("url"), str) and it["url"].startswith("http")):
            out.append(f"{i}: url {it.get('url')!r}")
        if not (isinstance(it.get("title"), str) and it["title"]):
            out.append(f"{i}: title {it.get('title')!r}")
        if it.get("value") is not None and not isinstance(it["value"], (int, float)):
            out.append(f"{i}: value {it['value']!r}")
        if it.get("since") is not None and not isinstance(it["since"], (int, float)):
            out.append(f"{i}: since {it['since']!r}")
        if "about" in it and not isinstance(it["about"], str):
            out.append(f"{i}: about {it['about']!r}")
        if "extra" in it and not isinstance(it["extra"], dict):
            out.append(f"{i}: extra {it['extra']!r}")
    return out


def routes(table):
    """A stand-in for http_json: the canned response of the first table entry whose key is in the URL."""
    def http_json(url, headers=None, data=None, secret=False):
        for part, body in table.items():
            if part in url:
                return body(url) if callable(body) else body
        raise AssertionError("unexpected request " + url)
    return http_json


KEYS = {"REDDIT_CLIENT_ID": "id", "REDDIT_CLIENT_SECRET": "secret", "X_BEARER_TOKEN": "t", "YOUTUBE_API_KEY": "k",
        "TWITCH_CLIENT_ID": "tid", "TWITCH_CLIENT_SECRET": "tsecret"}
CANNED = {
    "access_token": {"access_token": "tok", "expires_in": 3600},
    "oauth.reddit.com": {"data": {"children": [{"data": {"title": "Volcano erupts", "permalink": "/r/news/1/volcano/",
                                                          "subreddit": "news", "ups": 5000, "created_utc": T}}]}},
    "api.x.com": {"data": [{"trend_name": "#Volcano", "tweet_count": 1200}, {"trend_name": "Lava flow"}]},
    "googleapis.com/youtube": {"items": [{"id": "abc", "snippet": {"title": "Song (Official Video)", "channelTitle": "Band",
                                                                   "publishedAt": "2026-11-13T15:50:00Z"},
                                          "statistics": {"viewCount": "1234"}}, {"id": "def", "snippet": {"title": "Quiet", "channelTitle": "C"}}]},
    "topstories": [1, 2, 3],
    "v0/item/1": {"id": 1, "title": "Show HN: a volcano", "score": 99, "time": T},       # no url: a text post
    "v0/item/2": {"id": 2, "title": "FAA ground stop", "url": "https://n.example/faa", "score": 300, "time": T},
    "v0/item/3": None,                                                                    # deleted
    "trends/links": lambda url: [] if "offset" in url else [
        {"title": "Volcano erupts", "url": "https://n.example/1", "history": [{"uses": "5"}, {"uses": "2"}, {"uses": "99"}],
         "published_at": "2026-11-13T15:50:00Z", "description": "Lava"}],
    "id.twitch.tv/oauth2/token": {"access_token": "ttok", "expires_in": 5000000},
    "api.twitch.tv/helix/streams": {"data": [
        {"user_login": "burntpeanut", "user_name": "TheBurntPeanut", "game_name": "Arc Raiders",
         "title": "!drops 24/7 day 3 GRIND", "viewer_count": 41200, "started_at": "2026-11-13T15:50:00Z"},
        {"user_login": "quiet", "user_name": "Quiet", "game_name": "", "title": "", "viewer_count": 12}]},
    "lemmy.world/api/v3/post/list": {"posts": [
        {"post": {"id": 7, "name": "Volcano erupts near Reykjavik", "url": "https://n.example/volcano", "body": " Lava. ",
                  "published": "2026-11-13T15:50:00Z"}, "community": {"name": "news"}, "counts": {"score": 412, "comments": 9}},
        {"post": {"id": 8, "name": "Spicy", "nsfw": True}, "community": {"name": "x"}, "counts": {"score": 99}},
        {"post": {"id": 9, "name": "Me irl"}, "community": {"name": "memes"}, "counts": {"score": 30}},
        {"post": {"id": 10, "name": "Gone", "deleted": True}, "community": {"name": "news"}, "counts": {}}]},
    "getTrends": {"trends": [{"displayName": "Volcano", "link": "/profile/x", "startedAt": "2026-11-13T15:50:00Z"}]},
}


class Contract(unittest.TestCase):
    """Every fetcher, from canned responses, returns v1 facts and nothing it concluded."""

    def setUp(self):
        sources._reddit_token.update(value=None, expires=0)

    def fetch(self, fn):
        with mock.patch.dict(os.environ, KEYS), mock.patch.object(sources, "http_json", routes(CANNED)):
            return fn()

    def test_every_json_source_returns_only_v1_facts(self):
        for sid, _, fn in sources.SOURCES:
            if sid in ("gtrends", "gnews"):
                continue   # RSS: see Descriptions
            with self.subTest(sid):
                items = self.fetch(fn)
                self.assertTrue(items)
                self.assertEqual(v1_problems(items), [])

    def test_rss_sources_return_only_v1_facts(self):
        for fn, rss in ((sources.google_news, gnews_rss(("Volcano erupts", "The Post", ["Ash"]))),
                        (sources.google_trends, trends_rss("volcano", "Volcano erupts in Iceland"))):
            with mock.patch.object(sources, "urlopen", return_value=io.BytesIO(rss)):
                self.assertEqual(v1_problems(fn()), [], fn.__name__)

    def test_keyed_sources_say_what_to_set(self):
        with mock.patch.dict(os.environ, {k: "" for k in KEYS}):
            for fn in (sources.reddit, sources.x_trends, sources.youtube, sources.twitch):
                with self.assertRaises(sources.NotConfigured):
                    fn()

    def test_hacker_news_text_posts_link_to_hn_and_deleted_stories_are_skipped(self):
        items = self.fetch(sources.hacker_news)
        self.assertEqual([it["url"] for it in items], ["https://news.ycombinator.com/item?id=1", "https://n.example/faa"])
        self.assertEqual(items[0]["value"], 99)

    def test_reddit_keeps_its_subreddit_raw(self):
        it = self.fetch(sources.reddit)[0]
        self.assertEqual((it["url"], it["value"], it["since"], it["extra"]),
                         ("https://reddit.com/r/news/1/volcano/", 5000, T, {"subreddit": "news"}))

    def test_x_trend_without_a_count_has_no_value(self):
        a, b = self.fetch(sources.x_trends)
        self.assertEqual((a["value"], a["url"]), (1200, "https://x.com/search?q=%23Volcano"))
        self.assertNotIn("value", b)
        self.assertEqual(b["url"], "https://x.com/search?q=Lava%20flow")

    def test_youtube_keeps_the_raw_title_and_tolerates_missing_stats(self):
        a, b = self.fetch(sources.youtube)
        self.assertEqual((a["title"], a["value"], a["since"], a["extra"]), ("Song (Official Video)", 1234, T, {"channel": "Band"}))
        self.assertEqual((b["value"], b.get("since")), (0, None))

    def test_mastodon_counts_the_last_two_days_of_posts(self):
        self.assertEqual(self.fetch(sources.mastodon)[0]["value"], 7)

    def test_lemmy_keeps_the_hot_list_without_nsfw_and_links_to_the_post(self):
        got = self.fetch(sources.lemmy)
        self.assertEqual([it["title"] for it in got], ["Volcano erupts near Reykjavik", "Me irl"])
        self.assertEqual(got[0], {"url": "https://lemmy.world/post/7", "title": "Volcano erupts near Reykjavik",
                                  "value": 412, "since": T, "about": "Lava.",
                                  "extra": {"community": "news", "comments": 9, "link": "https://n.example/volcano"}})
        self.assertNotIn("link", got[1]["extra"])   # an image or text post: the post is the thing

    def test_twitch_keeps_what_twitch_said(self):
        sources._twitch_token.update(value=None, expires=0)
        got = self.fetch(sources.twitch)
        self.assertEqual(got[0], {"url": "https://www.twitch.tv/burntpeanut", "title": "!drops 24/7 day 3 GRIND",
                                  "value": 41200, "since": T,
                                  "extra": {"game": "Arc Raiders", "streamer": "TheBurntPeanut"}})
        self.assertEqual(got[1]["title"], "Quiet")   # no title: the streamer, so the fact still has words

    def test_bluesky_relative_links_become_absolute(self):
        self.assertEqual(self.fetch(sources.bluesky)[0]["url"], "https://bsky.app/profile/x")

    def test_a_validator_catches_conclusions(self):   # so the contract tests above can fail
        self.assertTrue(v1_problems([{"url": "https://a", "title": "t", "meta": "5 pts"}]))
        self.assertTrue(v1_problems([{"url": "https://a", "title": ""}]))
        self.assertTrue(v1_problems([{"url": "https://a", "title": "t", "value": "5"}]))


class Answer(io.BytesIO):
    """A stand-in HTTP response."""
    status = 200


def answering(table):
    """A stand-in for urlopen: the body (bytes, or an HTTP status to fail with) of the first table key in the URL."""
    def urlopen(req, timeout=None):
        for part, body in table.items():
            if part in req.full_url:
                if isinstance(body, int):
                    raise sources.HTTPError(req.full_url, body, "boom", {}, None)
                return Answer(body)
        raise AssertionError("unexpected request " + req.full_url)
    return urlopen


class Responses(unittest.TestCase):
    """Every response a fetch receives is recorded byte for byte, with no credential in it."""

    def record(self, fn, table, env=None):
        with mock.patch.dict(os.environ, env or {}), mock.patch.object(sources, "urlopen", answering(table)), \
                sources.recording() as got:
            try:
                fn()
            except sources.HTTPError:
                pass
        return got

    def test_a_json_source_records_each_response_as_received(self):
        body = json.dumps({"trends": [{"displayName": "Volcano", "link": "/x"}]}, ensure_ascii=False).encode()
        got = self.record(sources.bluesky, {"getTrends": body})
        self.assertEqual(got, [{"url": "https://public.api.bsky.app/xrpc/app.bsky.unspecced.getTrends?limit=25",
                                "status": 200, "body": body.decode()}])

    def test_an_rss_source_records_its_feed(self):
        rss = gnews_rss(("Volcano erupts", "The Post", []))
        self.assertEqual(self.record(sources.google_news, {"news.google.com": rss})[0]["body"], rss.decode())

    def test_hacker_news_records_every_request_its_threads_make(self):
        table = {"topstories": json.dumps(list(range(1, 21))).encode()}
        table.update({f"item/{i}.json": json.dumps({"id": i, "title": f"Story {i}", "score": i}).encode() for i in range(1, 21)})
        got = self.record(sources.hacker_news, table)
        self.assertEqual(len(got), 21)
        self.assertEqual(sorted(r["url"] for r in got[1:]),
                         sorted(f"https://hacker-news.firebaseio.com/v0/item/{i}.json" for i in range(1, 21)))

    def test_keys_in_urls_are_blanked(self):
        got = self.record(sources.youtube, {"googleapis.com": b'{"items": []}'}, {"YOUTUBE_API_KEY": "sekrit-123"})
        self.assertNotIn("sekrit", json.dumps(got))
        self.assertIn("key=REDACTED", got[0]["url"])
        self.assertIn("chart=mostPopular", got[0]["url"])

    def test_reddits_token_is_never_recorded(self):
        sources._reddit_token.update(value=None, expires=0)
        table = {"access_token": b'{"access_token": "sekrit-token", "expires_in": 3600}',
                 "oauth.reddit.com": json.dumps({"data": {"children": []}}).encode()}
        got = self.record(sources.reddit, table, {"REDDIT_CLIENT_ID": "id", "REDDIT_CLIENT_SECRET": "sekrit-secret"})
        self.assertEqual([r["url"] for r in got], ["https://oauth.reddit.com/r/all/hot?limit=60&raw_json=1"])
        self.assertNotIn("sekrit", json.dumps(got))

    def test_twitchs_secret_and_token_are_never_recorded(self):
        sources._twitch_token.update(value=None, expires=0)
        table = {"oauth2/token": b'{"access_token": "sekrit-token", "expires_in": 5000000}',
                 "helix/streams": json.dumps({"data": []}).encode()}
        got = self.record(sources.twitch, table, {"TWITCH_CLIENT_ID": "id", "TWITCH_CLIENT_SECRET": "sekrit-secret"})
        self.assertEqual([r["url"] for r in got], ["https://api.twitch.tv/helix/streams?first=100&language=en"])
        self.assertNotIn("sekrit", json.dumps(got))

    def test_a_failing_request_is_recorded_then_raised(self):
        got = self.record(sources.bluesky, {"getTrends": 503})
        self.assertEqual(got, [{"url": "https://public.api.bsky.app/xrpc/app.bsky.unspecced.getTrends?limit=25", "status": 503}])

    def test_a_refusal_keeps_its_page_and_retry_after_with_no_credential_in_it(self):
        def urlopen(req, timeout=None):
            raise sources.HTTPError(req.full_url, 429, "slow down", {"Retry-After": "120"},
                                    io.BytesIO(b"Too many requests for key sekrit-key-1"))
        with mock.patch.dict(os.environ, {"YOUTUBE_API_KEY": "sekrit-key-1"}), \
                mock.patch.object(sources, "urlopen", urlopen), sources.recording() as got:
            with self.assertRaises(sources.HTTPError):
                sources.youtube()
        self.assertEqual((got[0]["status"], got[0]["retry_after"]), (429, "120"))
        self.assertEqual(got[0]["body"], "Too many requests for key REDACTED")

    def test_a_token_we_were_given_is_blanked_if_a_response_quotes_it(self):
        # not a setting but the token Twitch handed us: an error page quoting the request must not keep it
        self.addCleanup(sources._twitch_token.update, value=None, expires=0)
        sources._twitch_token.update(value=None, expires=0)

        def urlopen(req, timeout=None):
            if "oauth2/token" in req.full_url:
                return Answer(b'{"access_token": "sekrit-token", "expires_in": 5000000}')
            raise sources.HTTPError(req.full_url, 400, "bad request", {}, io.BytesIO(b"Bad header: Bearer sekrit-token"))
        with mock.patch.dict(os.environ, {"TWITCH_CLIENT_ID": "id", "TWITCH_CLIENT_SECRET": "sekrit-secret"}), \
                mock.patch.object(sources, "urlopen", urlopen), sources.recording() as got:
            with self.assertRaises(sources.HTTPError):
                sources.twitch()
        self.assertEqual(got[0]["body"], "Bad header: Bearer REDACTED")

    def test_twitch_asks_for_a_new_token_after_a_401(self):
        sources._twitch_token.update(value=None, expires=0)
        tokens, streams = [], iter([401, b'{"data": []}'])

        def urlopen(req, timeout=None):
            if "oauth2/token" in req.full_url:
                tokens.append(1)
                return Answer(b'{"access_token": "tok", "expires_in": 5000000}')
            answer = next(streams)
            if isinstance(answer, int):
                raise sources.HTTPError(req.full_url, answer, "unauthorized", {}, None)
            return Answer(answer)
        with mock.patch.dict(os.environ, {"TWITCH_CLIENT_ID": "id", "TWITCH_CLIENT_SECRET": "sekrit"}), \
                mock.patch.object(sources, "urlopen", urlopen):
            with self.assertRaises(sources.HTTPError):
                sources.twitch()
            self.assertEqual(sources.twitch(), [])
        self.assertEqual(len(tokens), 2)   # a revoked token is replaced next poll, not kept for its 60 days

    def test_a_response_that_trickles_in_is_given_up_on(self):
        class Trickle(io.BytesIO):
            status = 200

            def read1(self, n=-1):
                time.sleep(0.02)
                return b"x"   # forever, a byte at a time: no single read ever times out
        with mock.patch.object(sources, "urlopen", lambda req, timeout=None: Trickle()), \
                mock.patch.object(sources, "REQUEST_DEADLINE", 0.2):
            started = time.monotonic()
            with self.assertRaises(TimeoutError):
                sources.get(sources.Request("https://x.example/x"))
        self.assertLess(time.monotonic() - started, 2)

    def test_one_hacker_news_story_failing_leaves_the_rest(self):
        table = {"topstories": json.dumps([1, 2, 3]).encode(), "item/2.json": 500}
        table.update({f"item/{i}.json": json.dumps({"id": i, "title": f"Story {i}"}).encode() for i in (1, 3)})
        with mock.patch.object(sources, "urlopen", answering(table)):
            self.assertEqual([it["title"] for it in sources.hacker_news()], ["Story 1", "Story 3"])
        with mock.patch.object(sources, "urlopen", answering({"topstories": b"[1, 2]", "item/": 500})):
            with self.assertRaises(ConnectionError):   # none at all: the fetch fails, as before
                sources.hacker_news()

    def test_bytes_that_arent_text_are_kept_as_base64(self):
        with mock.patch.object(sources, "urlopen", answering({"x": b"\xff\xfe"})), sources.recording() as got:
            sources.get(sources.Request("https://x.example/x"))
        self.assertEqual(got[0]["body64"], "//4=")

    def test_nothing_is_recorded_outside_a_recording(self):
        with mock.patch.object(sources, "urlopen", answering({"x": b"{}"})):
            self.assertEqual(sources.http_json("https://x.example/x"), {})   # and nothing breaks

    def test_redact_blanks_only_credentials(self):
        self.assertEqual(sources.redact("https://a.example/p?q=created:>2026-11-07&key=abc&Token=xyz&n=5"),
                         "https://a.example/p?q=created:>2026-11-07&key=REDACTED&Token=REDACTED&n=5")
        self.assertEqual(sources.redact("https://a.example/p"), "https://a.example/p")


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

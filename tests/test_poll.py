"""The poller: source statuses, stale items, slow sources, and the snapshot it serves. Run: python3 -m unittest discover tests"""
import io, json, os, sqlite3, sys, tempfile, threading, time, unittest
from contextlib import redirect_stdout
from email.utils import formatdate
from unittest import mock
from urllib.error import HTTPError

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import memory, server, sources
from sources import NotConfigured


def items(*titles):
    return [{"title": t, "url": "https://example.com/" + t.replace(" ", "-"), "value": 10 - i} for i, t in enumerate(titles)]


def close_store():
    if server._store is not None:
        server._store.close()
        server._store = None


class Fake:
    """Stands in for embed.Embedder: every headline tells one story (related), or each its own; or group(text) names
    each one's event. It remembers the texts it was given to group (given)."""
    def __init__(self, related, group=None):
        self.answer, self.group, self.given = related, group, []

    def related(self, a, b):
        return self.answer

    def events(self, texts):
        self.given = list(dict.fromkeys(texts))
        return {t: self.group(t) if self.group else 0 if self.answer else i for i, t in enumerate(self.given)}


class Poller(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        memory.SEEN_FILE = os.path.join(self.dir.name, "seen.json")
        server.RAW_DIR = os.path.join(self.dir.name, "raw")
        server.DB_FILE, server._store = os.path.join(self.dir.name, "snapshot.db"), None
        server.BODIES_DIR = os.path.join(self.dir.name, "bodies")
        server.SNAPSHOT_FILE = os.path.join(self.dir.name, "snapshot.json")
        self.addCleanup(close_store)
        memory.seen, memory.last_batch, server._feeds, server._snapshot, server._embedder = None, 0, {}, None, None
        memory.reset_stories()
        server._window = server.Window()
        self.calls = {"a": 0, "slow": 0}
        self.fail_a = False
        self.extra = False
        self.extra_ts = {}
        self.desc = {}
        self.climb = False
        self.titles = None      # what "a" returns instead of its volcano headlines

        def a():
            self.calls["a"] += 1
            if self.fail_a:
                raise HTTPError("u", 500, "boom", {}, None)
            out = items(*self.titles) if self.titles else \
                items("Volcano erupts", "Volcano ash spreads", *(["Volcano lava reaches the sea"] if self.extra else []))
            if self.climb:
                out[1]["value"] = 20
            for it in out:
                if it["title"] in self.extra_ts:
                    it["since"] = self.extra_ts[it["title"]]
                if it["title"] in self.desc:
                    it["about"] = self.desc[it["title"]]
            return out

        def slow():
            self.calls["slow"] += 1
            return items("volcano-sim — Volcano simulator")

        def locked():
            raise NotConfigured("Set KEY")

        self._sources = server.SOURCES
        server.SOURCES = [("a", "A", a), ("slow", "Slow", slow), ("k", "Keyed", locked)]
        self._every, server.EVERY = server.EVERY, {"slow": 600}

    def tearDown(self):
        server.SOURCES = self._sources
        server.EVERY = getattr(self, "_every", server.EVERY)
        self.dir.cleanup()

    def test_a_blocked_word_never_reaches_the_cloud(self):
        self.titles = ["Volcano shitstorm erupts", "Volcano shitstorm spreads", "Volcano ash spreads", "Volcano lava flows"]
        snap = server.poll_once(now=1000)
        keys = {w["key"] for w in snap["words"]}
        self.assertIn("volcano", keys)
        self.assertFalse(any(k.startswith("shit") for k in keys))
        self.assertFalse(any("shitstorm" in st["title"] for st in snap["stories"]))   # nor in any card

    def test_snapshot_has_words_stories_and_statuses(self):
        snap = server.poll_once(now=1000)
        self.assertEqual({s["id"]: s["status"] for s in snap["sources"]}, {"a": "ok", "slow": "ok"})   # k: not set up, not listed
        self.assertEqual(server._feeds["k"]["status"], "setup")
        self.assertEqual(server._feeds["k"]["why"], "Set KEY")   # kept for the logs, not served
        w = {w["key"]: w for w in snap["words"]}
        self.assertIn("volcano", w)
        self.assertEqual(w["volcano"]["rise"], 1.0)   # first batch is the baseline
        self.assertEqual(w["volcano"]["surge"], 0.0)
        self.assertIn("age", w["volcano"])
        self.assertTrue(all(0 <= ref[0] < len(snap["stories"]) for ref in w["volcano"]["items"]))

    def test_headlines_from_the_first_poll_are_not_new(self):
        snap = server.poll_once(now=1000)
        self.assertTrue(snap["stories"])
        self.assertFalse(any(s["new"] for s in snap["stories"]))

    def test_a_headline_that_arrives_later_is_new_until_the_window_passes(self):
        server.poll_once(now=1000)
        self.extra = True
        snap = server.poll_once(now=1060)
        new = {s["title"]: s["new"] for s in snap["stories"]}
        self.assertTrue(new["Volcano lava reaches the sea"])
        self.assertFalse(new["Volcano erupts"])
        snap = server.poll_once(now=1060 + memory.RECENT_TAU)
        self.assertFalse(any(s["new"] for s in snap["stories"]))

    def test_orange_is_growth_against_the_biggest_mover(self):
        server.poll_once(now=1000)                         # baseline: nothing growing
        self.extra = True
        snap = server.poll_once(now=1060)                  # lava arrives, and volcano gains a story
        fresh = {w["key"]: w["fresh"] for w in snap["words"]}
        self.assertEqual(max(fresh.values()), 1.0)         # the biggest mover is fully orange
        self.assertTrue(all(0 <= f <= 1 for f in fresh.values()))
        self.assertTrue(all("recent" in w for w in snap["words"]))

    def test_orange_is_squared_so_half_the_top_growth_tints_a_quarter(self):
        real = memory.mark_seen
        memory.mark_seen = lambda keys, scores, **kw: {
            "age": {k: 0 for k in keys}, "rise": {}, "surge": {}, "recent": {},
            "growth": {"volcano": 2.0, "ash": 1.0}}
        try:
            window = server.Window()
            window.add("a", items("Volcano ash erupts", "Volcano ash spreads"), 1000)
            words = {w["key"]: w for w in server.score(window, 1000)[1]}
        finally:
            memory.mark_seen = real
        self.assertEqual(words["volcano"]["fresh"], 1.0)
        self.assertEqual(words["ash"]["fresh"], 0.25)

    def test_new_means_recently_published_not_just_new_to_a_feed(self):
        self.extra_ts = {"Volcano erupts": 1000 - 16 * 3600, "Volcano ash spreads": 1000 - 600}
        snap = server.poll_once(now=1000)
        new = {s["title"]: s["new"] for s in snap["stories"]}
        self.assertFalse(new["Volcano erupts"])        # 16h old, however recently it reached the feed
        self.assertTrue(new["Volcano ash spreads"])    # 10 minutes old, even in the very first poll

    def test_a_headline_without_a_publish_time_is_dated_when_first_fetched(self):
        server.poll_once(now=1000)
        self.extra = True
        ts = {s["title"]: s["ts"] for s in server.poll_once(now=1060)["stories"]}
        self.assertEqual(ts["Volcano lava reaches the sea"], 1060)
        self.assertIsNone(ts["Volcano erupts"])   # in the baseline poll: when it arrived is unknown

    def test_an_updated_story_keeps_its_newest_time_and_says_when_it_first_appeared(self):
        now = 100_000
        self.extra_ts = {"Volcano erupts": now - 7 * 3600}
        st = {s["title"]: s for s in server.poll_once(now=now)["stories"]}
        self.assertNotIn("first", st["Volcano erupts"])                  # one time so far: just its age
        self.extra_ts = {"Volcano erupts": now + 60 - 1200}              # the outlet updates it
        st = {s["title"]: s for s in server.poll_once(now=now + 60)["stories"]}
        self.assertEqual((st["Volcano erupts"]["ts"], st["Volcano erupts"]["first"]), (now + 60 - 1200, now - 7 * 3600))
        self.assertTrue(st["Volcano erupts"]["new"])
        self.extra_ts = {"Volcano erupts": now - 7 * 3600}               # and Google News serves the old time again
        st = {s["title"]: s for s in server.poll_once(now=now + 120)["stories"]}
        self.assertEqual((st["Volcano erupts"]["ts"], st["Volcano erupts"]["first"]), (now + 60 - 1200, now - 7 * 3600))
        self.assertNotIn("back", st["Volcano erupts"])

    def test_a_story_back_after_an_hour_away_says_when_it_came_back(self):
        now = 100_000
        self.extra_ts = {"Ash closes airports": now - 9 * 3600}
        self.titles = ["Ash cloud grows", "Ash closes airports"]
        server.poll_once(now=now)
        self.titles = ["Ash cloud grows", "Budget passes"]           # its source drops it...
        server.poll_once(now=now + 60)
        self.titles = ["Ash closes airports", "Ash cloud grows"]     # ...and brings it back over an hour later
        back = now + 120 + memory.BACK_AFTER
        st = {s["title"]: s for s in server.poll_once(now=back)["stories"]}
        self.assertEqual(st["Ash closes airports"]["back"], back)
        self.assertEqual(st["Ash closes airports"]["ts"], now - 9 * 3600)   # its publish time, unchanged
        self.assertFalse(st["Ash closes airports"]["new"])                 # back, not new
        self.assertNotIn("back", st["Ash cloud grows"])                    # it never left
        self.assertNotIn("first", st["Ash closes airports"])               # one publish time: the page takes ts

    def test_stories_carry_pull_and_a_climber_glows(self):
        server.poll_once(now=1000)                         # baseline: "Volcano erupts" tops the feed
        snap = server.poll_once(now=1060)
        st = {s["title"]: s for s in snap["stories"]}
        self.assertEqual(st["Volcano erupts"]["pull"], 1.0)
        self.assertTrue(all(s["fresh"] == 0 for s in snap["stories"]))   # nothing moved
        self.climb = True                                 # ash overtakes erupts
        snap = server.poll_once(now=1120)
        st = {s["title"]: s for s in snap["stories"]}
        self.assertEqual(st["Volcano ash spreads"]["fresh"], 1.0)        # the fastest climber is fully lit
        self.assertEqual(st["Volcano erupts"]["fresh"], 0.0)             # it fell
        self.assertGreater(st["Volcano ash spreads"]["recent"], 0.9)     # all its gain is this hour's

    def test_every_good_fetch_goes_to_the_raw_log_unscored(self):
        server.poll_once(now=1000)
        self.fail_a = True
        server.poll_once(now=1060)
        log = list(server.rawlog.read(server.RAW_DIR))
        self.assertEqual([(t, src) for t, src, _ in log], [(1000, "a"), (1000, "slow")])   # not a's failure, not the keyed one
        self.assertEqual(log[0][2], items("Volcano erupts", "Volcano ash spreads"))

    def test_slow_sources_wait_their_turn(self):
        server.poll_once(now=1000)
        server.poll_once(now=1060)
        self.assertEqual(self.calls, {"a": 2, "slow": 1})
        server.poll_once(now=1600)
        self.assertEqual(self.calls["slow"], 2)

    def test_a_failing_sources_headlines_fade_out_over_the_window(self):
        server.poll_once(now=1000)
        self.fail_a = True
        snap = server.poll_once(now=1060)
        self.assertEqual(snap["sources"][0]["status"], "err")
        self.assertIn("volcano", {w["key"] for w in snap["words"]})   # still from a's last good items
        for t in range(1120, 1000 + server.WINDOW // 2 + 1, 60):
            snap = server.poll_once(now=t)
        pulls = self.word(snap, "volcano")
        self.assertAlmostEqual(pulls["Volcano erupts"], 0.5, places=1)   # fading, half way through the hour
        snap = server.poll_once(now=1000 + server.WINDOW)
        self.assertNotIn("volcano", {w["key"] for w in snap["words"]})   # only gh's one story is left

    def test_a_malformed_item_is_left_out_not_every_poll_after_it(self):
        good = items("Volcano erupts", "Volcano ash spreads")
        bad = [{"url": "https://example.com/x", "title": None},                        # a trend with a null name
               {"url": "https://example.com/y", "title": "Volcano y", "value": "1,204"},   # a count sent as text
               {"url": "javascript:alert(1)", "title": "Volcano z"}]
        server.SOURCES = [("a", "A", lambda: good + bad)]
        with redirect_stdout(io.StringIO()) as said:
            for t in (1000, 1060):
                snap = server.poll_once(now=t)
        self.assertIn("a: left out 3 malformed items", said.getvalue())
        self.assertEqual(snap["sources"][0]["status"], "ok")
        self.assertIn("volcano", {w["key"] for w in snap["words"]})
        self.assertEqual([[it["url"] for it in its] for _, _, its, _ in server._open_store().read()],
                         [[it["url"] for it in good]] * 2)   # stored without them

    def test_a_source_whose_items_cant_be_read_fails_alone_and_its_facts_are_kept(self):
        real = server.schema.view

        def view(sid, its):
            if sid == "a":
                raise KeyError("trend")
            return real(sid, its)
        with mock.patch.object(server.schema, "view", view), redirect_stdout(io.StringIO()):
            snap = server.poll_once(now=1000)
        st = {s["id"]: s for s in snap["sources"]}
        self.assertEqual((st["a"]["status"], st["a"]["why"]), ("err", "unreadable: KeyError"))
        self.assertEqual(st["slow"]["status"], "ok")
        self.assertEqual([sid for _, sid, _, _ in server._open_store().read()], ["a", "slow"])

    def test_a_source_slower_than_the_deadline_fails_this_poll_not_the_cloud(self):
        release = threading.Event()
        self.addCleanup(release.set)

        def stuck():
            release.wait(10)
            return items("Volcano late")
        server.SOURCES = server.SOURCES + [("stuck", "Stuck", stuck)]
        with mock.patch.object(server, "FETCH_DEADLINE", 0.3):
            started = time.monotonic()
            snap = server.poll_once(now=1000)
        self.assertLess(time.monotonic() - started, 3)
        st = {s["id"]: s for s in snap["sources"]}
        self.assertEqual((st["stuck"]["status"], st["stuck"]["why"]), ("err", "upstream too slow"))
        self.assertEqual(st["a"]["status"], "ok")
        self.assertIn("volcano", {w["key"] for w in snap["words"]})

    def test_a_failing_source_is_asked_less_often_until_it_answers(self):
        self.fail_a = True
        asked = []
        for t in range(1000, 1600, 60):
            before = self.calls["a"]
            server.poll_once(now=t)
            if self.calls["a"] > before:
                asked.append(t - 1000)
        self.assertEqual(asked, [0, 60, 180, 420])   # then again 1, 2 and 4 minutes after each failure
        self.fail_a = False
        server.poll_once(now=1900)
        server.poll_once(now=1960)
        self.assertEqual(self.calls["a"], 6)          # answering again: every minute
        self.assertEqual(server._feeds["a"]["status"], "ok")

    def test_a_source_down_for_hours_is_still_asked_every_fifteen_minutes(self):
        self.fail_a = True
        server.SOURCES = server.SOURCES[:1]
        asked = []
        for t in range(1000, 1000 + 2 * 3600 + 60, 60):
            before = self.calls["a"]
            server.poll_once(now=t)
            if self.calls["a"] > before:
                asked.append(t)
        gaps = [b - a for a, b in zip(asked, asked[1:])]
        self.assertEqual(gaps[:4], [60, 120, 240, 480])
        self.assertEqual(set(gaps[4:]), {server.BACKOFF_MAX})   # not 16, 32, 64 minutes: it may be back by then

    def test_a_source_that_says_retry_after_is_left_alone_that_long(self):
        def limited():
            self.calls["a"] += 1
            raise HTTPError("u", 429, "slow down", {"Retry-After": "600"}, None)
        server.SOURCES = [("a", "A", limited)]
        for t in range(1000, 1660, 60):
            server.poll_once(now=t)
        self.assertEqual(self.calls["a"], 2)   # at 1000, then not until 1600

    def test_retry_after_is_seconds_or_a_date_within_an_hour(self):
        def asked(v):
            return server.retry_after(HTTPError("u", 429, "slow down", {"Retry-After": v} if v is not None else {}, None))
        self.assertEqual(asked("120"), 120)
        self.assertAlmostEqual(asked(formatdate(time.time() + 300, usegmt=True)), 300, delta=2)
        self.assertEqual(asked("99999"), server.RETRY_AFTER_MAX)
        self.assertEqual([asked(v) for v in (None, "soon", "²", "-5")], [0, 0, 0, 0])

    def test_a_blocked_word_never_names_an_event(self):
        titles = ["Volcano erupts near town", "Volcano ash spreads over town", "Volcano lava reaches sea",
                  "Volcano closes airport"]
        server.SOURCES = [("a", "A", lambda: [{"title": t, "url": f"https://e.example/{i}", "value": 10 - i}
                                              for i, t in enumerate(titles)])]
        server._embedder = Fake(related=True)
        server.poll_once(now=1000)
        titles[2:] = ["Volcano shitstorm lava reaches sea", "Volcano shitstorm closes airport"]   # reworded, same urls
        snap = server.poll_once(now=1060)
        self.assertTrue(snap["events"])
        self.assertFalse([s for e in snap["events"] for s in e["signature"] if "shit" in s.lower()])

    def word(self, snap, key):
        """{title: pull} of a word's headlines in a snapshot, or None if the word isn't in it."""
        w = next((w for w in snap["words"] if w["key"] == key), None)
        return w and {snap["stories"][i]["title"]: p for i, p in w["items"]}

    def test_a_dropped_headline_fades_out_instead_of_vanishing(self):
        self.titles = ["Ash cloud grows", "Ash closes airports"]
        server.poll_once(now=1000)
        self.titles = ["Ash cloud grows", "Budget passes"]          # "Ash closes airports" rotates out
        ash = self.word(server.poll_once(now=1060), "ash")
        self.assertEqual(ash["Ash cloud grows"], 1.0)
        self.assertAlmostEqual(ash["Ash closes airports"], 0.935, places=1)      # its last pull, nearly in full at first
        for t in range(1120, 1000 + server.WINDOW // 2 + 1, 60):   # a poll a minute, as the server runs
            ash = self.word(server.poll_once(now=t), "ash")
        self.assertAlmostEqual(ash["Ash closes airports"], 0.935 / 2, places=2)  # half way through the hour after last seen
        for t in range(t + 60, 1000 + server.WINDOW + 1, 60):
            ash = self.word(server.poll_once(now=t), "ash")
        self.assertIsNone(ash)                                                    # gone an hour after it was last seen

    def test_a_dropped_headline_can_keep_a_word_but_not_start_one(self):
        self.titles = ["Ash cloud grows", "Budget passes"]          # one ash story: no word
        server.poll_once(now=1000)
        self.titles = ["Ash closes airports", "Budget passes"]      # another, but the first has left
        self.assertIsNone(self.word(server.poll_once(now=1060), "ash"))

    def test_a_word_that_left_the_cloud_cant_come_back_on_a_dropped_headline(self):
        server.SOURCES = server.SOURCES[:1]   # "slow" has a volcano of its own
        self.titles = ["Ash cloud grows", "Ash closes airports"]
        self.assertIsNotNone(self.word(server.poll_once(now=1000), "ash"))
        self.titles = ["Ash cloud grows", "Budget passes"]          # one ash story live, the other fading
        server.poll_once(now=1000 + server.WINDOW - 600)
        self.titles = ["Budget passes"]                             # the faded one has left: one story, no word
        self.assertIsNone(self.word(server.poll_once(now=1000 + server.WINDOW), "ash"))
        self.titles = ["Ash closes the port", "Budget passes"]      # two again, but only one of them live
        self.assertIsNone(self.word(server.poll_once(now=1060 + server.WINDOW), "ash"))

    def test_one_headline_on_two_sources_is_one_live_story(self):
        # with a dropped headline of another wording the word has two stories, but only one of them live: not enough
        same = "Ash cloud from the volcano grows over the town"
        feeds = {"a": ["Ash closes airports", "Budget passes"], "b": ["Budget passes"]}
        server.SOURCES = [(sid, sid.upper(), lambda sid=sid: [{"title": t, "url": f"https://{sid}.example/{i}", "value": 10 - i}
                                                            for i, t in enumerate(feeds[sid])]) for sid in "ab"]
        server.poll_once(now=1000)
        feeds.update(a=[same, "Budget passes"], b=[same])
        self.assertIsNone(self.word(server.poll_once(now=1060), "ash"))

    def test_a_word_kept_by_a_dropped_headline_survives_a_restart(self):
        self.titles = ["Ash cloud grows", "Ash closes airports"]
        server.poll_once(now=1000)
        self.titles = ["Ash cloud grows", "Budget passes"]
        server.poll_once(now=1060)
        memory.seen, server._window = None, server.Window()      # a restart: memory is read back from disk and log
        memory.reset_stories()
        server.backfill()   # as at startup: the log goes into the fact store first
        server.seed_stories(now=1180)
        self.assertIsNotNone(self.word(server.poll_once(now=1180), "ash"))

    def test_a_headline_back_in_its_feed_counts_as_live_again(self):
        self.titles = ["Ash cloud grows", "Ash closes airports"]
        server.poll_once(now=1000)
        self.titles = ["Ash cloud grows", "Budget passes"]
        server.poll_once(now=1060)
        self.titles = ["Ash closes airports", "Ash cloud grows"]    # back, and now on top
        ash = self.word(server.poll_once(now=1120 + server.WINDOW), "ash")
        self.assertEqual(ash, {"Ash closes airports": 1.0, "Ash cloud grows": 0.935})   # once each, at their live pulls

    def test_events_gate_words_and_version_the_rules(self):
        server._embedder = Fake(related=False)   # every headline its own event: no word repeats within one
        snap = server.poll_once(now=1000)
        self.assertEqual(snap["words"], [])
        server._embedder = Fake(related=True)
        snap = server.poll_once(now=1060)
        self.assertIn("volcano", {w["key"] for w in snap["words"]})
        self.assertEqual(memory.learned, server.rules_version())
        self.assertIn(server.embed.NAME, str(memory.learned))

    def test_rules_stay_plain_without_the_test(self):
        server.poll_once(now=1000)
        self.assertEqual(memory.learned, server.rules_version())
        self.assertNotIn(server.embed.NAME, memory.learned)
        self.assertTrue(all("event" not in s for s in server._snapshot["stories"]))

    def test_stories_carry_their_event(self):
        server._embedder = Fake(related=True, group=lambda t: "slow" if "sim" in t else "a")
        self.extra = True
        snap = server.poll_once(now=1000)
        self.assertEqual([s["event"] for s in snap["stories"]], [1, 1, 1])   # the cluster's persistent event

    def test_a_word_counts_only_the_events_it_repeats_in(self):
        # "a" has three volcano headlines in one event; the slow source's lone volcano item is another event, so it adds nothing
        server._embedder = Fake(related=True, group=lambda t: "slow" if "sim" in t else "a")
        self.extra = True
        w = {w["key"]: w for w in server.poll_once(now=1000)["words"]}["volcano"]
        self.assertEqual(w["sources"], ["a"])
        self.assertEqual(len(w["items"]), 3)

    def test_events_are_grouped_on_each_headline_with_its_description(self):
        fake = server._embedder = Fake(related=True)
        self.desc = {"Volcano erupts": "Lava reached the coast overnight."}
        snap = server.poll_once(now=1000)
        self.assertEqual(sorted(fake.given), ["Volcano ash spreads", "Volcano erupts. Lava reached the coast overnight.",
                                              "volcano-sim — Volcano simulator"])
        self.assertEqual([s["event"] for s in snap["stories"]], [1, 1, 1])
        self.assertTrue(all("desc" not in s for s in snap["stories"]))   # the page is not sent descriptions


    def test_events_keep_their_ids_across_a_restart(self):
        server._embedder = Fake(related=True)
        server.load_events(now=1000)
        first = {s["url"]: s["event"] for s in server.poll_once(now=1000)["stories"]}
        close_store()
        server._window = server.Window()   # a restart: nothing in memory
        server.load_events(now=1300)
        again = {s["url"]: s["event"] for s in server.poll_once(now=1300)["stories"]}
        self.assertEqual(again, {u: first[u] for u in again})   # the slow source isn't due again yet
        self.assertEqual(len(again), 2)
        self.assertEqual(server._open_store().db.execute("SELECT id, last FROM events").fetchall(), [(1, 1300)])

    def test_a_failing_store_never_stops_the_cloud_and_events_are_saved_later(self):
        server._embedder = Fake(related=True)
        server.load_events(now=1000)
        with mock.patch.object(server.tracker, "save", side_effect=sqlite3.OperationalError("disk I/O error")):
            snap = server.poll_once(now=1000)
        self.assertTrue(snap["words"])
        server.poll_once(now=1060)
        self.assertEqual(server._open_store().db.execute("SELECT COUNT(*) FROM event_members").fetchone()[0], 3)

    def test_each_events_score_is_stored_with_it(self):
        server._embedder = Fake(related=True)
        server.load_events(now=1000)
        server.poll_once(now=1000)
        server.poll_once(now=1060)   # within SCORE_EVERY: not stored again
        rows = server._open_store().db.execute("SELECT event, t, heads, sources, surge FROM event_scores").fetchall()
        self.assertEqual(rows, [(1, 1000, 3, 2, 0.0)])   # the first event of a fresh start is the baseline

    def test_each_events_signature_is_stored_as_it_changes(self):
        server._embedder = Fake(related=True)
        server.load_events(now=1000)
        snap = server.poll_once(now=1000)
        rows = server._open_store().db.execute("SELECT event, t, signature FROM event_signatures").fetchall()
        self.assertEqual([(k, t) for k, t, _ in rows], [(1, 1000)])
        self.assertEqual(json.loads(rows[0][2]), snap["events"][0]["signature"])

    def test_the_snapshot_lists_the_events_behind_the_cloud_with_signatures(self):
        server._embedder = Fake(related=True)
        snap = server.poll_once(now=1000)
        (ev,) = snap["events"]
        self.assertEqual(ev["id"], snap["stories"][0]["event"])
        self.assertIn("Volcano", ev["signature"])
        self.assertEqual((ev["headlines"], ev["sources"]), (3, 2))
        self.assertEqual((ev["recent"], ev["fresh"]), (0.0, 0.0))   # a fresh start is the baseline: not moving

    def test_without_events_the_list_is_empty(self):
        self.assertEqual(server.poll_once(now=1000)["events"], [])

    def test_a_failing_list_never_stops_the_cloud(self):
        server._embedder = Fake(related=True)
        with mock.patch.object(server.signature, "signature", side_effect=ValueError("boom")):
            snap = server.poll_once(now=1000)
        self.assertEqual(snap["events"], [])
        self.assertTrue(snap["words"])

    def test_without_a_loaded_tracker_nothing_is_saved(self):
        server._embedder = Fake(related=True)
        server.poll_once(now=1000)
        self.assertEqual(server._open_store().db.execute(
            "SELECT COUNT(*) FROM sqlite_master WHERE name = 'events'").fetchone()[0], 0)


class Window(unittest.TestCase):
    def test_a_slow_sources_headlines_stay_live_between_its_polls(self):
        w = server.Window()
        w.add("slow", items("volcano-sim — Volcano simulator"), 1000)
        w.add("a", items("Volcano erupts"), 1000)
        with mock.patch.object(server, "EVERY", {"slow": 600}):
            feeds, pull, live = w.headlines(1000 + 600)                # the slow source's next poll is only now due
        self.assertEqual(list(live), ["slow"])                         # "a" has missed polls: its headline fades
        self.assertEqual(pull[id(feeds["slow"][0])], 1.0)
        self.assertAlmostEqual(pull[id(feeds["a"][0])], 1 - 600 / server.WINDOW)


class Replay(unittest.TestCase):
    """After a deploy with new rules, usual levels are relearned from the raw log instead of restarting at today."""
    NOW = 1794528000

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        memory.SEEN_FILE = os.path.join(self.dir.name, "seen.json")
        server.RAW_DIR = os.path.join(self.dir.name, "raw")
        server.DB_FILE, server._store = os.path.join(self.dir.name, "snapshot.db"), None
        server.BODIES_DIR = os.path.join(self.dir.name, "bodies")
        server.SNAPSHOT_FILE = os.path.join(self.dir.name, "snapshot.json")
        self.addCleanup(close_store)
        memory.seen, memory.learned, memory.last_batch, server._feeds, server._embedder = None, None, 0, {}, None
        memory.reset_stories()
        server._window = server.Window()
        server.rawlog._hour.clear()
        self._sources = server.SOURCES
        # live: volcano is in two sources, so it scores 1.5x what it did when only "a" carried it
        server.SOURCES = [("a", "A", lambda: items("Volcano erupts", "Volcano ash spreads")),
                          ("slow", "Slow", lambda: items("volcano-sim — Volcano simulator"))]
        with open(memory.SEEN_FILE, "w") as f:   # learned under rules that no longer apply
            json.dump({"rules": "old", "words": {"volcano": [0, self.NOW - 60_000, 9.9]}}, f)

    def tearDown(self):
        server.SOURCES = self._sources
        self.dir.cleanup()

    def log_history(self, days=2):
        for t in range(self.NOW - days * 86400, self.NOW, 60):   # two days of "a" alone
            server.rawlog.append(server.RAW_DIR, t, "a", items("Volcano erupts", "Volcano ash spreads"))
        server.backfill()   # as at startup: the log goes into the fact store first

    def rise_now(self):
        return {w["key"]: w for w in server.poll_once(now=self.NOW)["words"]}["volcano"]["rise"]

    def test_new_rules_relearn_from_the_log_so_a_rise_still_shows(self):
        self.log_history()
        self.assertGreater(server.replay(now=self.NOW), server.REPLAY_SPAN // server.REPLAY_STEP - 2)
        self.assertGreater(self.rise_now(), 1.2)

    def test_without_a_log_new_rules_restart_levels_as_before(self):
        self.assertEqual(server.replay(now=self.NOW), 0)
        self.assertEqual(self.rise_now(), 1.0)

    def test_unchanged_rules_skip_the_replay(self):
        self.log_history()
        with open(memory.SEEN_FILE, "w") as f:
            json.dump({"rules": server.rules_version(), "words": {"volcano": [0, self.NOW - 60_000, 2.0]}}, f)
        self.assertEqual(server.replay(now=self.NOW), 0)

    def test_headlines_are_seeded_from_the_log_so_a_restart_keeps_what_is_new(self):
        log = server.rawlog.append
        log(server.RAW_DIR, self.NOW - 5400, "a", items("Volcano erupts"))                          # baseline fetch
        log(server.RAW_DIR, self.NOW - 600, "a", items("Volcano erupts", "Volcano ash spreads"))     # ash arrives
        server.backfill()   # as at startup: the log goes into the fact store first
        server.seed_stories(now=self.NOW)
        new = {s["title"]: s["new"] for s in server.poll_once(now=self.NOW)["stories"]}
        self.assertFalse(new["Volcano erupts"])
        self.assertTrue(new["Volcano ash spreads"])
        # and their pull levels are learned from the log too: ash, which arrived 10 minutes ago, is still climbing
        self.assertEqual(len(memory.story_seen["https://example.com/Volcano-ash-spreads"]), 8)
        self.assertGreater(memory.story_seen["https://example.com/Volcano-ash-spreads"][6], 0.5)

    def test_a_restart_remembers_which_headlines_came_back(self):
        log = server.rawlog.append
        log(server.RAW_DIR, self.NOW - 7200, "a", items("Volcano erupts", "Volcano ash spreads"))
        log(server.RAW_DIR, self.NOW - 7140, "a", items("Volcano erupts"))                         # ash drops out
        log(server.RAW_DIR, self.NOW - 600, "a", items("Volcano erupts", "Volcano ash spreads"))   # and comes back
        server.backfill()   # as at startup: the log goes into the fact store first
        server.seed_stories(now=self.NOW)
        st = {s["title"]: s for s in server.poll_once(now=self.NOW)["stories"]}
        self.assertEqual(st["Volcano ash spreads"]["back"], self.NOW - 600)
        self.assertNotIn("back", st["Volcano erupts"])

    def test_a_restart_remembers_the_headlines_feeds_dropped(self):
        log = server.rawlog.append
        log(server.RAW_DIR, self.NOW - 600, "a", items("Ash cloud grows", "Ash closes airports"))
        log(server.RAW_DIR, self.NOW - 300, "a", items("Ash cloud grows", "Budget passes"))   # it rotates out
        with open(memory.SEEN_FILE, "w") as f:   # and "ash" was showing when the server stopped
            json.dump({"rules": server.rules_version(), "words": {"ash": [0, (self.NOW - 300) * 1000, 1.9, 1.9, 1.9]}}, f)
        server.backfill()   # as at startup: the log goes into the fact store first
        server.seed_stories(now=self.NOW)
        server.SOURCES = [("a", "A", lambda: items("Ash cloud grows", "Budget passes"))]
        ash = next(w for w in server.poll_once(now=self.NOW)["words"] if w["key"] == "ash")
        self.assertEqual(len(ash["items"]), 2)                     # still counted after the restart

    def test_replay_counts_dropped_headlines_too(self):
        # an hour with both ash headlines, then an hour with one: the cloud keeps "ash" while the dropped one fades
        for t in range(self.NOW - 7200, self.NOW, 60):
            heads = ("Ash cloud grows", "Ash closes airports") if t < self.NOW - 3600 else ("Ash cloud grows", "Budget passes")
            server.rawlog.append(server.RAW_DIR, t, "a", items(*heads))
        server.backfill()   # as at startup: the log goes into the fact store first
        server.replay(now=self.NOW)
        self.assertGreater(memory.seen["ash"][1], (self.NOW - 1800) * 1000)   # last in the cloud well after the drop

    def test_replay_keeps_first_seen_times_and_saves(self):
        self.log_history()
        server.backfill()   # as at startup: the log goes into the fact store first
        server.replay(now=self.NOW)
        with open(memory.SEEN_FILE) as f:
            stored = json.load(f)
        self.assertEqual(stored["rules"], server.rules_version())
        self.assertEqual(stored["words"]["volcano"][0], 0)


def fresh(test, sources):
    """A server with empty memory in a temporary folder, polling these sources; undone after the test."""
    d = tempfile.TemporaryDirectory()
    test.addCleanup(d.cleanup)
    real = memory.SEEN_FILE, server.RAW_DIR, server.SOURCES
    test.addCleanup(lambda: setattr(server, "SOURCES", real[2]))
    memory.SEEN_FILE, server.RAW_DIR, server.SOURCES = os.path.join(d.name, "seen.json"), os.path.join(d.name, "raw"), sources
    server.DB_FILE, server._store = os.path.join(d.name, "snapshot.db"), None
    server.BODIES_DIR = os.path.join(d.name, "bodies")
    server.SNAPSHOT_FILE = os.path.join(d.name, "snapshot.json")
    test.addCleanup(close_store)
    memory.seen, memory.learned, memory.last_batch, server._feeds, server._snapshot, server._embedder = None, None, 0, {}, None, None
    memory.reset_stories()
    server._window = server.Window()
    server.rawlog._hour.clear()
    return d.name


class Resilience(unittest.TestCase):
    """One failing source, a disk error, or a failed replay must never stop the poller."""

    def test_a_source_that_crashes_is_marked_and_the_rest_still_score(self):
        def broken():
            raise ValueError("bad JSON")
        fresh(self, [("a", "A", lambda: items("Volcano erupts", "Volcano ash spreads")), ("b", "B", broken)])
        snap = server.poll_once(now=1000)
        self.assertEqual(snap["sources"][1]["status"], "err")
        self.assertEqual(snap["sources"][1]["why"], "upstream failed: ValueError")
        self.assertIn("volcano", {w["key"] for w in snap["words"]})

    def test_a_disk_that_wont_take_the_log_or_the_memory_doesnt_stop_the_cloud(self):
        d = fresh(self, [("a", "A", lambda: items("Volcano erupts", "Volcano ash spreads"))])
        blocker = os.path.join(d, "file")
        open(blocker, "w").close()
        server.RAW_DIR = os.path.join(blocker, "raw")              # a folder inside a file: every write fails
        memory.SEEN_FILE = os.path.join(blocker, "seen.json")
        with mock.patch("builtins.print"):
            snap = server.poll_once(now=1000)
            snap = server.poll_once(now=1060)
        self.assertIn("volcano", {w["key"] for w in snap["words"]})
        self.assertEqual(memory.seen["volcano"][1], 1_060_000)  # the memory still works in-process

    def test_the_poll_loop_outlives_failed_seeding_replay_and_polls(self):
        class Stop(Exception):
            pass
        fresh(self, [])
        sleeps = []

        def sleep(s):
            sleeps.append(s)
            if len(sleeps) == 2:
                raise Stop

        def boom(*a, **k):
            raise RuntimeError("boom")
        with mock.patch.object(server, "backfill", boom), mock.patch.object(server, "seed_stories", boom), \
                mock.patch.object(server, "load_events", boom), mock.patch.object(server, "replay", boom), \
                mock.patch.object(server, "poll_once", boom), mock.patch.object(server.time, "sleep", sleep), \
                mock.patch("builtins.print") as said:
            with self.assertRaises(Stop):
                server.poll_forever()
        self.assertEqual(len(sleeps), 2)   # it kept polling after every failure
        out = " ".join(str(c.args[0]) for c in said.call_args_list)
        for what in ("backfill failed", "seeding headlines failed", "loading events failed", "replay failed", "poll failed"):
            self.assertIn(what, out)

    def test_a_restart_seeds_only_the_last_day(self):
        fresh(self, [])
        now = 200_000
        server._open_store().add(now - memory.STORY_FORGET - 60, "hn", "ok", items=v1("Old volcano"), schema=1)
        server._open_store().add(now - 600, "hn", "ok", items=v1("New volcano"), schema=1)
        with mock.patch.object(server, "logged", wraps=server.logged) as read:
            server.seed_stories(now=now)
        self.assertEqual(read.call_args.kwargs["since"], now - memory.STORY_FORGET)   # not the whole store
        self.assertEqual(sorted(it["title"] for its in server._window.headlines(now)[0].values() for it in its),
                         ["New volcano"])

    def test_polls_a_little_late_still_count_a_source_as_live(self):
        # real polls drift past the minute (60.00x s and more): a source fetched last poll must still bring words in
        fresh(self, [("a", "A", lambda: v1(*self.titles)), ("b", "B", lambda: v1("Quiet day"))])
        self.titles = ["Volcano erupts"]
        server.poll_once(now=1000)
        self.titles = ["Volcano erupts", "Volcano ash spreads"]
        snap = server.poll_once(now=1061.3)
        self.assertIn("volcano", {w["key"] for w in snap["words"]})
        _, _, live = server._window.headlines(1121.7)   # the next poll, a little late too, before a answers again
        self.assertIn("a", live)


class SavedCloud(unittest.TestCase):
    """Each poll's cloud is saved, and a restart serves it until its own first poll, so a deploy doesn't blank the page."""

    def setUp(self):
        fresh(self, [("a", "A", lambda: items("Volcano erupts", "Volcano ash spreads"))])

    def restart(self):
        server._snapshot = None   # a new process: nothing to serve until it loads one

    def test_a_restart_serves_the_last_cloud_marked_until_its_first_poll(self):
        snap = server.poll_once(now=1000)
        self.restart()
        self.assertTrue(server.load_snapshot(now=1030))
        self.assertTrue(server._snapshot.pop("restored"))
        self.assertEqual(server._snapshot, json.loads(json.dumps(snap)))
        server.poll_once(now=1060)   # the new run's own cloud replaces it, unmarked, and is saved in turn
        self.assertNotIn("restored", server._snapshot)
        with open(server.SNAPSHOT_FILE) as f:
            self.assertEqual(json.load(f)["updated"], 1_060_000)

    def test_a_cloud_older_than_the_window_is_not_served(self):
        server.poll_once(now=1000)
        self.restart()
        self.assertFalse(server.load_snapshot(now=1000 + server.RESTORE_MAX + 1))
        self.assertIsNone(server._snapshot)

    def test_without_a_saved_cloud_or_with_a_broken_one_it_warms_up_as_before(self):
        self.assertFalse(server.load_snapshot(now=1000))   # a first start
        for junk in ('{"updated": 10', "[1, 2]", '"cloud"', "null", '{"words": []}', '{"updated": "soon"}'):
            with open(server.SNAPSHOT_FILE, "w") as f:
                f.write(junk)
            self.assertFalse(server.load_snapshot(now=1000), junk)
        self.assertIsNone(server._snapshot)

    def test_a_save_cut_short_leaves_the_last_cloud_whole(self):
        server.poll_once(now=1000)
        with mock.patch("builtins.print") as said:
            server.save_snapshot({"updated": 1_060_000, "words": [object()]})   # fails part way through writing
        self.assertIn("saving the cloud failed", said.call_args.args[0])
        self.restart()
        self.assertTrue(server.load_snapshot(now=1060))
        self.assertEqual(server._snapshot["updated"], 1_000_000)

    def test_a_disk_that_wont_take_it_doesnt_stop_the_cloud(self):
        d = os.path.dirname(server.SNAPSHOT_FILE)
        open(os.path.join(d, "file"), "w").close()
        server.SNAPSHOT_FILE = os.path.join(d, "file", "snapshot.json")   # a folder inside a file: every write fails
        with mock.patch("builtins.print") as said:
            snap = server.poll_once(now=1000)
        self.assertIn("volcano", {w["key"] for w in snap["words"]})
        self.assertTrue(any("saving the cloud failed" in c.args[0] for c in said.call_args_list))

    def test_the_poller_loads_the_model_after_the_server_is_up(self):
        # start_polling() runs in its own thread once the server listens: the model, then the poll loop with it
        order = []
        self.addCleanup(setattr, server, "_embedder", None)
        with mock.patch.object(server.embed, "load", lambda: (order.append("model") or Fake(True), "")), \
                mock.patch.object(server, "poll_forever", lambda: order.append(("poll", server._embedder is not None))), \
                mock.patch("builtins.print"):
            server.start_polling()
        self.assertEqual(order, ["model", ("poll", True)])

    def test_a_model_that_fails_to_load_still_lets_polling_start(self):
        polled = []
        self.addCleanup(setattr, server, "_embedder", None)
        with mock.patch.object(server.embed, "load", side_effect=OSError("damaged model")), \
                mock.patch.object(server, "poll_forever", lambda: polled.append(server._embedder)), \
                mock.patch("builtins.print") as said:
            server.start_polling()
        self.assertEqual(polled, [None])   # polling without events, not a dead thread under the saved cloud
        self.assertIn("damaged model", " ".join(str(c.args[0]) for c in said.call_args_list))


class MixedLog(unittest.TestCase):
    """Raw-log lines from before item schema v1 and after it read back alike, so restarts and replays span both."""

    def test_old_and_v1_lines_seed_the_same_headline_memory_and_window(self):
        fresh(self, [])
        old = [{"title": "Volcano erupts - The Post", "url": "https://n.example/1", "meta": "The Post", "ts": 1000,
                "desc": "Lava reaches the coast"}]
        server.rawlog.append(server.RAW_DIR, 5000, "gnews", [{"title": "Volcano erupts", "url": "https://n.example/1",
                                                              "meta": "The Post", "ts": 1000, "desc": "Lava reaches the coast"}])
        server.rawlog.append(server.RAW_DIR, 5060, "gnews", [{"title": old[0]["title"], "url": "https://n.example/1",
                                                              "since": 1000, "about": "Lava reaches the coast",
                                                              "extra": {"publisher": "The Post"}}], v=server.schema.SCHEMA)
        server.backfill()
        got = [items for _, _, items in server.logged(0)]
        self.assertEqual(got[0], got[1])   # the same working item from either line
        self.assertEqual(got[1][0]["title"], "Volcano erupts")
        self.assertEqual((got[1][0]["ts"], got[1][0]["desc"], got[1][0]["meta"]), (1000, "Lava reaches the coast", "The Post"))
        server.backfill()   # as at startup: the log goes into the fact store first
        server.seed_stories(now=5100)
        self.assertIn("https://n.example/1", memory.story_seen)

    def test_the_poller_logs_facts_tagged_with_the_schema(self):
        fresh(self, [("gnews", "Google News", lambda: [{"title": "Volcano erupts - The Post", "url": "https://n.example/1",
                                                         "extra": {"publisher": "The Post"}}])])
        server.poll_once(now=1000)
        path = os.path.join(server.RAW_DIR, os.listdir(server.RAW_DIR)[0])
        with open(path) as f:
            line = json.loads(f.readline())
        self.assertEqual(line["v"], server.schema.SCHEMA)
        self.assertEqual(line["items"][0]["title"], "Volcano erupts - The Post")   # the fact, not the view


class FactStore(unittest.TestCase):
    """Every fetch the poller makes goes to the fact store as the fetcher returned it, failures included."""

    def test_each_poll_records_every_due_source_as_fetched(self):
        def broken():
            raise HTTPError("u", 500, "boom", {}, None)

        def locked():
            raise NotConfigured("Set KEY")
        heads = [{"title": "Volcano erupts - The Post", "url": "https://n.example/1", "extra": {"publisher": "The Post"}}]
        fresh(self, [("gnews", "Google News", lambda: heads), ("b", "B", broken), ("k", "K", locked)])
        server.poll_once(now=1000)
        rows = server._store.db.execute("SELECT t, source, status, error, schema FROM fetches ORDER BY id").fetchall()
        self.assertEqual(rows, [(1000, "gnews", "ok", None, server.schema.SCHEMA), (1000, "b", "err", "upstream HTTP 500", None),
                                (1000, "k", "setup", "Set KEY", None)])
        self.assertEqual(list(server._store.read()), [(1000, "gnews", heads, server.schema.SCHEMA)])   # the facts, not the view

    def test_a_store_that_fails_is_reported_and_retried_while_the_cloud_goes_on(self):
        d = fresh(self, [("a", "A", lambda: items("Volcano erupts", "Volcano ash spreads"))])
        real = server.DB_FILE
        blocker = os.path.join(d, "file")
        open(blocker, "w").close()
        server.DB_FILE = os.path.join(blocker, "snapshot.db")   # can't be created
        with mock.patch("builtins.print") as said:
            snap = server.poll_once(now=1000)
        self.assertIn("volcano", {w["key"] for w in snap["words"]})
        self.assertIn("fact store failed", said.call_args.args[0])
        server.DB_FILE = real                                   # the disk is back
        server.poll_once(now=1060)
        self.assertEqual([t for t, *_ in server._store.read()], [1060])

    def test_a_store_that_breaks_after_opening_is_reopened(self):
        fresh(self, [("a", "A", lambda: items("Volcano erupts", "Volcano ash spreads"))])
        server.poll_once(now=1000)
        broken = server._store
        with mock.patch.object(broken, "add", side_effect=server.store.sqlite3.OperationalError("disk I/O error")), \
                mock.patch("builtins.print"):
            server.poll_once(now=1060)
        server.poll_once(now=1120)
        self.assertIsNot(server._store, broken)
        self.assertEqual([t for t, *_ in server._store.read()], [1000, 1120])   # 1060 is lost, nothing after it


def v1(*titles):
    return [{"title": t, "url": "https://n.example/" + t.replace(" ", "-"), "value": 10 - i} for i, t in enumerate(titles)]


class Backfill(unittest.TestCase):
    """At startup the fact store takes in every raw-log fetch newer than what it has, always in time order."""

    def setUp(self):
        fresh(self, [])

    def log(self, t, sid, items, v=1):
        server.rawlog.append(server.RAW_DIR, t, sid, items, v=v)

    def stored(self):
        return [(t, sid, [it["title"] for it in items]) for t, sid, items, _ in server._store.read()]

    def test_an_empty_store_takes_the_whole_log_old_lines_included(self):
        self.log(1000, "gnews", [{"title": "Volcano erupts", "url": "https://n.example/1", "meta": "The Post",
                                  "ts": 900, "desc": "Lava"}], v=None)                     # before item schema v1
        self.log(1000, "hn", v1("Volcano erupts"))
        self.log(1060, "hn", v1("Volcano erupts"))
        self.assertEqual(server.backfill(), 3)
        got = list(server._store.read())
        self.assertEqual(got[0], (1000, "gnews", [{"title": "Volcano erupts", "url": "https://n.example/1", "since": 900,
                                                   "about": "Lava", "extra": {"publisher": "The Post"}}], 1))
        self.assertEqual([(t, s) for t, s, _, _ in got], [(1000, "gnews"), (1000, "hn"), (1060, "hn")])
        same = server._store.db.execute("SELECT same_as FROM fetches ORDER BY id").fetchall()
        self.assertEqual(same, [(None,), (None,), (2,)])   # the repeated list still points back
        self.assertEqual(server.backfill(), 0)              # and again: nothing new

    def test_a_backfill_cut_short_carries_on_where_it_stopped(self):
        for i in range(4):
            self.log(1000 + 60 * i, "hn", v1("Volcano erupts", f"Story {i}"))
        server._store = server.store.Store(server.DB_FILE)
        for t, sid, items in list(server.rawlog.read(server.RAW_DIR))[:2]:   # it stopped after two
            server._store.add(t, sid, "ok", items=items, schema=1)
        self.assertEqual(server.backfill(), 2)
        self.assertEqual([t for t, _, _ in self.stored()], [1000, 1060, 1120, 1180])

    def test_a_poll_cut_short_fills_in_its_other_sources(self):
        self.log(1000, "hn", v1("Volcano erupts"))
        self.log(1000, "gnews", v1("Volcano ash"))
        server._store = server.store.Store(server.DB_FILE)
        server._store.add(1000, "hn", "ok", items=v1("Volcano erupts"), schema=1)   # gnews never made it
        self.assertEqual(server.backfill(), 1)
        self.assertEqual(self.stored(), [(1000, "hn", ["Volcano erupts"]), (1000, "gnews", ["Volcano ash"])])

    def test_each_source_carries_on_from_its_own_latest_fetch(self):
        server._store = server.store.Store(server.DB_FILE)
        for t in (1000, 1060, 1120, 1180):
            self.log(t, "hn", v1("Volcano erupts"))
            server._store.add(t, "hn", "ok", items=v1("Volcano erupts"), schema=1)
        self.log(1000, "slow", v1("volcano-sim"))
        server._store.add(1000, "slow", "ok", items=v1("volcano-sim"), schema=1)
        self.log(1060, "slow", v1("volcano-sim", "lava-map"))    # a slower source's fetch the store missed
        self.assertEqual(server.backfill(), 1)
        self.assertEqual([f for f in self.stored() if f[1] == "slow"], [(1000, "slow", ["volcano-sim"]),
                                                                      (1060, "slow", ["volcano-sim", "lava-map"])])

    def test_a_retired_sources_last_fetch_doesnt_make_a_restart_read_the_whole_log(self):
        server.SOURCES = [("hn", "HN", lambda: v1("Volcano erupts"))]
        server._store = server.store.Store(server.DB_FILE)
        server._store.add(1000, "gh", "ok", items=v1("a/sim"), schema=1)        # retired since
        server._store.add(90000, "hn", "ok", items=v1("Volcano erupts"), schema=1)
        self.log(90060, "hn", v1("Volcano ash"))
        with mock.patch.object(server.rawlog, "read", wraps=server.rawlog.read) as read:
            self.assertEqual(server.backfill(), 1)
        self.assertEqual(read.call_args.kwargs["since"], 90000)

    def test_fetches_the_store_missed_while_the_log_kept_going_are_added(self):
        server.SOURCES = [("hn", "HN", lambda: v1("Volcano erupts", "Volcano ash"))]
        server.poll_once(now=1000)
        with mock.patch.object(server.store.Store, "add", side_effect=server.store.sqlite3.OperationalError("full")), \
                mock.patch("builtins.print"):
            server.poll_once(now=1060)
            server.poll_once(now=1120)
        close_store()                                       # a restart
        self.assertEqual(server.backfill(), 2)
        self.assertEqual([t for t, _, _ in self.stored()], [1000, 1060, 1120])

    def test_a_restart_after_live_polls_adds_nothing(self):
        # real poll times have microseconds; the raw log keeps milliseconds: the same fetch must not look newer
        server.SOURCES = [("hn", "HN", lambda: v1("Volcano erupts")), ("gnews", "GN", lambda: v1("Volcano ash"))]
        for t in (1794625223.4567, 1794625283.0004, 1794625343.9996):
            server.poll_once(now=t)
        close_store()
        self.assertEqual(server.backfill(), 0)
        self.assertEqual(len(self.stored()), 6)

    def test_rows_stored_to_the_microsecond_before_the_fix_still_match_the_log(self):
        self.log(1794625223.457, "hn", v1("Volcano erupts"))      # the log rounds up
        server._store = server.store.Store(server.DB_FILE)
        server._store.db.execute("INSERT INTO fetches (t, source, status) VALUES (1794625223.4567, 'hn', 'ok')")
        self.assertEqual(server.backfill(), 0)

    def test_nothing_in_the_log_nothing_added(self):
        self.assertEqual(server.backfill(), 0)
        self.assertEqual(self.stored(), [])


class ReadsTheStore(unittest.TestCase):
    """Restarts and replays read the fact store; the raw log is only the fallback."""

    def setUp(self):
        fresh(self, [])

    def test_restarts_seed_from_the_store_not_the_log(self):
        server._open_store().add(1000, "hn", "ok", items=v1("Only in the store"), schema=1)
        server.rawlog.append(server.RAW_DIR, 1000, "hn", v1("Only in the log"), v=1)
        server.seed_stories(now=1060)
        self.assertEqual(set(memory.story_seen), {"https://n.example/Only-in-the-store"})

    def test_failed_fetches_in_the_store_are_not_replayed(self):
        server._open_store().add(1000, "hn", "err", "upstream HTTP 500")
        server._open_store().add(1000, "gnews", "ok", items=v1("Volcano ash"), schema=1)
        self.assertEqual([sid for _, sid, _ in server.logged(0)], ["gnews"])

    def test_a_store_that_wont_open_falls_back_to_the_log(self):
        server.rawlog.append(server.RAW_DIR, 1000, "hn", v1("Only in the log"), v=1)
        with mock.patch.object(server.store, "Store", side_effect=server.store.sqlite3.OperationalError("locked")), \
                mock.patch("builtins.print") as said:
            got = [items[0]["title"] for _, _, items in server.logged(0)]
        self.assertEqual(got, ["Only in the log"])
        self.assertIn("reading the raw log", said.call_args.args[0])

    def test_a_retired_sources_facts_stay_stored_but_out_of_restarts_and_replays(self):
        server._open_store().add(1000, "gh", "ok", items=v1("spam-fork"), schema=1)
        server._open_store().add(1000, "hn", "ok", items=v1("Volcano erupts"), schema=1)
        server.rawlog.append(server.RAW_DIR, 1000, "gh", v1("spam-fork"), v=1)
        self.assertEqual([sid for _, sid, _ in server.logged(0)], ["hn"])
        self.assertEqual([sid for _, sid, _ in server.logged(0, raw_dir=server.RAW_DIR)], [])
        self.assertEqual(len(list(server._open_store().read(0))), 2)   # still stored

    def test_another_store_file_is_read_and_closed(self):
        other = os.path.join(os.path.dirname(server.DB_FILE), "copy.db")
        facts = server.store.Store(other)
        facts.add(1000, "hn", "ok", items=v1("From the copy"), schema=1)
        facts.close()
        with mock.patch.object(server.store.Store, "close", autospec=True, side_effect=server.store.Store.close) as closed:
            self.assertEqual([items[0]["title"] for _, _, items in server.logged(0, db=other)], ["From the copy"])
        self.assertEqual(closed.call_count, 1)
        self.assertIsNone(server._store)   # the server's own store was never touched


class RawResponses(unittest.TestCase):
    """Each fetch's raw responses go to the hourly bodies log, failures included, kept BODY_DAYS."""

    def setUp(self):
        def ok():
            sources.get(sources.Request("https://a.example/feed?key=sekrit"))
            return v1("Volcano erupts", "Volcano ash")

        def broken():
            sources.get(sources.Request("https://b.example/feed"))

        def locked():
            raise NotConfigured("Set KEY")

        def urlopen(req, timeout=None):
            if "b.example" in req.full_url:
                raise HTTPError(req.full_url, 502, "bad gateway", {}, None)
            return io.BytesIO(b'{"stories": 2}')
        fresh(self, [("a", "A", ok), ("b", "B", broken), ("k", "K", locked)])
        patcher = mock.patch.object(sources, "urlopen", urlopen)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_every_fetch_that_got_an_answer_keeps_it(self):
        server.poll_once(now=1000)
        got = {e["src"]: e for e in server.rawlog.lines(server.BODIES_DIR)}
        self.assertEqual(set(got), {"a", "b"})   # k never asked anything
        self.assertEqual(got["a"]["t"], 1000)
        self.assertEqual(got["a"]["responses"], [{"url": "https://a.example/feed?key=REDACTED", "status": 200,
                                                  "body": '{"stories": 2}'}])
        self.assertEqual(got["b"]["responses"], [{"url": "https://b.example/feed", "status": 502}])

    def test_responses_are_kept_two_weeks(self):
        server.poll_once(now=1000)
        server.poll_once(now=1000 + server.BODY_DAYS * 86400 + 7200)
        self.assertEqual({e["t"] for e in server.rawlog.lines(server.BODIES_DIR)}, {1000 + server.BODY_DAYS * 86400 + 7200})

    def test_a_disk_that_wont_take_them_doesnt_stop_the_cloud(self):
        d = os.path.dirname(server.BODIES_DIR)
        open(os.path.join(d, "file"), "w").close()
        server.BODIES_DIR = os.path.join(d, "file", "bodies")
        with mock.patch("builtins.print") as said:
            snap = server.poll_once(now=1000)
        self.assertIn("volcano", {w["key"] for w in snap["words"]})
        self.assertTrue(any("raw responses failed" in c.args[0] for c in said.call_args_list))


class Serving(unittest.TestCase):
    """The HTTP side: the cloud as JSON, index.html, and nothing else (the .py files must never leak)."""

    @classmethod
    def setUpClass(cls):
        from http.server import ThreadingHTTPServer
        import threading
        cls.cwd = os.getcwd()
        os.chdir(os.path.join(os.path.dirname(__file__), ".."))   # it serves index.html from where it runs
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), type("Quiet", (server.Handler,), {"log_message": lambda *a: None}))
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.httpd.server_address[1]}"
        import analytics
        cls.tmp = tempfile.TemporaryDirectory()   # the ?since= checks count as watching: never in the project's file
        server._analytics = analytics.Analytics(os.path.join(cls.tmp.name, "analytics.db"))

    @classmethod
    def tearDownClass(cls):
        server._analytics = None
        cls.tmp.cleanup()
        cls.httpd.shutdown()
        cls.httpd.server_close()
        os.chdir(cls.cwd)

    def get(self, path):
        from urllib.request import urlopen
        try:
            with urlopen(self.base + path) as r:
                return r.status, r.headers.get("Content-Type", ""), r.read()
        except HTTPError as e:
            return e.code, "", b""

    def test_the_cloud_is_json_once_warm(self):
        real = server._snapshot
        self.addCleanup(lambda: setattr(server, "_snapshot", real))
        server._snapshot = None
        self.assertEqual(self.get("/api/cloud")[0], 503)
        server._snapshot = {"updated": 1, "sources": [], "stories": [], "words": []}
        status, kind, body = self.get("/api/cloud?x=1")
        self.assertEqual((status, kind, json.loads(body)["updated"]), (200, "application/json", 1))

    def test_a_page_with_the_latest_cloud_gets_nothing_back(self):
        real = server._snapshot
        self.addCleanup(lambda: setattr(server, "_snapshot", real))
        server._snapshot = {"updated": 5000, "sources": [], "stories": [], "words": []}
        self.assertEqual(self.get("/api/cloud?since=5000")[:3:2], (204, b""))
        self.assertEqual(self.get("/api/cloud?since=4000")[0], 200)
        self.assertEqual(self.get("/api/cloud?since=junk")[0], 200)
        # a page holding a newer cloud than the server's (one a restart's saved copy missed) keeps it
        self.assertEqual(self.get("/api/cloud?since=6000")[0], 204)

    def test_the_check_answers_even_when_counting_it_fails(self):
        real = server._snapshot
        self.addCleanup(lambda: setattr(server, "_snapshot", real))
        server._snapshot = {"updated": 5000, "sources": [], "stories": [], "words": []}
        with mock.patch.object(server._analytics, "check", side_effect=sqlite3.OperationalError("database is locked")):
            self.assertEqual(self.get("/api/cloud?since=5000")[0], 204)
            self.assertEqual(self.get("/api/cloud?since=4000")[0], 200)

    def test_a_restarted_server_serves_the_last_cloud_at_once(self):
        real = server._snapshot
        self.addCleanup(lambda: setattr(server, "_snapshot", real))
        fresh(self, [("a", "A", lambda: items("Volcano erupts", "Volcano ash spreads"))])
        server.poll_once(now=time.time() - 60)   # the old run's last poll, saved
        server._snapshot = None                    # the new run, before its first poll
        self.assertEqual(self.get("/api/cloud")[0], 503)
        server.load_snapshot()
        status, _, body = self.get("/api/cloud")
        cloud = json.loads(body)
        self.assertEqual((status, cloud["restored"]), (200, True))
        self.assertIn("volcano", {w["key"] for w in cloud["words"]})
        # a page open since before the restart already has it: nothing to send
        self.assertEqual(self.get(f"/api/cloud?since={cloud['updated']}")[0], 204)

    def test_everything_is_checked_with_the_server_each_time(self):
        from urllib.request import urlopen
        for path in ("/", "/manifest.webmanifest"):
            with urlopen(self.base + path) as r:
                self.assertEqual(r.headers.get("Cache-Control"), "no-cache", path)

    def test_the_page_is_served_at_root_and_by_name(self):
        for path in ("/", "/index.html", "/?utm=1"):
            status, kind, body = self.get(path)
            self.assertEqual((status, kind), (200, "text/html"), path)
            self.assertIn(b"<html", body.lower())

    def test_the_app_manifest_and_icons_are_served(self):
        status, kind, body = self.get("/manifest.webmanifest?v=2")   # the page links it with a version, to get past old caches
        self.assertEqual((status, kind), (200, "application/manifest+json"))
        icons = [i["src"] for i in json.loads(body)["icons"]]
        for path in icons + ["/icon.svg", "/icons/apple-touch-icon-light.png", "/icons/apple-touch-icon-dark.png",
                             "/icons/icon-dark-192.png", "/icons/icon-dark-512.png"]:
            status, kind, _ = self.get(path)
            self.assertEqual(status, 200, path)
            self.assertIn(kind, ("image/png", "image/svg+xml"), path)

    def test_nothing_else_is_served(self):
        for path in ("/icons/make_icons.py", "/icons/", "/server.py", "/sources.py", "/seen.json", "/raw/", "/tests/test_poll.py", "/../server.py",
                     "/%2e%2e/server.py", "/index.html/../server.py", "/.git/config", "/Dockerfile"):
            self.assertEqual(self.get(path)[0], 404, path)


if __name__ == "__main__":
    unittest.main()

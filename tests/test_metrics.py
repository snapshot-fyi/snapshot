"""Phase 0 measurement: event carry-over, blink-outs, visibility, and the replay that feeds them.
Run: python3 -m unittest discover tests"""
import os, sys, tempfile, unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import memory, metrics, rawlog, server, store

T0 = 1794528000   # 2026-11-13T00:00 UTC


def frame(t, words=(), events=None):
    return t, {k: 1.0 for k in words} if not isinstance(words, dict) else words, \
        {e: frozenset(us) for e, us in (events or {}).items()}


class Events(unittest.TestCase):
    def test_a_story_that_keeps_its_id_and_headlines_is_continued_and_kept(self):
        m = metrics.event_stability([frame(0, events={0: "ab"}), frame(60, events={0: "ab"})])
        self.assertEqual((m["continued"], m["kept_id"], m["born"], m["ended"]), (1, 1, 0, 0))
        self.assertEqual(m["overlap"], 1.0)

    def test_the_same_story_under_a_new_id_counts_as_churn(self):
        m = metrics.event_stability([frame(0, events={0: "xy", 1: "abc"}), frame(60, events={0: "abd"})])
        self.assertEqual((m["continued"], m["kept_id"]), (1, 0))   # abc -> abd shares 2 of 4: same story, id 1 -> 0
        self.assertEqual(m["ended"], 1)                            # xy is gone

    def test_too_little_overlap_is_a_new_story(self):
        m = metrics.event_stability([frame(0, events={0: "abc"}), frame(60, events={0: "cde"})])
        self.assertEqual((m["continued"], m["born"], m["ended"]), (0, 1, 1))


class Blinks(unittest.TestCase):
    def test_a_word_back_within_the_hour_is_a_blink(self):
        m = metrics.blinkouts([frame(0, "ab"), frame(60, "b"), frame(120, "b"), frame(180, "ab")])
        self.assertEqual(m, {"blinks": 1, "exits": 1, "gone": 180})

    def test_a_word_back_after_the_hour_is_not(self):
        m = metrics.blinkouts([frame(0, "a"), frame(60, ""), frame(4000, "a")])
        self.assertEqual((m["blinks"], m["exits"]), (0, 1))


class Visibility(unittest.TestCase):
    def test_measures_unbroken_stretches_of_words_that_reach_the_top(self):
        fs = [frame(0, {}), frame(60, {"z": 1, "a": 5, "b": 0.1}), frame(660, {"z": 1, "a": 5, "b": 0.1}),
              frame(1260, {"z": 1, "b": 0.1}), frame(1320, {"z": 1})]
        m = metrics.visibility(fs, top=1)
        self.assertEqual((m["runs"], m["median"], m["short"]), (1, 600, 1.0))   # a: 60 to 660; b never ranked
        self.assertEqual(m["cut"], 1)   # z tops the cloud once a is gone, and is still showing when the span ends

    def test_stretches_cut_by_the_span_are_left_out(self):
        m = metrics.visibility([frame(0, {"a": 5}), frame(60, {"a": 5, "b": 1})], top=1)
        self.assertEqual((m["runs"], m["cut"]), (0, 1))


class Fake:
    """Every headline whose title starts with the same word is one event."""
    def events(self, texts):
        ids = {}
        return {t: ids.setdefault(t.split()[0], len(ids)) for t in dict.fromkeys(texts)}


def its(*titles):
    return [{"title": t, "url": "u/" + t, "meta": "", "value": 10 - i} for i, t in enumerate(titles)]


class Replay(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        rawlog._hour.clear()
        self._seen_file = memory.SEEN_FILE
        memory.SEEN_FILE = os.path.join(self.tmp.name, "seen.json")

    def tearDown(self):
        memory.SEEN_FILE = self._seen_file
        server._embedder = None
        self.tmp.cleanup()

    def log(self, t, sid, *titles):
        rawlog.append(self.tmp.name, t, sid, its(*titles))

    def test_one_frame_per_poll_with_its_words_and_events(self):
        for i in range(3):
            self.log(T0 + 60 * i, "hn", "Volcano erupts", "Volcano ash spreads", "Quiet day")
            self.log(T0 + 60 * i, "gnews", "Volcano lava", "Other news")
        real = server.events
        fs = list(metrics.frames(T0 + 60, T0 + 120, embedder=Fake(), raw_dir=self.tmp.name))
        self.assertEqual([t for t, _, _ in fs], [T0 + 60, T0 + 120])   # from `since`, with the window filled before it
        _, words, events = fs[0]
        self.assertIn("volcano", words)
        self.assertEqual(list(events.values()), [frozenset({"u/Volcano erupts", "u/Volcano ash spreads", "u/Volcano lava"})])
        self.assertFalse(os.path.exists(memory.SEEN_FILE))                # a replay writes nothing
        self.assertIs(server.events, real)                                # and puts the server's grouping back

    def test_step_skips_polls(self):
        for i in range(6):
            self.log(T0 + 60 * i, "hn", "Volcano erupts", "Volcano ash spreads")
        fs = list(metrics.frames(T0, T0 + 300, step=120, raw_dir=self.tmp.name))
        self.assertEqual([t - T0 for t, _, _ in fs], [0, 120, 240])

    def test_polls_a_little_under_a_minute_apart_are_all_scored(self):
        for i in range(4):   # real polls drift: 59.6s apart is still one a minute
            self.log(T0 + 59.6 * i, "hn", "Volcano erupts", "Volcano ash spreads")
        self.assertEqual(len(list(metrics.frames(T0, T0 + 300, raw_dir=self.tmp.name))), 4)

    def test_measure_reports_every_metric(self):
        for i in range(3):
            self.log(T0 + 60 * i, "hn", "Volcano erupts", "Volcano ash spreads")
        m = metrics.measure(metrics.frames(T0, T0 + 120, embedder=Fake(), raw_dir=self.tmp.name))
        self.assertEqual(m["frames"], 3)
        self.assertEqual(m["id_churn"], 0.0)   # the fake keeps ids steady
        self.assertIsNone(m["title_churn"])
        self.assertIn("visible", metrics.text(m, "rules"))
        self.assertEqual(metrics.latest(self.tmp.name), T0 + 120)


class Command(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        rawlog._hour.clear()
        self._seen_file = memory.SEEN_FILE
        memory.SEEN_FILE = os.path.join(self.tmp.name, "seen.json")

    def tearDown(self):
        memory.SEEN_FILE = self._seen_file
        self.tmp.cleanup()

    def run_main(self, *args):
        import contextlib, io, json
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            metrics.main(["--raw", self.tmp.name, "--no-embed", *args])
        return out.getvalue()

    def test_prints_a_report_or_json_for_the_logs_last_hours(self):
        import json
        for i in range(5):
            rawlog.append(self.tmp.name, T0 + 60 * i, "hn", its("Volcano erupts", "Volcano ash spreads"), v=1)
        self.assertIn("blinks", self.run_main("--hours", "1"))
        m = json.loads(self.run_main("--hours", "1", "--json"))
        self.assertEqual((m["frames"], m["to"]), (5, T0 + 240))
        self.assertIn("rules", m)

    def test_an_empty_log_says_so(self):
        with self.assertRaises(SystemExit) as e:
            self.run_main()
        self.assertIn("nothing to replay", str(e.exception))
        self.assertIsNone(metrics.latest(self.tmp.name))

class FromTheStore(unittest.TestCase):
    """Replays read the fact store by default, and give the same frames as the raw log the store was filled from."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        rawlog._hour.clear()
        self._seen_file = memory.SEEN_FILE
        memory.SEEN_FILE = os.path.join(self.tmp.name, "seen.json")
        self.raw, self.db = os.path.join(self.tmp.name, "raw"), os.path.join(self.tmp.name, "snapshot.db")
        facts = store.Store(self.db)
        for i in range(5):
            heads = its("Volcano erupts", "Volcano ash spreads", *(["Volcano lava"] if i > 2 else []))
            rawlog.append(self.raw, T0 + 60.4567 * i, "hn", heads, v=1)
            facts.add(T0 + 60.4567 * i, "hn", "ok", items=heads, schema=1)
            facts.add(T0 + 60.4567 * i, "x", "setup", "Set X_BEARER_TOKEN")   # failures are not replayed
        facts.close()

    def tearDown(self):
        memory.SEEN_FILE = self._seen_file
        self.tmp.cleanup()

    def test_the_store_replays_exactly_as_the_raw_log(self):
        until = metrics.latest(db=self.db)
        self.assertEqual(until, metrics.latest(self.raw))
        a = list(metrics.frames(T0, until, embedder=Fake(), db=self.db))
        b = list(metrics.frames(T0, until, embedder=Fake(), raw_dir=self.raw))
        self.assertEqual(len(a), 5)
        self.assertEqual(a, b)

    def test_the_command_replays_the_store_unless_given_a_raw_log(self):
        import contextlib, io, json
        def run(*args):
            out = io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
                metrics.main(["--no-embed", "--json", *args])
            return json.loads(out.getvalue())
        self.assertEqual(run("--db", self.db)["frames"], 5)
        self.assertEqual({k: v for k, v in run("--db", self.db).items()}, run("--raw", self.raw))
        with self.assertRaises(SystemExit) as e:
            run("--db", os.path.join(self.tmp.name, "missing.db"))
        self.assertIn("no fact store", str(e.exception))
        self.assertFalse(os.path.exists(os.path.join(self.tmp.name, "missing.db")))   # not created by asking


if __name__ == "__main__":
    unittest.main()

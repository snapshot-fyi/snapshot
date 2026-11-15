"""A fixed replay: 90 minutes of production's facts (tests/fixtures/replay, 2026-11-15 14:19-15:49 UTC) run through
today's rules, its top words checked against a stored result. Any change that moves the cloud fails here, on purpose
or not; when it is on purpose (a tuned constant, a new rule), look at the diff and regenerate:

    .venv/bin/python tests/test_replay.py --regenerate

The first hour fills the window; the cloud is then checked every 10 minutes for 30 minutes. Without embeddings always;
with them (tests/fixtures/replay_expected_embed.json) when the model is present.
"""
import json, os, sys, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
import embed, memory, metrics, server

LOG = os.path.join(HERE, "fixtures", "replay")
START = 1794752440.0          # just before the fixture's first poll
SINCE, UNTIL = START + server.WINDOW, START + server.WINDOW + 30 * 60
CHECK_EVERY, TOP = 600, 15


def expected_file(embedded):
    return os.path.join(HERE, "fixtures", "replay_expected_embed.json" if embedded else "replay_expected.json")


def run(embedder=None):
    """The top words, every CHECK_EVERY seconds: {minutes in: [[key, score, surge, fresh], ...]}. The server's memory
    is this run's own and put back afterwards."""
    keep = memory.seen, memory.learned, memory.last_batch, server._embedder
    out, last = {}, None
    try:
        for t, _, words, _ in metrics.polls(SINCE, UNTIL, embedder=embedder, raw_dir=LOG):
            if last is None or t - last >= CHECK_EVERY - 5:
                out[str(round((t - SINCE) / 60))] = [[w["key"], round(w["score"], 3), round(w["surge"], 3),
                                                      round(w["fresh"], 3)] for w in words[:TOP]]
                last = t
    finally:
        memory.seen, memory.learned, memory.last_batch, server._embedder = keep
    return out


class Replay(unittest.TestCase):
    def check(self, embedder):
        with open(expected_file(embedder is not None)) as f:
            want = json.load(f)
        got = run(embedder)
        self.assertEqual(list(got), list(want), "checked at different minutes")
        for minute in want:
            with self.subTest(minute=minute):
                self.assertEqual([w[0] for w in got[minute]], [w[0] for w in want[minute]], "top words changed")
                self.assertEqual(got[minute], want[minute], "scores changed")

    def test_the_cloud_without_embeddings_is_unchanged(self):
        self.check(None)

    def test_the_cloud_with_embeddings_is_unchanged(self):
        emb, why = embed.load()
        if not emb:
            self.skipTest(why)
        self.check(emb)


if __name__ == "__main__":
    if sys.argv[1:] == ["--regenerate"]:
        emb, why = embed.load()
        for e in (None, emb) if emb else (None,):
            with open(expected_file(e is not None), "w") as f:
                json.dump(run(e), f, indent=1)
                f.write("\n")
            print("wrote", expected_file(e is not None))
        if not emb:
            print("embeddings off:", why)
    else:
        unittest.main()

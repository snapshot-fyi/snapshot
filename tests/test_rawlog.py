"""The raw log: append, hourly compression, pruning, reading back in order. Run: python3 -m unittest discover tests"""
import os, sys, tempfile, unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import rawlog

H = 3600
T0 = 1794528000   # 2026-11-13T00:00 UTC


def its(title):
    return [{"title": title, "url": "https://example.com", "meta": "", "value": 3}]


class RawLog(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = self.tmp.name
        rawlog._hour.clear()

    def tearDown(self):
        self.tmp.cleanup()

    def files(self):
        return sorted(os.listdir(self.dir))

    def test_reads_back_what_was_written_in_order(self):
        rawlog.append(self.dir, T0, "hn", its("Volcano erupts"))
        rawlog.append(self.dir, T0 + 60, "wiki", its("Volcano"))
        self.assertEqual(list(rawlog.read(self.dir)), [(T0, "hn", its("Volcano erupts")), (T0 + 60, "wiki", its("Volcano"))])

    def test_finished_hours_are_compressed_and_still_readable(self):
        rawlog.append(self.dir, T0, "hn", its("a"))
        rawlog.append(self.dir, T0 + H, "hn", its("b"))
        self.assertEqual(self.files(), ["2026-11-13T00.jsonl.xz", "2026-11-13T01.jsonl"])
        self.assertEqual([e[2][0]["title"] for e in rawlog.read(self.dir)], ["a", "b"])

    def test_since_skips_older_fetches(self):
        for i in range(3):
            rawlog.append(self.dir, T0 + i * H, "hn", its(str(i)))
        self.assertEqual([e[2][0]["title"] for e in rawlog.read(self.dir, since=T0 + H)], ["1", "2"])

    def test_since_skips_older_fetches_within_its_hour_too(self):
        for m in range(3):
            rawlog.append(self.dir, T0 + m * 600, "hn", its(str(m)))
        self.assertEqual([e[2][0]["title"] for e in rawlog.read(self.dir, since=T0 + 600)], ["1", "2"])

    def test_old_hours_are_dropped(self):
        rawlog.append(self.dir, T0, "hn", its("old"))
        rawlog.append(self.dir, T0 + (rawlog.KEEP_DAYS + 1) * 86400, "hn", its("new"))
        self.assertEqual([e[2][0]["title"] for e in rawlog.read(self.dir)], ["new"])

    def test_a_line_cut_short_by_a_crash_is_skipped(self):
        rawlog.append(self.dir, T0, "hn", its("a"))
        with open(os.path.join(self.dir, "2026-11-13T00.jsonl"), "a") as f:
            f.write('{"t": 1794528060, "src": "hn", "ite')
        self.assertEqual(len(list(rawlog.read(self.dir))), 1)

    def test_a_line_cut_mid_letter_is_skipped_and_the_next_fetch_kept(self):
        rawlog.append(self.dir, T0, "hn", its("Volcano — erupts"))
        line = '{"t": 1794528060, "src": "hn", "items": [{"title": "Ash — spreads"'.encode()
        with open(os.path.join(self.dir, "2026-11-13T00.jsonl"), "ab") as f:
            f.write(line[:line.index("—".encode()) + 1])   # a crash in the middle of the dash's three bytes
        rawlog.append(self.dir, T0 + 120, "hn", its("Lava"))   # after the restart: its own line, not glued on
        self.assertEqual([e[2][0]["title"] for e in rawlog.read(self.dir)], ["Volcano — erupts", "Lava"])

    def test_a_compressed_hour_cut_short_gives_what_it_has(self):
        for i in range(50):
            rawlog.append(self.dir, T0 + i, "hn", its(f"Story {i} " + "x" * 200))
        rawlog.append(self.dir, T0 + H, "hn", its("next hour"))   # compresses the first
        path = os.path.join(self.dir, "2026-11-13T00.jsonl.xz")
        with open(path, "rb") as f:
            data = f.read()
        with open(path, "wb") as f:
            f.write(data[: len(data) * 2 // 3])   # a damaged copy, say from a download cut short
        with mock.patch("builtins.print"):
            got = [e[2][0]["title"] for e in rawlog.read(self.dir)]
        self.assertEqual(got[-1], "next hour")   # the later hours still read

    def test_a_half_finished_compression_reads_each_hour_once(self):
        rawlog.append(self.dir, T0, "hn", its("a"))
        rawlog.append(self.dir, T0 + H, "hn", its("b"))
        with open(os.path.join(self.dir, "2026-11-13T00.jsonl"), "w") as f:   # the plain copy a crash left behind
            f.write('{"t": 1794528000, "src": "hn", "items": []}\n')
        self.assertEqual([e[2][0]["title"] for e in rawlog.read(self.dir)], ["a", "b"])


    def test_lines_carry_their_schema_and_upgrade_sees_it(self):
        rawlog.append(self.dir, T0, "hn", its("Old line"))
        rawlog.append(self.dir, T0 + 60, "hn", its("New line"), v=1)
        seen = []
        list(rawlog.read(self.dir, upgrade=lambda src, items, v: seen.append((src, items[0]["title"], v)) or items))
        self.assertEqual(seen, [("hn", "Old line", None), ("hn", "New line", 1)])
        self.assertEqual([items for _, _, items in rawlog.read(self.dir)], [its("Old line"), its("New line")])   # raw without one

    def test_any_hourly_log_can_be_written_with_its_own_retention(self):
        rawlog.write(self.dir, T0, {"src": "hn", "responses": [{"url": "u", "status": 200, "body": "{}"}]}, keep_days=14)
        rawlog.write(self.dir, T0 + 15 * 86400, {"src": "hn", "responses": []}, keep_days=14)
        self.assertEqual([e["t"] for e in rawlog.lines(self.dir)], [T0 + 15 * 86400])   # the first hour is past 14 days
        rawlog.write(self.dir, T0 + 15 * 86400 + 3600, {"src": "gh", "responses": []}, keep_days=14)
        self.assertEqual([f[-3:] for f in self.files()], [".xz", "onl"])                # finished hours compressed

if __name__ == "__main__":
    unittest.main()

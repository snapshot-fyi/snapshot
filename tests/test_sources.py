"""Source helpers that don't touch the network: publish-time parsing. Run: python3 -m unittest discover tests"""
import os, sys, unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import sources

T = 1794585000   # 2026-11-13T15:50:00Z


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

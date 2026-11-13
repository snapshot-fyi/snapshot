"""The optional relatedness test: it loads only when its model and libraries are there. Run: python3 -m unittest discover tests"""
import os, sys, tempfile, unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import embed


class Load(unittest.TestCase):
    def test_missing_model_turns_the_test_off_with_a_reason(self):
        with tempfile.TemporaryDirectory() as d:
            related, why = embed.load(os.path.join(d, "nope"))
        self.assertIsNone(related)
        self.assertIn("--fetch", why)

    @unittest.skipUnless(os.path.isdir(embed.MODEL_DIR), "no model fetched (python3 embed.py --fetch)")
    def test_model_tells_related_headlines_from_chance_overlaps(self):
        related, why = embed.load()
        self.assertTrue(related, why)
        self.assertTrue(related("Jensen Huang resigns as Nvidia CEO", "Nvidia CEO Jensen Huang quits amid spy scandal"))
        self.assertFalse(related("CDC reports six measles deaths", "Films watched more than six times"))
        self.assertTrue(related("Same headline", "Same headline"))


if __name__ == "__main__":
    unittest.main()

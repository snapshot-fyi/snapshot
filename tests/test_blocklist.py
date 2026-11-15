"""Words never shown in the cloud. Run: python3 -m unittest discover tests"""
import os, sys, unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from blocklist import blocked, headline_blocked


class Blocklist(unittest.TestCase):
    def test_slurs_and_crude_words_are_hidden_in_any_form(self):
        for w in ["fuck", "Fucking", "SHITTY", "bullshit", "fags", "retarded", "f-bomb-fuck", "motherfuckers"]:
            self.assertTrue(blocked(w), w)

    def test_ordinary_words_that_start_the_same_are_shown(self):
        for w in ["cockpit", "coonhound", "Cumberland", "Dick", "Scunthorpe", "shiitake", "spice", "Spicer", "China",
                  "Dykstra", "bitcoin", "who"]:
            self.assertFalse(blocked(w), w)


class Headlines(unittest.TestCase):
    def test_a_headline_with_any_blocked_word_is_left_out(self):
        self.assertTrue(headline_blocked("Me irl: this fucking printer again"))
        self.assertTrue(headline_blocked("XNXX"))
        self.assertTrue(headline_blocked("Pornhub blocks another state over age checks"))
        self.assertFalse(headline_blocked("Scunthorpe United win in the cockpit of the league"))


if __name__ == "__main__":
    unittest.main()

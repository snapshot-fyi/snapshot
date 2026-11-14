"""Event signatures: words the headlines share, weighted by how rare they are among events, names kept whole, nothing
only one headline says (unless the headlines share almost nothing). Run: python3 -m unittest discover tests"""
import os, sys, unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import signature as sg

BAUERS = ["Jake Bauers signs with Red Sox on one-year deal",
          "Red Sox agree to deal with Jake Bauers",
          "Brewers 'unclear' on Jake Bauers future after Red Sox deal - MLB Trade Rumors"]
OTHER = {2: ["Red Sox trade for a reliever", "Red Sox front office meets"],
         3: ["Brewers announce new deal for stadium", "Stadium deal approved"],
         4: ["Stock market rallies on Friday", "Stocks rally again"]}


def background(*extra):
    events = {1: BAUERS, **OTHER}
    for i, heads in enumerate(extra):
        events[10 + i] = heads
    return sg.background(events), len(events)


class Words(unittest.TestCase):
    def test_publisher_tails_and_possessives_go(self):
        self.assertEqual(sg.strip("Microsoft outage hits schools | TechCrunch"), "Microsoft outage hits schools")
        self.assertEqual(sg.strip("Brewers unclear on Bauers - MLB Trade Rumors"), "Brewers unclear on Bauers")
        self.assertEqual([w for _, w in sg.words("Wake Forest’s win: Huang's exit")], ["Wake", "Forest", "win", "Huang", "exit"])

    def test_everyday_words_and_short_numbers_drop(self):
        self.assertEqual([n for n, _ in sg.words("The latest: what we know about UFC 334 in 2 days")],
                         ["know", "ufc", "334", "day"])

    def test_plurals_meet(self):
        self.assertEqual(sg.stem("outages"), sg.stem("outage"))
        self.assertEqual(sg.stem("Huang’s"), "huang")
        self.assertEqual(sg.stem("press"), "press")


class Signature(unittest.TestCase):
    def test_names_stay_whole_and_rare_words_lead(self):
        df, n = background()
        sig = sg.signature(BAUERS, df, n)
        self.assertIn("Jake Bauers", sig)
        self.assertIn("Red Sox", sig)
        self.assertLess(sig.index("Jake Bauers"), sig.index("Red Sox"))   # in the order the headlines use them

    def test_only_shared_words_show(self):
        df, n = background()
        self.assertNotIn("one-year", " ".join(sg.signature(BAUERS, df, n)))   # one headline says it

    def test_at_most_show_words(self):
        heads = ["Alpha Beta Gamma Delta Epsilon Zeta Eta Theta"] * 3
        df, n = background(heads)
        self.assertLessEqual(sum(len(t.split()) for t in sg.signature(heads, df, n)), sg.SHOW)

    def test_headlines_that_share_little_still_get_words(self):
        heads = ["Peltola extends lead in Alaska", "New ballots counted for Senator race"]
        df, n = background(heads)
        self.assertGreaterEqual(len(sg.signature(heads, df, n)), 2)

    def test_no_headlines_no_words(self):
        self.assertEqual(sg.signature([], {}, 0), [])


if __name__ == "__main__":
    unittest.main()

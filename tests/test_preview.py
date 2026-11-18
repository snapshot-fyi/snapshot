"""The link preview: its picture, and how the page and server hand it out. Run: python3 -m unittest discover tests"""
import io, math, os, sys, threading, unittest
from http.server import ThreadingHTTPServer
from unittest import mock
from urllib.request import urlopen

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import preview, server

SNAP = {"updated": 1794775000000, "sources": [], "stories": [], "events": [],
        "words": [{"key": k, "label": k.title(), "score": 10 - i, "surge": 5 - i * 0.4, "recent": i / 10,
                   "fresh": 1.0 if i == 0 else 0.0, "sources": [], "items": []}
                  for i, k in enumerate(["ground", "stop", "newark", "flights", "faa", "delays", "airports", "duffy"])]}


@unittest.skipIf(preview.Image is None, "needs Pillow")
class Picture(unittest.TestCase):
    def test_a_cloud_becomes_a_1200_by_630_png(self):
        from PIL import Image
        png = preview.render(SNAP)
        im = Image.open(io.BytesIO(png))
        self.assertEqual((im.format, im.size), ("PNG", (1200, 630)))
        self.assertEqual(im.getpixel((5, 5)), preview.BG)

    def test_the_biggest_mover_is_vermilion(self):
        self.assertEqual(preview._color(0.5, 1.0), preview.ACCENT)
        g = preview._color(1.0, 0.0)
        self.assertEqual(g[0], g[1])   # a plain gray otherwise

    def test_a_storys_later_words_step_back_and_a_name_leads_ties(self):
        stories = [{"event": 1}, {"event": 1}, {"event": 2}]
        words = [{"key": "disbands", "label": "disbands", "surge": 4, "items": [[0, 1], [1, 1]]},
                 {"key": "nypd", "label": "NYPD", "surge": 4, "items": [[0, 1], [1, 1]]},
                 {"key": "unit", "label": "unit", "surge": 3, "items": [[0, 1]]},
                 {"key": "tariff", "label": "Tariff", "surge": 2, "items": [[2, 1]]}]
        back = preview.steps(words, stories)
        self.assertEqual(back["nypd"], 0)                        # the capitalised word leads the tie
        self.assertAlmostEqual(back["disbands"], 1 - 0.72)
        self.assertAlmostEqual(back["unit"], 1 - 0.72 ** 2)
        self.assertEqual(back["tariff"], 0)                      # another story: its own lead

    def test_steps_stop_at_30_percent_cap_a_group_at_15_and_fade_later_stories_as_the_page_does(self):
        stories = [{"event": e} for e in range(1, 7)]
        words = [{"key": f"w{i}", "label": f"w{i}", "surge": 10 - i / 2, "items": [[0, 1]]} for i in range(16)]
        words += [{"key": f"e{e}", "label": f"e{e}", "surge": 2 - e / 10, "items": [[e - 1, 1]]} for e in range(2, 7)]
        back = preview.steps(words, stories)
        self.assertAlmostEqual(back["w4"], 0.7)                  # 0.72 ** 4 is under 30%: no further back than that
        self.assertAlmostEqual(back["w14"], 0.7)
        self.assertEqual(back["w15"], 0)                         # its 16th word starts another group, with its own lead
        self.assertEqual(back["e2"], 0)                          # the leads of the first four groups stand out in full
        self.assertAlmostEqual(back["e4"], 1 - math.exp(-0.5))   # later ones step back, a third every two groups
        self.assertAlmostEqual(back["e6"], 0.7)

    def test_a_stepped_back_word_fades_toward_the_background_but_keeps_its_orange(self):
        self.assertEqual(preview._color(1.0, 0.0, 1.0), preview.BG)
        self.assertEqual(preview._color(1.0, 1.0, 0.7), preview.ACCENT)

    def test_nothing_to_draw(self):
        self.assertIsNone(preview.render(None))
        self.assertIsNone(preview.render({**SNAP, "words": []}))


class Serving(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), type("Quiet", (server.Handler,), {"log_message": lambda *a: None}))
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.httpd.server_port}"

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def setUp(self):
        server._preview.update(at=0.0, png=None)

    def test_the_page_links_a_fresh_picture(self):
        with mock.patch("time.time", return_value=1794775000.0):
            page = urlopen(self.base + "/").read().decode()
        self.assertIn('<meta property="og:image" content="https://snapshot.fyi/og.png?t=5982583">', page)
        self.assertIn('<meta name="twitter:card" content="summary_large_image">', page)

    @unittest.skipIf(preview.Image is None, "needs Pillow")
    def test_the_picture_is_served_and_redrawn_every_five_minutes(self):
        with mock.patch.object(server, "_snapshot", SNAP), mock.patch.object(preview, "render", wraps=preview.render) as r:
            res = urlopen(self.base + "/og.png?t=1")
            self.assertEqual(res.headers["Content-Type"], "image/png")
            self.assertTrue(res.read().startswith(b"\x89PNG"))
            server.preview_png(now=server._preview["at"] + 60)
            self.assertEqual(r.call_count, 1)
            server.preview_png(now=server._preview["at"] + server.PREVIEW_EVERY)
            self.assertEqual(r.call_count, 2)

    def test_a_failed_picture_never_breaks_the_page(self):
        with mock.patch.object(server, "_snapshot", SNAP), mock.patch.object(preview, "render", side_effect=OSError("no font")):
            with self.assertRaises(Exception) as e:
                urlopen(self.base + "/og.png")
            self.assertEqual(e.exception.code, 404)
            self.assertEqual(urlopen(self.base + "/").status, 200)


if __name__ == "__main__":
    unittest.main()

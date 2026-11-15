"""Cookie-free visit counting and the private stats page. Run: python3 -m unittest discover tests"""
import base64, json, os, sys, tempfile, threading, unittest
from http.server import ThreadingHTTPServer
from unittest import mock
from urllib.error import HTTPError
from urllib.request import Request, urlopen

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import analytics, server

DAY = 1794700800          # 2026-11-15 00:00 UTC
IP, UA = "203.0.113.7", "Mozilla/5.0 (Linux; Android 15) Chrome/157"


class Counting(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.path = os.path.join(self.dir.name, "a.db")
        self.a = analytics.Analytics(self.path)

    def rows(self):
        return self.a.db.execute("SELECT * FROM hits").fetchall()

    def test_a_visitor_is_one_id_a_day_and_another_the_next(self):
        v1 = self.a.visitor(IP, UA, DAY + 10)
        self.assertEqual(self.a.visitor(IP, UA, DAY + 80000), v1)
        self.assertNotEqual(self.a.visitor(IP, "Mozilla/5.0 Firefox", DAY + 10), v1)
        self.assertNotEqual(self.a.visitor(IP, UA, DAY + 86400 + 10), v1)
        self.assertEqual(self.a.db.execute("SELECT COUNT(*) FROM salts").fetchone()[0], 1)   # yesterday's salt gone

    def test_the_same_id_after_a_restart_the_same_day(self):
        v1 = self.a.visitor(IP, UA, DAY + 10)
        self.assertEqual(analytics.Analytics(self.path).visitor(IP, UA, DAY + 20), v1)

    def test_no_ip_or_browser_string_is_stored(self):
        self.a.hit(IP, UA, {"k": "view", "r": "https://news.ycombinator.com/item?id=1"}, now=DAY)
        dump = "\n".join(self.a.db.iterdump())
        self.assertNotIn(IP, dump)
        self.assertNotIn("Android", dump)

    def test_referrers_keep_the_site_only_or_the_ref_tag(self):
        self.a.hit(IP, UA, {"k": "view", "r": "https://www.reddit.com/r/InternetIsBeautiful/comments/x"}, now=DAY)
        self.a.hit(IP, UA, {"k": "view", "r": "https://news.ycombinator.com/item?id=1", "ref": "hn<script>"}, now=DAY)
        self.a.hit(IP, UA, {"k": "card", "d": "x" * 200, "r": "https://example.com/"}, now=DAY)
        self.assertEqual([r[5] for r in self.rows()], ["reddit.com", "?ref=hnscript", ""])
        self.assertEqual(len(self.rows()[2][4]), 80)

    def test_bots_unknown_kinds_and_floods_are_dropped(self):
        self.assertFalse(self.a.hit(IP, "Twitterbot/1.0", {"k": "view"}, now=DAY))
        self.assertFalse(self.a.hit(IP, "", {"k": "view"}, now=DAY))
        self.assertFalse(self.a.hit(IP, UA, {"k": "drop table"}, now=DAY))
        kept = sum(self.a.hit(IP, UA, {"k": "card", "d": "w"}, now=DAY) for _ in range(analytics.PER_DAY + 50))
        self.assertEqual(kept, analytics.PER_DAY)

    def test_watching_now_counts_open_pages_once(self):
        self.a.check(IP, UA, now=DAY)
        self.a.check(IP, UA, now=DAY + 10)
        self.a.check("198.51.100.1", UA, now=DAY + 10)
        self.a.check(IP, "Googlebot", now=DAY + 10)
        self.assertEqual(self.a.watching(now=DAY + 20), 2)
        self.assertEqual(self.a.watching(now=DAY + 45), 0)   # nobody checked in for 30s

    def test_the_report(self):
        for ip in ("1.1.1.1", "2.2.2.2"):
            self.a.hit(ip, UA, {"k": "view", "r": "https://news.ycombinator.com/"}, now=DAY + 100)
        self.a.hit("1.1.1.1", UA, {"k": "card", "d": "volcano"}, now=DAY + 200)
        self.a.hit("1.1.1.1", UA, {"k": "out", "d": "hn"}, now=DAY + 300)
        self.a.hit("2.2.2.2", UA, {"k": "install", "s": True}, now=DAY + 400)
        r = self.a.report(now=DAY + 500)
        self.assertEqual(r["days"], [("2026-11-15", 2, 2, 1, 1, 1, 1)])
        self.assertEqual(r["referrers"], [("news.ycombinator.com", 2, 2)])
        self.assertEqual(r["cards"], [("volcano", 1, 1)])
        self.assertIn("watching now", analytics.page(r))


class OverHTTP(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.TemporaryDirectory()
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), type("Quiet", (server.Handler,), {"log_message": lambda *a: None}))
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.httpd.server_port}"

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        cls.dir.cleanup()

    def setUp(self):
        server._analytics = analytics.Analytics(os.path.join(self.dir.name, f"{self.id()}.db"))
        self.addCleanup(setattr, server, "_analytics", None)

    def post(self, body, agent=UA):
        req = Request(self.base + "/api/hit", data=json.dumps(body).encode(), method="POST",
                      headers={"User-Agent": agent, "Fly-Client-IP": IP, "Content-Type": "text/plain"})
        return urlopen(req).status

    def test_a_beacon_is_counted_and_answered_with_nothing(self):
        self.assertEqual(self.post({"k": "view", "r": "https://news.ycombinator.com/"}), 204)
        self.assertEqual(server._analytics.report()["referrers"][0][0], "news.ycombinator.com")
        self.assertEqual(self.post({"k": "nonsense"}), 204)   # dropped, quietly
        req = Request(self.base + "/api/hit", data=b"not json", method="POST", headers={"User-Agent": UA})
        self.assertEqual(urlopen(req).status, 204)

    def test_an_open_page_checking_in_is_watching(self):
        with mock.patch.object(server, "_snapshot", {"updated": 5, "words": []}):
            urlopen(Request(self.base + "/api/cloud?since=5", headers={"User-Agent": UA})).read()
        self.assertEqual(server._analytics.watching(), 1)

    def test_stats_are_private(self):
        def get(auth=None):
            h = {"Authorization": "Basic " + base64.b64encode(auth.encode()).decode()} if auth else {}
            try:
                return urlopen(Request(self.base + "/stats", headers=h)).status
            except HTTPError as e:
                return e.code
        with mock.patch.dict(os.environ, {"STATS_PASSWORD": ""}):
            self.assertEqual(get("sam:anything"), 404)   # no password set: no page at all
        with mock.patch.dict(os.environ, {"STATS_PASSWORD": "correct horse"}):
            self.assertEqual(get(), 401)
            self.assertEqual(get("sam:wrong"), 401)
            self.assertEqual(get("sam:correct horse"), 200)


if __name__ == "__main__":
    unittest.main()

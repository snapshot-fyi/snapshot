"""Cookie-free visit counting, the private stats page and its sign-in. Run: python3 -m unittest discover tests"""
import http.client, io, json, os, sys, tempfile, threading, unittest
from contextlib import redirect_stderr, redirect_stdout
from http.server import ThreadingHTTPServer
from unittest import mock
from urllib.parse import urlencode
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
        self.assertTrue(self.a.hit(IP, UA, {"k": "card", "d": "w"}, now=DAY + 86400))   # a new day, a new allowance
        self.assertEqual(len(self.a.counts), 1)   # and yesterday's counts are let go, not kept in memory for good

    def test_what_visitors_send_is_escaped_on_the_stats_page(self):
        self.a.hit(IP, UA, {"k": "card", "d": "<script>alert(1)</script>"}, now=DAY)
        page = analytics.page(self.a.report(now=DAY))
        self.assertNotIn("<script>", page)
        self.assertIn("&lt;script&gt;", page)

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


class Access(unittest.TestCase):
    def test_with_no_password_or_key_set_nothing_opens(self):
        # the server answers 404 before asking these, but they must not open on their own if that check ever goes
        self.assertFalse(analytics.signed_in(f"{analytics.COOKIE}={analytics.session('')}", ""))
        self.assertFalse(analytics.key_ok("Bearer ", ""))
        self.assertTrue(analytics.key_ok("Bearer key-123", "key-123"))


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

    def call(self, method, path, body=None, headers=None):
        """(status, headers, body) of one request, redirects not followed."""
        c = http.client.HTTPConnection("127.0.0.1", self.httpd.server_port, timeout=5)
        try:
            c.request(method, path, body=body, headers=headers or {})
            r = c.getresponse()
            return r.status, r.headers, r.read().decode()
        finally:
            c.close()

    def sign_in(self, password):
        with mock.patch.object(server.time, "sleep"):   # a wrong one waits a second
            return self.call("POST", "/stats", urlencode({"username": "stats", "password": password}),
                             {"Content-Type": "application/x-www-form-urlencoded"})

    def test_stats_are_private_and_signed_into_with_a_form(self):
        with mock.patch.dict(os.environ, {"STATS_PASSWORD": ""}):
            self.assertEqual(self.call("GET", "/stats")[0], 404)   # no password set: no page at all
            self.assertEqual(self.sign_in("anything")[0], 404)
        with mock.patch.dict(os.environ, {"STATS_PASSWORD": "correct horse"}):
            status, _, page = self.call("GET", "/stats")
            self.assertEqual(status, 200)
            self.assertIn('autocomplete=current-password', page)   # a form a password manager fills
            self.assertNotIn("watching now", page)
            status, headers, page = self.sign_in("wrong")
            self.assertEqual((status, headers["Set-Cookie"]), (401, None))
            self.assertIn("isn't right", page)
            status, headers, _ = self.sign_in("correct horse")
            self.assertEqual((status, headers["Location"]), (303, "/stats"))
            cookie = headers["Set-Cookie"]
            for part in ("Path=/stats", "HttpOnly", "Secure", "SameSite=Lax", "Max-Age=2592000"):
                self.assertIn(part, cookie)
            self.assertNotIn("correct horse", cookie)
            jar = cookie.split(";")[0]
            self.assertIn("watching now", self.call("GET", "/stats", headers={"Cookie": jar})[2])
            self.assertNotIn("watching now", self.call("GET", "/stats", headers={"Cookie": "stats=forged"})[2])
        with mock.patch.dict(os.environ, {"STATS_PASSWORD": "a new one"}):   # a changed password signs everyone out
            self.assertNotIn("watching now", self.call("GET", "/stats", headers={"Cookie": jar})[2])

    def test_the_stats_key_opens_the_report_as_json_and_nothing_else(self):
        bearer = {"Authorization": "Bearer key-123"}
        with mock.patch.dict(os.environ, {"STATS_KEY": "", "STATS_PASSWORD": "correct horse"}):
            self.assertEqual(self.call("GET", "/stats.json", headers=bearer)[0], 404)   # no key set: nothing there
        with mock.patch.dict(os.environ, {"STATS_KEY": "key-123", "STATS_PASSWORD": "correct horse"}):
            self.assertEqual(self.call("GET", "/stats.json")[0], 401)
            self.assertEqual(self.call("GET", "/stats.json", headers={"Authorization": "Bearer nope"})[0], 401)
            self.assertEqual(self.call("GET", "/stats.json", headers={"Authorization": "key-123"})[0], 401)   # not as Bearer
            status, _, body = self.call("GET", "/stats.json", headers=bearer)
            self.assertEqual(status, 200)
            self.assertEqual(set(json.loads(body)), {"watching", "days", "referrers", "cards", "out"})
            self.assertNotIn("watching now", self.call("GET", "/stats", headers=bearer)[2])   # not the page

    def test_stats_py_prints_the_report(self):
        import stats
        self.post({"k": "view", "r": "https://news.ycombinator.com/"})
        with mock.patch.dict(os.environ, {"STATS_KEY": "key-123", "SNAPSHOT_STATS_KEY": "key-123"}), \
                mock.patch.object(sys, "argv", ["stats.py", "--url", self.base]), redirect_stdout(io.StringIO()) as out:
            self.assertEqual(stats.main(), 0)
        self.assertIn("news.ycombinator.com", out.getvalue())
        with mock.patch.dict(os.environ, {"STATS_KEY": "key-123", "SNAPSHOT_STATS_KEY": "wrong"}), \
                mock.patch.object(sys, "argv", ["stats.py", "--url", self.base]), redirect_stderr(io.StringIO()) as err:
            self.assertEqual(stats.main(), 1)
        self.assertIn("HTTP 401", err.getvalue())
        self.assertNotIn("wrong", err.getvalue().replace("doesn't match", ""))   # never the key itself

    def test_a_beacon_with_a_negative_length_is_not_read_to_the_end(self):
        status, _, _ = self.call("POST", "/api/hit", b"x" * 10, {"Content-Length": "-1"})
        self.assertEqual(status, 204)


if __name__ == "__main__":
    unittest.main()

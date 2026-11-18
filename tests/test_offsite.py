"""Off-site copies: request signing, what goes up and when, and that nothing stops it. Run: python3 -m unittest discover tests"""
import gzip, os, shutil, sqlite3, sys, tempfile, threading, unittest, unittest.mock
from unittest import mock
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import offsite

KEY_ID, SECRET = "AKIAIOSFODNN7EXAMPLE", "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY"


class Signing(unittest.TestCase):
    """AWS's own worked examples for Signature V4 on S3."""

    def test_get_object(self):
        auth = offsite.sign("GET", "examplebucket.s3.amazonaws.com", "/test.txt", {}, {"Range": "bytes=0-9"},
                            offsite.EMPTY, KEY_ID, SECRET, "us-east-1", "20130524T000000Z")
        self.assertEqual(auth, "AWS4-HMAC-SHA256 Credential=AKIAIOSFODNN7EXAMPLE/20130524/us-east-1/s3/aws4_request, "
                         "SignedHeaders=host;range;x-amz-content-sha256;x-amz-date, "
                         "Signature=f0e8bdb87c964420e857bd35b5d6ed310bd44f0170aba48dd91039c6036bdb41")

    def test_list_objects(self):
        auth = offsite.sign("GET", "examplebucket.s3.amazonaws.com", "/", {"max-keys": "2", "prefix": "J"}, {},
                            offsite.EMPTY, KEY_ID, SECRET, "us-east-1", "20130524T000000Z")
        self.assertTrue(auth.endswith("Signature=34b48302e7b5fa45bde8084f4b7868a86f0a534bc59db6670ed5711ef69dc6f7"))


class Fake:
    """An in-memory bucket."""
    def __init__(self):
        self.objects, self.puts = {}, []

    def put(self, key, path):
        with open(path, "rb") as f:
            self.objects[key] = f.read()
        self.puts.append(key)

    def keys(self, prefix):
        return sorted(k for k in self.objects if k.startswith(prefix))

    def delete(self, key):
        del self.objects[key]


class Copies(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.raw = os.path.join(self.dir, "raw")
        os.makedirs(self.raw)
        self.db = os.path.join(self.dir, "snapshot.db")
        con = sqlite3.connect(self.db)
        con.execute("CREATE TABLE items (id INTEGER PRIMARY KEY, title TEXT)")
        con.execute("INSERT INTO items (title) VALUES ('Ground stop at Newark')")
        con.commit()
        con.close()
        self.bucket, self.done = Fake(), set()

    def hour(self, name, finished=True):
        with open(os.path.join(self.raw, name + (".jsonl.xz" if finished else ".jsonl")), "wb") as f:
            f.write(name.encode())

    def test_only_finished_hours_go_up_and_each_once(self):
        self.hour("2026-11-15T10")
        self.hour("2026-11-15T11", finished=False)   # the hour still being written
        self.assertEqual(offsite.push_raw(self.bucket, self.raw, self.done), 1)
        self.assertEqual(self.bucket.keys("raw/"), ["raw/2026-11-15T10.jsonl.xz"])
        self.hour("2026-11-15T11")
        self.assertEqual(offsite.push_raw(self.bucket, self.raw, self.done), 1)
        self.assertEqual(offsite.push_raw(self.bucket, self.raw, self.done), 0)
        self.assertEqual(len(self.bucket.puts), 2)

    def test_the_fact_store_copy_opens_as_a_database(self):
        offsite.push_db(self.bucket, self.db, "2026-11-15", self.done)
        out = os.path.join(self.dir, "back.db")
        with open(out, "wb") as f:
            f.write(gzip.decompress(self.bucket.objects["db/daily/2026-11-15.db.gz"]))
        self.assertEqual(sqlite3.connect(out).execute("SELECT title FROM items").fetchall(), [("Ground stop at Newark",)])
        self.assertIn("db/monthly/2026-11.db.gz", self.bucket.objects)
        self.assertEqual(sorted(os.listdir(self.dir)), ["back.db", "raw", "snapshot.db"])   # no temp files left

    def test_no_copy_when_it_would_leave_the_volume_short(self):
        need = offsite.room_needed(self.db)
        self.assertGreater(need, offsite.RESERVE)
        with mock.patch.object(offsite.shutil, "disk_usage", return_value=mock.Mock(free=need - 1)):
            with self.assertRaises(OSError):
                offsite.push_db(self.bucket, self.db, "2026-11-15", self.done)
        self.assertEqual((self.bucket.puts, sorted(os.listdir(self.dir))), ([], ["raw", "snapshot.db"]))

    def test_the_room_needed_counts_the_write_ahead_log(self):
        # the poller writes in WAL mode: what isn't checkpointed yet is in the -wal file, and the copy holds it too
        before = offsite.room_needed(self.db)
        with open(self.db + "-wal", "wb") as f:
            f.write(b"\0" * 1_000_000)
        self.assertEqual(offsite.room_needed(self.db) - before, 1_500_000)

    def test_a_week_of_daily_copies_and_one_a_month_for_good(self):
        for d in range(1, 21):
            offsite.push_db(self.bucket, self.db, f"2026-11-{d:02d}", self.done)
        offsite.push_db(self.bucket, self.db, "2026-12-01", self.done)
        self.assertEqual(self.bucket.keys("db/daily/"), [f"db/daily/2026-{d}.db.gz" for d in
                                                         ["11-15", "11-16", "11-17", "11-18", "11-19", "11-20", "12-01"]])
        self.assertEqual(self.bucket.keys("db/monthly/"), ["db/monthly/2026-11.db.gz", "db/monthly/2026-12.db.gz"])
        self.assertEqual(self.bucket.puts.count("db/monthly/2026-11.db.gz"), 1)

    def test_the_fact_store_goes_up_once_a_day(self):
        self.hour("2026-11-15T10")
        t = 1794700800   # 2026-11-15 00:00 UTC
        offsite.step(self.bucket, self.raw, self.db, self.done, t + 3600)
        offsite.step(self.bucket, self.raw, self.db, self.done, t + 7200)
        self.assertEqual(self.bucket.puts.count("db/daily/2026-11-15.db.gz"), 1)
        offsite.step(self.bucket, self.raw, self.db, self.done, t + 86400 + 60)
        self.assertIn("db/daily/2026-11-16.db.gz", self.bucket.objects)

    def test_a_failure_never_stops_it(self):
        class Broken(Fake):
            calls = 0
            def keys(self, prefix):
                Broken.calls += 1
                if Broken.calls == 1:
                    raise OSError("network down")
                return super().keys(prefix)

        class Stop(Exception):
            pass
        rounds = []
        def sleep(s):
            rounds.append(s)
            if len(rounds) == 2:
                raise Stop
        bucket = Broken()
        self.hour("2026-11-15T10")
        with self.assertRaises(Stop):
            offsite.run(bucket, self.raw, self.db, sleep=sleep)
        self.assertIn("raw/2026-11-15T10.jsonl.xz", bucket.objects)   # the second round got through

    def test_off_without_all_four_settings(self):
        env = {"R2_ENDPOINT": "https://acct.r2.cloudflarestorage.com", "R2_BUCKET": "b",
               "R2_ACCESS_KEY_ID": KEY_ID, "R2_SECRET_ACCESS_KEY": SECRET}
        with unittest.mock.patch.dict(os.environ, {**env, "R2_BUCKET": ""}):
            self.assertIsNone(offsite.from_env())
        with unittest.mock.patch.dict(os.environ, env):
            b = offsite.from_env()
            self.assertEqual(repr(b), "Bucket(acct.r2.cloudflarestorage.com/b)")
            self.assertNotIn(SECRET, repr(b) + str(vars(b).get("host")))


class Server(BaseHTTPRequestHandler):
    """Stands in for R2: stores PUTs, lists keys two to a page, and records every request's headers."""
    objects: dict = {}
    seen: list = []

    def log_message(self, *a):
        pass

    def do_PUT(self):
        Server.seen.append((self.command, self.path, dict(self.headers)))
        Server.objects[self.path.split("/", 2)[2]] = self.rfile.read(int(self.headers["Content-Length"]))
        self.send_response(200)
        self.end_headers()

    def do_DELETE(self):
        Server.seen.append((self.command, self.path, dict(self.headers)))
        Server.objects.pop(self.path.split("/", 2)[2], None)
        self.send_response(204)
        self.end_headers()

    def do_GET(self):
        from urllib.parse import parse_qs, urlsplit
        Server.seen.append((self.command, self.path, dict(self.headers)))
        q = {k: v[0] for k, v in parse_qs(urlsplit(self.path).query).items()}
        keys = sorted(k for k in Server.objects if k.startswith(q.get("prefix", "")))
        start = int(q.get("continuation-token", "0"))
        page, more = keys[start:start + 2], start + 2 < len(keys)
        body = ('<?xml version="1.0" encoding="UTF-8"?><ListBucketResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/">'
                + "".join(f"<Contents><Key>{k}</Key></Contents>" for k in page)
                + f"<IsTruncated>{'true' if more else 'false'}</IsTruncated>"
                + (f"<NextContinuationToken>{start + 2}</NextContinuationToken>" if more else "")
                + "</ListBucketResult>").encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class OverHTTP(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Server)
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()
        cls.bucket = offsite.Bucket(f"http://127.0.0.1:{cls.httpd.server_port}", "snap", KEY_ID, SECRET)

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def test_upload_list_delete(self):
        Server.objects.clear(); Server.seen.clear()
        d = tempfile.mkdtemp()
        for i in range(5):
            p = os.path.join(d, f"2026-11-15T0{i}.jsonl.xz")
            with open(p, "wb") as f:
                f.write(b"x" * (i + 1))
            self.bucket.put("raw/" + os.path.basename(p), p)
        self.assertEqual(Server.objects["raw/2026-11-15T04.jsonl.xz"], b"xxxxx")
        self.assertEqual(self.bucket.keys("raw/"), [f"raw/2026-11-15T0{i}.jsonl.xz" for i in range(5)])   # three pages
        self.bucket.delete("raw/2026-11-15T00.jsonl.xz")
        self.assertEqual(len(self.bucket.keys("raw/")), 4)
        for method, path, headers in Server.seen:
            self.assertTrue(path.startswith("/snap"))
            self.assertTrue(headers["Authorization"].startswith(f"AWS4-HMAC-SHA256 Credential={KEY_ID}/"))
            self.assertNotIn(SECRET, path + repr(headers))   # the secret only ever signs, it is never sent


if __name__ == "__main__":
    unittest.main()

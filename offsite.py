"""Off-site copies of the data, in Cloudflare R2 (or any S3-compatible bucket), so losing the Fly volume, its host or
the account can't lose the facts: the sources keep no history, so a lost hour is gone for good.

Two things go up, from a thread of their own that never touches the poller:
- every finished hour of the raw log (`raw/<hour>.jsonl.xz`): append-only and never rewritten, kept forever. On its own
  it is enough to rebuild the fact store (startup's `backfill()` does exactly that from a raw log).
- a copy of the fact store once a UTC day (`db/daily/<day>.db.gz`, the last DAILY kept) and the first of each month
  kept for good (`db/monthly/<month>.db.gz`): events and scores too, without a replay.

Off unless all four are set (as Fly secrets): R2_ENDPOINT (https://<account id>.r2.cloudflarestorage.com),
R2_BUCKET, R2_ACCESS_KEY_ID, R2_SECRET_ACCESS_KEY. Requests are signed here (AWS Signature V4) with the standard
library, so the server stays free of an SDK. The key and secret never go in a log line or an error message.
"""
import datetime, glob, gzip, hashlib, hmac, os, shutil, sqlite3, time, urllib.parse, urllib.request
import xml.etree.ElementTree as ET
from typing import Callable

EVERY = 600     # seconds between checks for a newly finished raw-log hour (each hour's file is final once compressed)
DAILY = 7       # daily copies of the fact store kept; the monthly ones are kept for good
EMPTY = hashlib.sha256(b"").hexdigest()


def _hmac(key: bytes, msg: str) -> bytes:
    return hmac.new(key, msg.encode(), hashlib.sha256).digest()


def sign(method: str, host: str, path: str, query: dict[str, str], headers: dict[str, str], payload_hash: str,
         key_id: str, secret: str, region: str, amz_date: str) -> str:
    """The Authorization header for one request (AWS Signature Version 4, service s3). `path` is already URI-encoded;
    `headers` are the ones to sign besides host, x-amz-content-sha256 and x-amz-date, which are always signed."""
    signed = {k.lower(): " ".join(str(v).split()) for k, v in headers.items()}
    signed.update({"host": host, "x-amz-content-sha256": payload_hash, "x-amz-date": amz_date})
    names = ";".join(sorted(signed))
    canonical = "\n".join([
        method, path,
        "&".join(f"{urllib.parse.quote(k, safe='-_.~')}={urllib.parse.quote(v, safe='-_.~')}"
                 for k, v in sorted(query.items())),
        "".join(f"{k}:{signed[k]}\n" for k in sorted(signed)),
        names, payload_hash])
    scope = f"{amz_date[:8]}/{region}/s3/aws4_request"
    to_sign = "\n".join(["AWS4-HMAC-SHA256", amz_date, scope, hashlib.sha256(canonical.encode()).hexdigest()])
    k = _hmac(("AWS4" + secret).encode(), amz_date[:8])
    for part in (region, "s3", "aws4_request"):
        k = _hmac(k, part)
    sig = hmac.new(k, to_sign.encode(), hashlib.sha256).hexdigest()
    return f"AWS4-HMAC-SHA256 Credential={key_id}/{scope}, SignedHeaders={names}, Signature={sig}"


class Bucket:
    """One S3-compatible bucket, path-style (https://<endpoint>/<bucket>/<key>), as R2 serves it."""

    def __init__(self, endpoint: str, bucket: str, key_id: str, secret: str, region: str = "auto") -> None:
        u = urllib.parse.urlsplit(endpoint)
        self.scheme, self.host, self.bucket = u.scheme or "https", u.netloc, bucket
        self._key_id, self._secret, self.region = key_id, secret, region

    def __repr__(self) -> str:   # never the credentials
        return f"Bucket({self.host}/{self.bucket})"

    def _request(self, method: str, key: str = "", query: dict[str, str] | None = None, body=None,
                 length: int = 0, payload_hash: str = EMPTY) -> bytes:
        path = "/" + urllib.parse.quote(self.bucket + ("/" + key if key else ""), safe="/-_.~")
        query = query or {}
        amz_date = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
        headers = {"x-amz-content-sha256": payload_hash, "x-amz-date": amz_date,
                   "Authorization": sign(method, self.host, path, query, {}, payload_hash, self._key_id,
                                         self._secret, self.region, amz_date)}
        if body is not None:
            headers["Content-Length"] = str(length)
        url = f"{self.scheme}://{self.host}{path}" + ("?" + urllib.parse.urlencode(sorted(query.items()),
                                                                                  quote_via=urllib.parse.quote) if query else "")
        req = urllib.request.Request(url, data=body, method=method, headers=headers)
        with urllib.request.urlopen(req, timeout=300) as r:
            return r.read()

    def put(self, key: str, path: str) -> None:
        """Upload a local file as `key`."""
        h = hashlib.sha256()
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
        with open(path, "rb") as f:
            self._request("PUT", key, body=f, length=os.path.getsize(path), payload_hash=h.hexdigest())

    def keys(self, prefix: str) -> list[str]:
        """Every key under `prefix`, in order (pages of up to 1000)."""
        out: list[str] = []
        token = None
        while True:
            q = {"list-type": "2", "prefix": prefix, **({"continuation-token": token} if token else {})}
            root = ET.fromstring(self._request("GET", query=q))
            ns = root.tag[:root.tag.index("}") + 1] if root.tag.startswith("{") else ""
            out += [c.findtext(f"{ns}Key") or "" for c in root.iter(f"{ns}Contents")]
            token = root.findtext(f"{ns}NextContinuationToken")
            if root.findtext(f"{ns}IsTruncated") != "true" or not token:
                return out

    def delete(self, key: str) -> None:
        self._request("DELETE", key)


def from_env() -> Bucket | None:
    names = ("R2_ENDPOINT", "R2_BUCKET", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY")
    vals = [os.environ.get(n, "").strip() for n in names]
    return Bucket(*vals) if all(vals) else None


def push_raw(bucket: Bucket, raw_dir: str, done: set[str]) -> int:
    """Upload each finished (compressed) raw-log hour not yet in `done` (keys), oldest first; returns how many."""
    n = 0
    for path in sorted(glob.glob(os.path.join(raw_dir, "*.jsonl.xz"))):
        key = "raw/" + os.path.basename(path)
        if key not in done:
            bucket.put(key, path)
            done.add(key)
            n += 1
    return n


RESERVE = 100 << 20   # left free for the poller: a copy that filled the volume would cost the raw log and the store


def room_needed(db_file: str) -> int:
    """Bytes free a copy needs: the copy (at most the store and its write-ahead log), its gzip (well under that), and
    RESERVE besides."""
    size = sum(os.path.getsize(p) for p in (db_file, db_file + "-wal") if os.path.exists(p))
    return size * 3 // 2 + RESERVE


def push_db(bucket: Bucket, db_file: str, day: str, done: set[str]) -> None:
    """A consistent copy of the fact store (VACUUM INTO, safe while the poller writes), gzipped, as today's daily
    copy, and as the month's copy if it has none yet; then only the newest DAILY daily copies are kept."""
    tmp = db_file + ".offsite"
    for p in (tmp, tmp + ".gz"):
        if os.path.exists(p):
            os.remove(p)
    need, free = room_needed(db_file), shutil.disk_usage(os.path.dirname(os.path.abspath(db_file))).free
    if free < need:
        raise OSError(f"{free >> 20}MB free next to the fact store, a copy needs {need >> 20}MB: not copied")
    try:
        con = sqlite3.connect(db_file)
        try:
            con.execute("VACUUM INTO ?", (tmp,))
        finally:
            con.close()
        with open(tmp, "rb") as f, gzip.open(tmp + ".gz", "wb", compresslevel=6) as out:
            shutil.copyfileobj(f, out, 1 << 20)
        os.remove(tmp)
        daily, monthly = f"db/daily/{day}.db.gz", f"db/monthly/{day[:7]}.db.gz"
        bucket.put(daily, tmp + ".gz")
        done.add(daily)
        if monthly not in done:
            bucket.put(monthly, tmp + ".gz")
            done.add(monthly)
    finally:
        for p in (tmp, tmp + ".gz"):
            if os.path.exists(p):
                os.remove(p)
    for old in sorted(k for k in done if k.startswith("db/daily/"))[:-DAILY]:
        bucket.delete(old)
        done.discard(old)


def step(bucket: Bucket, raw_dir: str, db_file: str, done: set[str], now: float) -> None:
    """One round: new raw-log hours, and the fact store if today's copy isn't up yet."""
    n = push_raw(bucket, raw_dir, done)
    if n:
        print(f"off-site: {n} raw-log hour{'s' if n > 1 else ''} copied", flush=True)
    day = datetime.datetime.fromtimestamp(now, datetime.timezone.utc).strftime("%Y-%m-%d")
    if f"db/daily/{day}.db.gz" not in done and os.path.exists(db_file):
        started = time.time()
        push_db(bucket, db_file, day, done)
        print(f"off-site: fact store copied for {day} in {time.time() - started:.0f}s", flush=True)


def run(bucket: Bucket, raw_dir: str, db_file: str, sleep: Callable[[float], None] = time.sleep) -> None:
    """Forever: what's already up is listed once, then each round copies what's new. A failure (network, disk, the
    bucket) is reported and tried again next round; it never stops this thread, and never touches the poller."""
    done: set[str] | None = None
    while True:
        try:
            if done is None:
                done = set(bucket.keys("raw/")) | set(bucket.keys("db/"))
            step(bucket, raw_dir, db_file, done, time.time())
        except Exception as e:
            # an HTTPError's text is the status and reason only; the request's signature is not in it
            print(f"off-site copy failed: {type(e).__name__}: {e}", flush=True)
        sleep(EVERY)

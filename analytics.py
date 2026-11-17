"""Our own visit counting: no cookies, no third party, nothing that identifies a person kept past the day.

The page reports a few moments with a beacon (POST /api/hit): a view, a card opened (its word), a story clicked
through (its source), the app installed. Each is stored with a **visitor id**: a hash of the IP address and browser
string with a salt that is new every UTC day. The same visitor counts once a day; across days, or without the day's
salt, the id can't be tied to anyone. Salts older than the day are deleted, and IPs and browser strings are never
stored. Referrers keep only the site's host (news.ycombinator.com), plus the page's own `?ref=` tag.

"Watching now" comes from the page's 10-second checks: visitor ids seen in the last 30 seconds, kept in memory only.

Its own SQLite file (ANALYTICS_FILE), apart from the fact store, whose only writer is the poller. `report()` is what
the private /stats page shows.
"""
import hashlib, hmac, http.cookies, os, re, secrets, sqlite3, threading, time, urllib.parse
from typing import Any

KINDS = {"view", "card", "out", "install"}
BOTS = re.compile(r"bot|crawl|spider|slurp|preview|facebookexternalhit|embedly|whatsapp|telegram|discord|slack|"
                  r"curl|wget|python|go-http|headless|lighthouse|loadtest", re.I)
PER_DAY = 300        # beacons kept per visitor a day: far above real use, so a script can't fill the disk
WATCHING = 30        # seconds since a page's last check that still count it as watching (it checks every 10)


def day_of(t: float) -> str:
    return time.strftime("%Y-%m-%d", time.gmtime(t))


def ref_host(referrer: str | None) -> str:
    host = urllib.parse.urlsplit(referrer or "").hostname or ""
    return host[4:] if host.startswith("www.") else host


class Analytics:
    def __init__(self, path: str) -> None:
        self.db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS hits (t REAL, day TEXT, visitor TEXT, kind TEXT, detail TEXT, ref TEXT,
                                             app INTEGER);
            CREATE INDEX IF NOT EXISTS hits_day ON hits (day, kind);
            CREATE TABLE IF NOT EXISTS salts (day TEXT PRIMARY KEY, salt TEXT);""")
        self.lock = threading.Lock()
        self.salt: tuple[str, str] | None = None     # (day, salt)
        self.counts: dict[str, int] = {}             # today's beacons per visitor
        self.seen: dict[str, float] = {}             # visitor -> last check, for watching now

    def visitor(self, ip: str, agent: str, now: float) -> str:
        day = day_of(now)
        if not self.salt or self.salt[0] != day:
            with self.lock:
                row = self.db.execute("SELECT salt FROM salts WHERE day = ?", (day,)).fetchone()
                salt = row[0] if row else secrets.token_hex(16)
                self.db.execute("INSERT OR IGNORE INTO salts VALUES (?, ?)", (day, salt))
                self.db.execute("DELETE FROM salts WHERE day < ?", (day,))   # yesterday's ids can't be redone
                self.salt, self.counts = (day, salt), {}
        return hashlib.sha256(f"{self.salt[1]}|{ip}|{agent}".encode()).hexdigest()[:16]

    def hit(self, ip: str, agent: str, body: dict[str, Any], now: float | None = None) -> bool:
        """Store one beacon; False if it isn't one we keep (unknown kind, a bot, or over the day's limit)."""
        now = time.time() if now is None else now
        kind = body.get("k")
        if kind not in KINDS or not agent or BOTS.search(agent):
            return False
        v = self.visitor(ip, agent, now)
        if self.counts.get(v, 0) >= PER_DAY:
            return False
        self.counts[v] = self.counts.get(v, 0) + 1
        detail = str(body.get("d") or "")[:80]
        tag = re.sub(r"[^\w.-]", "", str(body.get("ref") or ""))[:30]
        ref = (("?ref=" + tag) if tag else ref_host(body.get("r"))[:80]) if kind == "view" else ""
        with self.lock:
            self.db.execute("INSERT INTO hits VALUES (?, ?, ?, ?, ?, ?, ?)",
                            (now, day_of(now), v, kind, detail, ref, 1 if body.get("s") else 0))
        return True

    def check(self, ip: str, agent: str, now: float | None = None) -> None:
        """A page's 10-second check: it is still open."""
        now = time.time() if now is None else now
        if agent and not BOTS.search(agent):
            self.seen[self.visitor(ip, agent, now)] = now
            if len(self.seen) > 50000:
                self.watching(now)

    def watching(self, now: float | None = None) -> int:
        now = time.time() if now is None else now
        self.seen = {v: t for v, t in self.seen.items() if now - t <= WATCHING}
        return len(self.seen)

    def report(self, now: float | None = None, days: int = 14) -> dict[str, Any]:
        now = time.time() if now is None else now
        since = day_of(now - (days - 1) * 86400)
        week = day_of(now - 6 * 86400)
        q = lambda sql, *a: self.db.execute(sql, a).fetchall()
        per_day = q("""SELECT day, COUNT(DISTINCT visitor), SUM(kind = 'view'), SUM(kind = 'card'), SUM(kind = 'out'),
                              SUM(kind = 'install'), COUNT(DISTINCT CASE WHEN app THEN visitor END)
                       FROM hits WHERE day >= ? GROUP BY day ORDER BY day DESC""", since)
        top = lambda col, kind: q(f"""SELECT {col}, COUNT(*), COUNT(DISTINCT visitor) FROM hits
                                      WHERE day >= ? AND kind = ? AND {col} != '' GROUP BY {col}
                                      ORDER BY COUNT(*) DESC LIMIT 15""", week, kind)
        return {"watching": self.watching(now), "days": per_day, "referrers": top("ref", "view"),
                "cards": top("detail", "card"), "out": top("detail", "out")}


# ---- who may see the report: Sam, signed in with STATS_PASSWORD on a plain form a password manager can fill, which
# leaves a cookie for /stats only (visitors still get none); or a script holding STATS_KEY, for /stats.json only.
COOKIE = "stats"
SESSION_DAYS = 30


def session(password: str) -> str:
    """The sign-in cookie's value: a hash of a fixed label under the password. Nothing is stored for it, a restart
    keeps it, and changing STATS_PASSWORD signs every browser out."""
    return hmac.new(password.encode(), b"snapshot stats session 1", hashlib.sha256).hexdigest()


def signed_in(cookies: str | None, password: str) -> bool:
    """Whether a request's Cookie header holds the session for this password."""
    jar = http.cookies.SimpleCookie()
    try:
        jar.load(cookies or "")
    except http.cookies.CookieError:
        return False
    given = jar[COOKIE].value if COOKIE in jar else ""
    return bool(password) and hmac.compare_digest(given.encode(), session(password).encode())


def set_cookie(password: str) -> str:
    """The Set-Cookie header after a good sign-in: sent back to /stats only, never readable by a script on the page."""
    return (f"{COOKIE}={session(password)}; Path=/stats; Max-Age={SESSION_DAYS * 86400}; HttpOnly; Secure; "
            "SameSite=Lax")


def key_ok(authorization: str | None, key: str) -> bool:
    """Whether a request's Authorization header is "Bearer <STATS_KEY>"."""
    given = (authorization or "").removeprefix("Bearer ")
    return bool(key) and (authorization or "").startswith("Bearer ") and hmac.compare_digest(given.encode(), key.encode())


def password_given(form: bytes) -> str:
    """The password from the sign-in form's body (application/x-www-form-urlencoded)."""
    return urllib.parse.parse_qs(form.decode("utf-8", "replace")).get("password", [""])[0]


_STYLE = """<meta name=viewport content="width=device-width, initial-scale=1"><meta name=robots content=noindex>
<style>:root{color-scheme:light dark;--bg:#fff;--ink:#111;--dim:#777;--line:#e6e6e6}
@media (prefers-color-scheme:dark){:root{--bg:#151516;--ink:#eee;--dim:#888;--line:#2a2a2b}}
body{margin:0 auto;max-width:720px;padding:20px 16px;background:var(--bg);color:var(--ink);font:15px/1.4 system-ui,sans-serif}
h1{font-size:20px} h2{font-size:15px;margin:28px 0 8px} .now{font-size:32px;font-weight:600} .dim,.none{color:var(--dim)}
table{border-collapse:collapse;width:100%} th,td{text-align:right;padding:5px 8px;border-bottom:1px solid var(--line);font-variant-numeric:tabular-nums}
th:first-child,td:first-child{text-align:left;overflow-wrap:anywhere} th{font-weight:500;color:var(--dim)}
form{display:grid;gap:12px;max-width:320px} label{display:grid;gap:4px;color:var(--dim)}
input{font:inherit;color:var(--ink);background:var(--bg);border:1px solid var(--line);border-radius:6px;padding:8px 10px}
button{font:inherit;padding:8px 10px;border-radius:6px;border:0;background:var(--ink);color:var(--bg);cursor:pointer}
.wrong{color:#c33}</style>"""


def sign_in_page(wrong: bool = False) -> str:
    """The form /stats shows until you sign in. Its fields are marked (autocomplete) so a password manager offers to
    fill and save them; the username is only for the password manager to file it under."""
    return f"""<!doctype html><html lang=en><head><meta charset=utf-8><title>Snapshot stats</title>{_STYLE}</head><body>
<h1>Snapshot stats</h1>
<form method=post action=/stats>
<label>Username <input name=username autocomplete=username value=stats></label>
<label>Password <input name=password type=password autocomplete=current-password required autofocus></label>
{"<p class=wrong>That password isn't right.</p>" if wrong else ""}<button>Sign in</button>
</form></body></html>"""


def page(r: dict[str, Any]) -> str:
    """The private /stats page: plain tables, light or dark with the system."""
    from html import escape
    def table(head: list[str], rows: list) -> str:
        if not rows:
            return "<p class=none>Nothing yet.</p>"
        th = "".join(f"<th>{escape(h)}</th>" for h in head)
        trs = "".join("<tr>" + "".join(f"<td>{escape(str(c if c is not None else 0))}</td>" for c in row) + "</tr>"
                      for row in rows)
        return f"<table><tr>{th}</tr>{trs}</table>"
    return f"""<!doctype html><html lang=en><head><meta charset=utf-8><title>Snapshot stats</title>{_STYLE}</head><body>
<h1>Snapshot stats</h1><div class=now>{r["watching"]}</div><div class=dim>watching now</div>
<h2>Per day (UTC)</h2>{table(["Day", "Visitors", "Views", "Cards", "Clicks out", "Installs", "In the app"], r["days"])}
<h2>Referrers, last 7 days</h2>{table(["From", "Views", "Visitors"], r["referrers"])}
<h2>Cards opened, last 7 days</h2>{table(["Word", "Opens", "Visitors"], r["cards"])}
<h2>Clicks out by source, last 7 days</h2>{table(["Source", "Clicks", "Visitors"], r["out"])}
<p class=dim>No cookies; visitors are a hash of IP and browser with a salt that changes daily.</p></body></html>"""

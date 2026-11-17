#!/usr/bin/env python3
"""The live /stats report in a terminal (dev tool, not deployed), read from /stats.json with the read-only STATS_KEY.

The key comes from SNAPSHOT_STATS_KEY or ~/.config/snapshot/stats_key, never from the command line, so it stays out
of shell history and anything that echoes commands. Set it up once (it never has to be seen or typed):
    key=$(python3 -c "import secrets; print(secrets.token_urlsafe(32))") && mkdir -p ~/.config/snapshot && \\
    (umask 077; printf %s "$key" > ~/.config/snapshot/stats_key) && \\
    flyctl secrets set --stage STATS_KEY="$key" --app smltr-snapshot
(--stage: the server picks it up on the next deploy instead of restarting now.)

Run: python3 stats.py [--url https://snapshot.fyi] [--json]
"""
import argparse, json, os, sys
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

KEY_FILE = os.path.expanduser("~/.config/snapshot/stats_key")


def key() -> str:
    k = os.environ.get("SNAPSHOT_STATS_KEY", "")
    if not k and os.path.exists(KEY_FILE):
        with open(KEY_FILE) as f:
            k = f.read().strip()
    return k


def table(title: str, head: list[str], rows: list[list]) -> str:
    if not rows:
        return title + "\n  nothing yet"
    cells = [head] + [[str(c if c is not None else 0) for c in r] for r in rows]
    widths = [max(len(r[i]) for r in cells) for i in range(len(head))]
    return "\n".join([title] + ["  " + "  ".join(c.ljust(w) if i == 0 else c.rjust(w)
                                                 for i, (c, w) in enumerate(zip(r, widths))) for r in cells])


def text(r: dict) -> str:
    return "\n\n".join([
        f"{r['watching']} watching now",
        table("Per day (UTC)", ["Day", "Visitors", "Views", "Cards", "Out", "Installs", "In app"], r["days"]),
        table("Referrers, last 7 days", ["From", "Views", "Visitors"], r["referrers"]),
        table("Cards opened, last 7 days", ["Word", "Opens", "Visitors"], r["cards"]),
        table("Clicks out by source, last 7 days", ["Source", "Clicks", "Visitors"], r["out"]),
    ])


def main() -> int:
    ap = argparse.ArgumentParser(description="The live /stats report in a terminal.")
    ap.add_argument("--url", default="https://snapshot.fyi")
    ap.add_argument("--json", action="store_true", help="print the report as JSON")
    a = ap.parse_args()
    k = key()
    if not k:
        print(f"No key: set SNAPSHOT_STATS_KEY or put it in {KEY_FILE} (see the top of stats.py)", file=sys.stderr)
        return 2
    req = Request(a.url.rstrip("/") + "/stats.json",
                  headers={"Authorization": f"Bearer {k}", "User-Agent": "snapshot-stats/1"})
    try:
        with urlopen(req, timeout=15) as resp:
            r = json.load(resp)
    except HTTPError as e:   # the status only: the request, and so the key, never goes in an error message
        hint = {401: "the key doesn't match the server's STATS_KEY", 404: "the server has no STATS_KEY set (or no analytics)"}
        print(f"stats: HTTP {e.code}: {hint.get(e.code, e.reason)}", file=sys.stderr)
        return 1
    except URLError as e:
        print(f"stats: can't reach {a.url}: {e.reason}", file=sys.stderr)
        return 1
    print(json.dumps(r, indent=1) if a.json else text(r))
    return 0


if __name__ == "__main__":
    sys.exit(main())

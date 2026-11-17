"""Snapshot's raw log: every successful fetch, as the fetcher returned it, one JSON line each:
{"t": unix seconds, "src": source id, "v": item schema version, "items": [...]} (lines from before item schema v1 have
no "v"). Nothing derived (scores, embeddings, events) goes in, so any
change to the rules can be replayed over it. Lines go to a plain file per UTC hour; once the hour is over it is
xz-compressed (about 1-5KB a poll instead of 75KB) and hours older than KEEP_DAYS are dropped.

write() and lines() keep any such hourly log: the server also keeps each source's raw responses with them (see
BODIES_DIR in server.py).
"""
import glob, json, lzma, os, time
from typing import Any, Iterator

from schema import Upgrade

KEEP_DAYS = 30   # at a pessimistic ~15MB a day that is under half the 1GB Fly volume
_hour: dict[str, str] = {}   # dir -> the hour file last written, so tidying runs once an hour, not every fetch


def _name(t: float) -> str:
    return time.strftime("%Y-%m-%dT%H", time.gmtime(t))


def append(log_dir: str, t: float, src: str, items: list[Any], v: int | None = None) -> None:
    write(log_dir, t, {"src": src, **({"v": v} if v is not None else {}), "items": items})


def write(log_dir: str, t: float, line: dict[str, Any], keep_days: float = KEEP_DAYS) -> None:
    """Append one line {"t": t, **line} to log_dir's file for t's hour; the first write of an hour tidies the folder,
    keeping keep_days of hours."""
    os.makedirs(log_dir, exist_ok=True)
    name = _name(t)
    with open(os.path.join(log_dir, name + ".jsonl"), "a+b") as f:
        if f.seek(0, os.SEEK_END):   # a crash mid-line left it without its newline: end that line, don't join it
            f.seek(-1, os.SEEK_END)
            if f.read(1) != b"\n":
                f.write(b"\n")
        f.write((json.dumps({"t": round(t, 3), **line}, ensure_ascii=False) + "\n").encode("utf-8"))
    if _hour.get(log_dir) != name:
        _hour[log_dir] = name
        tidy(log_dir, t, keep_days)


def tidy(log_dir: str, now: float, keep_days: float = KEEP_DAYS) -> None:
    """Compress every finished hour and drop hours older than keep_days."""
    current, oldest = _name(now), _name(now - keep_days * 86400)
    for path in glob.glob(os.path.join(log_dir, "*.jsonl")):
        if os.path.basename(path)[:13] < current:
            with open(path, "rb") as f, lzma.open(path + ".xz.tmp", "wb") as out:
                out.write(f.read())
            os.replace(path + ".xz.tmp", path + ".xz")
            os.remove(path)
    for path in glob.glob(os.path.join(log_dir, "*.jsonl*")):
        if os.path.basename(path)[:13] < oldest:
            os.remove(path)


def lines(log_dir: str, since: float = 0) -> Iterator[dict[str, Any]]:
    """Every line written at or after `since`, oldest first. A line cut short by a crash is skipped (cut mid-letter
    too), and a compressed hour cut short (a damaged copy) gives what it has."""
    files = {}   # hour -> its file; if a crash left both copies, the compressed one is complete
    for path in glob.glob(os.path.join(log_dir, "*.jsonl")) + glob.glob(os.path.join(log_dir, "*.jsonl.xz")):
        name = os.path.basename(path)[:13]
        if path.endswith(".xz") or name not in files:
            files[name] = path
    first = _name(since)
    for name in sorted(files):
        if name < first:
            continue
        path = files[name]
        try:
            with (lzma.open(path, "rt", encoding="utf-8", errors="replace") if path.endswith(".xz")
                  else open(path, encoding="utf-8", errors="replace")) as f:
                for line in f:
                    try:
                        e = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(e, dict) and e.get("t", -1) >= since:
                        yield e
        except (EOFError, lzma.LZMAError) as err:
            print(f"raw log {os.path.basename(path)} is cut short ({err}): read what it had", flush=True)


def read(log_dir: str, since: float = 0, upgrade: Upgrade | None = None) -> Iterator[tuple[float, str, list[Any]]]:
    """Yields (t, src, items) for fetches at or after `since`, oldest first.
    upgrade(src, items, v), if given, turns each line's items into the current schema (v: the line's, or None)."""
    for e in lines(log_dir, since):
        yield e["t"], e["src"], upgrade(e["src"], e["items"], e.get("v")) if upgrade else e["items"]

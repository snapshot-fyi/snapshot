"""Snapshot's raw log: every successful fetch, as the fetcher returned it, one JSON line each:
{"t": unix seconds, "src": source id, "v": item schema version, "items": [...]} (lines from before item schema v1 have
no "v"). Nothing derived (scores, embeddings, events) goes in, so any
change to the rules can be replayed over it. Lines go to a plain file per UTC hour; once the hour is over it is
xz-compressed (about 1-5KB a poll instead of 75KB) and hours older than KEEP_DAYS are dropped.
"""
import glob, json, lzma, os, time
from typing import Any, Iterator

from schema import Upgrade

KEEP_DAYS = 30   # at a pessimistic ~15MB a day that is under half the 1GB Fly volume
_hour: dict[str, str] = {}   # dir -> the hour file last written, so tidying runs once an hour, not every fetch


def _name(t: float) -> str:
    return time.strftime("%Y-%m-%dT%H", time.gmtime(t))


def append(log_dir: str, t: float, src: str, items: list[Any], v: int | None = None) -> None:
    os.makedirs(log_dir, exist_ok=True)
    name = _name(t)
    with open(os.path.join(log_dir, name + ".jsonl"), "a") as f:
        line = {"t": round(t, 3), "src": src, **({"v": v} if v is not None else {}), "items": items}
        f.write(json.dumps(line, ensure_ascii=False) + "\n")
    if _hour.get(log_dir) != name:
        _hour[log_dir] = name
        tidy(log_dir, t)


def tidy(log_dir: str, now: float) -> None:
    """Compress every finished hour and drop hours older than KEEP_DAYS."""
    current, oldest = _name(now), _name(now - KEEP_DAYS * 86400)
    for path in glob.glob(os.path.join(log_dir, "*.jsonl")):
        if os.path.basename(path)[:13] < current:
            with open(path, "rb") as f, lzma.open(path + ".xz.tmp", "wb") as out:
                out.write(f.read())
            os.replace(path + ".xz.tmp", path + ".xz")
            os.remove(path)
    for path in glob.glob(os.path.join(log_dir, "*.jsonl*")):
        if os.path.basename(path)[:13] < oldest:
            os.remove(path)


def read(log_dir: str, since: float = 0, upgrade: Upgrade | None = None) -> Iterator[tuple[float, str, list[Any]]]:
    """Yields (t, src, items) for fetches at or after `since`, oldest first. A line cut short by a crash is skipped.
    upgrade(src, items, v), if given, turns each line's items into the current schema (v: the line's, or None)."""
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
        with (lzma.open(path, "rt") if path.endswith(".xz") else open(path)) as f:
            for line in f:
                try:
                    e = json.loads(line)
                except ValueError:
                    continue
                if e["t"] >= since:
                    yield e["t"], e["src"], upgrade(e["src"], e["items"], e.get("v")) if upgrade else e["items"]

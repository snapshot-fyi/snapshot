#!/usr/bin/env python3
"""EXPERIMENTAL, not used by the app. E5 step 1: replay a fact store poll by poll through today's rules (embeddings and persistent events on) and record
everything a different definition of "the snapshot" might want, once, so the experiments in e5_snapshot.py can try
ideas in seconds instead of replaying each time.

Per poll: every headline in the window (url, source, its pull at that moment, its event id, live or fading) and the
cloud the server would have shown (each word's score, surge, recent, fresh and stories). Headlines no event owns keep
their own negative id. Saved as a gzipped pickle.
Dev only. Run: .venv/bin/python experiments/e5_record.py --db FILE [--hours H] [--out FILE]
"""
import argparse, gzip, os, pickle, sys, time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
import embed, metrics, server


def record(db, hours, step=60):
    emb, why = embed.load()
    if not emb:
        sys.exit(why)
    until = metrics.latest(None, db)
    since = until - hours * 3600
    server._seen, server._rules, server._last_batch, server._embedder = {}, None, 0, emb
    urls: dict[str, int] = {}
    meta: list[tuple[str, str, str]] = []          # url id -> (url, source id, title)
    seen: dict[int, list] = {}                    # this poll's headlines, by id(item): [url id, sid, event]
    real = server.events

    def uid(it, sid):
        u = it["url"]
        if u not in urls:
            urls[u] = len(meta)
            meta.append((u, sid, it["title"]))
        return urls[u]

    def events(items, tk=None, now=None):
        ev = real(items, tk, now)
        seen.clear()
        for sid, its in items.items():
            for it in its:
                seen[id(it)] = [uid(it, sid), sid, ev.get(id(it))]
        return ev

    window = server.Window()
    headlines, state = window.headlines, {}

    def capture(now):
        feeds, pull, live = headlines(now)
        state["pull"], state["live"] = pull, {id(it) for its in live.values() for it in its}
        return feeds, pull, live

    window.headlines = capture
    server.events = events
    polls, last, at, started = [], None, None, time.time()

    def frame(t):
        stories, words = server.score(window, t, save=False)
        pull, live = state["pull"], state["live"]
        heads = [(u, sid, round(pull.get(k, 0.0), 4), ev, k in live) for k, (u, sid, ev) in seen.items()]
        ws = [{"key": w["key"], "label": w["label"], "score": w["score"], "surge": w.get("surge", 0.0),
               "recent": w.get("recent", 0.0), "fresh": w.get("fresh", 0.0), "sources": w["sources"],
               "stories": [urls[stories[i]["url"]] for i, _ in w["items"]]} for w in words]
        polls.append({"t": t, "heads": heads, "words": ws})
        if len(polls) % 120 == 0:
            print(f"  {len(polls)} polls, {time.strftime('%H:%M', time.gmtime(t))} UTC, {time.time() - started:.0f}s",
                  flush=True)

    try:
        for t, sid, items in server.logged(since - server.WINDOW, None, db):
            if t > until:
                break
            if last is not None and t != last and last >= since and (at is None or last - at >= step - 5):
                frame(last)
                at = last
            window.add(sid, items, t)
            last = t
        if last is not None and last >= since:
            frame(last)
    finally:
        server.events = real
    return {"meta": meta, "polls": polls, "since": since, "until": until}


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", required=True)
    ap.add_argument("--hours", type=float, default=48)
    ap.add_argument("--out", default=os.path.join(HERE, "e5_polls.pkl.gz"))
    a = ap.parse_args()
    data = record(a.db, a.hours)
    with gzip.open(a.out, "wb") as f:
        pickle.dump(data, f)
    print(f"{len(data['polls'])} polls, {len(data['meta'])} headlines -> {a.out}")

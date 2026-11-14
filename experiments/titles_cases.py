#!/usr/bin/env python3
"""Phase 2 step 3, the title bake-off: the cases. Replays a fact store through today's rules (persistent events,
tracker.py) and picks events to title, each as it stood 30 minutes after its birth (or at its end, if sooner): its
headlines with their sources, descriptions and pulls, and the cloud words it carried. Writes titles_cases.json and
titles_cases.md (for reading them).

The pick, so the set covers what the page will meet: the 30 events with 2+ sources that rose highest (by peak surge),
the 12 single-source ones that rose highest (mostly Google Trends searches, which top the surge ranking), and 8 at
random from the rest, plus any event whose headlines mention --include (the FAA ground stop by default).

Dev only. Run: python3 experiments/titles_cases.py --db FILE [--hours 24]
"""
import argparse, json, os, random, sys, time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
import embed, metrics, server

AGE = 30 * 60       # the moment a case is taken: half an hour after birth, when a first title is due
MULTI, SINGLE, RANDOM = 30, 12, 8


def collect(db, hours, embedder):
    """{event id: case} for every event seen with 2+ headlines, at AGE (or its last sighting before that)."""
    held = {}
    real = server.events

    def ev(items, tk=None, now=None):
        held["tk"] = tk
        return real(items, tk, now)

    server.events = ev
    until = metrics.latest(None, db)
    cases, peak = {}, {}
    try:
        for t, stories, words, events in metrics.polls(until - hours * 3600, until, 60, embedder, None, db):
            tk = held["tk"]
            byword: dict[int, list[tuple[float, str]]] = {}
            for w in words:   # a word belongs to the event its stories mostly come from
                pulls: dict[int, float] = {}
                for n, p in w["items"]:
                    k = stories[n].get("event")
                    if k is not None and k > 0:
                        pulls[k] = pulls.get(k, 0.0) + p
                if pulls:
                    byword.setdefault(max(pulls, key=pulls.get), []).append((w["score"], w["label"]))
            for k, heads in events.items():
                e = tk.alive.get(k)
                if k <= 0 or e is None:
                    continue
                peak[k] = max(peak.get(k, 0.0), e.surge)
                if k in cases and cases[k]["age"] >= AGE // 60:
                    continue
                seen = {}
                for sid, it, p in sorted(heads, key=lambda h: -h[2]):
                    seen.setdefault(it["url"], {"source": sid, "title": it["title"], "desc": (it.get("desc") or "")[:300],
                                                "pull": round(p, 3)})
                cases[k] = {"id": f"e{k}", "event": k, "t": t, "at": time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(t)),
                            "age": round((t - e.born) / 60), "sources": sorted({h["source"] for h in seen.values()}),
                            "words": [label for _, label in sorted(byword.get(k, []), reverse=True)][:6],
                            "headlines": list(seen.values())}
    finally:
        server.events = real
    for k, c in cases.items():
        c["peak_surge"] = round(peak.get(k, 0.0), 3)
    return cases


def pick(cases, include):
    born_late = [c for c in cases.values() if c["age"] >= 5]   # seen for a while: not a flicker
    multi = sorted((c for c in born_late if len(c["sources"]) >= 2), key=lambda c: -c["peak_surge"])[:MULTI]
    single = sorted((c for c in born_late if len(c["sources"]) == 1), key=lambda c: -c["peak_surge"])[:SINGLE]
    chosen = {c["event"]: dict(c, tags=["multi-source"]) for c in multi}
    chosen.update({c["event"]: dict(c, tags=["single-source"]) for c in single})
    rest = [c for c in born_late if c["event"] not in chosen]
    for c in random.Random(0).sample(rest, min(RANDOM, len(rest))):
        chosen[c["event"]] = dict(c, tags=["random"])
    for c in cases.values():
        if include and any(include.lower() in h["title"].lower() for h in c["headlines"]):
            chosen.setdefault(c["event"], dict(c, tags=[]))["tags"].append(f"has '{include}'")
    return sorted(chosen.values(), key=lambda c: c["t"])


def markdown(cases):
    out = ["# Title bake-off: cases", "", f"{len(cases)} events, each 30 minutes after its birth (or when last seen).",
           "", "| id | when | tags | sources | headlines | peak surge | cloud words |", "|---|---|---|---|---|---|---|"]
    for c in cases:
        out.append(f"| {c['id']} | {c['at']} | {', '.join(c['tags'])} | {', '.join(c['sources'])} | {len(c['headlines'])} "
                   f"| {c['peak_surge']} | {', '.join(c['words'][:4])} |")
    for c in cases:
        out += ["", f"## {c['id']} ({c['at']}, {c['age']}m old)", ""]
        for h in c["headlines"]:
            out.append(f"- `{h['source']}` {h['title'].replace('|', '/')}" + (f"  \n  _{h['desc'][:140]}_" if h["desc"] else ""))
    return "\n".join(out) + "\n"


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--db", required=True)
    p.add_argument("--hours", type=float, default=24)
    p.add_argument("--include", default="ground stop")
    a = p.parse_args(argv)
    embedder, why = embed.load()
    if not embedder:
        sys.exit(f"embeddings off ({why})")
    cases = pick(collect(a.db, a.hours, embedder), a.include)
    with open(os.path.join(HERE, "titles_cases.json"), "w") as f:
        json.dump(cases, f, indent=1, ensure_ascii=False)
    with open(os.path.join(HERE, "titles_cases.md"), "w") as f:
        f.write(markdown(cases))
    print(f"{len(cases)} cases -> experiments/titles_cases.json, titles_cases.md")


if __name__ == "__main__":
    main()

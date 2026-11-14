#!/usr/bin/env python3
"""E3: signatures in event matching (Phase 2 step 3). Does a signature (signature.py's TF-IDF words) help the tracker
decide, together with the embedding, (1) whether a new headline joins an event, and (2) whether a "new" event is an
ended one coming back?

  joins    E1's 137 hand-labelled join tests (e1_join_pairs.jsonl + e1_join_labels.json): E same event, T same kind,
           U unrelated. For each rule, how many E it wrongly refuses (each one a false new event) and how many T and
           U it wrongly takes in (a stray in an event). Today's rule: embedding >= 0.4.
  revival  replays a fact store through today's rules and, at each event's birth, finds the most alike event that
           ended in the REVIVE hours before (by signature and by embedding), so the pairs can be labelled: is the
           newborn that story coming back? -> e3_revival.json, e3_revival.md. Replayed with joins by embedding
           alone (the rules before E3), as the labels in e3_revival_labels.json were made.
  e3_revived.json: every revival tracker.py itself made with looser bars and the join gate on, labelled (made with a
           patched Tracker._revive over the same replay; kept as data).

Background for signatures (how common each term is): in joins, the day's events (titles_events_all.json); in revival,
the events alive at that moment plus the ended candidates, as the tracker would have them.
Dev only. Run: .venv/bin/python experiments/e3_matching.py [joins] [revival --db FILE --hours 30]
"""
import argparse, json, math, os, sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, ".."))
import embed, signature as sg

REVIVE = 24 * 3600   # how far back an ended event can come back from


def vector(heads, df, n):
    """{term: weight} of a group of headlines, as signature() weighs them."""
    counts = {}
    for h in heads:
        for t in sg.terms(h):
            counts[t] = counts.get(t, 0) + 1
    return {t: c / len(heads) * math.log((1 + n) / (1 + df.get(t, 0))) for t, c in counts.items()} if heads else {}


def cosine(a, b):
    dot = sum(v * b.get(k, 0.0) for k, v in a.items())
    na, nb = math.sqrt(sum(v * v for v in a.values())), math.sqrt(sum(v * v for v in b.values()))
    return dot / (na * nb) if na and nb else 0.0


def centroid(emb, texts):
    v = sum(emb.vec(x) for x in texts)
    return v / (float((v @ v) ** 0.5) or 1.0)


def joins(emb):
    pairs = [json.loads(l) for l in open(os.path.join(HERE, "e1_join_pairs.jsonl"))]
    labels = json.load(open(os.path.join(HERE, "e1_join_labels.json")))["labels"]
    events = json.load(open(os.path.join(HERE, "titles_events_all.json")))
    df, n = sg.background(events), len(events)
    rows = []
    for i, lab in labels.items():
        p = pairs[int(i)]
        if not p["event"]:
            continue
        e = float(emb.vec(p["text"]) @ centroid(emb, p["event"]))
        s = cosine(vector([p["text"]], df, n), vector(p["event"], df, n))
        rows.append((lab, e, s, p["text"], p["event"][:3]))
    by = {k: [r for r in rows if r[0] == k] for k in "ETU"}
    print(f"joins: {len(by['E'])} same event, {len(by['T'])} same kind, {len(by['U'])} unrelated")
    print(f"{'rule':38s} {'E refused':>9s} {'T taken':>8s} {'U taken':>8s}")

    def report(name, ok):
        r = {k: sum(1 for x in v if ok(x[1], x[2])) for k, v in by.items()}
        print(f"{name:38s} {len(by['E']) - r['E']:4d} {(len(by['E']) - r['E']) / len(by['E']):4.0%} "
              f"{r['T']:3d} {r['T'] / len(by['T']):4.0%} {r['U']:3d} {r['U'] / len(by['U']):4.0%}")

    for a in (0.4, 0.45, 0.5, 0.55):
        report(f"embedding >= {a}", lambda e, s, a=a: e >= a)
    for s0 in (0.05, 0.1, 0.15, 0.2, 0.3):
        report(f"signature >= {s0}", lambda e, s, s0=s0: s >= s0)
    for a, s0 in ((0.4, 0.05), (0.4, 0.1), (0.35, 0.1), (0.3, 0.1), (0.35, 0.15)):
        report(f"emb >= {a} and sig >= {s0}", lambda e, s, a=a, s0=s0: e >= a and s >= s0)
    for a, b, s0 in ((0.4, 0.3, 0.2), (0.4, 0.3, 0.3), (0.45, 0.3, 0.2), (0.5, 0.3, 0.2), (0.5, 0.35, 0.15)):
        report(f"emb >= {a}, or >= {b} with sig >= {s0}",
               lambda e, s, a=a, b=b, s0=s0: e >= a or (e >= b and s >= s0))
    for w, c in ((0.5, 0.3), (0.5, 0.25), (0.7, 0.3), (0.7, 0.35)):
        report(f"{w}·emb + {1 - w:.1f}·sig >= {c}", lambda e, s, w=w, c=c: w * e + (1 - w) * s >= c)
    return rows


def revival(emb, db, hours, gate=False):
    import metrics, server, tracker
    if not gate:   # the rules the labels (e3_revival_labels.json) were made under: joins by embedding alone
        tracker.SIG_JOIN = -1.0
    held, texts, titles = {}, {}, {}
    real = server.events

    def ev(items, tk=None, now=None):
        held["tk"] = tk
        for its in items.values():
            for it in its:
                texts[it["url"]] = tracker.event_text(it)
                titles[it["url"]] = it["title"]
        return real(items, tk, now)

    server.events = ev
    until = metrics.latest(None, db)
    members: dict[int, set] = {}   # every url an event ever owned
    alive_at: dict[int, float] = {}   # event -> last poll it was alive
    ended: dict[int, float] = {}
    seen, fresh, out = set(), True, []
    try:
        for t, *_ in metrics.polls(until - hours * 3600, until, 60, emb, None, db):
            tk = held["tk"]
            for u, k in tk.owner.items():
                members.setdefault(k, set()).add(u)
            for k in list(alive_at):
                if k not in tk.alive and k not in ended:
                    ended[k] = alive_at[k]
            born = [k for k in tk.alive if k not in seen]
            for k in tk.alive:
                alive_at[k] = t
            seen |= set(tk.alive)
            if fresh:   # the first poll's events are the baseline, not births
                fresh = False
                continue
            pool = {k: e for k, e in ended.items() if t - e <= REVIVE}
            if not born or not pool:
                continue
            heads = {k: sorted({titles[u] for u in members.get(k, ()) if u in titles}) for k in set(tk.alive) | set(pool)}
            df, n = sg.background(heads), len(heads)
            vecs = {k: vector(heads[k], df, n) for k in pool}
            said = {k: [texts[u] for u in members.get(k, ()) if u in texts] for k in set(tk.alive) | set(pool)}
            tdf = sg.background(said)   # as the tracker sees them: title and description (tracker.event_text)
            cents = {k: centroid(emb, [texts[u] for u in members[k] if u in texts]) for k in pool}
            for k in born:
                mine = [u for u in members.get(k, ()) if u in texts]
                if len(mine) < 2:
                    continue
                v, c = vector(heads[k], df, n), centroid(emb, [texts[u] for u in mine])
                sig = {j: cosine(v, vecs[j]) for j in pool}
                em = {j: float(c @ cents[j]) for j in pool}
                bs, be = max(sig, key=sig.get), max(em, key=em.get)
                by_text = cosine(vector(said[k], tdf, n), vector(said[bs], tdf, n))
                out.append({"t": t, "id": k, "parent": tk.alive[k].parent, "heads": heads[k],
                            "sig": {"id": bs, "sim": round(sig[bs], 3), "emb": round(em[bs], 3), "text": round(by_text, 3),
                                    "ago": round((t - pool[bs]) / 60), "heads": heads[bs][:5]},
                            "emb": {"id": be, "sim": round(em[be], 3), "sig": round(sig[be], 3),
                                    "ago": round((t - pool[be]) / 60), "heads": heads[be][:5]}})
    finally:
        server.events = real
    with open(os.path.join(HERE, "e3_revival.json"), "w") as f:
        json.dump(out, f, indent=1)
    lines = ["# E3 revival candidates: each newborn event and the most alike event that ended in the 24h before", ""]
    for i, r in enumerate(sorted(out, key=lambda r: -max(r["sig"]["sim"], r["emb"]["sim"]))):
        lines.append(f"## {i} · new {r['id']} (parent {r['parent']})")
        lines += [f"- {h}" for h in r["heads"][:4]]
        for kind in ("sig", "emb"):
            c = r[kind]
            other = "emb" if kind == "sig" else "sig"
            lines.append(f"**best by {kind}: {c['id']}**, sig {c['sim'] if kind == 'sig' else c['sig']}, "
                         f"emb {c['emb'] if kind == 'sig' else c['sim']}, ended {c['ago']}m before")
            lines += [f"  - {h}" for h in c["heads"][:3]]
            if r["sig"]["id"] == r["emb"]["id"]:
                break
        lines.append("")
    with open(os.path.join(HERE, "e3_revival.md"), "w") as f:
        f.write("\n".join(lines) + "\n")
    print(f"revival: {len(out)} births with a candidate -> experiments/e3_revival.md")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("parts", nargs="*", default=["joins"])
    ap.add_argument("--db")
    ap.add_argument("--hours", type=float, default=30)
    a = ap.parse_args()
    emb, why = embed.load()
    if not emb:
        sys.exit(why)
    if "joins" in a.parts:
        joins(emb)
    if "revival" in a.parts:
        revival(emb, a.db, a.hours)


if __name__ == "__main__":
    main()

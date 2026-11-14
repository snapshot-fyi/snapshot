#!/usr/bin/env python3
"""Event signatures: a few words that pin down what an event is about and set it apart from the other events, both
as an at-a-glance anchor on the page and as a key for matching ("is this headline, or this returning story, that
event?"). Not a sentence: "Jake Bauers · Red Sox · deal".

Class-based TF-IDF (as BERTopic names its topics): a word's weight in an event is the share of the event's headlines
that use it, times how rare it is among the day's events, log((1 + N) / (1 + events using it)). Words two headlines
use side by side ("Red Sox", "Jake Bauers") are kept together as one term. Shown: the top terms used by 2+ headlines,
up to SHOW words, so nothing appears that only one headline says.

Two free tests:
  display   the signature of each bake-off case (titles_cases.json) beside Opus's title -> signatures_display.md
  matching  E1's hand-labelled join tests (e1_join_pairs.jsonl + e1_join_labels.json): AUC of signature similarity
            (cosine of TF-IDF vectors) for same event (E) against same kind (T) and unrelated (U), beside the
            embedding's, and the two combined; plus the FAA probe (nationwide headlines against NYC's ground stop)

Background (how common each word is): every event of production's 24 hours to 2026-11-14 15:40 UTC
(titles_events_all.json, from titles_cases.collect()).
Run: python3 experiments/signatures.py
"""
import json, math, os, re, sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, ".."))
import titles_bakeoff as b
import titles_phrases as ph
from e1_embed_compare import NATIONAL, NYC, auc

SHOW = 6   # words shown at most
STOP = b.STOP | ph.EDGE | set("will has have had not no more most can could would should may might just also via than "
                              "vs v live updates update watch video report reports news today latest week".split())


def strip(text):
    """Without a trailing " | Publisher" or " - Publisher"."""
    head, sep, tail = text.rpartition(" | ")
    return b.clean(head if sep and len(tail.split()) <= 4 else text)


def terms(text):
    """A headline's terms: its content words (normalised, as written), with words two headlines will put side by
    side kept as bigrams too, so "Red Sox" can win as one term."""
    toks = [(n, w) for n, w in ph.tokens(strip(text)) if n not in STOP and not n.isdigit() or (n.isdigit() and len(n) > 2)]
    out = {n: w for n, w in toks}
    for (a, wa), (c, wc) in zip(toks, toks[1:]):
        out[f"{a} {c}"] = f"{wa} {wc}"
    return out


def background(events):
    """{term: how many events use it}, and the number of events."""
    df: dict[str, int] = {}
    for heads in events.values():
        for t in set().union(*(terms(h) for h in heads)) if heads else set():
            df[t] = df.get(t, 0) + 1
    return df, len(events)


def weights(heads, df, n):
    """{term: weight} for a group of headlines (an event), and how each term is written."""
    counts: dict[str, int] = {}
    spell: dict[str, str] = {}
    for h in heads:
        for t, w in terms(h).items():
            counts[t] = counts.get(t, 0) + 1
            spell.setdefault(t, w)
    idf = lambda t: math.log((1 + n) / (1 + df.get(t, 0)))
    return {t: c / len(heads) * idf(t) for t, c in counts.items()}, counts, spell


def signature(heads, df, n):
    """The words shown for an event: its heaviest terms used by 2+ headlines (a name or pair two headlines put side
    by side stays whole: "Jake Bauers", "Red Sox"), up to SHOW words, in the order headlines tend to put them. With
    fewer than two such terms, the heaviest terms of any one headline make up the rest."""
    w, counts, spell = weights(heads, df, n)
    pos: dict[str, list[float]] = {}   # where in its headlines each term sits, 0 first word .. 1 last
    for h in heads:
        ts = list(terms(h))
        singles = [t for t in ts if " " not in t]
        for i, t in enumerate(singles):
            pos.setdefault(t, []).append(i / max(1, len(singles) - 1))
        for t in ts:
            if " " in t:
                a, _ = t.split()
                pos.setdefault(t, []).append(pos[a][-1])

    def whole(t):   # a word that two headlines mostly use inside a pair is shown as that pair
        pairs = [p for p in counts if " " in p and t in p.split() and counts[p] >= 2 and counts[p] >= 0.6 * counts[t]]
        return max(pairs, key=lambda p: counts[p]) if pairs else t

    def pick(cands):
        shown, used = [], set()
        for t in sorted(cands, key=lambda t: -w[t]):
            t = whole(t)
            parts = set(t.split())
            if parts & used:
                continue
            if sum(len(spell[s].split()) for s in shown) + len(parts) > SHOW:
                break
            shown.append(t)
            used |= parts
        return shown

    shown = pick([t for t in w if counts[t] >= 2 and " " not in t])
    if len(shown) < 2:   # little the headlines share: lean on the heaviest words any of them use
        shown += [t for t in pick([t for t in w if " " not in t]) if not set(t.split()) & {p for s in shown for p in s.split()}][:3]
    shown.sort(key=lambda t: sum(pos.get(t, [1])) / len(pos.get(t, [1])))
    return " · ".join(spell[t] for t in shown)


def cosine(a, bb):
    dot = sum(v * bb.get(k, 0.0) for k, v in a.items())
    na, nb = math.sqrt(sum(v * v for v in a.values())), math.sqrt(sum(v * v for v in bb.values()))
    return dot / (na * nb) if na and nb else 0.0


def display(df, n):
    cases = b.load_cases()
    opus = json.load(open(os.path.join(b.OUT, "opus.json")))
    lines = ["# Event signatures beside Opus's titles", "",
             "| case | sources | signature (free) | Opus 5.5 title |", "|---|---|---|---|"]
    for c in cases:
        heads = [t for t, _ in b.headline_lines(c)]
        lines.append(f"| {c['id']} | {len(c['sources'])} | {signature(heads, df, n) or '—'} | {opus[c['id']]['title']} |")
    with open(os.path.join(HERE, "signatures_display.md"), "w") as f:
        f.write("\n".join(lines) + "\n")
    return cases


def matching(df, n):
    import embed
    emb, why = embed.load()
    if not emb:
        sys.exit(why)
    pairs = [json.loads(l) for l in open(os.path.join(HERE, "e1_join_pairs.jsonl"))]
    labels = json.load(open(os.path.join(HERE, "e1_join_labels.json")))["labels"]

    def sig_sim(text, group):
        return cosine(weights([text], df, n)[0], weights(group, df, n)[0])

    def emb_sim(text, group):
        c = sum(emb.vec(g) for g in group)
        return float(emb.vec(text) @ c / (float((c @ c) ** 0.5) or 1))

    out = {}
    for name, fn in (("embedding (potion)", emb_sim), ("signature", sig_sim),
                     ("both (mean)", lambda t, g: (emb_sim(t, g) + sig_sim(t, g)) / 2)):
        by: dict[str, list[float]] = {"E": [], "T": [], "U": []}
        for i, lab in labels.items():
            p = pairs[int(i)]
            if p["event"]:
                by[lab].append(fn(p["text"], p["event"]))
        nat_nyc = sum(fn(t, NYC) for t in NATIONAL) / len(NATIONAL)
        nat_nat = sum(fn(t, [o for o in NATIONAL if o != t]) for t in NATIONAL) / len(NATIONAL)
        out[name] = (auc(by["E"], by["T"]), auc(by["E"], by["U"]), auc(by["E"], by["T"] + by["U"]), nat_nyc, nat_nat,
                     {k: len(v) for k, v in by.items()})
    return out


def main():
    events = json.load(open(os.path.join(HERE, "titles_events_all.json")))
    df, n = background(events)
    display(df, n)
    print("display -> experiments/signatures_display.md")
    res = matching(df, n)
    counts = next(iter(res.values()))[5]
    print(f"\nmatching, {counts['E']} same-event, {counts['T']} same-kind, {counts['U']} unrelated pairs (AUC: 1 perfect, 0.5 chance)")
    print(f"{'':20s} {'E vs T':>7s} {'E vs U':>7s} {'E vs all':>8s} | FAA: national→NYC  national→national  gap")
    for name, (et, eu, etu, nyc, nat, _) in res.items():
        print(f"{name:20s} {et:7.2f} {eu:7.2f} {etu:8.2f} |       {nyc:5.2f}             {nat:5.2f}        {nat - nyc:+.2f}")


if __name__ == "__main__":
    main()

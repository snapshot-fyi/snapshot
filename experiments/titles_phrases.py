#!/usr/bin/env python3
"""Title bake-off, free phrase methods: a 3-5 word title built only from words that 2+ of an event's headlines use,
so it can't say anything the headlines don't agree on.

  ngram      the longest run of words (2-5) that appears, in that order, in 2+ different headlines; ties go to the run
             more headlines share, then the earlier one
  wordgraph  multi-sentence compression (Filippova 2010), cut down: keep each headline's words that 2+ headlines use,
             link each kept word to the next kept word in the same headline (weight: how many headlines make that
             step), and take the heaviest path of 3-5 words, starting where headlines start

Writes titles_out/ngram.json and titles_out/wordgraph.json for titles_bakeoff.py grade.
Run: python3 experiments/titles_phrases.py
"""
import json, os, re, sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import titles_bakeoff as b

EDGE = set("a an the of in on at to for from by with and or as is are was were be after over into amid".split())


def tokens(title):
    """[(normalised, as written)] for each word of a headline."""
    out = []
    for w in re.findall(r"\w[\w'’.&-]*", title):
        w = re.sub(r"['’]s?$|\.$", "", w) if not re.fullmatch(r"(\w\.)+", w) else w   # Wake Forest’s -> Wake Forest
        if w:
            out.append((b.stem(w.lower().replace("’", "'")), w))
    return out


def shared(heads):
    """Normalised words used by 2+ different headlines."""
    count = {}
    for h in heads:
        for n in {n for n, _ in h}:
            count[n] = count.get(n, 0) + 1
    return {n for n, c in count.items() if c >= 2}


def trim(words):
    """No function words at either end ("ground stop on" -> "ground stop")."""
    while words and words[0][0] in EDGE:
        words = words[1:]
    while words and words[-1][0] in EDGE:
        words = words[:-1]
    return words


def ngram(heads):
    best, key = None, None
    for n in range(5, 1, -1):
        seen = {}
        for i, h in enumerate(heads):
            for j in range(len(h) - n + 1):
                g = tuple(x for x, _ in h[j:j + n])
                seen.setdefault(g, {"heads": set(), "words": h[j:j + n], "at": (i, j)})["heads"].add(i)
        for g, v in seen.items():
            words = trim(v["words"])
            if len(v["heads"]) >= 2 and len(words) >= 2:
                k = (len(words), len(v["heads"]), -v["at"][0], -v["at"][1])
                if key is None or k > key:
                    best, key = words, k
    return " ".join(w for _, w in best) if best else ""


def wordgraph(heads):
    keep = shared(heads) - EDGE
    edges, starts, spell = {}, {}, {}
    for h in heads:
        kept = [(n, w) for n, w in h if n in keep]
        for n, w in kept:
            spell.setdefault(n, w)
        if kept:
            starts[kept[0][0]] = starts.get(kept[0][0], 0) + 1
        for (a, _), (c, _) in zip(kept, kept[1:]):
            if a != c:
                edges[(a, c)] = edges.get((a, c), 0) + 1
    nxt = {}
    for (a, c), w in edges.items():
        nxt.setdefault(a, []).append((c, w))
    best, score = [], 0.0

    def walk(path, total):
        nonlocal best, score
        if 3 <= len(path) <= 5 and total / (len(path) - 1) * len(path) ** 0.5 > score:
            best, score = list(path), total / (len(path) - 1) * len(path) ** 0.5
        if len(path) == 5:
            return
        for c, w in nxt.get(path[-1], []):
            if c not in path and w >= 2:   # a step at least two headlines take
                walk(path + [c], total + w)

    for s in sorted(starts, key=lambda s: -starts[s]):
        walk([s], 0.0)
    if not best:   # nothing three long: the best shared pair
        pairs = sorted(((w, a, c) for (a, c), w in edges.items() if w >= 2), reverse=True)
        best = [pairs[0][1], pairs[0][2]] if pairs else []
    return " ".join(spell[n] for n in best)


def main():
    cases = b.load_cases()
    for name, fn in (("ngram", ngram), ("wordgraph", wordgraph)):
        out = {}
        for c in cases:
            heads = [tokens(t) for t, _ in b.headline_lines(c)]
            out[c["id"]] = {"title": fn(heads), "label": ""}
        with open(os.path.join(b.OUT, f"{name}.json"), "w") as f:
            json.dump(out, f, indent=1, ensure_ascii=False)
        print(f"{name}: {sum(1 for v in out.values() if v['title'])}/{len(cases)} titled")


if __name__ == "__main__":
    main()

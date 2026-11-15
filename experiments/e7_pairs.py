#!/usr/bin/env python3
"""EXPERIMENTAL, not used by the app. E7 step 1: pick the grouping test set. From two days of production's headlines
(experiments/e7_headlines.json: each unique headline as the page's working item, with the hours it was live), take
pairs that were live in the same hour (so the grouping could have compared them), score them with the current model,
and sample across bands of similarity, most of them near the grouping threshold, where mistakes happen. Pairs inside
one story (a Google trend and its headlines, a Lemmy cross-post) are left out: they are merged whatever the model says.

Writes experiments/e7_pairs.json: [{id, a, b, potion}] with a and b as {sid, title, desc}. Labels go in
experiments/e7_labels.json. Run: .venv/bin/python experiments/e7_pairs.py
"""
import json, os, random, sys
from collections import Counter, defaultdict

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
import numpy as np
import embed

BANDS = [(0.15, 0.25, 15), (0.25, 0.32, 20), (0.32, 0.38, 25), (0.38, 0.45, 25), (0.45, 0.60, 20), (0.60, 1.01, 15)]
SEED = 7


def text(it):
    return embed.text(it["title"], it.get("desc"))


def main():
    items = json.load(open(os.path.join(HERE, "e7_headlines.json")))
    emb, why = embed.load()
    if not emb:
        sys.exit(why)
    vec = np.array([emb.vec(text(it)) for it in items])
    by_hour = defaultdict(list)
    for i, it in enumerate(items):
        for h in it["hours"]:
            by_hour[h].append(i)
    pairs: dict[tuple[int, int], float] = {}
    for idx in by_hour.values():
        idx = np.array(idx)
        sims = vec[idx] @ vec[idx].T
        for x in range(len(idx)):
            for y in range(x + 1, len(idx)):
                s = sims[x, y]
                if s >= 0.15:
                    i, j = sorted((int(idx[x]), int(idx[y])))
                    a, b = items[i], items[j]
                    if a["sid"] == b["sid"] and a.get("story") and a.get("story") == b.get("story"):
                        continue   # one story: merged anyway
                    if a["title"].strip().lower() == b["title"].strip().lower():
                        continue   # the same words: nothing to decide
                    pairs[(i, j)] = float(s)
    rng = random.Random(SEED)
    chosen, used = [], Counter()
    for lo, hi, n in BANDS:
        band = [(p, s) for p, s in pairs.items() if lo <= s < hi]
        rng.shuffle(band)
        took, same, new = 0, 0, 0
        for (i, j), s in band:
            if took >= n:
                break
            a, b = items[i]["sid"], items[j]["sid"]
            if a == b and same >= n // 5:
                continue   # mostly cross-source pairs, the case grouping exists for; a fifth from one source
            if {"twitch", "lemmy"} & {a, b} and new >= n // 4:
                continue   # Twitch and Lemmy have one hour of headlines against two days: about a quarter
            same += a == b
            new += bool({"twitch", "lemmy"} & {a, b})
            if used[i] >= 2 or used[j] >= 2:
                continue   # spread the set over many headlines
            if {items[i]["sid"], items[j]["sid"]} == {"gtrends"} and rng.random() < 0.7:
                continue   # Google Trends is half the headlines: keep it from filling the set
            used[i] += 1
            used[j] += 1
            took += 1
            chosen.append((i, j, s))
    # and 15 more with the newest sources, near the threshold, where Rocket League went wrong
    extra = [(p, s) for p, s in pairs.items() if 0.25 <= s < 0.6 and {"twitch", "lemmy"} & {items[p[0]]["sid"], items[p[1]]["sid"]}
             and items[p[0]]["sid"] != items[p[1]]["sid"]]
    rng.shuffle(extra)
    for (i, j), s in extra:
        if sum(1 for c in chosen if {"twitch", "lemmy"} & {items[c[0]]["sid"], items[c[1]]["sid"]}) >= 20:
            break
        if used[i] >= 2 or used[j] >= 2:
            continue
        used[i] += 1
        used[j] += 1
        chosen.append((i, j, s))
    rng.shuffle(chosen)
    out = [{"id": n, "potion": round(s, 3),
            "a": {k: items[i][k] for k in ("sid", "title", "desc")},
            "b": {k: items[j][k] for k in ("sid", "title", "desc")}} for n, (i, j, s) in enumerate(chosen)]
    with open(os.path.join(HERE, "e7_pairs.json"), "w") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    print(f"{len(pairs)} candidate pairs, {len(out)} chosen;",
          Counter(f"{lo:.2f}-{hi:.2f}" for lo, hi, _ in BANDS for p in out if lo <= p["potion"] < hi),
          Counter("cross" if p["a"]["sid"] != p["b"]["sid"] else "same" for p in out),
          sum(1 for p in out if {"twitch", "lemmy"} & {p["a"]["sid"], p["b"]["sid"]}), "with Twitch or Lemmy")


if __name__ == "__main__":
    main()

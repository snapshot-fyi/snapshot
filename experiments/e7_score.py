#!/usr/bin/env python3
"""EXPERIMENTAL, not used by the app. E7: score embedding models on the grouping test set (experiments/e7_pairs.json,
labelled in e7_labels.json: E should be grouped, T same kind but a separate story, U unrelated).

For each model, each pair's similarity (texts as server.events() embeds them), then:
- AUC: how often an E pair scores above a non-E pair (1.0 perfect, 0.5 chance), overall and against T alone (the
  hard part: same kind of thing, different story);
- best accuracy: the share of pairs a single similarity cut gets right (group if at or above it), at the best cut
  for that model; for the current model also at the grouping threshold it really uses (embed.EVENT_SIMILARITY).
A pair is not the whole grouping (that is average-linkage over many headlines), but a model that can't rank pairs
can't group them.

Dev only: models other than the current one need sentence-transformers and torch.
Run from the project folder: HF_HUB_OFFLINE=1 python experiments/e7_score.py [model names...]
"""
import json, os, sys, time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
import numpy as np
import embed

MODELS = {   # name -> (Hugging Face id, prefix before every text, kwargs); None: the app's own model
    "potion (current)": (None, "", {}),
    "bge-small": ("BAAI/bge-small-en-v1.5", "", {}),
    "qwen3-0.6b": ("Qwen/Qwen3-Embedding-0.6B", "", {}),
    "qwen3-0.6b event": ("Qwen/Qwen3-Embedding-0.6B",
                         "Instruct: Identify the specific news event or topic this headline is about\nQuery: ", {}),
}


def encoder(name):
    hf, prefix, kw = MODELS[name]
    if hf is None:
        emb, why = embed.load()
        if not emb:
            sys.exit(why)
        return lambda ts: np.array([emb.vec(t) for t in ts])
    from sentence_transformers import SentenceTransformer
    m = SentenceTransformer(hf, device="cpu", **kw)
    return lambda ts: m.encode([prefix + t for t in ts], normalize_embeddings=True, batch_size=32)


def auc(pos, neg):
    return sum((p > n) + 0.5 * (p == n) for p in pos for n in neg) / (len(pos) * len(neg)) if pos and neg else None


def accuracy(sims, labels, cut):
    return sum((s >= cut) == (lab == "E") for s, lab in zip(sims, labels)) / len(labels)


def score(name, pairs, labels, sims=None):
    """The metrics for one model, from its similarities (computed here unless given)."""
    t0 = time.time()
    if sims is None:
        enc = encoder(name)
        texts = sorted({embed.text(p[k]["title"], p[k].get("desc")) for p in pairs for k in "ab"})
        vec = dict(zip(texts, enc(texts)))
        sims = [float(vec[embed.text(p["a"]["title"], p["a"].get("desc"))] @ vec[embed.text(p["b"]["title"], p["b"].get("desc"))])
                for p in pairs]
    by = {k: [s for s, lab in zip(sims, labels) if lab == k] for k in "ETU"}
    cuts = sorted(set(sims))
    best = max(cuts, key=lambda c: accuracy(sims, labels, c))
    row = {"model": name, "E_vs_rest": round(auc(by["E"], by["T"] + by["U"]), 3), "E_vs_T": round(auc(by["E"], by["T"]), 3),
           "best_accuracy": round(accuracy(sims, labels, best), 3), "best_cut": round(best, 3),
           "seconds": round(time.time() - t0, 1)}
    if MODELS.get(name, (1,))[0] is None:
        row["accuracy_at_app_threshold"] = round(accuracy(sims, labels, embed.EVENT_SIMILARITY), 3)
    return row, sims


def load():
    pairs = sorted(json.load(open(os.path.join(HERE, "e7_pairs.json"))), key=lambda p: p["id"])
    lab = json.load(open(os.path.join(HERE, "e7_labels.json")))["labels"]
    return pairs, [lab[str(p["id"])] for p in pairs]


if __name__ == "__main__":
    pairs, labels = load()
    for name in sys.argv[1:] or MODELS:
        try:
            print(json.dumps(score(name, pairs, labels)[0]), flush=True)
        except Exception as e:   # a model that no longer loads: report it, go on
            print(json.dumps({"model": name, "failed": f"{type(e).__name__}: {str(e)[:100]}"}), flush=True)

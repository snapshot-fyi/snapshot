#!/usr/bin/env python3
"""E1, embeddings: can a bigger or instruction-tuned model tell "same event" from "same kind of event"? Scores each
model on the hand-labelled join tests (e1_join_labels.json over e1_join_pairs.jsonl) the way early.py's tracker
decides a join: cosine of the new headline to the centroid of its event's headlines. Reports AUC (how often a
same-event pair outscores another pair; 1 perfect, 0.5 chance) for E against T (same kind, different event: the hard
case), E against U, and E against both; plus the FAA probe: the national ground stop's headlines against the regional
NYC ground stop and against each other.

Dev only: needs sentence-transformers and torch, which the server doesn't. Downloads the models on first run.
Run: python3 experiments/e1_embed_compare.py [model names...]
"""
import json, os, sys, time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))

EVENT = "Identify the specific news event this headline reports"
MODELS = {   # name -> (Hugging Face id, prefix put before every text, extra kwargs)
    "potion (current)": (None, "", {}),
    "bge-small": ("BAAI/bge-small-en-v1.5", "", {}),
    "nomic clustering": ("nomic-ai/nomic-embed-text-v1.5", "clustering: ", {"trust_remote_code": True}),
    "qwen3-0.6b plain": ("Qwen/Qwen3-Embedding-0.6B", "", {}),
    "qwen3-0.6b event": ("Qwen/Qwen3-Embedding-0.6B", f"Instruct: {EVENT}\nQuery: ", {}),
}

NYC = ["Ground stop issued at NYC area airports: what to know",
       "Weather across the northeast causes flight delays, cancellations at Logan, other airports",
       "Flights diverted to Bradley International Airport due to severe weather in NYC"]
NATIONAL = ["All US airports are currently ground stopped",
            "FAA issues nationwide ground stop due to \"extraordinary circumstances\"",
            "FAA imposes nationwide ground stop on all flights",
            "Rare nationwide ground stop ordered at airports over communication issues: FAA",
            "Flights grounded across US due to air traffic control 'communication issue'"]


def encoder(name):
    """texts -> unit vectors (numpy rows)."""
    import numpy as np
    hf, prefix, kw = MODELS[name]
    if hf is None:
        import embed
        emb, why = embed.load()
        if not emb:
            sys.exit(why)
        return lambda texts: np.array([emb.vec(t) for t in texts])
    from sentence_transformers import SentenceTransformer
    model = SentenceTransformer(hf, device="cpu", **kw)
    return lambda texts: model.encode([prefix + t for t in texts], normalize_embeddings=True, batch_size=32)


def auc(pos, neg):
    """Share of (pos, neg) pairs where pos scores higher, ties half."""
    if not pos or not neg:
        return None
    return sum((p > n) + 0.5 * (p == n) for p in pos for n in neg) / (len(pos) * len(neg))


def score(name, pairs, labels):
    import numpy as np
    enc = encoder(name)
    texts = sorted({p["text"] for p in pairs} | {t for p in pairs for t in p["event"]} | set(NYC) | set(NATIONAL))
    t0 = time.time()
    vec = dict(zip(texts, enc(texts)))
    ms = (time.time() - t0) / len(texts) * 1000

    def sim(text, group):
        c = np.mean([vec[g] for g in group], axis=0)
        return float(vec[text] @ c / (np.linalg.norm(c) or 1))

    by = {"E": [], "T": [], "U": []}
    for i, lab in labels.items():
        p = pairs[int(i)]
        if p["event"]:
            by[lab].append(sim(p["text"], p["event"]))
    nat_nyc = [sim(t, NYC) for t in NATIONAL]
    nat_nat = [sim(t, [o for o in NATIONAL if o != t]) for t in NATIONAL]
    return {"model": name, "ms": round(ms, 2),
            "E_vs_T": auc(by["E"], by["T"]), "E_vs_U": auc(by["E"], by["U"]), "E_vs_TU": auc(by["E"], by["T"] + by["U"]),
            "median": {k: round(float(np.median(v)), 3) for k, v in by.items()},
            "faa": {"national_to_nyc": round(float(np.mean(nat_nyc)), 3),
                    "national_to_national": round(float(np.mean(nat_nat)), 3)}}


def main(names):
    pairs = [json.loads(l) for l in open(os.path.join(HERE, "e1_join_pairs.jsonl"))]
    labels = json.load(open(os.path.join(HERE, "e1_join_labels.json")))["labels"]
    print(f"{'model':18s} {'E/T':>5s} {'E/U':>5s} {'E/TU':>5s}  median E   T    U   | FAA: nat-nyc nat-nat  gap | ms/text")
    for name in names or MODELS:
        r = score(name, pairs, labels)
        m, f = r["median"], r["faa"]
        print(f"{name:18s} {r['E_vs_T']:.2f}  {r['E_vs_U']:.2f}  {r['E_vs_TU']:.2f}   {m['E']:.2f} {m['T']:.2f} {m['U']:.2f} |"
              f"      {f['national_to_nyc']:.2f}    {f['national_to_national']:.2f}  {f['national_to_national'] - f['national_to_nyc']:+.2f} |"
              f" {r['ms']}", flush=True)


if __name__ == "__main__":
    main(sys.argv[1:])

#!/usr/bin/env python3
"""EXPERIMENTAL, not used by the app. E6 with other embedding models: does a bigger model keep "Rocket League" out of
the rocket launch event, and can a hint steer it without merging unrelated games?

For each model: embed one poll of every source (experiments/e6_poll.json) as server.events() would, set the grouping
threshold so the plain poll splits into as many events as the current model's does (each model scores similarity on
its own scale), then cluster with each hint in Twitch streams' desc. Reports, per model and hint: events, the biggest
Twitch event, events shared by Twitch and other sources, whether Minecraft keeps its YouTube link, and Rocket League's
event.

Dev only: needs sentence-transformers and torch (not the server's), and the models in the Hugging Face cache.
Run from the project folder: HF_HUB_OFFLINE=1 python experiments/e6_models.py [POLL.json [model names...]]
"""
import json, os, sys, time
from collections import defaultdict

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
import numpy as np
import embed, schema

MODELS = {   # name -> (Hugging Face id, prefix before every text, kwargs); None: the app's own model
    "potion (current)": (None, "", {}),
    "bge-small": ("BAAI/bge-small-en-v1.5", "", {}),
    "nomic clustering": ("nomic-ai/nomic-embed-text-v1.5", "clustering: ", {"trust_remote_code": True}),
    "qwen3-0.6b": ("Qwen/Qwen3-Embedding-0.6B", "", {}),
    "qwen3-0.6b event": ("Qwen/Qwen3-Embedding-0.6B",
                         "Instruct: Identify the specific news event or topic this headline is about\nQuery: ", {}),
}
NON_GAMES = {"Just Chatting", "IRL", "Music", "Art", "Sports", "Special Events", "Talk Shows & Podcasts", "ASMR",
             "Travel & Outdoors", "Food & Drink", "Science & Technology", "Software and Game Development",
             "Makers & Crafting", "Pools, Hot Tubs, and Beaches", "Politics", "Animals, Aquariums, and Zoos",
             "Fitness & Health"}
HINTS = {
    "none": lambda g, s: "",
    "full": lambda g, s: (f"A live Twitch stream of the video game {g} by {s}" if g and g not in NON_GAMES
                          else f"A live Twitch stream in {g} by {s}" if g else f"A live Twitch stream by {s}"),
    "short": lambda g, s: f"the video game {g}" if g and g not in NON_GAMES else (g or ""),
}


def items(poll):
    out = []
    for sid, e in poll.items():
        facts = schema.upgrade(sid, e["items"], e.get("v"))
        out += [(sid, f.get("extra") or {}, w) for f, w in zip(facts, schema.view(sid, facts))]
    return out


def texts_for(its, hint):
    return [embed.text(w["title"], HINTS[hint](x.get("game"), x.get("streamer")) if sid == "twitch" else w.get("desc"))
            for sid, x, w in its]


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


def groups(vecs, threshold):
    return embed.cluster(vecs, threshold, np)


def calibrate(vecs, target):
    """The threshold that splits vecs into about `target` groups (more groups as it rises)."""
    lo, hi = 0.0, 1.0
    for _ in range(18):
        mid = (lo + hi) / 2
        if len(set(groups(vecs, mid))) < target:
            lo = mid
        else:
            hi = mid
    return hi


def report(its, g):
    ev = defaultdict(list)
    for (sid, x, w), k in zip(its, g):
        ev[k].append((sid, w["title"]))
    tw = [m for m in ev.values() if any(s == "twitch" for s, _ in m)]
    mixed = [m for m in tw if any(s != "twitch" for s, _ in m)]
    rl = next(m for m in ev.values() if any(t.startswith("Rocket League") for _, t in m))
    mc = next(m for m in ev.values() if any(t.startswith("Minecraft ·") for _, t in m))
    rl_with = sorted({s for s, t in rl if not t.startswith("Rocket League")})
    return {"events": len(ev), "biggest_twitch": max(len(m) for m in tw), "shared": len(mixed),
            "minecraft_youtube": any(s == "yt" for s, _ in mc),
            "rocket_league_with": ", ".join(rl_with) or "only Rocket League streams",
            "rl_example": next((t[:50] for s, t in rl if not t.startswith("Rocket League")), "")}


ONLY = set(sys.argv[2:])   # model names to run (the current model always runs first, to set the event count)


def main(path):
    poll = json.load(open(path))
    its = items(poll)
    target = None
    rows = []
    for name in MODELS:
        if ONLY and name not in ONLY and target is not None:
            continue
        t0 = time.time()
        try:
            enc = encoder(name)
            vecs = {h: enc(texts_for(its, h)) for h in HINTS}
        except Exception as e:   # a model whose code no longer loads: skip it, keep the others
            print(f"  ({name}: failed, {type(e).__name__}: {str(e)[:80]})", flush=True)
            continue
        if target is None:   # the current model at its own threshold sets how fine the events are
            th = embed.EVENT_SIMILARITY
            target = len(set(groups(vecs["none"], th)))
        else:
            th = calibrate(vecs["none"], target)
        for h in HINTS:
            r = report(its, groups(vecs[h], th))
            rows.append({"model": name, "threshold": round(th, 3), "hint": h, **r})
            print(json.dumps(rows[-1]), flush=True)
        print(f"  ({name}: {time.time() - t0:.0f}s)", flush=True)
    return rows


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else os.path.join(HERE, "e6_poll.json"))

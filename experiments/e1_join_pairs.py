#!/usr/bin/env python3
"""E1, embeddings: dump every join test of early.py's tracker over a replay, with the full texts on both sides, so
other embedding models can be scored on the same decisions. A join test is one new headline against the headlines of
the event its cluster belongs to. Writes JSON lines: {t, sid, text, event: [texts], sim (current model)}.

Run: python3 experiments/e1_join_pairs.py RAW_DIR SINCE_UNIX HOURS > pairs.jsonl
"""
import json, os, sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import early, embed, metrics


def main(raw, since, hours):
    emb, why = embed.load()
    if not emb:
        sys.exit(why)
    early.JOIN = -1.0   # join everything: every test is recorded, whatever the bar
    tk = early.Tracker(emb)
    texts: dict[str, str] = {}
    now = [0.0]
    real = tk.close

    def close(head, tr):
        sim = real(head, tr)
        if sim is not None:
            sid, it, _ = head
            print(json.dumps({"t": now[0], "sid": sid, "text": embed.text(it["title"], it.get("desc")),
                              "event": [texts[u] for u in sorted(tr.urls) if u in texts], "sim": round(sim, 3)}))
        return sim

    tk.close = close  # type: ignore[method-assign]
    for t, stories, words, events in metrics.polls(raw, since, since + hours * 3600, 60, emb):
        now[0] = t
        for hs in events.values():
            for _, it, _ in hs:
                texts[it["url"]] = embed.text(it["title"], it.get("desc"))
        tk.step(t, events, stories, words)


if __name__ == "__main__":
    main(sys.argv[1], float(sys.argv[2]), float(sys.argv[3]))

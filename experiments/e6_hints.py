#!/usr/bin/env python3
"""EXPERIMENTAL, not used by the app. E6: grouping hints. Clusters one poll of every source (saved from the server's raw
log as {source id: raw-log line}) the way server.events() does, with a hint written into Twitch streams' desc, and
reports how many events there are, the biggest Twitch event, which events mix Twitch with other sources, and where
Rocket League lands. Variants: none, full ("A live Twitch stream of the video game G by S"), game, vg, vgs, thevg,
live, gamer (see hint()). Run: .venv/bin/python experiments/e6_hints.py POLL.json VARIANT
"""
import json, os, sys
from collections import Counter, defaultdict
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import embed, schema, tracker
emb, why = embed.load()
assert emb, why
raw = json.load(open(sys.argv[1]))
NON_GAMES = {"Just Chatting", "IRL", "Music", "Art", "Sports", "Special Events", "Talk Shows & Podcasts", "ASMR",
             "Travel & Outdoors", "Food & Drink", "Science & Technology", "Software and Game Development",
             "Makers & Crafting", "Pools, Hot Tubs, and Beaches", "Politics", "Animals, Aquariums, and Zoos", "Fitness & Health"}
VARIANT = sys.argv[2]
def hint(x):
    g, s = x.get("game"), x.get("streamer")
    if VARIANT == "game": return g or ""
    if VARIANT == "thevg": return f"the video game {g}" if g and g not in NON_GAMES else (g or "")
    if VARIANT == "live": return f"{g} video game livestream" if g and g not in NON_GAMES else f"{g} livestream"
    if VARIANT == "gamer": return f"{s} playing the video game {g}" if g and g not in NON_GAMES else f"{s}, {g}"
    if VARIANT == "vg": return (g + " (video game)") if g and g not in NON_GAMES else (g or "")
    if VARIANT == "vgs": return (f"{g} (video game), streamed by {s}") if g and g not in NON_GAMES else f"{g}, streamed by {s}"
    if not g: return f"A live Twitch stream by {s}"   # "full"
    if g in NON_GAMES: return f"A live Twitch stream in {g} by {s}"
    return f"A live Twitch stream of the video game {g} by {s}"
def run(use_hint):
    items = []
    for sid, e in raw.items():
        facts = schema.upgrade(sid, e["items"], e.get("v"))
        for f, w in zip(facts, schema.view(sid, facts)):
            if sid == "twitch" and use_hint: w["desc"] = hint(f.get("extra") or {})
            items.append((sid, w))
    texts = [tracker.Tracker.text(w) if hasattr(tracker.Tracker, "text") else embed.text(w["title"], w.get("desc")) for _, w in items]
    ev = emb.events(texts)
    groups = defaultdict(list)
    for (sid, w), t in zip(items, texts): groups[ev[t]].append((sid, w["title"]))
    return groups
for use in ((VARIANT != "none"),):
    g = run(use)
    tw = {e: m for e, m in g.items() if any(s == "twitch" for s, _ in m)}
    mixed = {e: m for e, m in tw.items() if any(s != "twitch" for s, _ in m)}
    print(f"\n=== hint {use}: {len(g)} events overall; Twitch streams in {len(tw)} events; biggest Twitch event "
          f"{max(len(m) for m in tw.values())} streams; {len(mixed)} events mix Twitch with other sources")
    for e, m in mixed.items():
        print("   mixed:", [f"{s}: {t[:45]}" for s, t in m][:6])
    for e, m in g.items():
        if any("Rocket League" in t for _, t in m):
            print("   Rocket League's event:", [f"{s}: {t[:40]}" for s, t in m][:8])
    big = sorted(tw.values(), key=len, reverse=True)[:3]
    for m in big: print("   big Twitch event:", Counter(t.split(' · ')[0] for _, t in m).most_common(4))

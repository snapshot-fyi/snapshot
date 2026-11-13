"""Snapshot's scoring: turn every source's items into ranked cloud words. Stdlib only.

A word's pull from one item is that item's share of its feed's biggest count (or its rank, when the feed has no counts),
between 0.35 and 1. A story adds its pull once, however many of its items repeat the word. Only words found in two or
more separate stories make the cloud, boosted by how many sources carry them.

Given a related(title_a, title_b) test (see embed.py), two stories only count if some pair of their headlines is about
the same thing, so "Six" in a measles story and a film story no longer makes a repeat.
"""
import re

# Bump this whenever the scoring changes: scores then shift for every word, so the server restarts usual levels
# instead of reading the shift as every word rising. 2: no phrase fusing, more stories per source.
RULES_VERSION = 2

STOP = set("""
a an the and or but if of to in on at by for with from as into over under about after before up down out off
than then so not no nor too very can could should would will just is are was were be been being am do does did
done has have had having it its this that these those there here they them their he she his her we our you
your i me my who whom what which when where why how also more most new says say said see get gets got make
makes made via per vs amid one two first last still now today yesterday week year years time like back
announces announce adds add using use used full free best top open built build let lets all any some every
each both few many much other another such own same only even ever never always already again further while
during against between through run runs running bring brings complete setup feature features installer tool
tools report reports live star stars desktop standalone pre-configured preconfigured going go goes take takes
come comes want wants need needs know knows think thinks set part found working next inside analysis heading
him promised alive dead secure suite trainer editor studio backups delta executive relationship care found
working part minutes needed answers wrong featuring global deal device presets re-release anniversary official
trailer teaser video lyric lyrics audio visualizer ft feat
""".split())
ACRONYMS = {"AI", "US", "UK", "EU", "UN", "VA", "TV", "PC", "AR", "VR", "EV", "FBI", "CIA", "NASA", "GPU", "CPU", "IPO"}
MAX_WORDS = 180

_TOKEN = re.compile(r"[^\W_](?:[^\W_]|['’-])*")
_CJK = re.compile(r"[\u3040-\u30ff\u3400-\u9fff]")   # Japanese and Chinese have no spaces: whole phrases, not words


def tokenize(s):
    out = []
    for t in _TOKEN.findall(s):
        if _CJK.search(t):
            continue
        t = re.sub(r"['’-]+$", "", re.sub(r"['’]s$", "", t, flags=re.I))
        if t:
            out.append(t)
    return out


def term_ok(raw, key):
    # 2-letter words only if known acronyms
    return key not in STOP and not re.fullmatch(r"\d+", key) and (3 <= len(raw) <= 24 or raw in ACRONYMS)


def has_related_stories(t, related):
    """True if headlines from two of this word's stories are related."""
    stories = list(t["titles"].values())
    for i, a in enumerate(stories):
        for b in stories[i + 1:]:
            if any(related(x, y) for x in a for y in b):
                return True
    return False


def pulls(items):
    """Each item's pull, 0.35-1: its share of its feed's biggest count, or its rank when the feed has no counts."""
    top = max([i.get("value") or 0 for i in items], default=0)
    return [0.35 + 0.65 * (it["value"] / top if top > 0 and it.get("value") else 1 - idx / len(items))
            for idx, it in enumerate(items)]


def build(feeds, related=None):
    """feeds: [(source_id, items)] in display order; related: optional (title, title) -> bool. Returns ranked words,
    biggest first: {key, label, score, sources: [ids], stories: {story: pull}, titles: {story: [titles]},
    items: [(item, source_id, pull)]}, items strongest first."""
    terms = {}
    for sid, items in feeds:
        for idx, (it, w) in enumerate(zip(items, pulls(items))):
            story, seen = f"{sid}\n{it.get('story', idx)}", set()
            for raw in tokenize(it["title"]):
                key = raw.lower()
                if key in seen or not term_ok(raw, key):
                    continue
                seen.add(key)
                t = terms.get(key)
                if t is None:
                    t = terms[key] = {"key": key, "label": raw, "score": 0.0, "sources": [], "stories": {}, "titles": {},
                                      "items": []}
                if raw[0].isupper() and not t["label"][0].isupper():
                    t["label"] = raw
                had = t["stories"].get(story, 0)
                if w > had:
                    t["score"] += w - had
                    t["stories"][story] = w
                t["items"].append((it, sid, w))
                t["titles"].setdefault(story, []).append(it["title"])
                if sid not in t["sources"]:
                    t["sources"].append(sid)
    # keep only words that turn up in two or more separate (and, given a test, related) stories; boost by spread
    words = [t for t in terms.values() if len(t["stories"]) >= 2 and (related is None or has_related_stories(t, related))]
    for t in words:
        t["score"] *= 1 + 0.5 * (len(t["sources"]) - 1)
        t["items"].sort(key=lambda x: -x[2])
    words.sort(key=lambda t: -t["score"])
    return words[:MAX_WORDS]


def payload(words):
    """JSON-ready (stories, words). Items become indexes into one shared stories list, so the page can tell which words
    share a story."""
    stories, index, out = [], {}, []
    for t in words:
        refs = []
        for it, sid, w in t["items"]:
            n = index.get(id(it))
            if n is None:
                n = index[id(it)] = len(stories)
                stories.append({"title": it["title"], "url": it["url"], "meta": it.get("meta", ""), "source": sid, "ts": it.get("ts")})
            refs.append([n, round(w, 3)])
        out.append({"key": t["key"], "label": t["label"], "score": round(t["score"], 3), "sources": t["sources"], "items": refs})
    return stories, out

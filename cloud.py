"""Snapshot's scoring: turn every source's items into ranked cloud words.

A word's pull from one item is that item's share of its feed's biggest count (or its rank, when the feed has no counts),
between 0.35 and 1. A story adds its pull once, however many of its items repeat the word. Only words found in two or
more separate stories make the cloud, boosted by how many sources carry them (spread(): one source x1, two x2, three
x2.5, each new one adding half what the last did).

Given a related(title_a, title_b) test (see embed.py), two stories only count if some pair of their headlines is about
the same thing, so "Six" in a measles story and a film story no longer makes a repeat.

Given each item's event instead (see embed.py's events()), a word only counts its stories within events where it
turns up in two or more of them: "Huang" in a dozen headlines about his resignation is a big word, "Trump" once each in
eight unrelated stories is none, and a word's card lists only the headlines from those events.
"""
import re
from typing import Any

# Bump this whenever the scoring changes: scores then shift for every word, so the server restarts usual levels
# instead of reading the shift as every word rising. 2: no phrase fusing, more stories per source. 3: given events,
# a word counts only the stories of events it repeats in. 4: sources boost by spread(), x2 for a second one, not x1.5.
RULES_VERSION = 4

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


def spread(n):
    """The boost for a word carried by n sources: 1, 2, 2.5, 2.75... A second source is the strongest sign that separate
    crowds are on a story, so it doubles a word; each one after adds half what the one before did. (Experiment E5: on
    production's 46h, top words from a single platform fell from 20% to 12%, with the same lead and stability.)"""
    return 3 - 2 * 0.5 ** (n - 1)


def pulls(items):
    """Each item's pull, 0.35-1: its share of its feed's biggest count, or its rank when the feed has no counts."""
    top = max([i.get("value") or 0 for i in items], default=0)
    return [0.35 + 0.65 * (it["value"] / top if top > 0 and it.get("value") else 1 - idx / len(items))
            for idx, it in enumerate(items)]


def build(feeds, related=None, event=None, pull=None):
    """feeds: [(source_id, items)] in display order; related: optional (title, title) -> bool; event: optional
    item -> its event id, which replaces related; pull: optional item -> its pull, in place of pulls() of its feed.
    Returns ranked words, biggest first: {key, label, score, sources: [ids], stories: {story: pull},
    titles: {story: [titles]}, items: [(item, source_id, pull)]}, items strongest first."""
    terms: dict[str, dict[str, Any]] = {}   # key -> {key, label, hits: [(item, source id, pull, story, event)]}
    for sid, items in feeds:
        for idx, (it, w) in enumerate(zip(items, map(pull, items) if pull else pulls(items))):
            story, ev, seen = f"{sid}\n{it.get('story', idx)}", event(it) if event else None, set()
            for raw in tokenize(it["title"]):
                key = raw.lower()
                if key in seen or not term_ok(raw, key):
                    continue
                seen.add(key)
                t = terms.setdefault(key, {"key": key, "label": raw, "hits": []})
                if raw[0].isupper() and not t["label"][0].isupper():
                    t["label"] = raw
                t["hits"].append((it, sid, w, story, ev))
    words = []
    for t in terms.values():
        hits = t.pop("hits")
        if event:   # only the events this word repeats in: two or more of its stories in one event
            per: dict[Any, set[str]] = {}
            for h in hits:
                per.setdefault(h[4], set()).add(h[3])
            hits = [h for h in hits if len(per[h[4]]) >= 2]
        stories: dict[str, float] = {}
        titles: dict[str, list[str]] = {}
        sources: list[str] = []
        for it, sid, w, story, _ in hits:
            stories[story] = max(w, stories.get(story, 0))   # a story adds its pull once
            titles.setdefault(story, []).append(it["title"])
            if sid not in sources:
                sources.append(sid)
        t.update(stories=stories, titles=titles, sources=sources)
        # keep only words that turn up in two or more separate (and, given a test, related) stories; boost by spread
        if len(stories) < 2 or (related and not event and not has_related_stories(t, related)):
            continue
        t["score"] = sum(stories.values()) * spread(len(sources))
        t["items"] = sorted(((it, sid, w) for it, sid, w, _, _ in hits), key=lambda x: -x[2])
        words.append(t)
    words.sort(key=lambda t: -t["score"])
    return words[:MAX_WORDS]


def payload(words, event=None):
    """JSON-ready (stories, words). Items become indexes into one shared stories list, so the page can tell which words
    share a story. Given event (item -> event id), each story carries its event."""
    stories: list[dict[str, Any]] = []
    index: dict[int, int] = {}
    out: list[dict[str, Any]] = []
    for t in words:
        refs = []
        for it, sid, w in t["items"]:
            n = index.get(id(it))
            if n is None:
                n = index[id(it)] = len(stories)
                stories.append({"title": it["title"], "url": it["url"], "meta": it.get("meta", ""), "source": sid, "ts": it.get("ts")})
                if event:
                    stories[-1]["event"] = event(it)
            refs.append([n, round(w, 3)])
        out.append({"key": t["key"], "label": t["label"], "score": round(t["score"], 3), "sources": t["sources"], "items": refs})
    return stories, out

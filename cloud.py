"""Snapshot's scoring: turn every source's items into ranked cloud words. Stdlib only.

A word's pull from one item is that item's share of its feed's biggest count (or its rank, when the feed has no counts),
between 0.35 and 1. A story adds its pull once, however many of its items repeat the word. Only words found in two or
more separate stories make the cloud, boosted by how many sources carry them.

Common words ("beating", "launch") can turn up in unrelated stories by chance, so they need context: at least two of
their stories must share another word too. A word is common if any headline writes it all lowercase mid-sentence;
names stay capitalised everywhere and only need to be shared.
"""
import re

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


def common_evidence(title):
    """Words this headline shows are common: all-lowercase words after the first, in a headline that capitalises
    something. All-lowercase headlines (Google Trends phrases, repo names) say nothing either way."""
    toks = tokenize(title)
    if not any(t[0].isupper() for t in toks):
        return set()
    return {t for t in toks[1:] if t == t.lower() and not t[0].isdigit()}


def has_context(t, story_terms):
    """True if two of this word's stories also share some other word."""
    stories = list(t["stories"])
    for i, a in enumerate(stories):
        for b in stories[i + 1:]:
            if (story_terms[a] & story_terms[b]) - {t["key"]}:
                return True
    return False


def build(feeds):
    """feeds: [(source_id, items)] in display order. Returns ranked words, biggest first:
    {key, label, score, sources: [ids], stories: {story: pull}, items: [(item, source_id, pull)]}, items strongest first."""
    terms, story_terms, common = {}, {}, set()
    for sid, items in feeds:
        top = max([i.get("value") or 0 for i in items], default=0)
        for idx, it in enumerate(items):
            # an item's pull: share of the feed's biggest value, or its rank when the feed has no counts
            w = 0.35 + 0.65 * (it["value"] / top if top > 0 and it.get("value") else 1 - idx / len(items))
            story, seen = f"{sid}\n{it.get('story', idx)}", set()
            common |= common_evidence(it["title"])
            for raw in tokenize(it["title"]):
                key = raw.lower()
                if key in seen or not term_ok(raw, key):
                    continue
                seen.add(key)
                story_terms.setdefault(story, set()).add(key)
                t = terms.get(key)
                if t is None:
                    t = terms[key] = {"key": key, "label": raw, "score": 0.0, "sources": [], "stories": {}, "items": []}
                if raw[0].isupper() and not t["label"][0].isupper():
                    t["label"] = raw
                had = t["stories"].get(story, 0)
                if w > had:
                    t["score"] += w - had
                    t["stories"][story] = w
                t["items"].append((it, sid, w))
                if sid not in t["sources"]:
                    t["sources"].append(sid)
    # keep only words that turn up in two or more separate stories (related ones, for common words); boost by spread
    words = [t for t in terms.values()
             if len(t["stories"]) >= 2 and (t["key"] not in common or has_context(t, story_terms))]
    for t in words:
        t["score"] *= 1 + 0.5 * (len(t["sources"]) - 1)
        t["items"].sort(key=lambda x: -x[2])
    words.sort(key=lambda t: -t["score"])
    return fuse(words[:220])[:MAX_WORDS]


def fuse(words):
    """Fuse neighbours that always appear together ("Jensen" + "Huang" -> "Jensen Huang"), in the order they're written."""
    i = 0
    while i < len(words):
        a, j = words[i], i + 1
        while j < len(words):
            b = words[j]
            if len(a["stories"]) < 2 or len(a["items"]) != len(b["items"]):
                j += 1
                continue
            pair = lambda x, y: all(f"{x['key']} {y['key']}" in it["title"].lower() for it, _, _ in a["items"])
            first = a if pair(a, b) else b if pair(b, a) else None
            if first is None:
                j += 1
                continue
            a["label"] = f"{a['label']} {b['label']}" if first is a else f"{b['label']} {a['label']}"
            a["key"] = f"{a['key']} {b['key']}" if first is a else f"{b['key']} {a['key']}"
            del words[j]
        i += 1
    return words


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
                stories.append({"title": it["title"], "url": it["url"], "meta": it.get("meta", ""), "source": sid})
            refs.append([n, round(w, 3)])
        out.append({"key": t["key"], "label": t["label"], "score": round(t["score"], 3), "sources": t["sources"], "items": refs})
    return stories, out

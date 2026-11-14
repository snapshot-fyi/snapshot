"""Event signatures: the few words that pin down what an event is about and set it apart from the other events, shown
beside the cloud as each event's anchor ("Jake Bauers × Brewers × Red Sox × deal"). Not a sentence, and not a title:
the headlines say what happened; the signature says what it is about.

Class-based TF-IDF (as BERTopic names its topics): a word's weight in an event is the share of the event's headlines
that use it, times how rare it is among the events it is compared with, log((1 + N) / (1 + events using it)). Names
two headlines put side by side stay whole ("Red Sox"). Shown: the heaviest words 2+ headlines use, up to SHOW words, in
the order headlines tend to put them, so nothing appears that only one headline says; an event whose headlines share
fewer than two such words falls back on its single heaviest headline words. Experiment E2 (EXPERIMENTS.md) tested it
on 52 production events, and found it also tells same-kind events apart better than embeddings (0.93 vs 0.89 AUC).
"""
import math, re
from functools import lru_cache
from typing import Mapping

SHOW = 6   # words at most
# common words that never name an event; the rarity weighting sinks the rest of the everyday words
STOP = set("""a an the of in on at to for from by with and or but as is are was were be been being its it it's this that
these those after before over under into about than then up down out off new says say said how what why who whom which
when where will has have had not no more most can could would should may might just also via vs v amid against per
live updates update watch video report reports news today latest week here there his her their our your my we you
they he she them him us""".split())


def stem(w: str) -> str:
    """A light normalisation, so "outages" meets "outage" and "Huang's" meets "Huang"."""
    w = w.lower().replace("’", "'").removesuffix("'s")
    return w[:-1] if len(w) > 3 and w.endswith("s") and not w.endswith("ss") else w


def strip(title: str) -> str:
    """A headline without a trailing " - Publisher" or " | Publisher" (Google News, YouTube, TechCrunch)."""
    for sep in (" | ", " - "):
        head, s, tail = title.rpartition(sep)
        if s and len(tail.split()) <= 4 and len(head.split()) >= 3:
            title = head
    return title


def words(title: str) -> list[tuple[str, str]]:
    """[(normalised, as written)] for each content word of a headline."""
    out = []
    for w in re.findall(r"\w[\w'’.&-]*", strip(title)):
        if not re.fullmatch(r"(\w\.)+", w):   # keep "U.S.", but "Forest’s" -> "Forest", "p.m." stays "p.m."
            w = re.sub(r"['’]s?$|\.$", "", w)
        n = stem(w)
        if w and n not in STOP and (not n.isdigit() or len(n) > 2):
            out.append((n, w))
    return out


@lru_cache(maxsize=16384)   # the same headlines are weighed poll after poll (a day's replay: ~5,200); never changed by callers
def terms(title: str) -> dict[str, str]:
    """A headline's terms {normalised: as written}: its words, and each pair of neighbouring words, so a name two
    headlines put side by side can be kept whole."""
    ws = words(title)
    out = dict(ws)
    for (a, wa), (b, wb) in zip(ws, ws[1:]):
        out[f"{a} {b}"] = f"{wa} {wb}"
    return out


def background(events: dict[int, list[str]]) -> dict[str, int]:
    """{term: how many of these events (id -> headlines) use it}."""
    df: dict[str, int] = {}
    for heads in events.values():
        for t in set().union(*(terms(h) for h in heads)) if heads else set():
            df[t] = df.get(t, 0) + 1
    return df


def weights(heads: list[str], df: Mapping[str, int], n: int) -> dict[str, float]:
    """{term: weight} for a group of headlines against df over n events: the share of them using each term times its
    rarity. What signature() picks from, and what similarity() compares."""
    counts: dict[str, int] = {}
    for h in heads:
        for t in terms(h):
            counts[t] = counts.get(t, 0) + 1
    return {t: c / len(heads) * math.log((1 + n) / (1 + df.get(t, 0))) for t, c in counts.items()} if heads else {}


def similarity(a: dict[str, float], b: dict[str, float]) -> float:
    """How alike two weights() are, 0-1 (cosine): high when they share the words that are rare among events."""
    if len(a) > len(b):
        a, b = b, a   # loop over the smaller
    dot = sum(v * b[k] for k, v in a.items() if k in b)
    if not dot:
        return 0.0
    na, nb = math.sqrt(sum(v * v for v in a.values())), math.sqrt(sum(v * v for v in b.values()))
    return dot / (na * nb)


def signature(heads: list[str], df: dict[str, int], n: int) -> list[str]:
    """The words shown for an event with these headlines, as terms ("Jake Bauers", "Red Sox", "deal"), against df
    over n events."""
    counts: dict[str, int] = {}
    spell: dict[str, str] = {}
    pos: dict[str, list[float]] = {}   # where each word sits in its headlines, 0 first .. 1 last
    for h in heads:
        ts = terms(h)
        singles = [t for t in ts if " " not in t]
        for t, w in ts.items():
            counts[t] = counts.get(t, 0) + 1
            spell.setdefault(t, w)
        for i, t in enumerate(singles):
            pos.setdefault(t, []).append(i / max(1, len(singles) - 1))
    weight = weights(heads, df, n)

    def whole(t: str) -> str:   # a word two headlines mostly use inside a pair is shown as that pair
        pairs = [p for p in counts if " " in p and t in p.split() and counts[p] >= 2 and counts[p] >= 0.6 * counts[t]]
        return max(pairs, key=lambda p: (counts[p], weight[p])) if pairs else t

    def pick(cands: list[str], limit: int) -> list[str]:
        shown: list[str] = []
        used: set[str] = set()
        for t in sorted(cands, key=lambda t: (-weight[t], t)):
            t = whole(t)
            parts = set(t.split())
            if parts & used:
                continue
            if sum(len(s.split()) for s in shown) + len(parts) > limit:
                break
            shown.append(t)
            used |= parts
        return shown

    singles = [t for t in weight if " " not in t]
    shown = pick([t for t in singles if counts[t] >= 2], SHOW)
    if len(shown) < 2:   # little the headlines share: lean on the heaviest words any of them use
        used = {p for s in shown for p in s.split()}
        shown += [t for t in pick(singles, SHOW) if not set(t.split()) & used][:3 - len(shown)]

    def place(t: str) -> float:
        ps = pos.get(t.split()[0], [1.0])
        return sum(ps) / len(ps)

    return [spell[t] for t in sorted(shown, key=place)]

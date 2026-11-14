"""Snapshot's headline embeddings: are two headlines about the same thing, and which ones tell one story? Optional: needs numpy and model2vec, and the
model saved in MODEL_DIR (default ./model). Without them the server scores without embeddings and logs why.

The model is potion-retrieval-32M, a static embedding model (a lookup table, no neural net at run time), quantised to
int8 and cut to 256 dimensions: 17MB on disk, about 0.02 ms a headline on one CPU. On a hand-labelled snapshot of the
live cloud, a 0.25 cosine bar kept every real repeat and dropped 73% of chance ones (0.33 dropped 89% but
also cut real ones; stray words are cheaper than lost stories). The same model groups headlines into events, so the
page can place words from one story together. Events are grouped on text(): the headline plus what its source says
about the story, when it says anything. On a live snapshot that joined one story told in different words ("Russia
strikes hospital in Kyiv" with "Starshield speed restrictions return") and split headlines that only share a piece of a
word ("IceWM" from "ICE overhaul"); a small contextual model did no better, and the same bar served both.
Fetch it once (downloads the full model from Hugging Face): python3 embed.py --fetch
"""
import os, sys

SOURCE = "minishlab/potion-retrieval-32M"
DIMS = 256
MIN_SIMILARITY = 0.25
EVENT_SIMILARITY = 0.35   # headlines this alike on average tell one story: Huang's resignation across 5 feeds, not "AI"
DESC_MAX = 300            # characters of a description that count toward an event: about three headlines' worth
NAME = f"potion-retrieval-32M-int8-{DIMS}@{MIN_SIMILARITY}"   # part of the scoring rules version: change it, levels restart
MODEL_DIR = os.environ.get("MODEL_DIR") or os.path.join(os.path.dirname(os.path.abspath(__file__)), "model")
CACHE_MAX = 5000   # headlines; the feeds hold a few hundred at a time


def text(title, desc=None):
    """What a headline is grouped into events on: the headline, plus its source's words about the story if it sent any
    (an item's desc, see sources.py)."""
    return f"{title}. {desc[:DESC_MAX]}" if desc else title


class Embedder:
    """related(a, b): are two headlines about the same thing? events(texts): which headlines tell the same story."""

    def __init__(self, model, np):
        self.model, self.np, self.cache = model, np, {}

    def vec(self, s):
        v = self.cache.get(s)
        if v is None:
            if len(self.cache) >= CACHE_MAX:
                self.cache.clear()
            v = self.model.encode([s])[0]
            v = self.cache[s] = v / (self.np.linalg.norm(v) or 1)
        return v

    def related(self, a, b):
        return a == b or float(self.vec(a) @ self.vec(b)) >= MIN_SIMILARITY

    def events(self, texts):
        """{text: event id}: headlines, each as its text(), grouped by cluster(); ids are numbered from 0 in order of
        first appearance."""
        texts = list(dict.fromkeys(texts))
        if not texts:
            return {}
        groups = cluster(self.np.array([self.vec(t) for t in texts]), EVENT_SIMILARITY, self.np)
        ids: dict[int, int] = {}
        return {t: ids.setdefault(g, len(ids)) for t, g in zip(texts, groups)}


def cluster(vecs, min_sim, np):
    """Average-linkage clustering of unit vectors: keep merging the two groups whose headlines are most similar on
    average, while that average is at least min_sim. Returns a group number per row."""
    n = len(vecs)
    sums = vecs @ vecs.T                     # summed similarity between groups i and j
    size = np.ones(n)
    avg = sums.copy()
    np.fill_diagonal(avg, -np.inf)
    group, alive = np.arange(n), np.ones(n, bool)
    for _ in range(n - 1):
        i, j = divmod(int(np.argmax(avg)), n)
        if avg[i, j] < min_sim:
            break
        sums[i] += sums[j]
        sums[:, i] = sums[i]
        size[i] += size[j]
        group[group == j] = i
        alive[j] = False                     # j is folded into i: it must never be picked again
        avg[i] = avg[:, i] = np.where(alive, sums[i] / (size[i] * size), -np.inf)
        avg[j] = avg[:, j] = avg[i, i] = -np.inf
    return group.tolist()


def load(model_dir=None):
    """Returns (Embedder, why), or (None, the reason it couldn't load)."""
    model_dir = model_dir or MODEL_DIR
    if not os.path.isdir(model_dir):
        return None, f"no model in {model_dir} (python3 embed.py --fetch)"
    try:
        import numpy as np
        from model2vec import StaticModel
    except ImportError as e:
        return None, f"{e.name} not installed"
    return Embedder(StaticModel.from_pretrained(model_dir, force_download=False), np), ""


def fetch(model_dir=None):
    from model2vec import StaticModel
    model = StaticModel.from_pretrained(SOURCE, quantize_to="int8", dimensionality=DIMS)
    model.save_pretrained(model_dir or MODEL_DIR)


if __name__ == "__main__":
    if sys.argv[1:] == ["--fetch"]:
        fetch()
        print(f"saved {SOURCE} (int8, {DIMS} dims) to {MODEL_DIR}")
    else:
        print(__doc__)

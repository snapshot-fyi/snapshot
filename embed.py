"""Snapshot's relatedness test: are two headlines about the same thing? Optional: needs numpy and model2vec, and the
model saved in MODEL_DIR (default ./model). Without them the server runs the stdlib-only rules and logs why.

The model is potion-retrieval-32M, a static embedding model (a lookup table, no neural net at run time), quantised to
int8 and cut to 256 dimensions: 17MB on disk, about 0.02 ms a headline on one CPU. On a hand-labelled snapshot of the
live cloud, a 0.25 cosine bar kept every real repeat and dropped 73% of chance ones (0.33 dropped 89% but
also cut real ones; stray words are cheaper than lost stories).
Fetch it once (downloads the full model from Hugging Face): python3 embed.py --fetch
"""
import os, sys

SOURCE = "minishlab/potion-retrieval-32M"
DIMS = 256
MIN_SIMILARITY = 0.25
NAME = f"potion-retrieval-32M-int8-{DIMS}@{MIN_SIMILARITY}"   # part of the scoring rules version: change it, levels restart
MODEL_DIR = os.environ.get("MODEL_DIR") or os.path.join(os.path.dirname(os.path.abspath(__file__)), "model")
CACHE_MAX = 5000   # headlines; the feeds hold a few hundred at a time


def load(model_dir=None):
    """Returns (related, why): related(title_a, title_b) -> bool, or None with the reason it couldn't load."""
    model_dir = model_dir or MODEL_DIR
    if not os.path.isdir(model_dir):
        return None, f"no model in {model_dir} (python3 embed.py --fetch)"
    try:
        import numpy as np
        from model2vec import StaticModel
    except ImportError as e:
        return None, f"{e.name} not installed"
    model = StaticModel.from_pretrained(model_dir, force_download=False)
    cache = {}

    def vec(title):
        v = cache.get(title)
        if v is None:
            if len(cache) >= CACHE_MAX:
                cache.clear()
            v = model.encode([title])[0]
            v = cache[title] = v / (np.linalg.norm(v) or 1)
        return v

    def related(a, b):
        return a == b or float(vec(a) @ vec(b)) >= MIN_SIMILARITY

    return related, ""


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

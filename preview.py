"""The link preview: a 1200x630 picture of the live cloud (`/og.png`), so a shared link to Snapshot shows what the
internet is talking about at that moment instead of a bare URL. Drawn with Pillow from the snapshot the page gets,
in the page's dark colors: each word sized by its surge, gray by whether it is still climbing, vermilion for the
biggest movers, and stepped back like the page's (`steps()`: a story's later words fade and shrink, so its lead stands
out). The words shown are the ones the page draws biggest. A simplified version of the page's packing (biggest first,
spiralling out from the centre), without the grouping by event: at this size the picture only needs to read as the
cloud.

Optional: without Pillow (or its font) `render()` returns None and the server serves the static card instead.
"""
import io, math, os

try:
    from PIL import Image, ImageDraw, ImageFont
except ImportError:   # the server still runs; previews fall back to the static card
    Image = None  # type: ignore[assignment]

W, H = 1200, 630
FONT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fonts", "InterTight.ttf")
WORDS = 25          # few enough to read in a chat bubble (40 was too small on a phone, 2026-11-15); the page shows up to 180
BG, INK, INK3 = (21, 21, 22), (240, 240, 240), (120, 120, 120)   # the page's dark theme (#151516)
QUIET, LOUD = 0.36, 0.84                                         # its gray from stopped (dim) to still climbing (bright)
ACCENT = (247, 112, 51)                                          # hsl(20 94% 57%), vermilion: moving right now


def _font(size: float, weight: float):
    f = ImageFont.truetype(FONT, max(8, round(size)))
    f.set_variation_by_axes([weight])
    return f


def _color(recent: float, fresh: float, back: float = 0.0) -> tuple[int, int, int]:
    """The page's color: its gray, faded `back` of the way toward the background, with vermilion mixed over by `fresh`."""
    g = 255 * (QUIET + (LOUD - QUIET) * max(0.0, min(1.0, recent)))
    t = max(0.0, min(1.0, fresh))
    return tuple(round(a * t + (g + (b - g) * back) * (1 - t)) for a, b in zip(ACCENT, BG))   # type: ignore[return-value]


def steps(words: list[dict], stories: list[dict], cap: int = 14) -> dict[str, float]:
    """How far each word steps back from its story's lead (0 for a lead, up to 0.7): the page's `stepped()`, in Python.
    `words` biggest first. A word sits with the event giving it the most pull (a full group of `cap` starts another);
    within a group the lead is the biggest word, a capitalised one among words that tie, and each further word keeps
    72% of the one before (down to 30%), as do groups past the first four (to a third every two further)."""
    groups: list[list[dict]] = []
    by_event: dict = {}
    for w in words:
        pull: dict = {}
        for i, p in w.get("items") or []:
            ev = stories[i].get("event") if i < len(stories) else None
            pull[ev] = pull.get(ev, 0) + p
        ev = max(pull.items(), key=lambda kv: kv[1])[0] if pull else ("word", w["key"])
        if ev is None:
            ev = ("word", w["key"])   # no event from the server: the word stands alone
        g = by_event.get(ev)
        if g is None or len(g) > cap:
            by_event[ev] = g = []
            groups.append(g)
        g.append(w)
    back = {}
    for story, g in enumerate(groups):
        top = (g[0].get("surge") or 0) or 1
        g.sort(key=lambda w: (-math.floor((w.get("surge") or 0) / top * 20 + 0.5), not w["label"][:1].isupper(),
                              -(w.get("surge") or 0)))
        for place, w in enumerate(g):
            back[w["key"]] = 1 - max(0.3, 0.72 ** place * math.exp(-max(0, story - 3) / 2))
    return back


def _layout(words: list[dict], scale: float, aspect: float):
    """Words at font size `scale` x their weight, packed biggest first along a spiral; returns their boxes."""
    placed: list[tuple[float, float, float, float, dict, object]] = []
    for w in words:
        font = _font(w["_r"] * scale, 500 + 100 * w["_r"])
        x0, y0, x1, y1 = font.getbbox(w["label"])
        bw, bh = x1 - x0 + scale * 0.12, y1 - y0 + scale * 0.06
        for i in range(30000):
            th = i * 0.05
            r = 0.6 * th * scale / 10
            x, y = r * math.cos(th) * aspect - bw / 2, r * math.sin(th) - bh / 2
            if not any(x < p[0] + p[2] and x + bw > p[0] and y < p[1] + p[3] and y + bh > p[1] for p in placed):
                placed.append((x, y, bw, bh, w, font))
                break
    return placed


def render(snapshot: dict | None) -> bytes | None:
    """The preview PNG for this snapshot, or None without Pillow, its font, or any words."""
    if Image is None or not os.path.exists(FONT) or not snapshot or not snapshot.get("words"):
        return None
    words = [dict(w) for w in sorted(snapshot["words"], key=lambda w: (-(w.get("surge") or 0), -(w.get("score") or 0)))[:180]]
    back = steps(words, snapshot.get("stories") or [])
    ref = (words[0].get("surge") or 0) or 1
    for w in words:   # the page's size rule: relative to the biggest word, flattened a little, then stepped back
        w["_back"] = back.get(w["key"], 0)
        w["_size"] = (min(1.15, ((w.get("surge") or 0) / ref) ** 0.8) if ref > 0 else 0) * (1 - 0.3 * w["_back"])
    words = sorted(words, key=lambda w: -w["_size"])[:WORDS]   # the ones the page draws biggest
    for w in words:
        w["_r"] = 0.4 + 0.6 * w["_size"]   # the smallest words stay readable as a thumbnail

    top, bottom, side = 36, 118, 52         # room for the name along the bottom
    box_w, box_h = W - 2 * side, H - top - bottom
    placed = _layout(words, 90, box_w / box_h)
    minx, maxx = min(p[0] for p in placed), max(p[0] + p[2] for p in placed)
    miny, maxy = min(p[1] for p in placed), max(p[1] + p[3] for p in placed)
    fit = min(box_w / (maxx - minx), box_h / (maxy - miny), 1.6)
    placed = _layout(words, 90 * fit, box_w / box_h)   # again at the size that fills the frame, so text stays crisp
    minx, maxx = min(p[0] for p in placed), max(p[0] + p[2] for p in placed)
    miny, maxy = min(p[1] for p in placed), max(p[1] + p[3] for p in placed)
    ox, oy = side + (box_w - (maxx - minx)) / 2 - minx, top + (box_h - (maxy - miny)) / 2 - miny

    im = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(im)
    for x, y, bw, bh, w, font in placed:
        x0, y0, _, _ = font.getbbox(w["label"])
        d.text((x + ox - x0 + font.size * 0.06, y + oy - y0 + font.size * 0.03), w["label"], font=font,
               fill=_color(w.get("recent") or 0, w.get("fresh") or 0, w["_back"]))

    # the name along the bottom: the ring logo, "Snapshot", and what it is
    cy = H - 60
    d.ellipse((side, cy - 20, side + 40, cy + 20), outline=INK, width=8)
    name = _font(54, 680)
    d.text((side + 58, cy), "Snapshot", font=name, fill=INK, anchor="lm")
    tag = _font(36, 520)
    d.text((W - side, cy), "what's trending, right now", font=tag, fill=(150, 150, 150), anchor="rm")
    out = io.BytesIO()
    im.save(out, "PNG", optimize=True)
    return out.getvalue()


if __name__ == "__main__":   # dev: python3 preview.py snapshot.json out.png
    import json, sys
    with open(sys.argv[1]) as f:
        png = render(json.load(f))
    with open(sys.argv[2], "wb") as out:
        out.write(png or b"")

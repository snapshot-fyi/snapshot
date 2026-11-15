"""The link preview: a 1200x630 picture of the live cloud (`/og.png`), so a shared link to Snapshot shows what the
internet is talking about at that moment instead of a bare URL. Drawn with Pillow from the snapshot the page gets,
in the page's dark colors: each word sized by its surge, gray by whether it is still climbing, vermilion for the
biggest movers. A simplified version of the page's packing (biggest first, spiralling out from the centre), without
the grouping by event: at this size the picture only needs to read as the cloud.

Optional: without Pillow (or its font) `render()` returns None and the server serves the static card instead.
"""
import io, math, os

try:
    from PIL import Image, ImageDraw, ImageFont
except ImportError:   # the server still runs; previews fall back to the static card
    Image = None  # type: ignore[assignment]

W, H = 1200, 630
FONT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fonts", "InterTight.ttf")
WORDS = 30          # few enough to read in a chat bubble (40 was too small on a phone, 25 a little sparse; 2026-11-15); the page shows up to 180
BG, INK, INK3 = (21, 21, 22), (240, 240, 240), (120, 120, 120)   # the page's dark theme (#151516)
QUIET, LOUD = 0.36, 0.84                                         # its gray from stopped (dim) to still climbing (bright)
ACCENT = (247, 112, 51)                                          # hsl(20 94% 57%), vermilion: moving right now


def _font(size: float, weight: float):
    f = ImageFont.truetype(FONT, max(8, round(size)))
    f.set_variation_by_axes([weight])
    return f


def _color(recent: float, fresh: float) -> tuple[int, int, int]:
    g = round(255 * (QUIET + (LOUD - QUIET) * max(0.0, min(1.0, recent))))
    t = max(0.0, min(1.0, fresh))
    return tuple(round(a * t + g * (1 - t)) for a in ACCENT)   # type: ignore[return-value]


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
    words = sorted(snapshot["words"], key=lambda w: (-(w.get("surge") or 0), -(w.get("score") or 0)))[:WORDS]
    # sizes spread across the words shown, smallest to biggest: the top 30 are all fairly big on the page (surge
    # within ~3.5x of each other on 2026-11-15), so sizing them against the biggest alone drew only big and medium
    # words. Spread from the smallest shown, curved so most words are small or medium and a few stand out.
    hi = words[0].get("surge") or 0
    lo = min(w.get("surge") or 0 for w in words)
    for w in words:
        t = ((w.get("surge") or 0) - lo) / (hi - lo) if hi > lo else 1.0
        w["_r"] = 0.36 + 0.64 * t ** 1.3   # the smallest words stay readable as a thumbnail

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
               fill=_color(w.get("recent") or 0, w.get("fresh") or 0))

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

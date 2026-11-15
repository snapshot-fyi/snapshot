#!/usr/bin/env python3
"""Draws Snapshot's app icons: the header's ring logo (a 15px circle with a 3px stroke) centred on a plain square, in
light (dark ring on white) and dark (light ring on the dark page's gray). Square and full-bleed, so one file serves as
both an "any" and a "maskable" icon: the ring sits well inside the maskable safe zone (a circle 80% of the width).
Dev only (needs Pillow); the PNGs it writes are committed. Run: python3 icons/make_icons.py
"""
import os
from PIL import Image, ImageDraw

HERE = os.path.dirname(os.path.abspath(__file__))
THEMES = {"light": ("#ffffff", "#111111"), "dark": ("#151516", "#ededed")}   # (background, ring), as index.html's --bg/--ink
RING = 0.46     # the ring's outer diameter, as a share of the icon
STROKE = 0.2    # the stroke, as a share of the ring's diameter (3px of 15px on the page)
SS = 4          # drawn this many times larger, then scaled down, for smooth edges


def icon(size, bg, ink):
    big = size * SS
    im = Image.new("RGB", (big, big), bg)
    d = ImageDraw.Draw(im)
    r = big * RING / 2
    c = big / 2
    d.ellipse((c - r, c - r, c + r, c + r), outline=ink, width=round(2 * r * STROKE))
    return im.resize((size, size), Image.LANCZOS)


if __name__ == "__main__":
    for name, (bg, ink) in THEMES.items():
        for size in (192, 512):
            icon(size, bg, ink).save(os.path.join(HERE, f"icon-{name}-{size}.png"), optimize=True)
        icon(180, bg, ink).save(os.path.join(HERE, f"apple-touch-icon-{name}.png"), optimize=True)
    print("icons written to", HERE)

"""Generate the site's share image and icons: web/og-image.png (1200x630), web/favicon-32.png, web/apple-touch-icon.png, web/favicon.svg.

Deterministic: fixed seed, Pillow's built-in font, no timestamps or metadata, so the same Pillow gives the same bytes.
Needs Pillow (not a dependency of the app; run it with any Python that has it):

    python3 scripts/make_brand_assets.py            # writes into web/
    python3 scripts/make_brand_assets.py --out DIR  # writes somewhere else

The picture is an illustration: a grid of coloured squares standing for 30 m satellite pixels. It is not real data and says so.
"""
import argparse
import os
import random

from PIL import Image, ImageDraw, ImageFont

HERE = os.path.dirname(os.path.abspath(__file__))
BG_TOP, BG_BOTTOM = (14, 22, 18), (24, 40, 30)
INK, MUTED, ACCENT = (232, 240, 235), (169, 185, 175), (95, 209, 150)
FORESTS = [(31, 107, 69), (38, 128, 82), (46, 148, 96), (27, 92, 60)]
LOSS = [(122, 98, 72), (140, 112, 80)]
ICON_BG, ICON_TREE, ICON_TRUNK = (14, 22, 18), (95, 209, 150), (169, 185, 175)

FAVICON_SVG = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64" role="img" aria-label="Global deforestation check">
<rect width="64" height="64" rx="14" fill="#0e1612"/>
<path d="M32 9 L47 29 H39 L50 43 H14 L25 29 H17 Z" fill="#5fd196"/>
<rect x="29" y="43" width="6" height="11" rx="1.5" fill="#a9b9af"/>
</svg>
"""


def font(size):
    return ImageFont.load_default(size)


def gradient(w, h):
    img = Image.new("RGB", (w, h))
    px = ImageDraw.Draw(img)
    for y in range(h):
        t = y / (h - 1)
        px.line([(0, y), (w, y)], fill=tuple(round(a + (b - a) * t) for a, b in zip(BG_TOP, BG_BOTTOM)))
    return img


def og_image():
    w, h = 1200, 630
    img = gradient(w, h)
    d = ImageDraw.Draw(img)
    d.text((72, 70), "Global deforestation check", font=font(78), fill=INK)
    d.text((72, 182), "Free API for tree cover loss, anywhere 60S to 80N", font=font(37), fill=MUTED)
    d.rounded_rectangle((72, 268, 372, 330), radius=12, fill=(10, 16, 13), outline=ACCENT, width=2)
    d.text((98, 282), "POST /v1/check", font=font(30), fill=ACCENT)
    d.text((72, 372), "Draw a plot or send a polygon.", font=font(30), fill=INK)
    d.text((72, 416), "Get hectares lost by year, with forest-map", font=font(30), fill=MUTED)
    d.text((72, 456), "comparisons. Tree cover loss, not legal", font=font(30), fill=MUTED)
    d.text((72, 496), "deforestation. No key needed.", font=font(30), fill=MUTED)
    # map-like motif: a grid of "pixels", mostly forest, a few lost. Fixed seed, purely decorative.
    rng = random.Random(2020)
    cols, rows, cell, gap = 11, 7, 30, 6
    x0, y0 = w - 72 - cols * (cell + gap) + gap, 292
    lost = {(c, r) for c, r in [(2, 2), (3, 2), (3, 3), (4, 3), (4, 4), (8, 5), (9, 5), (9, 4), (7, 1), (8, 1)]}
    for r in range(rows):
        for c in range(cols):
            colour = rng.choice(LOSS) if (c, r) in lost else rng.choice(FORESTS)
            x, y = x0 + c * (cell + gap), y0 + r * (cell + gap)
            d.rounded_rectangle((x, y, x + cell, y + cell), radius=5, fill=colour)
    d.text((x0, y0 + rows * (cell + gap) + 6), "Illustration of 30 m pixels, not real data", font=font(20), fill=MUTED)
    d.text((72, 572), "Open source, AGPL-3.0", font=font(22), fill=MUTED)
    return img


def icon(size):
    s = 8  # draw large, then shrink for smooth edges
    big = size * s
    img = Image.new("RGB", (big, big), ICON_BG)
    d = ImageDraw.Draw(img)
    u = big / 64
    d.polygon([(32 * u, 9 * u), (47 * u, 29 * u), (39 * u, 29 * u), (50 * u, 43 * u), (14 * u, 43 * u), (25 * u, 29 * u), (17 * u, 29 * u)], fill=ICON_TREE)
    d.rounded_rectangle((29 * u, 43 * u, 35 * u, 54 * u), radius=1.5 * u, fill=ICON_TRUNK)
    return img.resize((size, size), Image.LANCZOS)


def save_png(img, path):
    img.save(path, format="PNG", optimize=False, compress_level=9)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--out", default=os.path.join(os.path.dirname(HERE), "web"))
    out = ap.parse_args().out
    os.makedirs(out, exist_ok=True)
    save_png(og_image(), os.path.join(out, "og-image.png"))
    save_png(icon(32), os.path.join(out, "favicon-32.png"))
    save_png(icon(180), os.path.join(out, "apple-touch-icon.png"))
    with open(os.path.join(out, "favicon.svg"), "w", encoding="utf-8") as f:
        f.write(FAVICON_SVG)
    print("wrote og-image.png, favicon-32.png, apple-touch-icon.png, favicon.svg to", out)


if __name__ == "__main__":
    main()

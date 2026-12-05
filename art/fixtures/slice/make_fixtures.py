#!/usr/bin/env python3
# /// script
# requires-python = ">=3.11"
# dependencies = ["pillow>=10"]
# ///
"""Regenerates the 9-slice test fixtures next to this file (artgen
`verify --slice` / `process --slice` / `slice-preview`). Run:
`uv run art/fixtures/slice/make_fixtures.py`.

All frames use 16 px insets, a 6 px light line along every edge (UI line
weight 3 logical px at 2x), a corner ornament inside each corner, and a flat
dark centre.

- good.png          64x64, passes `verify --slice 16,16,16,16`
- gradient.png      64x64, the centre is a horizontal gradient (fails: centre)
- empty_corner.png  64x64, the top-left corner is transparent (fails: corners)
- tiny.png          24x24, too small for 16 px insets (fails: insets)
- odd.png           65x63, a good frame at an odd size (for `process --slice`)
"""
from pathlib import Path

from PIL import Image, ImageDraw

HERE = Path(__file__).parent
LINE, FILL, ORNAMENT = (200, 208, 218, 255), (40, 48, 60, 255), (127, 147, 168, 255)


def frame(w: int, h: int, inset: int = 16, line: int = 6) -> Image.Image:
    img = Image.new("RGBA", (w, h), FILL)
    d = ImageDraw.Draw(img)
    for i in range(line):
        d.rectangle((i, i, w - 1 - i, h - 1 - i), outline=LINE)
    o = line + 2  # a 4x4 rivet in each corner, inside the insets
    for x, y in ((o, o), (w - o - 4, o), (o, h - o - 4), (w - o - 4, h - o - 4)):
        d.rectangle((x, y, x + 3, y + 3), fill=ORNAMENT)
    assert o + 4 <= inset
    return img


def main():
    frame(64, 64).save(HERE / "good.png")
    g = frame(64, 64)
    d = ImageDraw.Draw(g)
    for x in range(16, 48):
        v = 40 + (x - 16) * 5
        d.line((x, 16, x, 47), fill=(v, v, v, 255))
    g.save(HERE / "gradient.png")
    e = frame(64, 64)
    ImageDraw.Draw(e).rectangle((0, 0, 15, 15), fill=(0, 0, 0, 0))
    e.save(HERE / "empty_corner.png")
    frame(24, 24, inset=8, line=2).save(HERE / "tiny.png")
    frame(65, 63).save(HERE / "odd.png")


if __name__ == "__main__":
    main()

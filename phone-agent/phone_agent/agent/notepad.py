"""The voice model's "thought page": an image on the video input that carries the thinker's current thoughts.

Sajjad (2026-12-21): like a person who pictures something in their mind while talking. The voice model treats the
page as its own thinking and never mentions it. Rendered fresh for every new thought (a few ms with Pillow).
"""
from __future__ import annotations

import io
import textwrap


def render_jpeg(thought: str, facts: list[str] | None = None, w: int = 640, h: int = 360) -> bytes:
    from PIL import Image, ImageDraw, ImageFont   # optional dependency, only for the video channel
    img = Image.new("RGB", (w, h), "white")
    d = ImageDraw.Draw(img)
    try:
        big, small = ImageFont.truetype("DejaVuSans.ttf", 30), ImageFont.truetype("DejaVuSans.ttf", 22)
    except OSError:
        big = small = ImageFont.load_default()
    d.text((24, 14), "MY THOUGHTS", fill="black", font=small)
    y = 52
    for line in textwrap.wrap(thought, 34)[:4]:
        d.text((24, y), line, fill="black", font=big)
        y += 42
    y += 10
    for f in (facts or [])[:4]:
        for line in textwrap.wrap(f, 50)[:1]:
            d.text((24, y), "- " + line, fill=(60, 60, 60), font=small)
            y += 30
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=80)
    return buf.getvalue()

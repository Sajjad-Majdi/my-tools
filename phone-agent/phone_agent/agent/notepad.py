"""A 'notepad' image that carries a hint for the voice model over the video input (hint_channel "video")."""
from __future__ import annotations

import io
import textwrap


def render_jpeg(text: str, w: int = 640, h: int = 360) -> bytes:
    from PIL import Image, ImageDraw, ImageFont   # optional dependency, only for the video channel
    img = Image.new("RGB", (w, h), "white")
    d = ImageDraw.Draw(img)
    try:
        font = ImageFont.truetype("DejaVuSans.ttf", 30)
    except OSError:
        font = ImageFont.load_default()
    d.text((24, 18), "PRIVATE NOTE FROM YOUR OWNER", fill="black", font=font)
    y = 80
    for line in textwrap.wrap(text, 34)[:6]:
        d.text((24, y), line, fill="black", font=font)
        y += 44
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=80)
    return buf.getvalue()

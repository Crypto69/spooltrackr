"""A filament's colour read off its store picture, for catalog colours no list gives a value for.

Bambu and Sunlu both show each colour as a printed vase in the middle of a plain light grey
picture, so the middle of the picture, less the background, is the filament. Shading makes the
result a little darker than the maker's own value: close enough for a swatch. A few Sunlu
pictures show the whole spool on white instead; those are skipped, as the spool would win.
"""
from __future__ import annotations

import asyncio
import io
import statistics

import httpx
from PIL import Image


def photo_hex(data: bytes) -> str | None:
    """The filament's colour in a store picture: the median of the middle of the picture,
    leaving out pixels that match the background."""
    try:
        im = Image.open(io.BytesIO(data))
        im.draft("RGB", (400, 400))  # JPEG: decode small, it is much faster
        if im.mode in ("RGBA", "LA", "P"):  # transparent PNG: lay it on the store's grey
            im = im.convert("RGBA")
            bg = Image.new("RGBA", im.size, (240, 240, 240, 255))
            bg.alpha_composite(im)
            im = bg
        im = im.convert("RGB")
        im.thumbnail((200, 200))
    except Exception:
        return None
    w, h = im.size
    background = im.getpixel((2, h - 3))
    if min(background) >= 250:  # pure white: a photo of the whole spool, which is mostly the spool
        return None
    px = []
    for y in range(int(h * 0.3), int(h * 0.7)):
        for x in range(int(w * 0.3), int(w * 0.7)):
            p = im.getpixel((x, y))
            if sum(abs(a - b) for a, b in zip(p, background)) > 18:
                px.append(p)
    if len(px) < 50:  # nothing but background: no filament to read
        return None
    return "".join(f"{int(statistics.median(p[i] for p in px)):02X}" for i in range(3))


async def fetch_photo_hex(client: httpx.AsyncClient, url: str) -> str | None:
    r = await client.get(url)
    r.raise_for_status()
    await asyncio.sleep(0.3)  # be polite to the image host
    return photo_hex(r.content)

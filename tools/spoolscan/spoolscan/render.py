"""Tiny numpy + Pillow rasterizer: orthographic isometric view, painter's algorithm.

Good enough for an 88 px card (and fine at 512). Self-intersecting meshes show artefacts;
a z-buffer is the later upgrade.
"""
from __future__ import annotations

import io
import math
import time

import numpy as np
from PIL import Image, ImageDraw

BASE = np.array([205, 210, 220], dtype=np.float64)
LIGHT = np.array([-0.4, 0.6, 0.7])
LIGHT = LIGHT / np.linalg.norm(LIGHT)
TOO_LARGE = 3_000_000
TIME_BUDGET_S = 60.0
MIN_AREA_PX2 = 0.3
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


def _rot_z(deg: float) -> np.ndarray:
    a = math.radians(deg)
    c, s = math.cos(a), math.sin(a)
    return np.array([[c, -s, 0], [s, c, 0], [0, 0, 1]])


def _rot_x(deg: float) -> np.ndarray:
    a = math.radians(deg)
    c, s = math.cos(a), math.sin(a)
    return np.array([[1, 0, 0], [0, c, -s], [0, s, c]])


# Model +Z ends up pointing up the screen and slightly toward the viewer.
ISO = _rot_x(-(90.0 - 35.264)) @ _rot_z(-45.0)


def render(tris: np.ndarray, size: int = 512, max_triangles: int = 150_000, seed: int = 0) -> tuple[bytes | None, dict]:
    """Return (png_bytes | None, notes). notes may hold render_note / render_skipped."""
    notes: dict = {}
    t0 = time.monotonic()
    if tris is None or len(tris) == 0:
        return None, {"thumb_none": "empty_mesh"}
    if len(tris) > TOO_LARGE:
        return None, {"render_skipped": "too_large"}

    t = np.asarray(tris, dtype=np.float64)
    # drop zero-area faces
    n = np.cross(t[:, 1] - t[:, 0], t[:, 2] - t[:, 0])
    area2 = np.linalg.norm(n, axis=1)
    keep = area2 > 1e-12
    t, n, area2 = t[keep], n[keep], area2[keep]
    if len(t) == 0:
        return None, {"thumb_none": "degenerate_mesh"}

    # centre on bbox centre, rotate into camera space (x right, y up, z toward viewer)
    pts = t.reshape(-1, 3)
    centre = (pts.min(axis=0) + pts.max(axis=0)) / 2
    cam = ((pts - centre) @ ISO.T).reshape(-1, 3, 3)
    n = n @ ISO.T
    n = n / area2[:, None]
    # faces pointing away from the viewer are flipped, not culled: hobby STLs are often
    # inconsistently wound and culling them leaves holes. Painter's order hides the back ones.
    flip = n[:, 2] < 0
    n[flip] *= -1
    shade = 0.30 + 0.70 * np.clip(n @ LIGHT, 0, None)

    # orthographic project + fit into 0.9 of a 2x supersampled square
    S = size * 2
    xy = cam[:, :, :2]
    lo = xy.reshape(-1, 2).min(axis=0)
    hi = xy.reshape(-1, 2).max(axis=0)
    ext = float((hi - lo).max()) or 1.0
    scale = 0.9 * S / ext
    off = (S - (hi - lo) * scale) / 2
    px = (xy - lo) * scale + off
    px[:, :, 1] = S - px[:, :, 1]  # flip y

    # decimate: sub-pixel faces first, then area-weighted subsample
    e1 = px[:, 1] - px[:, 0]
    e2 = px[:, 2] - px[:, 0]
    parea = 0.5 * np.abs(e1[:, 0] * e2[:, 1] - e1[:, 1] * e2[:, 0])
    depth = cam[:, :, 2].mean(axis=1)
    big = parea >= MIN_AREA_PX2
    if big.sum() >= 3:
        px, shade, depth, parea = px[big], shade[big], depth[big], parea[big]
        if (~big).sum():
            notes["render_note"] = f"dropped {int((~big).sum())} sub-pixel faces"
    if len(px) > max_triangles:
        rng = np.random.default_rng(seed)
        total = float(parea.sum())
        p = parea / total if total > 0 else None
        idx = rng.choice(len(px), size=max_triangles, replace=False, p=p)
        px, shade, depth = px[idx], shade[idx], depth[idx]
        notes["render_note"] = f"decimated to {max_triangles} of {len(tris)} faces"
    if time.monotonic() - t0 > TIME_BUDGET_S:
        return None, {"render_skipped": "timeout"}

    order = np.argsort(depth, kind="stable")  # back (most negative z) first
    px = px[order]
    cols = np.clip(BASE[None, :] * shade[order][:, None], 0, 255).astype(np.uint8)

    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    flat = px.reshape(len(px), 6).tolist()
    for poly, c in zip(flat, cols.tolist()):
        col = (c[0], c[1], c[2], 255)
        draw.polygon(poly, fill=col, outline=col)
        # time guard every so often is overkill; polygon loop is bounded by max_triangles
    img = img.resize((size, size), Image.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return buf.getvalue(), notes


def pad_square(png: bytes) -> bytes:
    """Embedded thumbnails may be e.g. 512x384; pad to square with transparent borders."""
    try:
        im = Image.open(io.BytesIO(png))
        im.load()
    except Exception:
        return png
    w, h = im.size
    if w == h:
        return png
    s = max(w, h)
    out = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    out.paste(im.convert("RGBA"), ((s - w) // 2, (s - h) // 2))
    buf = io.BytesIO()
    out.save(buf, format="PNG", optimize=True)
    return buf.getvalue()

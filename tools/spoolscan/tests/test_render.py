import io
import time

import numpy as np
from PIL import Image

from spoolscan.render import PNG_MAGIC, pad_square, render

from .conftest import PNG_1x1, cube_tris


def _img(png: bytes) -> Image.Image:
    im = Image.open(io.BytesIO(png))
    im.load()
    return im


def test_cube_render_shape_and_shading(cube):
    png, notes = render(cube, size=512)
    assert png.startswith(PNG_MAGIC)
    im = _img(png)
    assert im.size == (512, 512) and im.mode == "RGBA"
    a = np.asarray(im)
    opaque = (a[:, :, 3] > 0).mean()
    assert 0.15 < opaque < 0.7, opaque  # plausible silhouette of an isometric cube
    # top face (upper-middle) is lit brighter than the lower faces
    ys, xs = np.nonzero(a[:, :, 3] > 200)
    top_band = a[ys.min() + 20 : ys.min() + 60, 256 - 20 : 256 + 20]
    low_band = a[ys.max() - 120 : ys.max() - 80, 256 - 120 : 256 - 80]
    assert top_band[:, :, 0].mean() > low_band[:, :, 0].mean()
    assert "render_skipped" not in notes


def test_small_size_and_notes(cube):
    png, _ = render(cube, size=64)
    assert _img(png).size == (64, 64)


def test_many_tiny_triangles_decimate_fast():
    rng = np.random.default_rng(1)
    base = rng.random((1_000_000, 1, 3), dtype=np.float32) * 100
    tris = base + rng.random((1_000_000, 3, 3), dtype=np.float32) * 0.05
    t0 = time.monotonic()
    png, notes = render(tris, size=256, max_triangles=20_000)
    assert time.monotonic() - t0 < 20
    assert png is not None
    assert "render_note" in notes


def test_empty_and_degenerate():
    assert render(np.zeros((0, 3, 3), dtype=np.float32)) == (None, {"thumb_none": "empty_mesh"})
    flat = np.zeros((5, 3, 3), dtype=np.float32)
    png, notes = render(flat)
    assert png is None and notes == {"thumb_none": "degenerate_mesh"}


def test_too_large_skipped(monkeypatch):
    import spoolscan.render as r

    monkeypatch.setattr(r, "TOO_LARGE", 10)
    png, notes = render(cube_tris())
    assert png is None and notes == {"render_skipped": "too_large"}


def test_pad_square():
    assert pad_square(PNG_1x1) == PNG_1x1  # already square: returned verbatim
    im = Image.new("RGBA", (40, 20), (255, 0, 0, 255))
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    out = _img(pad_square(buf.getvalue()))
    assert out.size == (40, 40)
    a = np.asarray(out)
    assert a[0, 0, 3] == 0 and a[20, 20, 3] == 255
    assert pad_square(b"not png") == b"not png"

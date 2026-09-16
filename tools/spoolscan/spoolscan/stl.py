"""STL -> (N,3,3) float32 triangles. Binary detected by the size formula, not the header."""
from __future__ import annotations

import re
import struct

import numpy as np

BINARY_DT = np.dtype([("n", "<f4", 3), ("v", "<f4", (3, 3)), ("a", "<u2")])
_VERTEX = re.compile(rb"vertex\s+([-+0-9.eE]+)\s+([-+0-9.eE]+)\s+([-+0-9.eE]+)")


class StlError(ValueError):
    pass


def is_binary(data: bytes) -> bool:
    if len(data) < 84:
        return False
    (n,) = struct.unpack("<I", data[80:84])
    return len(data) == 84 + 50 * n


def _binary_tris(data: bytes, n: int) -> np.ndarray:
    return np.frombuffer(data, dtype=BINARY_DT, count=n, offset=84)["v"].astype(np.float32, copy=True)


def parse(data: bytes) -> np.ndarray:
    """Return triangles as (N,3,3) float32. Raises StlError on garbage.

    Order of trust: exact binary size formula > ASCII facets actually present > binary with a
    padded/truncated tail. A "solid" header alone proves nothing (many binary exporters use it)."""
    if data.startswith(b"\xef\xbb\xbf"):
        data = data[3:]
    if len(data) >= 84 and is_binary(data):
        (n,) = struct.unpack("<I", data[80:84])
        tris = _binary_tris(data, n)
    else:
        looks_ascii = data[:512].lstrip().lower().startswith(b"solid")
        nums = _VERTEX.findall(data) if looks_ascii or len(data) < 84 else []
        if nums:
            arr = np.array(nums, dtype=np.float32)
            arr = arr[: len(arr) - len(arr) % 3]
            tris = arr.reshape(-1, 3, 3)
        elif looks_ascii and b"endsolid" in data.lower():
            return np.zeros((0, 3, 3), dtype=np.float32)  # "solid x / endsolid x": an empty ASCII solid
        elif len(data) >= 84:
            (n,) = struct.unpack("<I", data[80:84])
            usable = min(n, (len(data) - 84) // 50)
            if usable <= 0:
                raise StlError("truncated binary STL")
            tris = _binary_tris(data, usable)
        else:
            raise StlError("not an STL file")
    if len(tris):
        ok = np.isfinite(tris).all(axis=(1, 2))
        if not ok.all():
            tris = tris[ok]
    return tris


def parse_file(path: str) -> np.ndarray:
    with open(path, "rb") as f:
        return parse(f.read())


def bbox_mm(tris: np.ndarray) -> list[float] | None:
    if tris is None or len(tris) == 0:
        return None
    pts = tris.reshape(-1, 3)
    ext = pts.max(axis=0) - pts.min(axis=0)
    return [round(float(x), 2) for x in ext]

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


def parse(data: bytes) -> np.ndarray:
    """Return triangles as (N,3,3) float32. Raises StlError on garbage."""
    if len(data) >= 84 and is_binary(data):
        (n,) = struct.unpack("<I", data[80:84])
        tris = np.frombuffer(data, dtype=BINARY_DT, count=n, offset=84)["v"].astype(np.float32, copy=True)
    else:
        head = data[:512].lstrip()
        if not head.lower().startswith(b"solid") and len(data) >= 84:
            # Looks binary but the size formula failed: truncated or padded file.
            (n,) = struct.unpack("<I", data[80:84])
            usable = min(n, (len(data) - 84) // 50)
            if usable <= 0:
                raise StlError("truncated binary STL")
            tris = np.frombuffer(data, dtype=BINARY_DT, count=usable, offset=84)["v"].astype(np.float32, copy=True)
        else:
            nums = _VERTEX.findall(data)
            if not nums:
                if head.lower().startswith(b"solid"):
                    return np.zeros((0, 3, 3), dtype=np.float32)
                raise StlError("not an STL file")
            arr = np.array(nums, dtype=np.float32)
            arr = arr[: len(arr) - len(arr) % 3]
            tris = arr.reshape(-1, 3, 3)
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

"""Fixtures built in code: no binaries in git."""
from __future__ import annotations

import io
import struct
import zipfile

import numpy as np
import pytest

CORE = "http://schemas.microsoft.com/3dmanufacturing/core/2015/02"
PROD = "http://schemas.microsoft.com/3dmanufacturing/production/2015/06"

# 1x1 transparent PNG
PNG_1x1 = bytes.fromhex(
    "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c4890000000d4944415478da6360000002000154a24f5d0000000049454e44ae426082"
)


def cube_tris(size: float = 10.0, offset=(0.0, 0.0, 0.0)) -> np.ndarray:
    s = size
    v = np.array(
        [[0, 0, 0], [s, 0, 0], [s, s, 0], [0, s, 0], [0, 0, s], [s, 0, s], [s, s, s], [0, s, s]], dtype=np.float32
    ) + np.array(offset, dtype=np.float32)
    faces = [
        (0, 2, 1), (0, 3, 2),  # bottom (-z)
        (4, 5, 6), (4, 6, 7),  # top (+z)
        (0, 1, 5), (0, 5, 4),  # -y
        (1, 2, 6), (1, 6, 5),  # +x
        (2, 3, 7), (2, 7, 6),  # +y
        (3, 0, 4), (3, 4, 7),  # -x
    ]
    return v[np.array(faces)]


def binary_stl(tris: np.ndarray, header: bytes = b"spoolscan test") -> bytes:
    out = io.BytesIO()
    out.write(header.ljust(80, b"\0")[:80])
    out.write(struct.pack("<I", len(tris)))
    for t in tris:
        n = np.cross(t[1] - t[0], t[2] - t[0])
        n = n / (np.linalg.norm(n) or 1)
        out.write(struct.pack("<3f", *n))
        for v in t:
            out.write(struct.pack("<3f", *v))
        out.write(b"\0\0")
    return out.getvalue()


def ascii_stl(tris: np.ndarray, name: str = "cube") -> bytes:
    lines = [f"solid {name}"]
    for t in tris:
        lines.append("  facet normal 0 0 0\n    outer loop")
        for v in t:
            lines.append(f"      vertex {v[0]:.6e} {v[1]:.6e} {v[2]:.6e}")
        lines.append("    endloop\n  endfacet")
    lines.append(f"endsolid {name}")
    return "\n".join(lines).encode()


def mesh_xml(tris: np.ndarray) -> str:
    verts: list[tuple] = []
    idx: dict[tuple, int] = {}
    faces = []
    for t in tris:
        f = []
        for v in t:
            k = tuple(float(x) for x in v)
            if k not in idx:
                idx[k] = len(verts)
                verts.append(k)
            f.append(idx[k])
        faces.append(f)
    vs = "".join(f'<vertex x="{x}" y="{y}" z="{z}"/>' for x, y, z in verts)
    ts = "".join(f'<triangle v1="{a}" v2="{b}" v3="{c}"/>' for a, b, c in faces)
    return f"<mesh><vertices>{vs}</vertices><triangles>{ts}</triangles></mesh>"


def model_xml(objects: str, build: str, unit: str = "millimeter", metadata: str = "") -> str:
    return (
        f'<?xml version="1.0" encoding="UTF-8"?>\n<model unit="{unit}" xml:lang="en-US" xmlns="{CORE}" xmlns:p="{PROD}">'
        f"{metadata}<resources>{objects}</resources><build>{build}</build></model>"
    )


def build_3mf(parts: dict[str, bytes | str], rels: bool = True) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        if rels and "_rels/.rels" not in parts:
            zf.writestr(
                "_rels/.rels",
                '<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                '<Relationship Target="/3D/3dmodel.model" Id="rel-1" Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/></Relationships>',
            )
        for name, data in parts.items():
            zf.writestr(name, data)
    return buf.getvalue()


def simple_3mf(tris: np.ndarray, unit: str = "millimeter", metadata: str = "", extra: dict | None = None) -> bytes:
    objects = f'<object id="1" type="model">{mesh_xml(tris)}</object>'
    build = '<item objectid="1"/>'
    parts = {"3D/3dmodel.model": model_xml(objects, build, unit, metadata)}
    parts.update(extra or {})
    return build_3mf(parts)


@pytest.fixture
def cube():
    return cube_tris()

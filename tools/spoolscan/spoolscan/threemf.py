"""3MF reader: embedded thumbnail, metadata, and the assembled mesh.

Structure is parsed with ElementTree, but vertex/triangle payloads are pulled out with regexes
over the raw bytes first (an 80 MB object file would otherwise take ages and a lot of RAM).
Handles the production extension (`<component p:path=...>` pointing at 3D/Objects/*.model),
per-file object ids, composed transforms, units, cycles.
"""
from __future__ import annotations

import io
import os
import posixpath
import re
import zipfile
from dataclasses import dataclass, field
from xml.etree import ElementTree as ET

import numpy as np

CORE = "http://schemas.microsoft.com/3dmanufacturing/core/2015/02"
PROD = "http://schemas.microsoft.com/3dmanufacturing/production/2015/06"
REL_MODEL = "http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"
UNIT_MM = {"micron": 0.001, "millimeter": 1.0, "centimeter": 10.0, "inch": 25.4, "foot": 304.8, "meter": 1000.0}
MAX_DEPTH = 8
META_KEYS = {"Title": "title", "Designer": "designer", "Application": "application", "CreationDate": "creation_date"}
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"

_MESH = re.compile(rb"<mesh\b[^>]*>(.*?)</mesh>", re.S)
_VERTEX_FAST = re.compile(rb'<vertex\s+x="([^"]*)"\s+y="([^"]*)"\s+z="([^"]*)"')
_VERTEX_ANY = re.compile(rb"<vertex\b([^>]*)>")
_TRI_FAST = re.compile(rb'<triangle\s+v1="(\d+)"\s+v2="(\d+)"\s+v3="(\d+)"')
_TRI_ANY = re.compile(rb"<triangle\b([^>]*)>")
_ATTR = re.compile(rb'([a-zA-Z0-9_:]+)="([^"]*)"')
_VERTEX_TAG = re.compile(rb"<vertex\b")
_TRI_TAG = re.compile(rb"<triangle\b")
_PLATE_PNG = re.compile(r"^Metadata/plate_(\d+)\.png$")
_PLATE_GCODE = re.compile(r"^Metadata/plate_(\d+)\.gcode$")


class ThreeMFError(ValueError):
    pass


@dataclass
class Obj:
    id: str
    mesh: np.ndarray | None = None  # (N,3,3) float32
    components: list[tuple[str | None, str, np.ndarray]] = field(default_factory=list)  # (path, objectid, 4x4)


@dataclass
class Model:
    path: str
    unit: str
    metadata: dict[str, str]
    objects: dict[str, Obj]
    build: list[tuple[str | None, str, np.ndarray]]  # (path, objectid, 4x4)


def _tag(el: ET.Element) -> str:
    return el.tag.rsplit("}", 1)[-1]


def parse_transform(s: str | None) -> np.ndarray:
    """3MF transform: 12 floats, row-vector convention (v' = v @ M3 + t) -> 4x4 [[M,0],[t,1]]."""
    T = np.eye(4, dtype=np.float64)
    if not s:
        return T
    vals = [float(x) for x in s.replace(",", " ").split()]
    if len(vals) != 12:
        return T
    T[:3, :3] = np.array(vals[:9]).reshape(3, 3)
    T[3, :3] = vals[9:12]
    return T


def _parse_mesh(blob: bytes) -> np.ndarray:
    vm = _VERTEX_FAST.findall(blob)
    if len(vm) != len(_VERTEX_TAG.findall(blob)):
        vm = []
        for m in _VERTEX_ANY.finditer(blob):
            a = dict(_ATTR.findall(m.group(1)))
            vm.append((a.get(b"x", b"0"), a.get(b"y", b"0"), a.get(b"z", b"0")))
    if not vm:
        return np.zeros((0, 3, 3), dtype=np.float32)
    verts = np.array(vm, dtype="S32").astype(np.float64)
    tm = _TRI_FAST.findall(blob)
    if len(tm) != len(_TRI_TAG.findall(blob)):
        tm = []
        for m in _TRI_ANY.finditer(blob):
            a = dict(_ATTR.findall(m.group(1)))
            tm.append((a.get(b"v1", b"0"), a.get(b"v2", b"0"), a.get(b"v3", b"0")))
    if not tm:
        return np.zeros((0, 3, 3), dtype=np.float32)
    idx = np.array(tm, dtype="S16").astype(np.int64)
    ok = (idx >= 0).all(axis=1) & (idx < len(verts)).all(axis=1)
    idx = idx[ok]
    return verts[idx].astype(np.float32)


def parse_model(data: bytes, path: str) -> Model:
    meshes: list[np.ndarray] = []

    def _stash(m: re.Match) -> bytes:
        meshes.append(_parse_mesh(m.group(1)))
        return b'<mesh spoolscan_idx="%d"/>' % (len(meshes) - 1)

    stripped = _MESH.sub(_stash, data)
    try:
        root = ET.fromstring(stripped)
    except ET.ParseError as e:
        raise ThreeMFError(f"bad model XML in {path}: {e}") from e
    unit = root.get("unit", "millimeter")
    metadata: dict[str, str] = {}
    objects: dict[str, Obj] = {}
    build: list[tuple[str | None, str, np.ndarray]] = []
    for el in root:
        t = _tag(el)
        if t == "metadata" and el.get("name"):
            metadata[el.get("name")] = (el.text or "").strip()
        elif t == "resources":
            for o in el:
                if _tag(o) != "object":
                    continue
                obj = Obj(id=o.get("id", ""))
                for ch in o:
                    ct = _tag(ch)
                    if ct == "mesh":
                        i = ch.get("spoolscan_idx")
                        obj.mesh = meshes[int(i)] if i is not None else np.zeros((0, 3, 3), dtype=np.float32)
                    elif ct == "components":
                        for c in ch:
                            if _tag(c) != "component":
                                continue
                            p = c.get(f"{{{PROD}}}path") or c.get("p:path")
                            obj.components.append((p, c.get("objectid", ""), parse_transform(c.get("transform"))))
                objects[obj.id] = obj
        elif t == "build":
            for it in el:
                if _tag(it) != "item":
                    continue
                p = it.get(f"{{{PROD}}}path") or it.get("p:path")
                build.append((p, it.get("objectid", ""), parse_transform(it.get("transform"))))
    return Model(path=path, unit=unit, metadata=metadata, objects=objects, build=build)


class ThreeMF:
    def __init__(self, src: str | bytes):
        try:
            self.zf = zipfile.ZipFile(io.BytesIO(src) if isinstance(src, bytes) else src)
        except (zipfile.BadZipFile, OSError) as e:
            raise ThreeMFError(f"not a zip: {e}") from e
        self.names = self.zf.namelist()
        self._models: dict[str, Model] = {}
        self._root_path: str | None = None

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()

    def close(self):
        self.zf.close()

    # ---- structure ----
    def _norm(self, p: str) -> str:
        p = posixpath.normpath(p.lstrip("/"))
        if p in self.names:
            return p
        low = {n.lower(): n for n in self.names}
        return low.get(p.lower(), p)

    def root_model_path(self) -> str:
        if self._root_path:
            return self._root_path
        target = None
        if "_rels/.rels" in self.names:
            try:
                rels = ET.fromstring(self.zf.read("_rels/.rels"))
                for r in rels:
                    if r.get("Type") == REL_MODEL and r.get("Target"):
                        target = r.get("Target")
                        break
            except ET.ParseError:
                pass
        if not target:
            target = "3D/3dmodel.model"
        self._root_path = self._norm(target)
        if self._root_path not in self.names:
            raise ThreeMFError("no root model in 3MF")
        return self._root_path

    def model(self, path: str) -> Model:
        p = self._norm(path)
        if p not in self._models:
            if p not in self.names:
                raise ThreeMFError(f"missing model part {path}")
            self._models[p] = parse_model(self.zf.read(p), p)
        return self._models[p]

    def root(self) -> Model:
        return self.model(self.root_model_path())

    # ---- mesh ----
    def mesh(self) -> np.ndarray:
        """All build items, assembled and transformed, in millimetres. (N,3,3) float32."""
        root = self.root()
        items = root.build
        if not items:
            items = [(None, oid, np.eye(4)) for oid in root.objects]
        parts: list[np.ndarray] = []
        for path, oid, T in items:
            self._collect(path or root.path, oid, T, 0, frozenset(), parts)
        scale = UNIT_MM.get(root.unit, 1.0)
        if not parts:
            return np.zeros((0, 3, 3), dtype=np.float32)
        tris = np.concatenate(parts, axis=0)
        if scale != 1.0:
            tris = tris * np.float32(scale)
        return tris

    def _collect(self, model_path: str, oid: str, T: np.ndarray, depth: int, visited: frozenset, out: list) -> None:
        key = (self._norm(model_path), oid)
        if depth > MAX_DEPTH or key in visited:
            return
        m = self.model(model_path)
        obj = m.objects.get(oid)
        if obj is None:
            return
        if obj.mesh is not None and len(obj.mesh):
            pts = obj.mesh.reshape(-1, 3).astype(np.float64)
            pts = pts @ T[:3, :3] + T[3, :3]
            out.append(pts.reshape(-1, 3, 3).astype(np.float32))
        for cpath, coid, cT in obj.components:
            self._collect(cpath or m.path, coid, cT @ T, depth + 1, visited | {key}, out)

    # ---- metadata ----
    def meta(self) -> dict:
        md = self.root().metadata
        out = {v: md[k] for k, v in META_KEYS.items() if md.get(k)}
        plates = {m.group(1) for n in self.names for m in [_PLATE_PNG.match(n)] if m}
        out["plates"] = len(plates)
        out["sliced"] = any(_PLATE_GCODE.match(n) for n in self.names)
        out["unit"] = self.root().unit
        return out

    def title(self) -> str | None:
        return self.root().metadata.get("Title") or None

    # ---- thumbnail ----
    def thumbnail(self) -> bytes | None:
        """Embedded PNG by preference order; None when there is none worth using."""
        cands: list[str] = []
        try:
            tm = self.root().metadata.get("Thumbnail_Middle")
            if tm:
                cands.append(tm)
        except ThreeMFError:
            pass
        cands += ["Metadata/plate_1.png", "Metadata/thumbnail.png", "Auxiliaries/.thumbnails/thumbnail_middle.png"]
        plates = sorted((int(m.group(1)), n) for n in self.names for m in [_PLATE_PNG.match(n)] if m)
        cands += [n for _, n in plates]
        cands += ["Metadata/plate_1_small.png", "Thumbnails/thumbnail.png"]
        for c in cands:
            p = self._norm(c)
            if p in self.names:
                data = self.zf.read(p)
                if data.startswith(PNG_MAGIC) and len(data) > 100:
                    return data
        return None


def inspect_file(path: str) -> dict:
    with ThreeMF(path) as t:
        tris = t.mesh()
        from .stl import bbox_mm

        return {
            "triangles": int(len(tris)),
            "bbox_mm": bbox_mm(tris),
            "meta": t.meta(),
            "display_name": t.title() or os.path.splitext(os.path.basename(path))[0],
        }

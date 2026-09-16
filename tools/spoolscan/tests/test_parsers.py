import numpy as np
import pytest

from spoolscan import stl, threemf
from spoolscan.threemf import ThreeMF, ThreeMFError, parse_transform

from .conftest import CORE, PNG_1x1, ascii_stl, binary_stl, build_3mf, cube_tris, mesh_xml, model_xml, simple_3mf


# ---------------- STL ----------------
def test_binary_stl(cube):
    t = stl.parse(binary_stl(cube))
    assert t.shape == (12, 3, 3) and t.dtype == np.float32
    assert stl.bbox_mm(t) == [10.0, 10.0, 10.0]


def test_ascii_stl(cube):
    t = stl.parse(ascii_stl(cube))
    assert t.shape == (12, 3, 3)
    np.testing.assert_allclose(t, cube, rtol=1e-5)


def test_binary_starting_with_solid(cube):
    """The classic trap: a binary file whose 80-byte header begins with 'solid'."""
    data = binary_stl(cube, header=b"solid exported by Fusion")
    assert stl.is_binary(data)
    assert stl.parse(data).shape == (12, 3, 3)


def test_binary_solid_header_with_trailing_newline(cube):
    """Size formula off by one byte AND a 'solid' header: must still be read as binary."""
    data = binary_stl(cube, header=b"solid part") + b"\n"
    assert not stl.is_binary(data)
    assert stl.parse(data).shape == (12, 3, 3)


def test_ascii_with_bom(cube):
    t = stl.parse(b"\xef\xbb\xbf" + ascii_stl(cube))
    assert t.shape == (12, 3, 3) and stl.bbox_mm(t) == [10.0, 10.0, 10.0]


def test_truncated_binary_is_partial_not_crash(cube):
    data = binary_stl(cube)[: 84 + 50 * 5 + 20]
    t = stl.parse(data)
    assert t.shape == (5, 3, 3)


def test_garbage_raises():
    with pytest.raises(stl.StlError):
        stl.parse(b"\x00" * 90)
    with pytest.raises(stl.StlError):
        stl.parse(b"hello world")


def test_nan_rows_dropped(cube):
    bad = cube.copy()
    bad[0, 0, 0] = np.nan
    t = stl.parse(binary_stl(bad))
    assert t.shape == (11, 3, 3)


def test_empty_ascii_solid():
    assert stl.parse(b"solid empty\nendsolid empty\n").shape == (0, 3, 3)


# ---------------- 3MF ----------------
def test_3mf_single_mesh(cube):
    data = simple_3mf(cube, metadata='<metadata name="Title">My Cube</metadata><metadata name="Designer">me</metadata>')
    with ThreeMF(data) as t:
        m = t.mesh()
        assert m.shape == (12, 3, 3)
        assert stl.bbox_mm(m) == [10.0, 10.0, 10.0]
        assert t.title() == "My Cube"
        meta = t.meta()
        assert meta["title"] == "My Cube" and meta["designer"] == "me" and meta["plates"] == 0 and meta["sliced"] is False
        assert t.thumbnail() is None


def test_3mf_translated_component_and_build_transform(cube):
    objects = (
        f'<object id="1" type="model">{mesh_xml(cube)}</object>'
        '<object id="2" type="model"><components>'
        '<component objectid="1" transform="1 0 0 0 1 0 0 0 1 100 0 0"/>'
        '<component objectid="1" transform="1 0 0 0 1 0 0 0 1 0 100 0"/>'
        "</components></object>"
    )
    build = '<item objectid="2" transform="1 0 0 0 1 0 0 0 1 0 0 50"/>'
    with ThreeMF(build_3mf({"3D/3dmodel.model": model_xml(objects, build)})) as t:
        m = t.mesh()
        assert m.shape == (24, 3, 3)
        pts = m.reshape(-1, 3)
        assert pts[:, 2].min() == pytest.approx(50) and pts[:, 2].max() == pytest.approx(60)
        assert pts[:, 0].max() == pytest.approx(110) and pts[:, 1].max() == pytest.approx(110)
        assert stl.bbox_mm(m) == [110.0, 110.0, 10.0]


def test_3mf_production_path_subfile_with_per_file_ids(cube):
    """Bambu layout: root has only components pointing at 3D/Objects/object_N.model, and ids restart per file."""
    sub = model_xml(f'<object id="1" type="model">{mesh_xml(cube)}</object>', "")
    root_objects = (
        '<object id="7" type="model"><components>'
        '<component p:path="/3D/Objects/object_7.model" objectid="1" transform="1 0 0 0 1 0 0 0 1 5 0 0"/>'
        "</components></object>"
        # id 1 in the ROOT is something else entirely: must not be picked up for the component
        f'<object id="1" type="model">{mesh_xml(cube_tris(1.0, (500, 500, 500)))}</object>'
    )
    parts = {"3D/3dmodel.model": model_xml(root_objects, '<item objectid="7"/>'), "3D/Objects/object_7.model": sub}
    with ThreeMF(build_3mf(parts)) as t:
        m = t.mesh()
        assert m.shape == (12, 3, 3)
        pts = m.reshape(-1, 3)
        assert pts[:, 0].min() == pytest.approx(5) and pts.max() < 100


def test_3mf_cycle_terminates(cube):
    objects = (
        f'<object id="1" type="model">{mesh_xml(cube)}</object>'
        '<object id="2" type="model"><components><component objectid="1"/><component objectid="3"/></components></object>'
        '<object id="3" type="model"><components><component objectid="2"/></components></object>'
    )
    with ThreeMF(build_3mf({"3D/3dmodel.model": model_xml(objects, '<item objectid="2"/>')})) as t:
        assert t.mesh().shape == (12, 3, 3)


def test_3mf_unit_inch(cube):
    with ThreeMF(simple_3mf(cube, unit="inch")) as t:
        assert stl.bbox_mm(t.mesh()) == [254.0, 254.0, 254.0]
        assert t.meta()["unit"] == "inch"


def test_3mf_empty_build_uses_all_objects(cube):
    objects = f'<object id="1" type="model">{mesh_xml(cube)}</object><object id="2" type="model">{mesh_xml(cube_tris(1, (50, 0, 0)))}</object>'
    with ThreeMF(build_3mf({"3D/3dmodel.model": model_xml(objects, "")})) as t:
        assert t.mesh().shape == (24, 3, 3)


def test_3mf_thumbnail_pick_order(cube):
    big = PNG_1x1 + b"\0" * 200  # > 100 bytes so it counts
    # Thumbnail_Middle metadata wins
    md = '<metadata name="Thumbnail_Middle">/Metadata/plate_2.png</metadata>'
    extra = {"Metadata/plate_1.png": big + b"1", "Metadata/plate_2.png": big + b"2", "Metadata/plate_1.gcode": b";gcode"}
    with ThreeMF(simple_3mf(cube, metadata=md, extra=extra)) as t:
        assert t.thumbnail().endswith(b"2")
        m = t.meta()
        assert m["plates"] == 2 and m["sliced"] is True
    # otherwise plate_1
    with ThreeMF(simple_3mf(cube, extra=extra)) as t:
        assert t.thumbnail().endswith(b"1")
    # first plate_N when no plate_1
    with ThreeMF(simple_3mf(cube, extra={"Metadata/plate_3.png": big + b"3", "Metadata/plate_1_small.png": big + b"s"})) as t:
        assert t.thumbnail().endswith(b"3")
    # non-PNG is rejected
    with ThreeMF(simple_3mf(cube, extra={"Metadata/plate_1.png": b"GIF89a" + b"\0" * 200})) as t:
        assert t.thumbnail() is None


def test_3mf_rels_fallback_and_errors(cube):
    parts = {"3D/3dmodel.model": model_xml(f'<object id="1" type="model">{mesh_xml(cube)}</object>', '<item objectid="1"/>')}
    with ThreeMF(build_3mf(parts, rels=False)) as t:
        assert t.mesh().shape == (12, 3, 3)
    with pytest.raises(ThreeMFError):
        ThreeMF(b"not a zip at all")
    with pytest.raises(ThreeMFError):
        ThreeMF(build_3mf({"Metadata/x": b""}, rels=False)).root()
    with pytest.raises(ThreeMFError):
        ThreeMF(build_3mf({"3D/3dmodel.model": b"<model><unclosed"})).root()


def test_3mf_attribute_order_and_extra_attrs():
    mesh = (
        '<mesh><vertices><vertex z="0" y="0" x="0"/><vertex x="1" y="0" z="0" extra="1"/><vertex x="0" y="1" z="0"/></vertices>'
        '<triangles><triangle v1="0" v2="1" v3="2" paint_color="4"/><triangle v3="0" v1="1" v2="2"/></triangles></mesh>'
    )
    xml = model_xml(f'<object id="1" type="model">{mesh}</object>', '<item objectid="1"/>')
    with ThreeMF(build_3mf({"3D/3dmodel.model": xml})) as t:
        m = t.mesh()
        assert m.shape == (2, 3, 3)
        assert m[1, 2].tolist() == [0.0, 0.0, 0.0]


def test_3mf_fast_path_is_used(monkeypatch, cube):
    """The <triangles> wrapper must not trip the fast-regex sanity count."""
    import spoolscan.threemf as tm

    calls = []

    class Spy:
        def __init__(self, rx):
            self.rx = rx

        def findall(self, *a, **k):
            calls.append(1)
            return self.rx.findall(*a, **k)

    monkeypatch.setattr(tm, "_ATTR", Spy(tm._ATTR))
    with ThreeMF(simple_3mf(cube)) as t:
        assert t.mesh().shape == (12, 3, 3)
    assert calls == []  # slow attribute path never ran


def test_parse_transform_row_vector():
    T = parse_transform("0 1 0 -1 0 0 0 0 1 10 20 30")
    v = np.array([1.0, 0.0, 0.0])
    out = v @ T[:3, :3] + T[3, :3]
    assert out.tolist() == [10.0, 21.0, 30.0]
    assert parse_transform(None).tolist() == np.eye(4).tolist()
    assert parse_transform("1 2 3").tolist() == np.eye(4).tolist()

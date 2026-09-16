import os
import platform
import unicodedata
from datetime import timezone

import pytest

from spoolscan import macmeta
from spoolscan.walk import Entry, expand_root, nfc, root_available, volume_of, walk


def test_walk_filters_and_unicode(tmp_path):
    (tmp_path / "a.STL").write_bytes(b"x")
    (tmp_path / "b.3mf").write_bytes(b"y")
    (tmp_path / "c.txt").write_bytes(b"z")
    (tmp_path / "node_modules").mkdir()
    (tmp_path / "node_modules" / "d.stl").write_bytes(b"n")
    (tmp_path / "Backups.backupdb").mkdir()
    (tmp_path / "Backups.backupdb" / "e.stl").write_bytes(b"n")
    sub = tmp_path / "Gehäuse ü"
    sub.mkdir()
    nfd = unicodedata.normalize("NFD", "ünïcode.stl")
    (sub / nfd).write_bytes(b"u")
    os.symlink(tmp_path, tmp_path / "loop")  # symlink loop must not be followed
    os.symlink(tmp_path / "a.STL", tmp_path / "link.stl")

    got = sorted(
        walk([str(tmp_path)], [".stl", ".3mf"], exclude_dirs=["node_modules"], exclude_globs=["*/Backups.backupdb/*"]), key=lambda e: e.path
    )
    names = sorted(os.path.basename(e.path) for e in got)
    assert names == ["a.STL", "b.3mf", "ünïcode.stl"]
    assert all(unicodedata.is_normalized("NFC", e.path) for e in got)
    assert all(e.size == 1 and e.mtime_ns > 0 for e in got)
    assert isinstance(got[0], Entry)


def test_root_helpers(tmp_path):
    assert expand_root("~/Downloads").startswith(os.path.expanduser("~"))
    assert root_available(str(tmp_path))
    assert not root_available(str(tmp_path / "nope"))
    assert volume_of(os.path.expanduser("~/Downloads/x.stl")) == "~"
    assert volume_of("/Volumes/Rugged/REA back up/x.stl") == "/Volumes/Rugged"
    assert volume_of("/opt/x.stl") == "/"
    assert nfc(unicodedata.normalize("NFD", "é")) == "é"


@pytest.mark.skipif(platform.system() != "Darwin", reason="/Volumes only exists on macOS")
def test_volumes_root_needs_mount(tmp_path):
    assert not root_available("/Volumes/definitely-not-mounted-spoolscan")


def test_mdls_parsing():
    out = b"2026-08-30 11:30:02 +0000\0(\n    \"https://makerworld.com/en/models/1\",\n    \"https://makerworld.com/\"\n)\0(null)\0(null)"
    res = macmeta.parse_mdls_output(out, ["/a.stl", "/b.stl"])
    a, b = res["/a.stl"], res["/b.stl"]
    assert a["date_added"].isoformat() == "2026-08-30T11:30:02+00:00"
    assert a["where_from"] == "https://makerworld.com/en/models/1"
    assert b == {"date_added": None, "where_from": None}
    # short output (mdls choked) does not crash
    res = macmeta.parse_mdls_output(b"", ["/a.stl"])
    assert res["/a.stl"] == {"date_added": None, "where_from": None}
    assert macmeta.parse_where_from('"only-one"') == "only-one"
    assert macmeta.parse_date("garbage") is None


@pytest.mark.skipif(platform.system() != "Darwin", reason="mdls is macOS only")
def test_mdls_real_call(tmp_path):
    p = tmp_path / "x.stl"
    p.write_bytes(b"solid x\nendsolid x\n")
    res = macmeta.mdls([str(p)])
    assert str(p) in res and set(res[str(p)]) == {"date_added", "where_from"}
    dt = macmeta.fallback_date_added(str(p), 0)
    assert dt.tzinfo is timezone.utc and dt.year >= 2026

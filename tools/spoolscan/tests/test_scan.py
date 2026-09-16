"""Client sequencing against a fake server (httpx.MockTransport)."""
from __future__ import annotations

import json

import httpx
import pytest

from spoolscan import scan as scanmod
from spoolscan.client import Client
from spoolscan.config import Config
from spoolscan.scan import analyze, run_scan

from .conftest import PNG_1x1, binary_stl, cube_tris, simple_3mf


class FakeServer:
    """Just enough of /api/library to drive the CLI. Records every call."""

    def __init__(self, known: dict[str, bool] | None = None, unchanged: set[str] | None = None):
        self.calls: list[tuple[str, str, object]] = []
        self.known = known or {}  # hash -> has_thumb
        self.unchanged = unchanged or set()
        self.thumbs: dict[str, bytes] = {}
        self.files: list[dict] = []
        self.finish: dict | None = None
        self.progress: list[dict] = []

    def handler(self, req: httpx.Request) -> httpx.Response:
        path = req.url.path.replace("/api/library", "")
        body = json.loads(req.content) if req.content and req.headers.get("content-type", "").startswith("application/json") else None
        self.calls.append((req.method, path, body))
        if path == "/scans":
            assert req.headers.get("x-spool-token") == "tok"
            return httpx.Response(201, json={"id": 7, "started_at": "now"})
        if path.endswith("/progress"):
            self.progress.append(body)
            return httpx.Response(200, json={"ok": True})
        if path == "/hashes/check":
            return httpx.Response(200, json={"known": [h for h in body["hashes"] if h in self.known], "with_thumb": [h for h in body["hashes"] if self.known.get(h)]})
        if path.endswith("/check"):
            return httpx.Response(200, json={"unchanged": [e["path"] for e in body["entries"] if e["path"] in self.unchanged]})
        if path.endswith("/files"):
            self.files += body["files"]
            need = [f["hash"] for f in body["files"] if not self.known.get(f["hash"])]
            return httpx.Response(200, json={"need_thumb": need, "added": len(need), "updated": len(body["files"]) - len(need)})
        if path.startswith("/thumbs/"):
            self.thumbs[path.split("/")[-1]] = req.content
            return httpx.Response(200, json={"ok": True, "url": path})
        if path.endswith("/finish"):
            self.finish = body
            return httpx.Response(200, json={"status": body["status"]})
        return httpx.Response(404)

    def client(self) -> Client:
        return Client("http://fake", token="tok", transport=httpx.MockTransport(self.handler))


@pytest.fixture
def tree(tmp_path):
    (tmp_path / "Downloads").mkdir()
    (tmp_path / "Downloads" / "cube.stl").write_bytes(binary_stl(cube_tris()))
    (tmp_path / "Downloads" / "cube copy.stl").write_bytes(binary_stl(cube_tris()))  # duplicate bytes
    (tmp_path / "Downloads" / "box.3mf").write_bytes(simple_3mf(cube_tris(5), metadata='<metadata name="Title">Boxy</metadata>'))
    (tmp_path / "Downloads" / "broken.3mf").write_bytes(b"this is not a zip")
    return tmp_path


def _cfg(tmp_path) -> Config:
    return Config(server="http://fake", roots=[str(tmp_path / "Downloads"), str(tmp_path / "Offline")], jobs=1, thumb_size=64)


def test_full_scan_sequence(tree, tmp_path):
    srv = FakeServer()
    s = run_scan(_cfg(tmp_path), client=srv.client(), verbose=False, log=lambda *_: None)
    assert s.status == "done" and s.scan_id == 7
    assert s.walked == 4 and s.unchanged == 0
    methods = [(m, p) for m, p, _ in srv.calls]
    assert methods[0] == ("POST", "/scans")
    assert ("POST", "/scans/7/check") in methods and ("POST", "/hashes/check") in methods
    assert methods[-1] == ("POST", "/scans/7/finish")
    # 3 distinct hashes over 4 paths: cube + copy collapse into one FileIn with 2 locations
    assert len(srv.files) == 3
    cube = next(f for f in srv.files if len(f["locations"]) == 2)
    assert {l["filename"] for l in cube["locations"]} == {"cube.stl", "cube copy.stl"}
    assert cube["kind"] == "stl" and cube["triangles"] == 12 and cube["bbox_mm"] == [10.0, 10.0, 10.0] and cube["display_name"] in ("cube", "cube copy")
    box = next(f for f in srv.files if f["kind"] == "3mf" and f["display_name"] == "Boxy")
    assert box["meta"]["title"] == "Boxy" and box["locations"][0]["error"] is None
    broken = next(f for f in srv.files if f["locations"][0]["filename"] == "broken.3mf")
    assert broken["locations"][0]["error"].startswith("ThreeMFError") and broken["triangles"] is None
    assert broken["meta"].get("thumb_none") == "parse_error"
    # thumbs uploaded for the two good files only
    assert set(srv.thumbs) == {cube["hash"], box["hash"]}
    assert all(v.startswith(b"\x89PNG") for v in srv.thumbs.values())
    assert s.thumbs == 2 and s.errors == 1
    # offline root skipped, never marked missing
    assert srv.finish["roots_scanned"] == [str(tmp_path / "Downloads")] and srv.finish["roots_skipped"] == [str(tmp_path / "Offline")]
    assert srv.finish["status"] == "done"
    # location metadata present
    loc = cube["locations"][0]
    assert loc["volume"] in ("/", "~") and loc["mtime"].endswith("+00:00") and loc["date_added"]
    # progress was reported with phases
    assert {p.get("phase") for p in srv.progress} >= {"walk", "check", "upload"}


def test_unchanged_never_hashed_and_known_never_parsed(tree, tmp_path, monkeypatch):
    import hashlib

    cube_hash = hashlib.sha256(binary_stl(cube_tris())).hexdigest()
    box_hash = hashlib.sha256((tmp_path / "Downloads" / "box.3mf").read_bytes()).hexdigest()
    unchanged = {str(tmp_path / "Downloads" / "broken.3mf")}
    srv = FakeServer(known={cube_hash: True, box_hash: False}, unchanged=unchanged)

    hashed: list[str] = []
    real_sha = scanmod.sha256_file
    monkeypatch.setattr(scanmod, "sha256_file", lambda p: (hashed.append(p), real_sha(p))[1])
    analyzed: list[str] = []
    real_an = scanmod.analyze
    monkeypatch.setattr(scanmod, "analyze", lambda p, *a: (analyzed.append(p), real_an(p, *a))[1])

    s = run_scan(_cfg(tmp_path), client=srv.client(), log=lambda *_: None)
    assert s.status == "done" and s.unchanged == 1
    assert not any(p.endswith("broken.3mf") for p in hashed)  # unchanged: never hashed
    assert not any(p.endswith("cube") for p in analyzed) and not any("cube" in p for p in analyzed)  # known with thumb: never parsed
    assert any(p.endswith("box.3mf") for p in analyzed)  # known but no thumb yet: parsed + rendered
    assert set(srv.thumbs) == {box_hash}
    # known files are still posted so their locations get refreshed
    assert {f["hash"] for f in srv.files} == {cube_hash, box_hash}


def test_full_flag_skips_check_and_no_thumbs(tree, tmp_path):
    srv = FakeServer(unchanged={str(tmp_path / "Downloads" / "cube.stl")})
    s = run_scan(_cfg(tmp_path), client=srv.client(), full=True, thumbs=False, log=lambda *_: None)
    assert s.unchanged == 0 and not srv.thumbs and s.status == "done"
    assert not any(p == "/scans/7/check" for _, p, _ in srv.calls)


def test_dry_run_talks_to_nobody(tree, tmp_path):
    lines: list[str] = []
    s = run_scan(_cfg(tmp_path), dry_run=True, log=lines.append)
    assert s.scan_id is None and s.status == "done" and s.walked == 4 and s.added == 3 and s.thumbs == 2
    assert lines and "4 files" in lines[-1]


def test_no_roots_available(tmp_path):
    s = run_scan(Config(roots=[str(tmp_path / "nope")]), dry_run=True, log=lambda *_: None)
    assert s.status == "failed" and s.message == "no roots available"


def test_interrupt_finishes_failed(tree, tmp_path, monkeypatch):
    srv = FakeServer()

    def boom(*a, **k):
        raise KeyboardInterrupt

    monkeypatch.setattr(scanmod, "sha256_file", boom)
    s = run_scan(_cfg(tmp_path), client=srv.client(), log=lambda *_: None)
    assert s.status == "failed" and s.message == "interrupted"
    assert srv.finish["status"] == "failed" and srv.finish["message"] == "interrupted"


def test_server_error_finishes_failed(tree, tmp_path):
    srv = FakeServer()
    real = srv.handler

    def handler(req):
        if req.url.path.endswith("/files"):
            return httpx.Response(422, json={"detail": "nope"})
        return real(req)

    c = Client("http://fake", token="tok", transport=httpx.MockTransport(handler))
    s = run_scan(_cfg(tmp_path), client=c, log=lambda *_: None)
    assert s.status == "failed" and "422" in s.message and srv.finish["status"] == "failed"


def test_analyze_embedded_thumbnail_verbatim(tmp_path):
    big = PNG_1x1  # square already -> returned verbatim
    p = tmp_path / "t.3mf"
    p.write_bytes(simple_3mf(cube_tris(), extra={"Metadata/plate_1.png": big + b"\0" * 200}))
    r = analyze(str(p), True, 64, 1000)
    assert r["thumb_source"] == "embedded" and r["thumb"] == big + b"\0" * 200 and r["error"] is None
    r = analyze(str(p), False, 64, 1000)
    assert r["thumb"] is None and r["triangles"] == 12


def test_inspect_and_cli(tree, tmp_path, capsys):
    from spoolscan.cli import main

    assert main(["inspect", str(tmp_path / "Downloads" / "box.3mf")]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["kind"] == "3mf" and out["display_name"] == "Boxy" and len(out["hash"]) == 64 and out["locations"][0]["filename"] == "box.3mf"
    assert main(["render", str(tmp_path / "Downloads" / "cube.stl"), "-o", str(tmp_path / "o.png"), "--size", "32"]) == 0
    assert (tmp_path / "o.png").read_bytes().startswith(b"\x89PNG")
    assert main(["render", str(tmp_path / "Downloads" / "box.3mf"), "-o", str(tmp_path / "o2.png"), "--size", "32"]) == 0


def test_init_and_config(tmp_path, monkeypatch):
    from spoolscan import config
    from spoolscan.cli import main

    p = tmp_path / "scan.toml"
    monkeypatch.setattr(config, "CONFIG_PATH", p)
    assert main(["init", "--server", "http://nas:8322"]) == 0
    assert main(["init"]) == 1  # exists
    cfg = config.load(p)
    assert cfg.server == "http://nas:8322" and cfg.thumb_size == 512 and ".git" in cfg.exclude_dirs
    monkeypatch.setenv("SPOOLSCAN_TOKEN", "abc")
    assert config.load(p).token == "abc"
    assert cfg.with_overrides(server=None, token="x").server == "http://nas:8322"
    # scan refuses to run against the placeholder server
    monkeypatch.setattr(config, "CONFIG_PATH", tmp_path / "missing.toml")
    p.write_text(config.DEFAULT_TOML)
    monkeypatch.setattr(config, "CONFIG_PATH", p)
    assert main(["scan"]) == 2

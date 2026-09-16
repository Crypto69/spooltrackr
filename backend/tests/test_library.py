"""File library: ingest from the CLI, search, thumbnails, missing-marking, SSE, status."""
import asyncio
import hashlib
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

from app.bus import bus
from app.config import settings as env

# Smallest valid 1x1 transparent PNG.
PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c4890000000d4944415478da6360000002000154a24f5d0000000049454e44ae426082"
)
H = lambda s: hashlib.sha256(s.encode()).hexdigest()  # noqa: E731
T0 = datetime(2026, 8, 30, 11, 30, 2, tzinfo=timezone.utc)
DL = "/Users/x/Downloads"
RUG = "/Volumes/Rugged/REA back up"


def loc(path, mtime=T0, date_added=None, where_from=None, size=100, error=None):
    import os

    return {
        "path": path,
        "filename": os.path.basename(path),
        "folder": os.path.dirname(path),
        "volume": "~" if path.startswith("/Users") else path.split("/", 3)[0] if not path.startswith("/Volumes") else "/".join(path.split("/")[:3]),
        "size_bytes": size,
        "mtime": mtime.isoformat(),
        "date_added": (date_added or mtime).isoformat(),
        "where_from": where_from,
        "error": error,
    }


def fin(name, kind, locs, **kw):
    f = {"hash": H(name), "kind": kind, "size_bytes": 100, "triangles": 12, "bbox_mm": [10, 20, 30], "display_name": name, "meta": {}, "locations": locs}
    f.update(kw)
    return f


async def start(client, roots=(DL, RUG)):
    r = await client.post("/api/library/scans", json={"host": "test-mac", "roots": list(roots)})
    assert r.status_code == 201, r.text
    return r.json()["id"]


async def seed(client):
    """Scan with 3 locations over 2 distinct files: servo (3mf, in Downloads + Rugged) and arm (stl)."""
    sid = await start(client)
    r = await client.post(
        f"/api/library/scans/{sid}/files",
        json={
            "files": [
                fin("servo bracket Y", "3mf", [loc(f"{DL}/servo bracket Y.3mf", where_from="https://makerworld.com/models/1"), loc(f"{RUG}/servo bracket Y.3mf")]),
                fin("top arm 1", "stl", [loc(f"{DL}/top arm 1.stl", mtime=T0 - timedelta(days=3))]),
            ]
        },
    )
    assert r.status_code == 200, r.text
    return sid, r.json()


async def test_ingest_dedupes_by_hash(client):
    sid = await start(client)
    r = await client.post(f"/api/library/scans/{sid}/check", json={"entries": [{"path": f"{DL}/a.stl", "size_bytes": 1, "mtime": T0.isoformat()}]})
    assert r.json() == {"unchanged": []}
    sid, out = await seed(client)
    assert out["added"] == 2 and out["updated"] == 0
    assert sorted(out["need_thumb"]) == sorted([H("servo bracket Y"), H("top arm 1")])

    r = await client.get("/api/library/files")
    body = r.json()
    assert body["total"] == 2 and len(body["items"]) == 2
    servo = next(i for i in body["items"] if i["display_name"] == "servo bracket Y")
    assert servo["present_count"] == 2 and len(servo["locations"]) == 2 and servo["missing"] is False
    assert servo["where_from"] == "https://makerworld.com/models/1"
    assert servo["thumb_url"] is None
    # newest added first
    assert body["items"][0]["display_name"] == "servo bracket Y"

    one = (await client.get(f"/api/library/files/{servo['id']}")).json()
    assert {l["path"] for l in one["locations"]} == {f"{DL}/servo bracket Y.3mf", f"{RUG}/servo bracket Y.3mf"}
    assert (await client.get("/api/library/files/9999")).status_code == 404


async def test_thumbs(client):
    sid, out = await seed(client)
    h = H("servo bracket Y")
    r = await client.put(f"/api/library/thumbs/{h}?source=embedded", content=PNG)
    assert r.status_code == 200 and r.json()["url"] == f"/api/library/thumbs/{h}.png"
    r = await client.get(f"/api/library/thumbs/{h}.png")
    assert r.status_code == 200 and r.content == PNG
    assert r.headers["cache-control"] == "public, max-age=31536000, immutable"
    assert (env.data_dir / "library" / "thumbs" / h[:2] / f"{h}.png").is_file()
    f = (await client.get("/api/library/files?q=servo")).json()["items"][0]
    assert f["thumb_url"] == f"/api/library/thumbs/{h}.png" and f["thumb_source"] == "embedded"

    assert (await client.put(f"/api/library/thumbs/{H('top arm 1')}", content=b"GIF89a....")).status_code == 400
    assert (await client.put(f"/api/library/thumbs/{H('top arm 1')}", content=PNG + b"\0" * env.library_thumb_max_bytes)).status_code == 413
    assert (await client.put(f"/api/library/thumbs/{H('nope')}", content=PNG)).status_code == 404
    assert (await client.get(f"/api/library/thumbs/{H('nope')}.png")).status_code == 404
    assert (await client.get("/api/library/thumbs/zz.png")).status_code == 404

    # once a thumb exists the hash is reported with_thumb and never asked for again
    r = await client.post("/api/library/hashes/check", json={"hashes": [h, H("top arm 1"), H("nope")]})
    assert sorted(r.json()["known"]) == sorted([h, H("top arm 1")]) and r.json()["with_thumb"] == [h]
    sid2 = await start(client)
    out = (await client.post(f"/api/library/scans/{sid2}/files", json={"files": [fin("servo bracket Y", "3mf", [loc(f"{DL}/servo bracket Y.3mf")])]})).json()
    assert out["need_thumb"] == [] and out["updated"] == 0  # nothing changed: not counted as updated


async def test_check_unchanged_needs_settled_thumb(client):
    sid, _ = await seed(client)
    h = H("servo bracket Y")
    await client.put(f"/api/library/thumbs/{h}", content=PNG)
    sid2 = await start(client)
    entries = [
        {"path": f"{DL}/servo bracket Y.3mf", "size_bytes": 100, "mtime": (T0 + timedelta(milliseconds=400)).isoformat()},  # within 1 s
        {"path": f"{RUG}/servo bracket Y.3mf", "size_bytes": 100, "mtime": (T0 + timedelta(seconds=5)).isoformat()},  # changed
        {"path": f"{DL}/top arm 1.stl", "size_bytes": 100, "mtime": (T0 - timedelta(days=3)).isoformat()},  # same, but no thumb yet
        {"path": f"{DL}/unknown.stl", "size_bytes": 5, "mtime": T0.isoformat()},
    ]
    r = await client.post(f"/api/library/scans/{sid2}/check", json={"entries": entries})
    assert r.json()["unchanged"] == [f"{DL}/servo bracket Y.3mf"]
    # a file the CLI could not render is settled too
    await client.post(f"/api/library/scans/{sid2}/files", json={"files": [{"hash": H("top arm 1"), "kind": "stl", "meta": {"render_skipped": "too_large"}}]})
    r = await client.post(f"/api/library/scans/{sid2}/check", json={"entries": entries[2:3]})
    assert r.json()["unchanged"] == [f"{DL}/top arm 1.stl"]


async def test_finish_marks_missing_only_under_scanned_roots(client):
    sid, _ = await seed(client)
    r = await client.post(f"/api/library/scans/{sid}/finish", json={"roots_scanned": [DL, RUG], "roots_skipped": []})
    assert r.status_code == 200 and r.json()["status"] == "done" and r.json()["missing"] == 0

    # Second scan only walks Downloads and does not see `top arm 1`; Rugged is offline.
    sid2 = await start(client)
    await client.post(f"/api/library/scans/{sid2}/check", json={"entries": [{"path": f"{DL}/servo bracket Y.3mf", "size_bytes": 100, "mtime": T0.isoformat()}]})
    # (servo has no thumb, so check did not mark it; re-ingest it instead)
    await client.post(f"/api/library/scans/{sid2}/files", json={"files": [fin("servo bracket Y", "3mf", [loc(f"{DL}/servo bracket Y.3mf")])]})
    r = await client.post(f"/api/library/scans/{sid2}/finish", json={"roots_scanned": [DL], "roots_skipped": ["/Volumes/Rugged"]})
    assert r.json()["missing"] == 1 and "offline: /Volumes/Rugged" in r.json()["message"]

    files = (await client.get("/api/library/files")).json()
    assert files["total"] == 1 and files["items"][0]["display_name"] == "servo bracket Y"
    servo = files["items"][0]
    assert servo["present_count"] == 2  # Rugged copy untouched: its root was not scanned
    all_files = (await client.get("/api/library/files?include_missing=true")).json()
    assert all_files["total"] == 2
    arm = next(i for i in all_files["items"] if i["display_name"] == "top arm 1")
    assert arm["missing"] is True and arm["locations"][0]["status"] == "missing" and arm["locations"][0]["missing_since"]

    # a failed finish never marks anything missing
    sid3 = await start(client)
    r = await client.post(f"/api/library/scans/{sid3}/finish", json={"roots_scanned": [DL, RUG], "status": "failed", "message": "interrupted"})
    assert r.json()["status"] == "failed" and r.json()["missing"] == 0
    assert (await client.get("/api/library/files")).json()["total"] == 1
    assert (await client.post(f"/api/library/scans/{sid3}/finish", json={})).status_code == 409

    # resurrect: seen again via check (same size+mtime) -> present
    sid4 = await start(client)
    await client.put(f"/api/library/thumbs/{H('top arm 1')}", content=PNG)
    r = await client.post(f"/api/library/scans/{sid4}/check", json={"entries": [{"path": f"{DL}/top arm 1.stl", "size_bytes": 100, "mtime": (T0 - timedelta(days=3)).isoformat()}]})
    assert r.json()["unchanged"] == [f"{DL}/top arm 1.stl"]
    assert (await client.get("/api/library/files")).json()["total"] == 2


async def test_edit_in_place_repoints_location(client):
    sid, _ = await seed(client)
    # same path, new content hash
    out = (await client.post(f"/api/library/scans/{sid}/files", json={"files": [fin("top arm v2", "stl", [loc(f"{DL}/top arm 1.stl", mtime=T0)])]})).json()
    assert out["added"] == 1
    files = (await client.get("/api/library/files?include_missing=true")).json()
    by = {i["display_name"]: i for i in files["items"]}
    assert by["top arm v2"]["present_count"] == 1 and by["top arm 1"]["present_count"] == 0
    assert (await client.get("/api/library/files")).json()["total"] == 2  # servo + v2


async def test_search_filters_sort_paging(client):
    sid, _ = await seed(client)
    await client.post(
        f"/api/library/scans/{sid}/files",
        json={"files": [fin("Ünïcode Gehäuse", "stl", [loc("/Volumes/ExternalHD/3D print files/Gehäuse ü.stl", mtime=T0 + timedelta(days=1))], size_bytes=5000, triangles=999)]},
    )
    async def items(qs):
        r = await client.get(f"/api/library/files?{qs}")
        assert r.status_code == 200, r.text
        return [i["display_name"] for i in r.json()["items"]], r.json()["total"]

    assert (await items("q=servo"))[0] == ["servo bracket Y"]
    assert (await items("q=bracket+rugged"))[0] == ["servo bracket Y"]  # tokens over filename + folder
    assert (await items("q=makerworld"))[0] == ["servo bracket Y"]  # where_from
    assert (await items("q=Gehäuse"))[0] == ["Ünïcode Gehäuse"]
    assert (await items("q=geh%C3%A4use+print"))[0] == ["Ünïcode Gehäuse"]
    assert (await items("q=nothing+here"))[1] == 0
    assert (await items("kind=3mf"))[0] == ["servo bracket Y"]
    assert (await items("kind=STL"))[1] == 2
    assert (await items(f"added_after={quote((T0 + timedelta(hours=1)).isoformat())}"))[0] == ["Ünïcode Gehäuse"]
    assert (await items(f"added_before={quote((T0 - timedelta(days=1)).isoformat())}"))[0] == ["top arm 1"]
    assert (await items("sort=date_added"))[0] == ["top arm 1", "servo bracket Y", "Ünïcode Gehäuse"]
    assert (await items("sort=name"))[0] == ["servo bracket Y", "top arm 1", "Ünïcode Gehäuse"]
    assert (await items("sort=-size"))[0][0] == "Ünïcode Gehäuse"
    assert (await items("sort=-triangles"))[0][0] == "Ünïcode Gehäuse"
    assert (await client.get("/api/library/files?sort=bogus")).status_code == 422
    names, total = await items("limit=2&offset=0&sort=name")
    assert names == ["servo bracket Y", "top arm 1"] and total == 3
    names, total = await items("limit=2&offset=2&sort=name")
    assert names == ["Ünïcode Gehäuse"] and total == 3
    assert (await client.get("/api/library/files?limit=999")).status_code == 422
    assert (await client.get("/api/library/files?limit=0")).status_code == 422


async def test_progress_publishes_sse_and_status(client, monkeypatch):
    q = bus.subscribe()
    try:
        sid = await start(client)
        msg = q.get_nowait()
        assert msg["event"] == "library" and msg["data"]["type"] == "started" and msg["data"]["scan_id"] == sid
        r = await client.post(f"/api/library/scans/{sid}/progress", json={"phase": "render", "done": 3, "total": 10, "current": "x.stl", "added": 2})
        assert r.status_code == 200
        msg = q.get_nowait()
        assert msg["data"] == {"type": "progress", "scan_id": sid, "phase": "render", "done": 3, "total": 10, "current": "x.stl", "added": 2, "updated": 0, "unchanged": 0, "errors": 0}

        st = (await client.get("/api/library/status")).json()
        assert st["running"]["id"] == sid and st["running"]["done"] == 3 and st["last"] is None
        assert st["counts"] == {"files": 0, "present": 0, "missing": 0, "stl": 0, "3mf": 0}

        # a new scan supersedes a running one
        sid2 = await start(client)
        assert (await client.post(f"/api/library/scans/{sid}/progress", json={"done": 4})).status_code == 409
        st = (await client.get("/api/library/status")).json()
        assert st["running"]["id"] == sid2 and st["last"]["id"] == sid and st["last"]["status"] == "stale"

        # stale detection: heartbeat older than 5 min
        from app.services import library as lib

        real = lib.utcnow
        monkeypatch.setattr(lib, "utcnow", lambda: real() + timedelta(minutes=10))
        st = (await client.get("/api/library/status")).json()
        assert st["running"] is None and st["last"]["id"] == sid2 and st["last"]["status"] == "stale"
        monkeypatch.setattr(lib, "utcnow", real)

        # finish publishes finished + toast
        while not q.empty():
            q.get_nowait()
        sid3 = await start(client)
        q.get_nowait()
        await client.post(f"/api/library/scans/{sid3}/files", json={"files": [fin("servo bracket Y", "3mf", [loc(f"{DL}/servo bracket Y.3mf")])]})
        await client.post(f"/api/library/scans/{sid3}/progress", json={"added": 1})
        q.get_nowait()
        r = await client.post(f"/api/library/scans/{sid3}/finish", json={"roots_scanned": [DL]})
        assert r.json()["status"] == "done"
        events = [q.get_nowait() for _ in range(2)]
        assert events[0]["event"] == "library" and events[0]["data"]["type"] == "finished" and events[0]["data"]["added"] == 1
        assert events[1]["event"] == "toast" and "1 new" in events[1]["data"]["text"]
        st = (await client.get("/api/library/status")).json()
        assert st["running"] is None and st["last"]["id"] == sid3 and st["counts"]["3mf"] == 1
    finally:
        bus.unsubscribe(q)


async def test_token_required_when_configured(client, monkeypatch):
    monkeypatch.setattr(env, "library_token", "s3cret")
    assert (await client.post("/api/library/scans", json={"host": "m", "roots": []})).status_code == 401
    assert (await client.post("/api/library/scans", json={"host": "m", "roots": []}, headers={"X-Spool-Token": "wrong"})).status_code == 401
    r = await client.post("/api/library/scans", json={"host": "m", "roots": []}, headers={"X-Spool-Token": "s3cret"})
    assert r.status_code == 201
    # reads stay open
    assert (await client.get("/api/library/files")).status_code == 200
    assert (await client.get("/api/library/status")).status_code == 200


async def test_stale_scan_cannot_write_or_finish_done(client):
    sid, _ = await seed(client)
    await client.post(f"/api/library/scans/{sid}/finish", json={"roots_scanned": [DL, RUG]})
    old = await start(client)
    new = await start(client)  # supersedes `old` -> stale
    entry = {"path": f"{DL}/servo bracket Y.3mf", "size_bytes": 100, "mtime": T0.isoformat()}
    assert (await client.post(f"/api/library/scans/{old}/check", json={"entries": [entry]})).status_code == 409
    assert (await client.post(f"/api/library/scans/{old}/files", json={"files": []})).status_code == 409
    assert (await client.post(f"/api/library/scans/{old}/progress", json={"done": 1})).status_code == 409
    # a stale scan's finish can only be a failure and marks nothing missing
    r = await client.post(f"/api/library/scans/{old}/finish", json={"roots_scanned": [DL, RUG], "status": "done"})
    assert r.status_code == 200 and r.json()["status"] == "failed" and r.json()["missing"] == 0
    assert (await client.get("/api/library/files")).json()["total"] == 2
    # retried finish with the same terminal status is idempotent; a different one conflicts
    await client.post(f"/api/library/scans/{new}/files", json={"files": [fin("servo bracket Y", "3mf", [loc(f"{DL}/servo bracket Y.3mf"), loc(f"{RUG}/servo bracket Y.3mf")]), fin("top arm 1", "stl", [loc(f"{DL}/top arm 1.stl", mtime=T0 - timedelta(days=3))])]})
    r1 = await client.post(f"/api/library/scans/{new}/finish", json={"roots_scanned": [DL, RUG]})
    r2 = await client.post(f"/api/library/scans/{new}/finish", json={"roots_scanned": [DL, RUG]})
    assert r1.status_code == 200 and r2.status_code == 200 and r2.json()["status"] == "done"
    assert (await client.post(f"/api/library/scans/{new}/finish", json={"status": "failed"})).status_code == 409


async def test_seen_paths_are_not_marked_missing(client):
    sid, _ = await seed(client)
    await client.post(f"/api/library/scans/{sid}/finish", json={"roots_scanned": [DL, RUG]})
    sid2 = await start(client)
    # top arm 1 exists but could not be read this time: reported as seen, nothing else
    r = await client.post(f"/api/library/scans/{sid2}/check", json={"entries": [], "seen": [f"{DL}/top arm 1.stl", f"{DL}/never-indexed.stl"]})
    assert r.status_code == 200
    await client.post(f"/api/library/scans/{sid2}/files", json={"files": [fin("servo bracket Y", "3mf", [loc(f"{DL}/servo bracket Y.3mf"), loc(f"{RUG}/servo bracket Y.3mf")])]})
    r = await client.post(f"/api/library/scans/{sid2}/finish", json={"roots_scanned": [DL, RUG]})
    assert r.json()["missing"] == 0
    assert (await client.get("/api/library/files")).json()["total"] == 2


async def test_settled_failures_and_full_rescan(client):
    sid, _ = await seed(client)
    h = H("top arm 1")
    # CLI could not render: settled, so not asked again, and check treats it as unchanged
    out = (await client.post(f"/api/library/scans/{sid}/files", json={"files": [{"hash": h, "kind": "stl", "meta": {"render_failed": "MemoryError"}}]})).json()
    assert h not in out["need_thumb"]
    r = await client.post("/api/library/hashes/check", json={"hashes": [h]})
    assert r.json()["with_thumb"] == [h]
    r = await client.post("/api/library/hashes/check", json={"hashes": [h], "strict": True})
    assert r.json()["with_thumb"] == []
    # --full asks again and clears the recorded failure once a PNG lands
    out = (await client.post(f"/api/library/scans/{sid}/files", json={"files": [fin("top arm 1", "stl", [loc(f"{DL}/top arm 1.stl", mtime=T0 - timedelta(days=3))])], "force_thumbs": True})).json()
    assert out["need_thumb"] == [h]
    await client.put(f"/api/library/thumbs/{h}", content=PNG)
    f = (await client.get("/api/library/files?q=arm")).json()["items"][0]
    assert f["thumb_url"] and "render_failed" not in f["meta"]
    # --no-thumbs scans: unchanged does not require a thumbnail
    sid2 = await start(client)
    entries = [{"path": f"{DL}/servo bracket Y.3mf", "size_bytes": 100, "mtime": T0.isoformat()}]
    assert (await client.post(f"/api/library/scans/{sid2}/check", json={"entries": entries})).json()["unchanged"] == []
    assert (await client.post(f"/api/library/scans/{sid2}/check", json={"entries": entries, "need_thumbs": False})).json()["unchanged"] == [f"{DL}/servo bracket Y.3mf"]


async def test_unicode_root_prefix_and_like_escaping(client):
    sid = await start(client)
    root = "/Volumes/Ruggéd/100%_prints"
    await client.post(f"/api/library/scans/{sid}/files", json={"files": [fin("a", "stl", [loc(f"{root}/a.stl")]), fin("b", "stl", [loc("/Volumes/Ruggéd/100X_prints/b.stl")])]})
    await client.post(f"/api/library/scans/{sid}/finish", json={"roots_scanned": [root]})
    sid2 = await start(client)
    r = await client.post(f"/api/library/scans/{sid2}/finish", json={"roots_scanned": [root]})
    assert r.json()["missing"] == 1  # only a.stl: the % in the root is literal, 100X_prints is another folder
    names = {i["display_name"] for i in (await client.get("/api/library/files")).json()["items"]}
    assert names == {"b"}

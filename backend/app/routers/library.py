"""File library API: ingest from the `spoolscan` Mac CLI, read for the Files page.

Everything (thumbnails included) lives under /api/library so the SPA catch-all and the
Vite proxy leave it alone.
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..bus import bus
from ..config import settings as env
from ..db import get_session
from ..models import LibraryFile
from ..services import library as lib

router = APIRouter(prefix="/api/library")


# ---------------- auth ----------------
async def ingest_token(x_spool_token: str | None = Header(default=None)) -> None:
    if env.library_token and x_spool_token != env.library_token:
        raise HTTPException(401, "missing or bad X-Spool-Token")


async def load_scan(scan_id: int, db: AsyncSession, require_running: bool = True) -> Any:
    """Ingest endpoints only accept a running scan: once a scan is stale (superseded or no
    heartbeat) its walk is untrustworthy and must not touch last_seen or mark anything missing."""
    scan = await lib.get_scan(db, scan_id)
    if scan is None:
        raise HTTPException(404, "unknown scan")
    if require_running and scan.status != "running":
        raise HTTPException(409, f"scan is {scan.status}")
    return scan


# ---------------- schemas ----------------
class ScanStart(BaseModel):
    host: str = Field(default="mac", max_length=64)
    roots: list[str] = Field(default_factory=list)


class Progress(BaseModel):
    phase: str | None = Field(default=None, max_length=16)
    done: int | None = None
    total: int | None = None
    current: str | None = None
    added: int | None = None
    updated: int | None = None
    unchanged: int | None = None
    errors: int | None = None


class CheckEntry(BaseModel):
    path: str
    size_bytes: int
    mtime: datetime


class CheckIn(BaseModel):
    entries: list[CheckEntry] = Field(default_factory=list, max_length=1000)
    need_thumbs: bool = True  # false => a --no-thumbs scan; unchanged does not require a thumbnail
    seen: list[str] = Field(default_factory=list, max_length=1000)  # present but unreadable: keep, do not mark missing


class HashesIn(BaseModel):
    hashes: list[str] = Field(default_factory=list, max_length=5000)
    strict: bool = False  # true => with_thumb only lists hashes that really have a PNG (--full)


class LocationIn(BaseModel):
    path: str
    filename: str | None = None
    folder: str | None = None
    volume: str | None = None
    size_bytes: int | None = None
    mtime: datetime
    date_added: datetime | None = None
    where_from: str | None = None
    error: str | None = None


class FileIn(BaseModel):
    hash: str = Field(min_length=64, max_length=64, pattern=r"^[0-9a-f]{64}$")
    kind: Literal["stl", "3mf"]
    size_bytes: int = 0
    triangles: int | None = None
    bbox_mm: list[float] | None = None
    display_name: str = ""
    meta: dict = Field(default_factory=dict)
    locations: list[LocationIn] = Field(default_factory=list)


class FilesIn(BaseModel):
    files: list[FileIn] = Field(default_factory=list, max_length=100)
    force_thumbs: bool = False  # --full: ask for a thumbnail even if an earlier attempt was recorded as impossible


class FinishIn(BaseModel):
    roots_scanned: list[str] = Field(default_factory=list)
    roots_skipped: list[str] = Field(default_factory=list)
    status: Literal["done", "failed"] = "done"
    message: str | None = None


# ---------------- ingest (CLI -> backend) ----------------
@router.post("/scans", status_code=201, dependencies=[Depends(ingest_token)])
async def start_scan(body: ScanStart, db: AsyncSession = Depends(get_session)):
    scan = await lib.start_scan(db, body.host, body.roots)
    await db.commit()
    bus.publish("library", {"type": "started", "scan_id": scan.id, "host": scan.host, "roots": scan.roots})
    return {"id": scan.id, "started_at": scan.started_at}


@router.post("/scans/{scan_id}/progress", dependencies=[Depends(ingest_token)])
async def progress(scan_id: int, body: Progress, db: AsyncSession = Depends(get_session)):
    scan = await load_scan(scan_id, db)
    lib.heartbeat(scan, **body.model_dump())
    await db.commit()
    bus.publish(
        "library",
        {
            "type": "progress",
            "scan_id": scan.id,
            "phase": scan.phase,
            "done": scan.done,
            "total": scan.total,
            "current": scan.current,
            "added": scan.added,
            "updated": scan.updated,
            "unchanged": scan.unchanged,
            "errors": scan.errors,
        },
    )
    return {"ok": True}


@router.post("/scans/{scan_id}/check", dependencies=[Depends(ingest_token)])
async def check(scan_id: int, body: CheckIn, db: AsyncSession = Depends(get_session)):
    scan = await load_scan(scan_id, db)
    unchanged = await lib.mark_unchanged(db, scan, [e.model_dump() for e in body.entries], body.need_thumbs)
    await lib.mark_seen(db, scan, body.seen)
    lib.heartbeat(scan)
    await db.commit()
    return {"unchanged": unchanged}


@router.post("/hashes/check", dependencies=[Depends(ingest_token)])
async def hashes_check(body: HashesIn, db: AsyncSession = Depends(get_session)):
    if not body.hashes:
        return {"known": [], "with_thumb": []}
    rows = (await db.execute(select(LibraryFile).where(LibraryFile.hash.in_(body.hashes)))).scalars().all()
    settled = (lambda f: f.thumb_path is not None) if body.strict else lib.thumb_settled
    return {"known": [f.hash for f in rows], "with_thumb": [f.hash for f in rows if settled(f)]}


@router.post("/scans/{scan_id}/files", dependencies=[Depends(ingest_token)])
async def ingest_files(scan_id: int, body: FilesIn, db: AsyncSession = Depends(get_session)):
    scan = await load_scan(scan_id, db)
    need_thumb, added, updated = await lib.upsert_files(db, scan, [f.model_dump() for f in body.files], body.force_thumbs)
    lib.heartbeat(scan)
    await db.commit()
    return {"need_thumb": need_thumb, "added": added, "updated": updated}


@router.put("/thumbs/{hash_}", dependencies=[Depends(ingest_token)])
async def put_thumb(hash_: str, request: Request, db: AsyncSession = Depends(get_session), source: Literal["embedded", "render"] = "render"):
    if len(hash_) != 64:
        raise HTTPException(404, "unknown hash")
    data = await request.body()
    try:
        await lib.save_thumb(db, hash_, data, source)
    except ValueError:
        raise HTTPException(400, "body is not a PNG")
    except OverflowError:
        raise HTTPException(413, f"thumbnail larger than {env.library_thumb_max_bytes} bytes")
    except LookupError:
        raise HTTPException(404, "unknown hash")
    await db.commit()
    return {"ok": True, "url": lib.thumb_url(hash_)}


@router.post("/scans/{scan_id}/finish", dependencies=[Depends(ingest_token)])
async def finish(scan_id: int, body: FinishIn, db: AsyncSession = Depends(get_session)):
    scan = await load_scan(scan_id, db, require_running=False)
    if scan.status in ("done", "failed"):
        if scan.status == body.status:
            return lib.scan_out(scan)  # retried finish after a timeout: idempotent
        raise HTTPException(409, f"scan already {scan.status}")
    scan = await lib.finish_scan(db, scan, body.roots_scanned, body.roots_skipped, body.status, body.message)
    await db.commit()
    out = lib.scan_out(scan)
    bus.publish(
        "library",
        {
            "type": "finished",
            "scan_id": scan.id,
            "status": scan.status,
            "added": scan.added,
            "updated": scan.updated,
            "unchanged": scan.unchanged,
            "missing": scan.missing,
            "errors": scan.errors,
            "finished_at": scan.finished_at,
        },
    )
    if scan.status == "done":
        bits = [f"{scan.added} new", f"{scan.updated} updated", f"{scan.unchanged} unchanged"]
        if scan.missing:
            bits.append(f"{scan.missing} missing")
        if scan.errors:
            bits.append(f"{scan.errors} errors")
        text = "File scan finished: " + ", ".join(bits)
        if scan.message:
            text += f" ({scan.message})"
        bus.publish("toast", {"kind": "success" if not scan.errors else "warn", "text": text})
    else:
        bus.publish("toast", {"kind": "error", "text": f"File scan failed: {scan.message or 'unknown error'}"})
    return out


# ---------------- read (frontend) ----------------
@router.get("/files")
async def list_files(
    q: str = "",
    kind: str | None = None,
    added_after: datetime | None = None,
    added_before: datetime | None = None,
    include_missing: bool = False,
    sort: str = "-date_added",
    limit: int = Query(default=60, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    db: AsyncSession = Depends(get_session),
):
    if sort not in lib.SORTS:
        raise HTTPException(422, f"sort must be one of {sorted(lib.SORTS)}")
    if kind and kind.lower() not in ("stl", "3mf"):
        raise HTTPException(422, "kind must be stl or 3mf")
    items, total = await lib.search(db, q, kind, added_after, added_before, include_missing, sort, limit, offset)
    return {"items": [lib.file_out(f) for f in items], "total": total, "limit": limit, "offset": offset}


@router.get("/files/{file_id}")
async def get_file(file_id: int, db: AsyncSession = Depends(get_session)):
    f = await lib.get_file(db, file_id)
    if f is None:
        raise HTTPException(404, "unknown file")
    return lib.file_out(f)


@router.get("/thumbs/{hash_}.png", include_in_schema=False)
async def get_thumb(hash_: str):
    if len(hash_) != 64 or not all(c in "0123456789abcdef" for c in hash_):
        raise HTTPException(404)
    p = lib.thumb_abs(hash_)
    if not p.is_file():
        raise HTTPException(404)
    return FileResponse(p, media_type="image/png", headers={"Cache-Control": "public, max-age=31536000, immutable"})


@router.get("/status")
async def status(db: AsyncSession = Depends(get_session)):
    out, expired = await lib.status(db)
    await db.commit()
    for sid in expired:
        bus.publish("library", {"type": "finished", "scan_id": sid, "status": "stale"})
    return out

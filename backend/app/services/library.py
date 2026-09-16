"""File library: STL / 3MF catalogue fed by the `spoolscan` Mac CLI.

The CLI walks the Mac's disks, hashes files and renders thumbnails; this module owns
the server-side truth: one LibraryFile per content hash, one LibraryLocation per path,
thumbnails as PNGs under `data_dir/library/thumbs/<hash[:2]>/<hash>.png`.
"""
from __future__ import annotations

import asyncio
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import exists, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from ..config import settings as env
from ..models import LibraryFile, LibraryLocation, LibraryScan, utcnow

PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
STALE_AFTER = timedelta(minutes=5)
MTIME_TOLERANCE = timedelta(seconds=1)
SORTS = {
    "date_added": (LibraryFile.date_added.asc().nulls_last(), LibraryFile.id.asc()),
    "-date_added": (LibraryFile.date_added.desc().nulls_last(), LibraryFile.id.desc()),
    "name": (func.lower(LibraryFile.display_name).asc(), LibraryFile.id.asc()),
    "-size": (LibraryFile.size_bytes.desc(), LibraryFile.id.desc()),
    "-triangles": (LibraryFile.triangles.desc().nulls_last(), LibraryFile.id.desc()),
}


# ---------------- paths ----------------
def thumbs_dir() -> Path:
    return env.data_dir / "library" / "thumbs"


def thumb_rel_path(hash_: str) -> str:
    return f"{hash_[:2]}/{hash_}.png"


def thumb_abs(hash_: str) -> Path:
    return thumbs_dir() / thumb_rel_path(hash_)


def thumb_url(hash_: str) -> str:
    return f"/api/library/thumbs/{hash_}.png"


def _aware(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def _like_escape(s: str) -> str:
    return s.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


SETTLE_KEYS = ("render_skipped", "render_failed", "thumb_none")


def thumb_settled(f: LibraryFile) -> bool:
    """True when we should not ask the CLI for a thumbnail again (has one, or the CLI
    recorded why it could not make one). `--full` on the CLI side overrides this."""
    meta = f.meta or {}
    return f.thumb_path is not None or any(k in meta for k in SETTLE_KEYS)


# ---------------- scans ----------------
async def start_scan(db: AsyncSession, host: str, roots: list[str]) -> LibraryScan:
    await db.execute(update(LibraryScan).where(LibraryScan.status == "running").values(status="stale", finished_at=utcnow()))
    scan = LibraryScan(host=host[:64], roots=roots, status="running", phase="walk")
    db.add(scan)
    await db.flush()
    return scan


async def get_scan(db: AsyncSession, scan_id: int) -> LibraryScan | None:
    return await db.get(LibraryScan, scan_id)


async def expire_stale(db: AsyncSession) -> list[int]:
    """Flip running scans without a recent heartbeat to `stale`; returns their ids."""
    cutoff = utcnow() - STALE_AFTER
    rows = (
        await db.execute(
            update(LibraryScan)
            .where(LibraryScan.status == "running", LibraryScan.last_heartbeat_at < cutoff)
            .values(status="stale", finished_at=utcnow(), message="no heartbeat for 5 minutes")
            .returning(LibraryScan.id)
        )
    ).scalars().all()
    return list(rows)


def heartbeat(scan: LibraryScan, **fields: Any) -> None:
    scan.last_heartbeat_at = utcnow()
    for k, v in fields.items():
        if v is not None:
            setattr(scan, k, v)


# ---------------- ingest ----------------
async def mark_unchanged(db: AsyncSession, scan: LibraryScan, entries: list[dict], need_thumbs: bool = True) -> list[str]:
    """Locations whose (path, size, mtime) still match are bumped and reported back so the
    CLI can skip hashing them. Missing ones are resurrected. When the CLI is rendering
    thumbnails, files without a settled one are deliberately NOT reported unchanged, so the
    CLI gets another go at rendering."""
    by_path = {e["path"]: e for e in entries}
    if not by_path:
        return []
    rows = (
        await db.execute(
            select(LibraryLocation).options(selectinload(LibraryLocation.file)).where(LibraryLocation.path.in_(list(by_path)))
        )
    ).scalars().all()
    unchanged: list[str] = []
    touched: set[int] = set()
    now = utcnow()
    for loc in rows:
        e = by_path[loc.path]
        mtime = _aware(e["mtime"])
        if loc.size_bytes != e["size_bytes"] or abs(_aware(loc.mtime) - mtime) > MTIME_TOLERANCE:
            continue
        if need_thumbs and not thumb_settled(loc.file):
            continue
        if loc.status != "present":
            loc.status = "present"
            loc.missing_since = None
            touched.add(loc.file_id)
        loc.last_seen_scan_id = scan.id
        loc.last_seen_at = now
        unchanged.append(loc.path)
    if touched:
        await recompute_files(db, touched)
    return unchanged


async def mark_seen(db: AsyncSession, scan: LibraryScan, paths: list[str]) -> int:
    """The CLI saw these paths but could not read them (permissions, iCloud-evicted...).
    Bump last_seen so a successful finish does not mark them missing."""
    if not paths:
        return 0
    res = await db.execute(
        update(LibraryLocation)
        .where(LibraryLocation.path.in_(paths))
        .values(last_seen_scan_id=scan.id, last_seen_at=utcnow())
    )
    return res.rowcount or 0


async def upsert_files(db: AsyncSession, scan: LibraryScan, files: list[dict], force_thumbs: bool = False) -> tuple[list[str], int, int]:
    """Get-or-create files by hash and locations by path. Returns (need_thumb, added, updated)."""
    added = updated = 0
    now = utcnow()
    touched: set[LibraryFile] = set()
    batch_files: dict[str, LibraryFile] = {}

    hashes = {f["hash"] for f in files}
    if hashes:
        for row in (await db.execute(select(LibraryFile).where(LibraryFile.hash.in_(list(hashes))))).scalars():
            batch_files[row.hash] = row
    paths = [loc["path"] for f in files for loc in f.get("locations", [])]
    existing_locs: dict[str, LibraryLocation] = {}
    if paths:
        for row in (
            await db.execute(select(LibraryLocation).options(selectinload(LibraryLocation.file)).where(LibraryLocation.path.in_(paths)))
        ).scalars():
            existing_locs[row.path] = row

    for fin in files:
        f = batch_files.get(fin["hash"])
        meta = dict(fin.get("meta") or {})
        if f is None:
            f = LibraryFile(
                hash=fin["hash"],
                kind=fin["kind"],
                size_bytes=fin["size_bytes"],
                triangles=fin.get("triangles"),
                bbox_mm=fin.get("bbox_mm"),
                display_name=fin.get("display_name") or "",
                meta=meta,
                first_seen_at=now,
            )
            db.add(f)
            batch_files[f.hash] = f
            added += 1
        else:
            changed = False
            if fin.get("triangles") is not None and f.triangles is None:
                f.triangles, changed = fin["triangles"], True
            if fin.get("bbox_mm") and not f.bbox_mm:
                f.bbox_mm, changed = fin["bbox_mm"], True
            if fin.get("display_name") and not f.display_name:
                f.display_name, changed = fin["display_name"], True
            if meta and {**(f.meta or {}), **meta} != (f.meta or {}):
                f.meta, changed = {**(f.meta or {}), **meta}, True
            if force_thumbs:
                f.meta = {k: v for k, v in (f.meta or {}).items() if k not in SETTLE_KEYS}
            if changed:
                f.updated_at = now
                updated += 1
        touched.add(f)

        for lin in fin.get("locations", []):
            loc = existing_locs.get(lin["path"])
            if loc is None:
                loc = LibraryLocation(path=lin["path"], file=f)
                db.add(loc)
                existing_locs[loc.path] = loc
                if f.id is not None:
                    updated += 1  # existing file gained a location
            elif loc.file is not f:
                touched.add(loc.file)  # old file loses a location
                loc.file = f
                updated += 1
            elif loc.status != "present":
                updated += 1  # resurrected
            loc.folder = lin.get("folder") or os.path.dirname(lin["path"])
            loc.filename = lin.get("filename") or os.path.basename(lin["path"])
            loc.volume = (lin.get("volume") or "/")[:64]
            loc.size_bytes = lin.get("size_bytes") or fin["size_bytes"]
            loc.mtime = _aware(lin.get("mtime")) or now
            loc.date_added = _aware(lin.get("date_added"))
            loc.where_from = lin.get("where_from")
            loc.error = lin.get("error")
            loc.status = "present"
            loc.missing_since = None
            loc.last_seen_scan_id = scan.id
            loc.last_seen_at = now
        if not fin.get("display_name") and not f.display_name and fin.get("locations"):
            f.display_name = os.path.splitext(fin["locations"][0].get("filename") or os.path.basename(fin["locations"][0]["path"]))[0]

    await db.flush()  # one round of batched INSERTs for every new file and location
    await recompute_files(db, {f.id for f in touched})
    need_thumb = [h for h, f in batch_files.items() if h in hashes and (f.thumb_path is None if force_thumbs else not thumb_settled(f))]
    return need_thumb, added, updated


async def recompute_files(db: AsyncSession, file_ids: set[int]) -> None:
    """Refresh the denormalised present_count / date_added / where_from on the given files."""
    if not file_ids:
        return
    await db.flush()
    rows = (
        await db.execute(
            select(
                LibraryLocation.file_id,
                func.count().filter(LibraryLocation.status == "present"),
                func.min(func.coalesce(LibraryLocation.date_added, LibraryLocation.mtime)),
            )
            .where(LibraryLocation.file_id.in_(list(file_ids)))
            .group_by(LibraryLocation.file_id)
        )
    ).all()
    stats = {fid: (cnt, dt) for fid, cnt, dt in rows}
    wf_rows = (
        await db.execute(
            select(LibraryLocation.file_id, LibraryLocation.where_from)
            .where(LibraryLocation.file_id.in_(list(file_ids)), LibraryLocation.where_from.is_not(None))
            .order_by(LibraryLocation.file_id, LibraryLocation.id)
        )
    ).all()
    where_from: dict[int, str] = {}
    for fid, wf in wf_rows:
        where_from.setdefault(fid, wf)
    files = (await db.execute(select(LibraryFile).where(LibraryFile.id.in_(list(file_ids))))).scalars().all()
    for f in files:
        fid = f.id
        cnt, dt = stats.get(fid, (0, None))
        f.present_count = cnt
        f.date_added = dt
        f.where_from = where_from.get(fid)


async def save_thumb(db: AsyncSession, hash_: str, data: bytes, source: str = "render") -> LibraryFile:
    """Validate and store a PNG for `hash_`. Raises ValueError (bad png), OverflowError (too big),
    LookupError (unknown hash)."""
    if not data.startswith(PNG_MAGIC):
        raise ValueError("not a PNG")
    if len(data) > env.library_thumb_max_bytes:
        raise OverflowError("thumbnail too large")
    f = (await db.execute(select(LibraryFile).where(LibraryFile.hash == hash_))).scalar_one_or_none()
    if f is None:
        raise LookupError("unknown hash")
    target = thumb_abs(hash_)

    def _write() -> None:
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_suffix(".tmp")
        tmp.write_bytes(data)
        os.replace(tmp, target)

    await asyncio.to_thread(_write)
    f.thumb_path = thumb_rel_path(hash_)
    f.thumb_source = source if source in ("embedded", "render") else "render"
    if f.meta and any(k in f.meta for k in SETTLE_KEYS):
        f.meta = {k: v for k, v in f.meta.items() if k not in SETTLE_KEYS}
    f.updated_at = utcnow()
    return f


async def finish_scan(
    db: AsyncSession,
    scan: LibraryScan,
    roots_scanned: list[str],
    roots_skipped: list[str] | None,
    status: str,
    message: str | None = None,
) -> LibraryScan:
    """Close a scan. On `done`, present locations under a scanned root that this scan did not
    see become `missing`. A `failed` finish never marks anything missing."""
    now = utcnow()
    missing = 0
    if scan.status == "stale":
        status = "failed"
        message = message or "superseded or timed out before it finished"
    if status == "done" and roots_scanned:
        under_root = [
            or_(LibraryLocation.path == r.rstrip("/"), LibraryLocation.path.like(_like_escape(r.rstrip("/")) + "/%", escape="\\"))
            for r in roots_scanned
        ]
        candidates = (
            await db.execute(
                select(LibraryLocation).where(
                    LibraryLocation.status == "present",
                    or_(LibraryLocation.last_seen_scan_id.is_(None), LibraryLocation.last_seen_scan_id != scan.id),
                    or_(*under_root),
                )
            )
        ).scalars().all()
        touched: set[int] = set()
        for loc in candidates:
            loc.status = "missing"
            loc.missing_since = now
            touched.add(loc.file_id)
            missing += 1
        await recompute_files(db, touched)
    scan.status = "done" if status == "done" else "failed"
    scan.finished_at = now
    scan.last_heartbeat_at = now
    scan.phase = "finish"
    scan.roots_scanned = roots_scanned
    scan.missing = missing
    notes = []
    if message:
        notes.append(message)
    if roots_skipped:
        notes.append("offline: " + ", ".join(roots_skipped))
    scan.message = "; ".join(notes) or None
    return scan


# ---------------- read ----------------
async def search(
    db: AsyncSession,
    q: str = "",
    kind: str | None = None,
    added_after: datetime | None = None,
    added_before: datetime | None = None,
    include_missing: bool = False,
    sort: str = "-date_added",
    limit: int = 60,
    offset: int = 0,
) -> tuple[list[LibraryFile], int]:
    stmt = select(LibraryFile)
    for tok in (q or "").split():
        pat = f"%{tok}%"
        loc_match = exists(
            select(LibraryLocation.id).where(
                LibraryLocation.file_id == LibraryFile.id,
                or_(
                    LibraryLocation.filename.ilike(pat),
                    LibraryLocation.folder.ilike(pat),
                    LibraryLocation.where_from.ilike(pat),
                ),
            )
        )
        stmt = stmt.where(or_(LibraryFile.display_name.ilike(pat), loc_match))
    if kind:
        stmt = stmt.where(LibraryFile.kind == kind.lower())
    if added_after:
        stmt = stmt.where(LibraryFile.date_added >= _aware(added_after))
    if added_before:
        stmt = stmt.where(LibraryFile.date_added <= _aware(added_before))
    if not include_missing:
        stmt = stmt.where(LibraryFile.present_count > 0)
    total = (await db.execute(select(func.count()).select_from(stmt.subquery()))).scalar_one()
    order = SORTS.get(sort, SORTS["-date_added"])
    stmt = stmt.options(selectinload(LibraryFile.locations)).order_by(*order).limit(limit).offset(offset)
    items = (await db.execute(stmt)).scalars().all()
    return list(items), total


async def get_file(db: AsyncSession, file_id: int) -> LibraryFile | None:
    return (
        await db.execute(select(LibraryFile).options(selectinload(LibraryFile.locations)).where(LibraryFile.id == file_id))
    ).scalar_one_or_none()


async def status(db: AsyncSession) -> tuple[dict, list[int]]:
    expired = await expire_stale(db)
    running = (
        await db.execute(select(LibraryScan).where(LibraryScan.status == "running").order_by(LibraryScan.started_at.desc()))
    ).scalars().first()
    last = (
        await db.execute(select(LibraryScan).where(LibraryScan.status != "running").order_by(LibraryScan.started_at.desc()))
    ).scalars().first()
    row = (
        await db.execute(
            select(
                func.count(),
                func.count().filter(LibraryFile.present_count > 0),
                func.count().filter(LibraryFile.present_count == 0),
                func.count().filter(LibraryFile.present_count > 0, LibraryFile.kind == "stl"),
                func.count().filter(LibraryFile.present_count > 0, LibraryFile.kind == "3mf"),
            ).select_from(LibraryFile)
        )
    ).one()
    return {
        "running": scan_out(running) if running else None,
        "last": scan_out(last) if last else None,
        "counts": {"files": row[0], "present": row[1], "missing": row[2], "stl": row[3], "3mf": row[4]},
    }, expired


# ---------------- serialisers ----------------
def scan_out(s: LibraryScan) -> dict:
    return {
        "id": s.id,
        "host": s.host,
        "roots": s.roots or [],
        "roots_scanned": s.roots_scanned,
        "status": s.status,
        "started_at": s.started_at,
        "finished_at": s.finished_at,
        "last_heartbeat_at": s.last_heartbeat_at,
        "phase": s.phase,
        "total": s.total,
        "done": s.done,
        "added": s.added,
        "updated": s.updated,
        "unchanged": s.unchanged,
        "missing": s.missing,
        "errors": s.errors,
        "current": s.current,
        "message": s.message,
    }


def location_out(l: LibraryLocation) -> dict:
    return {
        "id": l.id,
        "path": l.path,
        "folder": l.folder,
        "filename": l.filename,
        "volume": l.volume,
        "status": l.status,
        "date_added": l.date_added,
        "where_from": l.where_from,
        "mtime": l.mtime,
        "size_bytes": l.size_bytes,
        "missing_since": l.missing_since,
        "error": l.error,
    }


def file_out(f: LibraryFile, with_locations: bool = True) -> dict:
    d = {
        "id": f.id,
        "hash": f.hash,
        "kind": f.kind,
        "display_name": f.display_name,
        "size_bytes": f.size_bytes,
        "triangles": f.triangles,
        "bbox_mm": f.bbox_mm,
        "thumb_url": thumb_url(f.hash) if f.thumb_path else None,
        "thumb_source": f.thumb_source,
        "date_added": f.date_added,
        "where_from": f.where_from,
        "present_count": f.present_count,
        "missing": f.present_count == 0,
        "meta": f.meta or {},
        "first_seen_at": f.first_seen_at,
        "updated_at": f.updated_at,
    }
    if with_locations:
        d["locations"] = [location_out(l) for l in f.locations]
    return d

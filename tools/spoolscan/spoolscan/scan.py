"""Scan orchestration: walk -> check -> mdls + hash -> parse/render -> upload -> finish.

The server is the source of truth; there is no local database. `analyze()` is the CPU-heavy
per-file worker (parse + render) and runs in a process pool when jobs > 1.
"""
from __future__ import annotations

import os
import socket
import sys
import time
import traceback
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timezone

from . import macmeta, stl, threemf
from .client import Client, ServerError
from .config import Config
from .hashing import sha256_file
from .render import pad_square, render
from .walk import Entry, expand_root, nfc, root_available, volume_of, walk

CHECK_CHUNK = 500
BATCH = 50


def kind_of(path: str) -> str:
    return "3mf" if path.lower().endswith(".3mf") else "stl"


def analyze(path: str, want_thumb: bool, thumb_size: int, max_tris: int) -> dict:
    """Parse one file (and render its thumbnail). Never raises; errors land in `error`."""
    out: dict = {"triangles": None, "bbox_mm": None, "meta": {}, "display_name": None, "thumb": None, "thumb_source": None, "error": None}
    kind = kind_of(path)
    try:
        if kind == "3mf":
            with threemf.ThreeMF(path) as t:
                out["meta"] = t.meta()
                out["display_name"] = t.title()
                if want_thumb:
                    png = t.thumbnail()
                    if png:
                        out["thumb"], out["thumb_source"] = pad_square(png), "embedded"
                tris = t.mesh()
        else:
            tris = stl.parse_file(path)
        out["triangles"] = int(len(tris))
        out["bbox_mm"] = stl.bbox_mm(tris)
        if want_thumb and out["thumb"] is None:
            png, notes = render(tris, size=thumb_size, max_triangles=max_tris)
            out["meta"].update(notes)
            if png:
                out["thumb"], out["thumb_source"] = png, "render"
    except Exception as e:  # noqa: BLE001 - per-file failures must not stop the scan
        out["error"] = f"{type(e).__name__}: {e}"[:500]
        if want_thumb and out["thumb"] is None:
            # settle the thumbnail so the server stops asking (a --full scan retries it)
            out["meta"]["thumb_none" if out["triangles"] is None else "render_failed"] = out["error"][:120]
    return out


def _analyze_star(args):
    return analyze(*args)


@dataclass
class Summary:
    scan_id: int | None = None
    walked: int = 0
    unchanged: int = 0
    added: int = 0
    updated: int = 0
    errors: int = 0
    thumbs: int = 0
    roots_scanned: list[str] = field(default_factory=list)
    roots_skipped: list[str] = field(default_factory=list)
    status: str = "done"
    message: str | None = None

    def line(self) -> str:
        bits = [f"{self.walked} files", f"{self.unchanged} unchanged", f"{self.added} new", f"{self.updated} updated", f"{self.thumbs} thumbs"]
        if self.errors:
            bits.append(f"{self.errors} errors")
        if self.roots_skipped:
            bits.append("offline: " + ", ".join(self.roots_skipped))
        return f"scan {self.scan_id or '-'} {self.status}: " + ", ".join(bits)


class Progress:
    """Throttled progress poster: at most once per second (or every 10 files)."""

    def __init__(self, client: Client | None, scan_id: int | None, verbose: bool = False, log=print):
        self.client, self.scan_id, self.verbose, self.log = client, scan_id, verbose, log
        self.last = 0.0
        self.count_at_last = 0
        self.total = 0
        self.done = 0
        self.stats = {"added": 0, "updated": 0, "unchanged": 0, "errors": 0}

    def post(self, phase: str, current: str | None = None, force: bool = False) -> None:
        now = time.monotonic()
        if not force and now - self.last < 1.0 and self.done - self.count_at_last < 10:
            return
        self.last, self.count_at_last = now, self.done
        if self.verbose:
            self.log(f"  [{phase}] {self.done}/{self.total} {current or ''}")
        if self.client and self.scan_id is not None:
            self.client.progress(self.scan_id, phase=phase, done=self.done, total=self.total, current=(current or "")[:200] or None, **self.stats)


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat()


def run_scan(
    cfg: Config,
    roots: list[str] | None = None,
    full: bool = False,
    dry_run: bool = False,
    thumbs: bool = True,
    jobs: int | None = None,
    verbose: bool = False,
    host: str | None = None,
    client: Client | None = None,
    log=print,
) -> Summary:
    summary = Summary()
    wanted = [expand_root(r) for r in (roots or cfg.roots)]
    for r in wanted:
        (summary.roots_scanned if root_available(r) else summary.roots_skipped).append(r)
    if not summary.roots_scanned:
        summary.status = "failed"
        summary.message = "no roots available"
        log(summary.line())
        return summary

    jobs = jobs or cfg.jobs or max(1, (os.cpu_count() or 2) // 2)
    host = host or socket.gethostname().split(".")[0]
    own_client = False
    if dry_run:
        client = None
    elif client is None:
        client = Client(cfg.server, cfg.token)
        own_client = True

    scan_id: int | None = None
    prog = Progress(None, None, verbose, log)
    pool = ProcessPoolExecutor(max_workers=jobs) if jobs > 1 else None
    unreadable: list[str] = []  # walked, but could not be hashed: keep them, never mark missing
    try:
        if client:
            scan_id = client.start_scan(host, wanted)
            summary.scan_id = scan_id
            prog = Progress(client, scan_id, verbose, log)

        # 1. walk. A root we cannot read (launchd without Full Disk Access, a drive that
        # vanished after the probe) must not count as scanned, or everything under it
        # would be marked missing at finish.
        entries: list[Entry] = []
        errs: list[str] = []
        bad_roots: set[str] = set()

        def on_error(path: str, ex: OSError) -> None:
            errs.append(path)
            if path in summary.roots_scanned:
                bad_roots.add(path)

        for e in walk(summary.roots_scanned, cfg.extensions, cfg.exclude_dirs, cfg.exclude_globs, on_error=on_error):
            entries.append(e)
            prog.total = len(entries)
            prog.post("walk", e.path)
        for r in list(summary.roots_scanned):
            if r in bad_roots or not root_available(r):
                summary.roots_scanned.remove(r)
                summary.roots_skipped.append(r)
                log(f"  ! root not readable, skipped: {r}")
        summary.walked = prog.total = len(entries)
        if verbose and errs:
            log(f"  {len(errs)} unreadable dirs/files skipped")
        prog.post("walk", force=True)

        # 2. check unchanged
        todo = entries
        if client and not full:
            todo = []
            for i in range(0, len(entries), CHECK_CHUNK):
                chunk = entries[i : i + CHECK_CHUNK]
                unchanged = set(
                    client.check(
                        scan_id,
                        [{"path": e.path, "size_bytes": e.size, "mtime": _iso(datetime.fromtimestamp(e.mtime_ns / 1e9, tz=timezone.utc))} for e in chunk],
                        need_thumbs=thumbs,
                    )
                )
                todo += [e for e in chunk if e.path not in unchanged]
                prog.done += len(unchanged)
                prog.stats["unchanged"] += len(unchanged)
                prog.post("check", force=True)
        summary.unchanged = prog.stats["unchanged"]

        # 3. per batch: mdls, hash, hashes/check, analyze, upload
        for i in range(0, len(todo), BATCH):
            batch = todo[i : i + BATCH]
            prog.post("hash", os.path.basename(batch[0].path), force=True)
            meta = macmeta.mdls([e.path for e in batch])
            hashes: dict[str, str] = {}
            for e in batch:
                try:
                    hashes[e.path] = sha256_file(e.path)
                except OSError as ex:
                    prog.stats["errors"] += 1
                    unreadable.append(e.path)
                    log(f"  ! {e.path}: {ex}")
                prog.post("hash", os.path.basename(e.path))  # heartbeat: big files on slow disks take a while
            known, with_thumb = client.hashes_check(sorted(set(hashes.values())), strict=full) if client else (set(), set())

            # one analyze per distinct hash; known hashes are only re-parsed when they still need a thumbnail
            first_path_for: dict[str, str] = {}
            for e in batch:
                h = hashes.get(e.path)
                if h and h not in first_path_for:
                    first_path_for[h] = e.path
            work = [
                (p, thumbs and h not in with_thumb, cfg.thumb_size, cfg.max_render_triangles)
                for h, p in first_path_for.items()
                if h not in known or (thumbs and h not in with_thumb)
            ]
            paths_per_hash: dict[str, int] = {}
            for h in hashes.values():
                paths_per_hash[h] = paths_per_hash.get(h, 0) + 1
            base_done = prog.done
            results: dict[str, dict] = {}
            for (path, *_), res in zip(work, pool.map(_analyze_star, work) if pool else map(_analyze_star, work)):
                results[path] = res
                prog.done += paths_per_hash.get(hashes[path], 1)
                prog.post("render", os.path.basename(path))
            prog.done = base_done

            files: list[dict] = []
            by_hash: dict[str, dict] = {}
            for e in batch:
                h = hashes.get(e.path)
                if not h:
                    continue
                res = results.get(first_path_for[h])
                f = by_hash.get(h)
                if f is None:
                    f = by_hash[h] = {
                        "hash": h,
                        "kind": kind_of(e.path),
                        "size_bytes": e.size,
                        "triangles": res["triangles"] if res else None,
                        "bbox_mm": res["bbox_mm"] if res else None,
                        "display_name": (res["display_name"] if res else None) or os.path.splitext(os.path.basename(e.path))[0],
                        "meta": res["meta"] if res else {},
                        "locations": [],
                    }
                    files.append(f)
                m = meta.get(e.path, {})
                f["locations"].append(
                    {
                        "path": e.path,
                        "filename": os.path.basename(e.path),
                        "folder": os.path.dirname(e.path),
                        "volume": volume_of(e.path),
                        "size_bytes": e.size,
                        "mtime": _iso(datetime.fromtimestamp(e.mtime_ns / 1e9, tz=timezone.utc)),
                        "date_added": _iso(m.get("date_added") or macmeta.fallback_date_added(e.path, e.mtime_ns)),
                        "where_from": m.get("where_from"),
                        "error": res["error"] if res else None,
                    }
                )
                if res and res["error"]:
                    prog.stats["errors"] += 1
                    if verbose:
                        log(f"  ! {e.path}: {res['error']}")
            if client and files:
                prog.post("upload", files[0]["locations"][0]["filename"], force=True)
                r = client.files(scan_id, files, force_thumbs=full)
                prog.stats["added"] += r.get("added", 0)
                prog.stats["updated"] += r.get("updated", 0)
                for h in r.get("need_thumb", []):
                    res = results.get(first_path_for.get(h, ""))
                    if res and res["thumb"]:
                        try:
                            client.put_thumb(h, res["thumb"], res["thumb_source"])
                            summary.thumbs += 1
                        except ServerError as ex:
                            log(f"  ! thumb {h[:12]}: {ex}")
            elif not client:
                prog.stats["added"] += len(files)
                summary.thumbs += sum(1 for r in results.values() if r["thumb"])
            prog.done += len(batch)
            prog.post("upload", force=True)

        summary.added, summary.updated, summary.errors = prog.stats["added"], prog.stats["updated"], prog.stats["errors"]
        if client:
            for i in range(0, len(unreadable), CHECK_CHUNK):
                client.check(scan_id, [], need_thumbs=thumbs, seen=unreadable[i : i + CHECK_CHUNK])
            # a drive that went away during the scan must not have its files marked missing
            for r in list(summary.roots_scanned):
                if not root_available(r):
                    summary.roots_scanned.remove(r)
                    summary.roots_skipped.append(r)
            client.finish(scan_id, summary.roots_scanned, summary.roots_skipped, "done")
    except KeyboardInterrupt:
        summary.status = "failed"
        summary.message = "interrupted"
        if client and scan_id is not None:
            try:
                client.finish(scan_id, summary.roots_scanned, summary.roots_skipped, "failed", "interrupted")
            except ServerError:
                pass
    except Exception as ex:  # noqa: BLE001
        summary.status = "failed"
        summary.message = f"{type(ex).__name__}: {ex}"
        if verbose:
            traceback.print_exc(file=sys.stderr)
        if client and scan_id is not None:
            try:
                client.finish(scan_id, summary.roots_scanned, summary.roots_skipped, "failed", summary.message[:500])
            except ServerError:
                pass
    finally:
        if pool:
            pool.shutdown(wait=False, cancel_futures=True)
        if own_client and client:
            client.close()
    log(summary.line())
    return summary


def inspect(path: str) -> dict:
    """The FileIn the scanner would send for one file (thumb omitted)."""
    path = nfc(os.path.abspath(os.path.expanduser(path)))
    st = os.stat(path)
    res = analyze(path, False, 512, 150_000)
    m = macmeta.mdls([path]).get(path, {})
    return {
        "hash": sha256_file(path),
        "kind": kind_of(path),
        "size_bytes": st.st_size,
        "triangles": res["triangles"],
        "bbox_mm": res["bbox_mm"],
        "display_name": res["display_name"] or os.path.splitext(os.path.basename(path))[0],
        "meta": res["meta"],
        "locations": [
            {
                "path": path,
                "filename": os.path.basename(path),
                "folder": os.path.dirname(path),
                "volume": volume_of(path),
                "size_bytes": st.st_size,
                "mtime": _iso(datetime.fromtimestamp(st.st_mtime, tz=timezone.utc)),
                "date_added": _iso(m.get("date_added") or macmeta.fallback_date_added(path, st.st_mtime_ns)),
                "where_from": m.get("where_from"),
                "error": res["error"],
            }
        ],
    }

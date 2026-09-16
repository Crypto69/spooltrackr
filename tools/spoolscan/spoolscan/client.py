"""httpx calls to /api/library/*, with the shared-secret header and a little retry."""
from __future__ import annotations

import time
from typing import Any

import httpx

RETRIES = 4


class ServerError(RuntimeError):
    def __init__(self, msg: str, status: int | None = None):
        super().__init__(msg)
        self.status = status


class Client:
    def __init__(self, server: str, token: str = "", transport: httpx.BaseTransport | None = None, timeout: float = 60.0):
        headers = {"X-Spool-Token": token} if token else {}
        self.http = httpx.Client(base_url=server.rstrip("/") + "/api/library", headers=headers, timeout=timeout, transport=transport)

    def close(self) -> None:
        self.http.close()

    def _req(self, method: str, path: str, **kw) -> Any:
        last: Exception | None = None
        for attempt in range(RETRIES):
            try:
                r = self.http.request(method, path, **kw)
            except httpx.TransportError as e:
                last = e
                time.sleep(min(2**attempt, 8))
                continue
            if r.status_code >= 500:
                last = ServerError(f"{method} {path} -> {r.status_code}: {r.text[:200]}", r.status_code)
                time.sleep(min(2**attempt, 8))
                continue
            if r.status_code >= 400:
                raise ServerError(f"{method} {path} -> {r.status_code}: {r.text[:300]}", r.status_code)
            return r.json() if r.content else None
        raise ServerError(f"{method} {path} failed after {RETRIES} attempts: {last}")

    # ---- ingest ----
    def start_scan(self, host: str, roots: list[str]) -> int:
        return int(self._req("POST", "/scans", json={"host": host, "roots": roots})["id"])

    def progress(self, scan_id: int, **fields) -> None:
        try:
            self._req("POST", f"/scans/{scan_id}/progress", json={k: v for k, v in fields.items() if v is not None})
        except ServerError as e:
            if e.status == 409:
                raise  # scan superseded or stale: stop
            # otherwise progress is best-effort

    def check(self, scan_id: int, entries: list[dict], need_thumbs: bool = True, seen: list[str] | None = None) -> list[str]:
        body = {"entries": entries, "need_thumbs": need_thumbs, "seen": seen or []}
        return self._req("POST", f"/scans/{scan_id}/check", json=body)["unchanged"]

    def hashes_check(self, hashes: list[str], strict: bool = False) -> tuple[set[str], set[str]]:
        """(known, with_thumb). with_thumb = settled (has a PNG or a recorded reason for none);
        strict=True (--full) only counts a real PNG so earlier failures get retried."""
        r = self._req("POST", "/hashes/check", json={"hashes": hashes, "strict": strict})
        return set(r["known"]), set(r["with_thumb"])

    def files(self, scan_id: int, files: list[dict], force_thumbs: bool = False) -> dict:
        return self._req("POST", f"/scans/{scan_id}/files", json={"files": files, "force_thumbs": force_thumbs})

    def put_thumb(self, hash_: str, png: bytes, source: str) -> None:
        self._req("PUT", f"/thumbs/{hash_}", params={"source": source}, content=png, headers={"Content-Type": "image/png"})

    def finish(self, scan_id: int, roots_scanned: list[str], roots_skipped: list[str], status: str = "done", message: str | None = None) -> dict:
        return self._req(
            "POST",
            f"/scans/{scan_id}/finish",
            json={"roots_scanned": roots_scanned, "roots_skipped": roots_skipped, "status": status, "message": message},
        )

    # ---- read ----
    def status(self) -> dict:
        return self._req("GET", "/status")

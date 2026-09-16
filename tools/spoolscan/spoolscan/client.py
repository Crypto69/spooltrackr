"""httpx calls to /api/library/*, with the shared-secret header and a little retry."""
from __future__ import annotations

import time
from typing import Any

import httpx

RETRIES = 4


class ServerError(RuntimeError):
    pass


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
                last = ServerError(f"{method} {path} -> {r.status_code}: {r.text[:200]}")
                time.sleep(min(2**attempt, 8))
                continue
            if r.status_code >= 400:
                raise ServerError(f"{method} {path} -> {r.status_code}: {r.text[:300]}")
            return r.json() if r.content else None
        raise ServerError(f"{method} {path} failed after {RETRIES} attempts: {last}")

    # ---- ingest ----
    def start_scan(self, host: str, roots: list[str]) -> int:
        return int(self._req("POST", "/scans", json={"host": host, "roots": roots})["id"])

    def progress(self, scan_id: int, **fields) -> None:
        try:
            self._req("POST", f"/scans/{scan_id}/progress", json={k: v for k, v in fields.items() if v is not None})
        except ServerError as e:
            if "409" in str(e):
                raise
            # progress is best-effort

    def check(self, scan_id: int, entries: list[dict]) -> list[str]:
        return self._req("POST", f"/scans/{scan_id}/check", json={"entries": entries})["unchanged"]

    def hashes_check(self, hashes: list[str]) -> tuple[set[str], set[str]]:
        r = self._req("POST", "/hashes/check", json={"hashes": hashes})
        return set(r["known"]), set(r["with_thumb"])

    def files(self, scan_id: int, files: list[dict]) -> dict:
        return self._req("POST", f"/scans/{scan_id}/files", json={"files": files})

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

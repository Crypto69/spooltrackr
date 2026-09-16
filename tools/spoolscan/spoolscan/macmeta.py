"""Finder metadata via `mdls`: kMDItemDateAdded and kMDItemWhereFroms, batched.

`mdls -name A -name B -raw f1 f2 ...` prints one value per (file, attribute), separated by
NUL bytes; `(null)` when absent; arrays as `(\n    "url",\n    "referrer"\n)`.
"""
from __future__ import annotations

import os
import platform
import re
import subprocess
from datetime import datetime, timezone

ATTRS = ["kMDItemDateAdded", "kMDItemWhereFroms"]
BATCH = 100
_QUOTED = re.compile(r'"((?:[^"\\]|\\.)*)"')


def is_mac() -> bool:
    return platform.system() == "Darwin"


def parse_date(raw: str | None) -> datetime | None:
    if not raw or raw == "(null)":
        return None
    raw = raw.strip()
    for fmt in ("%Y-%m-%d %H:%M:%S %z", "%Y-%m-%d %H:%M:%S.%f %z"):
        try:
            return datetime.strptime(raw, fmt)
        except ValueError:
            pass
    return None


_URLISH = re.compile(r"^[a-z][a-z0-9+.-]*://\S+$", re.I)


def parse_where_from(raw: str | None) -> str | None:
    """First quoted string of the mdls array (the source URL); a bare value is only accepted
    when it looks like a URL, so glued-on mdls error text never becomes a link."""
    if not raw or raw == "(null)":
        return None
    m = _QUOTED.search(raw)
    if m:
        v = m.group(1)
        return v.encode("utf-8").decode("unicode_escape", errors="ignore") if "\\" in v else v
    raw = raw.strip()
    return raw if _URLISH.match(raw) else None


def parse_mdls_output(out: bytes, paths: list[str]) -> dict[str, dict] | None:
    """Split the NUL-separated output back into per-path {date_added, where_from}.
    Returns None when the output does not line up with the paths (mdls stops at the first
    path it cannot open and prints an error without a NUL), so the caller can retry per file."""
    fields = out.split(b"\0")
    n = len(ATTRS)
    if len(fields) < len(paths) * n or (len(fields) > len(paths) * n and any(f.strip() for f in fields[len(paths) * n :])):
        return None
    res: dict[str, dict] = {}
    for i, p in enumerate(paths):
        vals = [fields[i * n + j].decode("utf-8", "replace") for j in range(n)]
        res[p] = {"date_added": parse_date(vals[0]), "where_from": parse_where_from(vals[1])}
    return res


def _run(chunk: list[str]) -> bytes | None:
    cmd = ["mdls"]
    for a in ATTRS:
        cmd += ["-name", a]
    cmd += ["-raw", "--", *chunk]
    try:
        return subprocess.run(cmd, capture_output=True, check=False, timeout=120).stdout
    except (OSError, subprocess.TimeoutExpired):
        return None


def mdls(paths: list[str]) -> dict[str, dict]:
    res: dict[str, dict] = {}
    if not paths or not is_mac():
        return {p: {"date_added": None, "where_from": None} for p in paths}
    empty = {"date_added": None, "where_from": None}
    for i in range(0, len(paths), BATCH):
        chunk = [p for p in paths[i : i + BATCH] if os.path.exists(p)]
        out = _run(chunk) if chunk else b""
        parsed = parse_mdls_output(out, chunk) if out is not None else None
        if parsed is None:  # a path vanished mid-batch or mdls choked: fall back to one call per file
            parsed = {}
            for p in chunk:
                one = _run([p])
                got = parse_mdls_output(one, [p]) if one is not None else None
                parsed[p] = (got or {}).get(p, dict(empty))
        res.update(parsed)
    for p in paths:
        res.setdefault(p, dict(empty))
    return res


def fallback_date_added(path: str, mtime_ns: int) -> datetime:
    """kMDItemDateAdded > st_birthtime > st_mtime."""
    try:
        st = os.stat(path, follow_symlinks=False)
        bt = getattr(st, "st_birthtime", None)
        if bt:
            return datetime.fromtimestamp(bt, tz=timezone.utc)
    except OSError:
        pass
    return datetime.fromtimestamp(mtime_ns / 1e9, tz=timezone.utc)

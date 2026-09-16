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


def parse_where_from(raw: str | None) -> str | None:
    if not raw or raw == "(null)":
        return None
    m = _QUOTED.search(raw)
    if m:
        return m.group(1).encode("utf-8").decode("unicode_escape", errors="ignore") if "\\" in m.group(1) else m.group(1)
    raw = raw.strip()
    return raw or None


def parse_mdls_output(out: bytes, paths: list[str]) -> dict[str, dict]:
    """Split the NUL-separated output back into per-path {date_added, where_from}."""
    fields = out.split(b"\0")
    res: dict[str, dict] = {}
    n = len(ATTRS)
    for i, p in enumerate(paths):
        vals = [fields[i * n + j].decode("utf-8", "replace") if i * n + j < len(fields) else None for j in range(n)]
        res[p] = {"date_added": parse_date(vals[0]), "where_from": parse_where_from(vals[1])}
    return res


def mdls(paths: list[str]) -> dict[str, dict]:
    res: dict[str, dict] = {}
    if not paths or not is_mac():
        return {p: {"date_added": None, "where_from": None} for p in paths}
    for i in range(0, len(paths), BATCH):
        chunk = paths[i : i + BATCH]
        cmd = ["mdls"]
        for a in ATTRS:
            cmd += ["-name", a]
        cmd += ["-raw", "--", *chunk]
        try:
            out = subprocess.run(cmd, capture_output=True, check=False, timeout=120).stdout
            res.update(parse_mdls_output(out, chunk))
        except (OSError, subprocess.TimeoutExpired):
            res.update({p: {"date_added": None, "where_from": None} for p in chunk})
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

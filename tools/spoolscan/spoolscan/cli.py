"""spoolscan: scan | inspect | render | init | watch"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time

from . import __version__, config


def _add_common(p: argparse.ArgumentParser) -> None:
    p.add_argument("--server", help="SpoolTrackr base URL, e.g. http://nas:8322 (default from scan.toml)")
    p.add_argument("--token", help="X-Spool-Token shared secret (default from scan.toml / SPOOLSCAN_TOKEN)")
    p.add_argument("-v", "--verbose", action="store_true")


def _scan_args(p: argparse.ArgumentParser) -> None:
    _add_common(p)
    p.add_argument("--root", action="append", help="scan this folder instead of the configured roots (repeatable)")
    p.add_argument("--full", action="store_true", help="re-hash everything, ignore the unchanged check")
    p.add_argument("--dry-run", action="store_true", help="walk and parse but do not talk to the server")
    p.add_argument("--no-thumbs", action="store_true", help="skip thumbnail rendering/upload")
    p.add_argument("--jobs", type=int, help="parallel parse/render workers (default cpu/2)")
    p.add_argument("--host", help="name reported to the server (default: this Mac's hostname)")


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="spoolscan", description="Catalogue STL/3MF files into SpoolTrackr.")
    ap.add_argument("--version", action="version", version=f"spoolscan {__version__}")
    sub = ap.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("scan", help="scan the configured roots and push results to the app")
    _scan_args(s)

    w = sub.add_parser("watch", help="scan on a schedule, forever")
    _scan_args(w)
    w.add_argument("--interval", default="1h", help="e.g. 30m, 1h, 6h (default 1h)")

    i = sub.add_parser("inspect", help="print the FileIn JSON for one file (no upload)")
    i.add_argument("file")

    r = sub.add_parser("render", help="render a thumbnail PNG for one file (debug the rasterizer)")
    r.add_argument("file")
    r.add_argument("-o", "--out", required=True)
    r.add_argument("--size", type=int, default=512)
    r.add_argument("--max-triangles", type=int, default=150_000)
    r.add_argument("--no-embedded", action="store_true", help="ignore a 3MF's embedded thumbnail and render the mesh")

    n = sub.add_parser("init", help="write the default ~/.config/spooltrackr/scan.toml")
    n.add_argument("--force", action="store_true")
    n.add_argument("--server", help="server URL to put in the file")
    return ap


def _interval_seconds(s: str) -> int:
    s = s.strip().lower()
    mult = {"s": 1, "m": 60, "h": 3600, "d": 86400}
    if s and s[-1] in mult:
        return int(float(s[:-1]) * mult[s[-1]])
    return int(s)


def cmd_scan(a: argparse.Namespace) -> int:
    from .scan import run_scan

    cfg = config.load().with_overrides(server=a.server, token=a.token)
    if not a.dry_run and "<nas>" in cfg.server:
        print("error: set `server` in ~/.config/spooltrackr/scan.toml or pass --server", file=sys.stderr)
        return 2
    s = run_scan(cfg, roots=a.root, full=a.full, dry_run=a.dry_run, thumbs=not a.no_thumbs, jobs=a.jobs, verbose=a.verbose, host=a.host)
    return 0 if s.status == "done" else 1


def cmd_watch(a: argparse.Namespace) -> int:
    every = _interval_seconds(a.interval)
    while True:
        rc = cmd_scan(a)
        if a.verbose:
            print(f"next scan in {every}s (exit {rc})")
        try:
            time.sleep(every)
        except KeyboardInterrupt:
            return 0


def cmd_inspect(a: argparse.Namespace) -> int:
    from .scan import inspect

    print(json.dumps(inspect(a.file), indent=2, ensure_ascii=False))
    return 0


def cmd_render(a: argparse.Namespace) -> int:
    from . import stl, threemf
    from .render import pad_square, render

    path = os.path.expanduser(a.file)
    png = None
    if path.lower().endswith(".3mf"):
        with threemf.ThreeMF(path) as t:
            if not a.no_embedded:
                emb = t.thumbnail()
                if emb:
                    png = pad_square(emb)
                    print("using embedded thumbnail")
            tris = t.mesh() if png is None else None
    else:
        tris = stl.parse_file(path)
    if png is None:
        t0 = time.monotonic()
        png, notes = render(tris, size=a.size, max_triangles=a.max_triangles)
        print(f"{len(tris)} triangles, {time.monotonic() - t0:.2f}s, notes={notes}")
        if png is None:
            print("no image produced", file=sys.stderr)
            return 1
    with open(a.out, "wb") as f:
        f.write(png)
    print(f"wrote {a.out} ({len(png)} bytes)")
    return 0


def cmd_init(a: argparse.Namespace) -> int:
    try:
        p = config.write_default(force=a.force)
    except FileExistsError as e:
        print(f"{e} already exists (use --force to overwrite)", file=sys.stderr)
        return 1
    if a.server:
        p.write_text(p.read_text().replace('server = "http://<nas>:8322"', f'server = "{a.server}"'))
    print(f"wrote {p}")
    return 0


def main(argv: list[str] | None = None) -> int:
    a = build_parser().parse_args(argv)
    return {"scan": cmd_scan, "watch": cmd_watch, "inspect": cmd_inspect, "render": cmd_render, "init": cmd_init}[a.cmd](a)


if __name__ == "__main__":
    sys.exit(main())

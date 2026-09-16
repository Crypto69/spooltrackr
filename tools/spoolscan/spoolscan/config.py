"""~/.config/spooltrackr/scan.toml plus flag / env overrides."""
from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field, replace
from pathlib import Path

CONFIG_PATH = Path(os.environ.get("SPOOLSCAN_CONFIG", "~/.config/spooltrackr/scan.toml")).expanduser()

DEFAULT_TOML = """\
# spoolscan: where to look for STL / 3MF files and where SpoolTrackr lives.
server = "http://<nas>:8322"
roots = ["~/Downloads", "~/Documents", "~/Desktop", "/Volumes/ExternalHD", "/Volumes/Rugged"]
exclude_dirs  = ["node_modules", ".git", "Library", ".Trash", "com.apple.TimeMachine.localsnapshots", ".Spotlight-V100", ".fseventsd"]
exclude_globs = ["*/Backups.backupdb/*"]
extensions = [".stl", ".3mf"]
thumb_size = 512
max_render_triangles = 150000
jobs = 4
token = ""
"""


@dataclass
class Config:
    server: str = "http://localhost:8000"
    roots: list[str] = field(default_factory=lambda: ["~/Downloads", "~/Documents", "~/Desktop", "/Volumes/ExternalHD", "/Volumes/Rugged"])
    exclude_dirs: list[str] = field(
        default_factory=lambda: ["node_modules", ".git", "Library", ".Trash", "com.apple.TimeMachine.localsnapshots", ".Spotlight-V100", ".fseventsd"]
    )
    exclude_globs: list[str] = field(default_factory=lambda: ["*/Backups.backupdb/*"])
    extensions: list[str] = field(default_factory=lambda: [".stl", ".3mf"])
    thumb_size: int = 512
    max_render_triangles: int = 150_000
    jobs: int = 0  # 0 => max(1, cpu // 2)
    token: str = ""

    def with_overrides(self, **kw) -> "Config":
        return replace(self, **{k: v for k, v in kw.items() if v is not None})


def load(path: Path | None = None) -> Config:
    p = path or CONFIG_PATH
    cfg = Config()
    if p.is_file():
        with open(p, "rb") as f:
            data = tomllib.load(f)
        known = {k: v for k, v in data.items() if k in Config.__dataclass_fields__}
        cfg = replace(cfg, **known)
    if os.environ.get("SPOOLSCAN_SERVER"):
        cfg.server = os.environ["SPOOLSCAN_SERVER"]
    if os.environ.get("SPOOLSCAN_TOKEN"):
        cfg.token = os.environ["SPOOLSCAN_TOKEN"]
    return cfg


def write_default(path: Path | None = None, force: bool = False) -> Path:
    p = path or CONFIG_PATH
    if p.exists() and not force:
        raise FileExistsError(str(p))
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(DEFAULT_TOML)
    return p

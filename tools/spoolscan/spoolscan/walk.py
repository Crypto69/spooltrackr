"""Walk roots for files with the wanted extensions. No symlink following, NFC paths."""
from __future__ import annotations

import fnmatch
import os
import unicodedata
from dataclasses import dataclass
from typing import Iterator


@dataclass(frozen=True)
class Entry:
    path: str  # NFC-normalised absolute path
    size: int
    mtime_ns: int


def nfc(s: str) -> str:
    return unicodedata.normalize("NFC", s)


def expand_root(root: str) -> str:
    """Absolute, ~-expanded and NFC-normalised, so it compares equal to the entry paths."""
    return nfc(os.path.abspath(os.path.expanduser(root)))


def root_available(root: str) -> bool:
    """A root counts as present when it exists; a /Volumes/<x> root must also be a real mount
    (an empty leftover folder in /Volumes must not make the whole drive look wiped)."""
    if not os.path.isdir(root):
        return False
    parts = root.split("/")
    if len(parts) >= 3 and parts[1] == "Volumes":
        vol = "/".join(parts[:3])
        return os.path.ismount(vol)
    return True


def volume_of(path: str) -> str:
    home = os.path.expanduser("~")
    if path == home or path.startswith(home + "/"):
        return "~"
    parts = path.split("/")
    if len(parts) >= 3 and parts[1] == "Volumes":
        return "/".join(parts[:3])
    return "/"


def walk(
    roots: list[str],
    extensions: list[str],
    exclude_dirs: list[str] | None = None,
    exclude_globs: list[str] | None = None,
    on_error=None,
) -> Iterator[Entry]:
    exts = tuple(e.lower() for e in extensions)
    ex_dirs = set(exclude_dirs or [])
    ex_globs = list(exclude_globs or [])
    seen_dirs: set[tuple[int, int]] = set()
    for root in roots:
        stack = [root]
        while stack:
            d = stack.pop()
            try:
                st = os.stat(d, follow_symlinks=False)
                key = (st.st_dev, st.st_ino)
                if key in seen_dirs:
                    continue
                seen_dirs.add(key)
                it = os.scandir(d)
            except OSError as e:
                if on_error:
                    on_error(d, e)
                continue
            with it:
                for de in it:
                    try:
                        if de.is_symlink():
                            continue
                        if de.is_dir(follow_symlinks=False):
                            if de.name in ex_dirs:
                                continue
                            p = de.path
                            if any(fnmatch.fnmatch(p, g) or fnmatch.fnmatch(p + "/", g) for g in ex_globs):
                                continue
                            stack.append(p)
                        elif de.is_file(follow_symlinks=False) and de.name.lower().endswith(exts):
                            p = de.path
                            if any(fnmatch.fnmatch(p, g) for g in ex_globs):
                                continue
                            st = de.stat(follow_symlinks=False)
                            yield Entry(nfc(os.path.abspath(p)), st.st_size, st.st_mtime_ns)
                    except OSError as e:
                        if on_error:
                            on_error(de.path, e)

# spoolscan

Mac-side helper for SpoolTrackr's **Files** page. It walks your folders for `.stl` / `.3mf`
files, reads Finder's "date added" and download URL (`mdls`), hashes each file, parses the mesh,
renders a thumbnail, and pushes everything to the app over HTTP. The app (in Docker on the NAS)
never sees your disk; the server is the source of truth, there is no local database.

Duplicate files (same bytes in two folders) become one card with N locations. Files that
disappear from a scanned folder are marked *missing*, never deleted, and come back when seen again.
A volume that is not mounted is skipped and never marked missing.

## Install

Needs Homebrew Python 3.11+ (3.14 works). From the repo root:

```sh
brew install pipx            # once
pipx install -e tools/spoolscan
spoolscan init --server http://<nas>:8322
spoolscan scan
```

Or without pipx:

```sh
python3 -m venv ~/.spoolscan && ~/.spoolscan/bin/pip install -e tools/spoolscan
~/.spoolscan/bin/spoolscan init --server http://<nas>:8322
```

`spoolscan init` writes `~/.config/spooltrackr/scan.toml`:

```toml
server = "http://<nas>:8322"
roots = ["~/Downloads", "~/Documents", "~/Desktop", "/Volumes/ExternalHD", "/Volumes/Rugged"]
exclude_dirs  = ["node_modules", ".git", "Library", ".Trash", "com.apple.TimeMachine.localsnapshots", ".Spotlight-V100", ".fseventsd"]
exclude_globs = ["*/Backups.backupdb/*"]
extensions = [".stl", ".3mf"]
thumb_size = 512
max_render_triangles = 150000
jobs = 4
token = ""       # must match SPOOL_LIBRARY_TOKEN on the server if that is set
```

`SPOOLSCAN_SERVER` and `SPOOLSCAN_TOKEN` environment variables override the file.

## Commands

```
spoolscan scan [--server URL] [--root PATH ...] [--full] [--dry-run] [--no-thumbs] [--jobs N] [-v]
spoolscan watch --interval 1h [same flags as scan]     # scan forever on a schedule
spoolscan inspect FILE                                  # print the JSON the scanner would send
spoolscan render FILE -o out.png [--size 512] [--no-embedded]   # debug the rasterizer
spoolscan init [--server URL] [--force]                 # write the default scan.toml
```

- The first scan renders every file (1–2 s per big mesh, parallel with `jobs`). Re-scans skip
  anything whose path, size and mtime are unchanged and take seconds.
- `--full` re-hashes everything. `--dry-run` walks and parses but talks to nobody.
- Ctrl-C finishes the scan as `failed`; nothing is marked missing.

## How a scan works

1. Expand roots; skip any that are not mounted.
2. `POST /api/library/scans` → scan id.
3. Walk (no symlinks, exclusions, NFC-normalised paths).
4. Chunks of 500 → `POST /scans/{id}/check` → drop unchanged paths.
5. Batches of 50: `mdls` for date added / where-from, sha256, `POST /hashes/check` (skip
   parsing for hashes the server already has with a thumbnail), parse + render in a process
   pool, `POST /scans/{id}/files`, `PUT /thumbs/{hash}` for what the server asks for.
6. `POST /scans/{id}/finish` → the server marks unseen files under the scanned roots as missing
   and shows a toast in the UI.

Progress is posted at most once a second and shows up live on the Files page.

## Thumbnails

3MF: the embedded plate image (`Metadata/plate_1.png`, or whatever `Thumbnail_Middle` points at)
is used as-is, padded to square. Otherwise the mesh is rendered: orthographic isometric view,
Lambert shading, painter's algorithm, 2× supersampled then downscaled to 512 px RGBA with a
transparent background. Meshes over 150k faces are decimated (area-weighted); over 3M faces the
render is skipped and the card shows a placeholder.

## Run it on a schedule (launchd)

Save as `~/Library/LaunchAgents/com.spooltrackr.spoolscan.plist`, then
`launchctl load ~/Library/LaunchAgents/com.spooltrackr.spoolscan.plist`. Adjust the program
path (`which spoolscan`).

```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>com.spooltrackr.spoolscan</string>
  <key>ProgramArguments</key>
  <array>
    <string>/Users/you/.local/bin/spoolscan</string>
    <string>scan</string>
  </array>
  <key>StartInterval</key><integer>3600</integer>
  <key>RunAtLoad</key><true/>
  <key>StandardOutPath</key><string>/tmp/spoolscan.log</string>
  <key>StandardErrorPath</key><string>/tmp/spoolscan.log</string>
</dict>
</plist>
```

Alternatively run `spoolscan watch --interval 1h` in a terminal or tmux.

## Tests

```sh
cd tools/spoolscan && python3 -m venv .venv && .venv/bin/pip install -e ".[dev]" && .venv/bin/pytest
```

Fixtures (STL, 3MF, PNG) are generated in code; nothing binary is checked in.

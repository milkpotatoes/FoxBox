#!/usr/bin/env python3
"""Export the runtime icon cache into a maintainable icon-assets directory.

Usage:
    python3 scripts/export-icon-assets.py <output_dir> [--db PATH] [--zip PATH]

Writes (idempotently, skipping byte-identical files):
    icons/<bundle_name>.<ext>   flat icon files
    manifest.json               bundle -> {file, sha256, bytes, mime, app_name, source}
    blacklist.json              bundle -> reason

Sources merged:
    - icon cache DB (default src-tauri/icon_cache.db): runtime cache,
      app_name + updated_at recorded
    - icons.zip (default icons.zip): curated pack, source "icons.zip"
      (DB copy wins if the same bundle exists in both)

Real mime is sniffed from magic bytes: the DB stores many entries as
application/octet-stream because the fetch pipeline recorded the HTTP
Content-Type verbatim.
"""

import argparse
import hashlib
import json
import sqlite3
import sys
import zipfile
from pathlib import Path

MAGIC = [
    (b"\x89PNG\r\n\x1a\n", "image/png", "png"),
    (b"\xff\xd8\xff", "image/jpeg", "jpg"),
    (b"GIF87a", "image/gif", "gif"),
    (b"GIF89a", "image/gif", "gif"),
    (b"BM", "image/bmp", "bmp"),
    (b"<svg", "image/svg+xml", "svg"),
]


def sniff(data: bytes) -> tuple[str, str]:
    """Return (mime, extension), falling back to webp guess then bin."""
    for magic, mime, ext in MAGIC:
        if data.startswith(magic):
            return mime, ext
    if data[0:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp", "webp"
    return "application/octet-stream", "bin"


def safe_bundle(name: str) -> str:
    keep = "-._~ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789"
    out = "".join(c if c in keep else "_" for c in name.strip())
    return out or "_unnamed"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("output_dir", type=Path)
    ap.add_argument("--db", type=Path, default=Path("src-tauri/icon_cache.db"))
    ap.add_argument("--zip", dest="zip_path", type=Path, default=Path("icons.zip"))
    args = ap.parse_args()

    icons_dir = args.output_dir / "icons"
    icons_dir.mkdir(parents=True, exist_ok=True)

    entries: dict[str, dict] = {}
    blacklist: dict[str, str] = {}
    written, skipped, conflicts = 0, 0, []

    if args.db.is_file():
        db = sqlite3.connect(args.db)
        for bundle, blob, mime, app_name, updated_at in db.execute(
            "SELECT bundle_name, icon_blob, icon_mime, app_name, updated_at "
            "FROM icons"
        ):
            if blob is None or not blob:
                continue
            entries[bundle] = (blob, app_name, updated_at, "icon_cache.db")
        for bundle, reason in db.execute("SELECT bundle_name, reason FROM blacklist"):
            blacklist[bundle] = reason
        db.close()
    else:
        print(f"warning: {args.db} not found, skipping DB source", file=sys.stderr)

    if args.zip_path.is_file():
        with zipfile.ZipFile(args.zip_path) as z:
            for info in z.infolist():
                if info.is_dir():
                    continue
                bundle = Path(info.filename).stem
                with z.open(info) as f:
                    data = f.read()
                if bundle in entries and entries[bundle][0] != data:
                    conflicts.append(bundle)
                    continue  # DB copy wins
                entries[bundle] = (data, None, info.date_time, "icons.zip")
    else:
        print(f"warning: {args.zip_path} not found, skipping zip source", file=sys.stderr)

    manifest = {"version": 1, "entries": {}}
    for bundle in sorted(entries):
        data, app_name, updated_at, source = entries[bundle]
        mime, ext = sniff(data)
        digest = hashlib.sha256(data).hexdigest()
        target = icons_dir / f"{bundle}.{ext}"
        if target.is_file() and target.read_bytes() == data:
            skipped += 1
        else:
            target.write_bytes(data)
            written += 1
        entry = {
            "file": f"icons/{target.name}",
            "sha256": digest,
            "bytes": len(data),
            "mime": mime,
            "source": source,
        }
        if app_name:
            entry["app_name"] = app_name
        if updated_at is not None:
            entry["updated_at"] = updated_at
        manifest["entries"][bundle] = entry

    (args.output_dir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    (args.output_dir / "blacklist.json").write_text(
        json.dumps(blacklist, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )

    print(
        f"bundles: {len(manifest['entries'])} (written {written}, unchanged {skipped}), "
        f"blacklist: {len(blacklist)}"
    )
    if conflicts:
        print(
            f"note: icons.zip copy differed from DB for {len(conflicts)} bundle(s), "
            f"kept DB: {', '.join(conflicts[:5])}",
            file=sys.stderr,
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())

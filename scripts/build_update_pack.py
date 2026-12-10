#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Generate gzip update packs from the current data directory.

A pack contains the full JSON value of every file whose semantic content
changed relative to HEAD.  Timestamp-only changes are ignored.  The client
applies packs newest-first and keeps the first value, so it can show the
latest state before older packs have arrived while still filling in files
that did not change in the newest pack.

Usage:
    python3 scripts/build_update_pack.py --site mobile --dir data
    python3 scripts/build_update_pack.py --site gb --dir gd/data
"""
import argparse
import gzip
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "pipelines"))
from site_compact import unpack_obj  # noqa: E402


def git_show(path):
    try:
        return subprocess.check_output(
            ["git", "show", "HEAD:" + path], cwd=str(ROOT), stderr=subprocess.DEVNULL
        )
    except Exception:
        return None


def changed_paths(directory):
    rel = str(directory).replace(os.sep, "/").strip("/")
    out = set()
    for args in (
        ["git", "diff", "--name-only", "HEAD", "--", rel],
        ["git", "ls-files", "--others", "--exclude-standard", "--", rel],
    ):
        try:
            out.update(subprocess.check_output(args, cwd=str(ROOT), text=True).splitlines())
        except Exception:
            pass
    return sorted(p for p in out if p.endswith(".json"))


def semantic(value, path):
    """Remove build-time metadata only; keep all real content."""
    if not isinstance(value, dict):
        return value
    out = dict(value)
    for key in ("timestamp", "updated", "generated_at"):
        out.pop(key, None)
    return out


def readable(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:
        return None


def version_num(value):
    return re.sub(r"[^0-9]", "", str(value or ""))[:14]


def bump_version(value):
    """Keep package versions monotonic when a data rebuild changes content
    but the upstream updated timestamp was not advanced."""
    try:
        ts = time.mktime(time.strptime(str(value)[:19], "%Y-%m-%d %H:%M:%S")) + 1
        return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts))
    except Exception:
        return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(time.time() + 1))


def atomic_write(path, data, binary=False):
    tmp = Path(str(path) + ".tmp")
    tmp.parent.mkdir(parents=True, exist_ok=True)
    if binary:
        tmp.write_bytes(data)
    else:
        tmp.write_text(data, encoding="utf-8")
    tmp.replace(path)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--site", required=True, help="mobile / unicom / telecom / gb")
    ap.add_argument("--dir", required=True, help="site data directory")
    ap.add_argument("--out", default="", help="pack directory; default <dir>/updates")
    ap.add_argument("--keep-days", type=int, default=3)
    args = ap.parse_args()

    data_dir = (ROOT / args.dir).resolve()
    out_dir = (ROOT / args.out).resolve() if args.out else data_dir / "updates"
    if not data_dir.is_dir():
        print("[update-pack] data directory missing:", data_dir)
        return 0

    latest_new = readable(data_dir / "latest.json") or {}
    manifest_path = out_dir / "manifest.json"
    old_manifest = readable(manifest_path) or {}
    version = str(latest_new.get("updated") or latest_new.get("timestamp") or "")
    if not version:
        version = time.strftime("%Y-%m-%d %H:%M:%S")
    # Guard against a data rebuild that changes content but leaves latest.updated
    # unchanged: otherwise the new pack would have the same version and clients
    # already at that version would never fetch it.
    old_versions = [str(old_manifest.get("version") or "")]
    old_versions += [str(p.get("to") or "") for p in (old_manifest.get("packages") or []) if isinstance(p, dict)]
    old_latest = max(old_versions, key=version_num) if old_versions else ""
    if old_latest and version_num(version) <= version_num(old_latest):
        version = bump_version(old_latest)

    # Only files that changed semantically. latest/history_recent are added
    # after we know there is a real data change.
    changed = []
    for path in changed_paths(args.dir):
        p = ROOT / path
        if not p.is_file():
            continue
        rel = p.relative_to(data_dir).as_posix()
        if rel.startswith("updates/") or rel.endswith(".bak") or rel == "fetch_status.json":
            continue
        if rel == "latest.json" or rel == "history_recent.json":
            continue
        new_raw = readable(p)
        if new_raw is None:
            continue
        old_raw = git_show(path)
        if old_raw is not None:
            try:
                old_raw = json.loads(old_raw.decode("utf-8"))
            except Exception:
                old_raw = None
        try:
            old_sem = semantic(unpack_obj(old_raw), rel) if old_raw is not None else None
            new_sem = semantic(unpack_obj(new_raw), rel)
        except Exception:
            old_sem, new_sem = old_raw, new_raw
        if old_sem is not None and old_sem == new_sem:
            continue
        changed.append((rel, new_raw))

    if not changed:
        print("[update-pack]", args.site, "semantic changes: 0, skip")
        return 0

    # latest.json is the client's version marker; history_recent mirrors history.
    for rel in ("latest.json", "history_recent.json"):
        p = data_dir / rel
        if p.is_file():
            raw = readable(p)
            if raw is not None:
                changed = [x for x in changed if x[0] != rel] + [(rel, raw)]

    # Stable ordering makes the pack reproducible.
    changed.sort(key=lambda x: x[0])
    bundle = {
        "site": args.site,
        "version": version,
        "files": {("data/" + rel): raw for rel, raw in changed},
    }
    payload = json.dumps(bundle, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    packed = gzip.compress(payload, compresslevel=6)

    out_dir.mkdir(parents=True, exist_ok=True)
    safe_ver = re.sub(r"[^0-9A-Za-z]", "", version)[:15] or str(int(time.time()))
    name = safe_ver + ".json.gz"
    target = out_dir / name
    atomic_write(target, packed, binary=True)

    packages = [p for p in (old_manifest.get("packages") or []) if isinstance(p, dict)]
    pack_rel = target.relative_to(data_dir).as_posix()
    entry = {
        "id": safe_ver,
        "from": str(old_manifest.get("version") or ""),
        "to": version,
        "file": "data/" + pack_rel,
        "bytes": len(packed),
        "files": [("data/" + rel) for rel, _ in changed],
    }
    packages = [p for p in packages if p.get("to") != version]
    packages.append(entry)
    packages.sort(key=lambda p: str(p.get("to") or ""), reverse=True)

    # Keep a short rolling window.  The client only needs “前天 → 现在” for
    # the normal case; older local versions fall back to ordinary prefetch.
    # 3 days covers the required two-day gap without retaining a week of
    # multi-megabyte packs in git (repo size grows by ~12 packs/day).
    cutoff = time.time() - max(1, args.keep_days) * 86400
    keep = []
    for p in packages:
        try:
            ts = time.mktime(time.strptime(str(p.get("to") or "")[:19], "%Y-%m-%d %H:%M:%S"))
        except Exception:
            ts = cutoff
        if ts >= cutoff:
            keep.append(p)
    keep = keep[:48]
    # A manifest must never point at a pack that is missing (e.g. an interrupted
    # checkout). Drop broken references before writing the new manifest.
    valid = []
    for p in keep:
        rel = str(p.get("file") or "")
        if not rel.startswith("data/"):
            continue
        if (data_dir / rel[5:]).is_file():
            valid.append(p)
    keep = valid
    if not keep:
        print("[update-pack] no valid package files, keep old manifest")
        return 1
    referenced = {p.get("file") for p in keep}
    for old in out_dir.glob("*.json.gz"):
        if ("data/" + old.relative_to(data_dir).as_posix()) not in referenced:
            try:
                old.unlink()
            except Exception:
                pass

    manifest = {
        "site": args.site,
        "version": version,
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "cutoff": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(cutoff)),
        "packages": keep,
    }
    atomic_write(manifest_path, json.dumps(manifest, ensure_ascii=False, separators=(",", ":")))
    print("[update-pack]", args.site, "version", version, "files", len(changed), "bytes", len(packed), "packages", len(keep))
    return 0


if __name__ == "__main__":
    sys.exit(main())
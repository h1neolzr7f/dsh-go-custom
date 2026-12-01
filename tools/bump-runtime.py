"""Rewrite manifest.json runtimeVersion so the app re-extracts/upgrades the engine.

The app keys "do we need to unpack/upgrade?" off runtimeVersion. Replacing the
archive and its hashes is not enough: if runtimeVersion is unchanged the app
keeps the previously unpacked runtime and your patch never runs.

Supports both manifest schema 1 (rootfsSha256) and schema 2 (layers.engine.sha256).
Replaces an existing trailing hex hash segment with the first 12 hex chars of
the new archive sha256, or appends it if no trailing hash exists.

Usage:
    APK_DIR=/path/to/build python3 tools/bump-runtime.py
"""
import json
import os
import re
import sys

BASE = os.environ.get("APK_DIR", os.getcwd())
MANIFEST = os.path.join(BASE, "manifest.json")
HEX_SUFFIX_RE = re.compile(r"^[0-9a-f]{8,}$")


def get_archive_sha256(man):
    schema = man.get("schema", 1)
    if schema == 1:
        return man["rootfsSha256"]
    if schema == 2:
        return man["layers"]["engine"]["sha256"]
    raise RuntimeError(f"Unsupported manifest schema: {schema}")


def bump_version(old, archive_sha256):
    new_suffix = archive_sha256[:12]
    parts = old.split("-")
    if parts[-1] == new_suffix:
        return old, False
    if HEX_SUFFIX_RE.match(parts[-1]):
        parts[-1] = new_suffix
    else:
        parts.append(new_suffix)
    return "-".join(parts), True


def main():
    with open(MANIFEST, "r", encoding="utf-8") as fh:
        man = json.load(fh)

    old = man["runtimeVersion"]
    new, changed = bump_version(old, get_archive_sha256(man))
    if not changed:
        print("runtimeVersion already suffixed: %s" % old)
        return 0

    man["runtimeVersion"] = new
    with open(MANIFEST, "w", encoding="utf-8") as fh:
        json.dump(man, fh, ensure_ascii=False, indent=2)
        fh.write("\n")

    print("old: %s" % old)
    print("new: %s" % new)
    return 0


if __name__ == "__main__":
    sys.exit(main())

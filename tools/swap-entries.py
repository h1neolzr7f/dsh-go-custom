"""Replace the runtime archive and manifest inside the APK, preserving compression modes.

Automatically adapts to manifest schema 1 (`assets/runtime/rootfs-<abi>.tar.xz`)
and schema 2 (`assets/runtime/engine-<abi>.tar.xz` / `.tar.gz`), plus
`assets/runtime/manifest.json`.

Old v1 signature artifacts under META-INF/ (MANIFEST.MF, *.SF, *.RSA, *.DSA,
*.EC) are stripped so the subsequent `zipalign` + `apksigner sign` step
produces a clean signature without stale upstream entries.

Usage:
    APK_DIR=/path/to/build python3 tools/swap-entries.py SRC.apk OUT.apk
"""
import json
import os
import shutil
import sys
import zipfile

BASE = os.environ.get("APK_DIR", os.getcwd())
MANIFEST = os.path.join(BASE, "manifest.json")
SIG_EXTS = (".sf", ".rsa", ".dsa", ".ec")


def resolve_substitutions():
    with open(MANIFEST, "r", encoding="utf-8") as fh:
        man = json.load(fh)
    schema = man.get("schema", 1)
    if schema == 1:
        asset = man.get("rootfs", "rootfs-arm64-v8a.tar.xz")
        local_archive = os.path.join(BASE, "rootfs-new.tar.xz")
    elif schema == 2:
        asset = man["layers"]["engine"]["asset"]
        ext = ".tar.gz" if asset.endswith(".tar.gz") else ".tar.xz"
        local_archive = os.path.join(BASE, "engine-new" + ext)
    else:
        raise RuntimeError(f"Unsupported manifest schema: {schema}")

    return {
        f"assets/runtime/{asset}": local_archive,
        "assets/runtime/manifest.json": MANIFEST,
    }


def is_v1_sig_entry(name):
    if not name.startswith("META-INF/"):
        return False
    rest = name[len("META-INF/"):]
    if "/" in rest:
        return False
    lower = rest.lower()
    return lower == "manifest.mf" or lower.endswith(SIG_EXTS)


def main():
    if len(sys.argv) != 3:
        print(__doc__)
        return 2
    src, dst = sys.argv[1], sys.argv[2]
    subs = resolve_substitutions()

    replaced = 0
    stripped_sigs = 0
    try:
        with zipfile.ZipFile(src, "r") as zin, zipfile.ZipFile(
            dst, "w", compression=zipfile.ZIP_DEFLATED
        ) as zout:
            for item in zin.infolist():
                if is_v1_sig_entry(item.filename):
                    stripped_sigs += 1
                    continue

                target = subs.get(item.filename)
                if target is not None:
                    zout.write(
                        target,
                        arcname=item.filename,
                        compress_type=item.compress_type,
                    )
                    replaced += 1
                    continue

                zinfo = zipfile.ZipInfo(item.filename, date_time=item.date_time)
                zinfo.compress_type = item.compress_type
                zinfo.external_attr = item.external_attr
                if item.is_dir():
                    zout.writestr(zinfo, b"")
                else:
                    with zin.open(item, "r") as fin, zout.open(zinfo, "w") as fout:
                        shutil.copyfileobj(fin, fout, length=1 << 20)
    except Exception:
        if os.path.exists(dst):
            os.remove(dst)
        raise

    if replaced != len(subs):
        if os.path.exists(dst):
            os.remove(dst)
        print(
            "error: expected to replace %d entries (%s), got %d"
            % (len(subs), ", ".join(subs), replaced),
            file=sys.stderr,
        )
        return 1

    print(
        "replaced=%d stripped_sigs=%d out=%s bytes=%d"
        % (replaced, stripped_sigs, dst, os.path.getsize(dst))
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())

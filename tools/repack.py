"""Rebuild the runtime tar archive as GNU tar, injecting patched prompt & helpers.

Supports both manifest schema 1 (single rootfs-<abi>.tar.xz) and schema 2
(layered layers.engine = engine-<abi>.tar.xz / .tar.gz).

Replaces:
    opt/dsh/node_modules/@deepseek-ai/dsh-system-prompt/lib/index.js
And installs helper assets inside ENGINE_PATHS (opt/dsh-go/) so same-signature
upgrades preserve user data (/root/.dsh, /root/workspace) while updating these:
    opt/dsh-go/dsh-migrate.sh      (mode 0755)
    opt/dsh-go/<file>              (optional extra files from patches/extra/)

Usage:
    APK_DIR=/path/to/build python3 tools/repack.py

Environment:
    APK_DIR       build directory (default: current directory)
    XZ_PRESET     xz compression level 0-9 (default: 6)
    EXTRA_ASSETS  set to 0 to skip bundling opt/dsh-go/ helper files (default: 1)
"""
import copy
import gzip
import hashlib
import io
import json
import lzma
import os
import shutil
import subprocess
import sys
import tarfile

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BASE = os.environ.get("APK_DIR", os.getcwd())
MANIFEST = os.path.join(BASE, "manifest.json")
FALLBACK_MANIFEST = os.path.join(BASE, "ex/assets/runtime/manifest.json")
TARGET = "opt/dsh/node_modules/@deepseek-ai/dsh-system-prompt/lib/index.js"
PATCHED = os.path.join(BASE, "rootfs", TARGET)
EXTRA_DIR = os.path.join(REPO_ROOT, "patches", "extra")

DEFAULT_HELPER_ASSETS = [
    (
        "opt/dsh-go/dsh-migrate.sh",
        os.path.join(REPO_ROOT, "tools", "dsh-migrate.sh"),
        0o755,
    ),
]


def norm(name):
    while name.startswith("./"):
        name = name[2:]
    return name.lstrip("/").rstrip("/")


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def load_manifest():
    src_manifest = MANIFEST if os.path.exists(MANIFEST) else FALLBACK_MANIFEST
    if not os.path.exists(src_manifest):
        raise FileNotFoundError(
            f"manifest.json not found at {MANIFEST} or {FALLBACK_MANIFEST}"
        )
    with open(src_manifest, "r", encoding="utf-8") as fh:
        return json.load(fh)


def resolve_archive_spec(man):
    schema = man.get("schema", 1)
    if schema == 1:
        asset = man.get("rootfs", "rootfs-arm64-v8a.tar.xz")
        return 1, asset, "rootfs-new.tar", "rootfs-new.tar.xz"
    if schema == 2:
        asset = man["layers"]["engine"]["asset"]
        ext = ".tar.gz" if asset.endswith(".tar.gz") else ".tar.xz"
        return 2, asset, "engine-new.tar", "engine-new" + ext
    raise RuntimeError(f"Unsupported manifest schema: {schema}")


def compress_archive(tar_path, out_path, preset):
    if out_path.endswith(".gz"):
        with open(tar_path, "rb") as fin, gzip.open(out_path, "wb", compresslevel=preset) as fout:
            shutil.copyfileobj(fin, fout, length=1 << 20)
        return

    xz_bin = shutil.which("xz")
    if xz_bin:
        with open(out_path, "wb") as fout:
            subprocess.run(
                [xz_bin, "-T0", "-c", f"-{preset}", tar_path],
                stdout=fout,
                check=True,
            )
        return

    with open(tar_path, "rb") as fin, open(out_path, "wb") as fout:
        comp = lzma.LZMACompressor(format=lzma.FORMAT_XZ, preset=preset)
        for chunk in iter(lambda: fin.read(1 << 20), b""):
            fout.write(comp.compress(chunk))
        fout.write(comp.flush())


def make_regular_tarinfo(name, size, mode, mtime):
    ti = tarfile.TarInfo(name=name)
    ti.type = tarfile.REGTYPE
    ti.size = size
    ti.mode = mode & 0o777
    ti.uid = 0
    ti.gid = 0
    ti.uname = "root"
    ti.gname = "root"
    ti.mtime = mtime
    return ti


def load_extra_assets():
    if os.environ.get("EXTRA_ASSETS", "1") == "0":
        return {}
    extras = {}
    for tar_path, host_path, mode in DEFAULT_HELPER_ASSETS:
        if not os.path.exists(host_path):
            raise FileNotFoundError(f"Required helper asset missing: {host_path}")
        with open(host_path, "rb") as fh:
            extras[tar_path] = (fh.read(), mode)

    if os.path.isdir(EXTRA_DIR):
        for fn in sorted(os.listdir(EXTRA_DIR)):
            full = os.path.join(EXTRA_DIR, fn)
            if not os.path.isfile(full) or fn.startswith("."):
                continue
            mode = 0o755 if os.access(full, os.X_OK) else 0o644
            with open(full, "rb") as fh:
                extras[f"opt/dsh-go/{fn}"] = (fh.read(), mode)
    return extras


def main():
    preset = int(os.environ.get("XZ_PRESET", "6"))
    if not 0 <= preset <= 9:
        print("error: XZ_PRESET must be between 0 and 9", file=sys.stderr)
        return 2

    man = load_manifest()
    schema, asset_name, tar_name, out_name = resolve_archive_spec(man)
    src_archive = os.path.join(BASE, "ex/assets/runtime", asset_name)
    tar_out = os.path.join(BASE, tar_name)
    comp_out = os.path.join(BASE, out_name)

    with open(PATCHED, "rb") as fh:
        patched = fh.read()
    extras = load_extra_assets()
    written_extras = set()

    counts = {"dir": 0, "file": 0, "symlink": 0}
    uncompressed = 0
    replaced = 0
    parent_mtime = 1767225600
    saw_opt_dsh_go = False
    open_mode = "r:gz" if src_archive.endswith(".gz") else "r:xz"

    with tarfile.open(src_archive, open_mode) as src, tarfile.open(
        tar_out, "w", format=tarfile.GNU_FORMAT
    ) as dst:
        for m in src:
            clean = norm(m.name)
            if m.isdir():
                counts["dir"] += 1
            elif m.issym():
                counts["symlink"] += 1
            elif m.isreg():
                counts["file"] += 1

            if clean == TARGET:
                m2 = copy.copy(m)
                m2.size = len(patched)
                if m2.pax_headers and "size" in m2.pax_headers:
                    m2.pax_headers = dict(m2.pax_headers)
                    m2.pax_headers.pop("size", None)
                dst.addfile(m2, io.BytesIO(patched))
                uncompressed += len(patched)
                replaced += 1
                continue

            if clean in extras and m.isreg():
                data, mode = extras[clean]
                m2 = copy.copy(m)
                m2.size = len(data)
                m2.mode = mode & 0o777
                m2.uid = 0
                m2.gid = 0
                m2.uname = "root"
                m2.gname = "root"
                if m2.pax_headers and "size" in m2.pax_headers:
                    m2.pax_headers = dict(m2.pax_headers)
                    m2.pax_headers.pop("size", None)
                dst.addfile(m2, io.BytesIO(data))
                uncompressed += len(data)
                written_extras.add(clean)
                continue

            payload = src.extractfile(m) if m.isreg() else None
            dst.addfile(m, payload)
            if m.isreg():
                uncompressed += m.size

            if clean == "opt/dsh-go" and m.isdir():
                saw_opt_dsh_go = True
                parent_mtime = m.mtime

        remaining = [k for k in sorted(extras) if k not in written_extras]
        if remaining:
            if not saw_opt_dsh_go:
                d = tarfile.TarInfo(name="opt/dsh-go")
                d.type = tarfile.DIRTYPE
                d.mode = 0o755
                d.uid = 0
                d.gid = 0
                d.uname = "root"
                d.gname = "root"
                d.mtime = parent_mtime
                dst.addfile(d)
                counts["dir"] += 1
            for name in remaining:
                data, mode = extras[name]
                ti = make_regular_tarinfo(name, len(data), mode, parent_mtime)
                dst.addfile(ti, io.BytesIO(data))
                counts["file"] += 1
                uncompressed += len(data)
                written_extras.add(name)

    print(
        "schema=%d asset=%s replaced=%d extras=%d entries=%s uncompressed=%d"
        % (schema, asset_name, replaced, len(written_extras), counts, uncompressed)
    )
    if replaced != 1:
        if os.path.exists(tar_out):
            os.remove(tar_out)
        print(
            "error: expected to replace exactly 1 member (%s), got %d; aborted before modifying manifest"
            % (TARGET, replaced),
            file=sys.stderr,
        )
        return 1

    compress_archive(tar_out, comp_out, preset)

    tar_bytes = os.path.getsize(tar_out)
    comp_bytes = os.path.getsize(comp_out)
    tar_sha = sha256_file(tar_out)
    comp_sha = sha256_file(comp_out)

    if schema == 1:
        man["rootfsSha256"] = comp_sha
        man["rootfsBytes"] = comp_bytes
        man["tarSha256"] = tar_sha
        man["tarBytes"] = tar_bytes
        man["uncompressedBytes"] = uncompressed
        man["entries"] = counts
    else:
        layer = man["layers"]["engine"]
        layer["sha256"] = comp_sha
        layer["bytes"] = comp_bytes
        layer["tarSha256"] = tar_sha
        layer["tarBytes"] = tar_bytes
        layer["uncompressedBytes"] = uncompressed
        if "entries" in layer:
            layer["entries"] = counts

    with open(MANIFEST, "w", encoding="utf-8") as fh:
        json.dump(man, fh, ensure_ascii=False, indent=2)
        fh.write("\n")

    print("tarBytes=%d tarSha=%s" % (tar_bytes, tar_sha))
    print("archiveBytes=%d archiveSha=%s" % (comp_bytes, comp_sha))
    return 0


if __name__ == "__main__":
    sys.exit(main())

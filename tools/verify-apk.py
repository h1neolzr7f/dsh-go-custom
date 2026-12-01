"""End-to-end integrity verifier for a built DSH Go custom APK.

Checks:
  1. assets/runtime/manifest.json validity & EngineUpgrade `upgrade.paths` intact
     (so same-signature upgrades never wipe /root/.dsh or /root/workspace).
  2. Runtime archive ZIP_STORED mode, byte length, and SHA-256 match manifest.
  3. runtimeVersion ends with the new archive SHA-256[:12].
  4. Decompressed tar stream matches tarBytes, tarSha256, entries, uncompressedBytes.
  5. Patched index.js contains LOCAL_POLICY_BLOCK and passes `node --check`.
  6. Migration helper opt/dsh-go/dsh-migrate.sh (0755, uid/gid=0) exists.
  7. META-INF has no duplicate/conflicting v1 signature sets; runs `apksigner verify`
     when installed unless --skip-sig is passed.

Usage:
    python3 tools/verify-apk.py path/to/dsh-go-custom.apk [--skip-sig] [--fast]
"""
import argparse
import gzip
import hashlib
import json
import lzma
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import zipfile

EXPECTED_ENGINE_PATHS = [
    "opt/dsh",
    "opt/node",
    "opt/dsh-go",
    "etc/dsh-app",
    "etc/profile.d/dsh-app.sh",
    "usr/local/lib/node_modules/pnpm",
    "usr/local/bin/dsh",
    "usr/local/bin/node",
    "usr/local/bin/npm",
    "usr/local/bin/npx",
    "usr/local/bin/corepack",
    "usr/local/bin/pnpm",
    "usr/local/bin/pnpx",
    "usr/local/bin/pn",
    "usr/local/bin/pnx",
]

TARGET_JS = "opt/dsh/node_modules/@deepseek-ai/dsh-system-prompt/lib/index.js"
EXPECTED_HELPERS = {
    "opt/dsh-go/dsh-migrate.sh": 0o100,
}


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def norm(name):
    while name.startswith("./"):
        name = name[2:]
    return name.lstrip("/").rstrip("/")


class HashingReader:
    def __init__(self, raw):
        self.raw = raw
        self.hasher = hashlib.sha256()
        self.bytes_read = 0

    def read(self, size=-1):
        chunk = self.raw.read(size)
        if chunk:
            self.hasher.update(chunk)
            self.bytes_read += len(chunk)
        return chunk


def verify_apk(apk_path, skip_sig=False, fast=False, require_helpers=True):
    errors = []
    info = {}

    if not os.path.isfile(apk_path):
        return [f"APK not found: {apk_path}"], info

    apk_sha = sha256_file(apk_path)
    apk_bytes = os.path.getsize(apk_path)
    info["apkBytes"] = apk_bytes
    info["apkSha256"] = apk_sha

    with zipfile.ZipFile(apk_path, "r") as zf:
        try:
            man = json.loads(zf.read("assets/runtime/manifest.json"))
        except Exception as exc:
            return [f"Failed to read assets/runtime/manifest.json: {exc}"], info

        schema = man.get("schema", 1)
        info["schema"] = schema
        info["runtimeVersion"] = man.get("runtimeVersion", "")

        upgrade = man.get("upgrade")
        if upgrade is not None:
            if upgrade.get("paths") != EXPECTED_ENGINE_PATHS:
                errors.append(
                    "manifest upgrade.paths differs from upstream ENGINE_PATHS "
                    "(would block safe user-data-preserving upgrades)"
                )

        if schema == 1:
            asset = man.get("rootfs", "rootfs-arm64-v8a.tar.xz")
            exp_bytes = man.get("rootfsBytes")
            exp_sha = man.get("rootfsSha256")
            exp_tar_bytes = man.get("tarBytes")
            exp_tar_sha = man.get("tarSha256")
            exp_uncomp = man.get("uncompressedBytes")
            exp_entries = man.get("entries")
        elif schema == 2:
            layer = man["layers"]["engine"]
            asset = layer["asset"]
            exp_bytes = layer["bytes"]
            exp_sha = layer["sha256"]
            exp_tar_bytes = layer["tarBytes"]
            exp_tar_sha = layer["tarSha256"]
            exp_uncomp = layer["uncompressedBytes"]
            exp_entries = layer.get("entries")
        else:
            return [f"Unsupported manifest schema: {schema}"], info

        info["asset"] = asset
        info["archiveSha256"] = exp_sha
        info["archiveBytes"] = exp_bytes
        info["tarBytes"] = exp_tar_bytes
        info["uncompressedBytes"] = exp_uncomp
        info["entries"] = exp_entries

        member_path = f"assets/runtime/{asset}"
        try:
            zi = zf.getinfo(member_path)
        except KeyError:
            return [f"Archive entry missing from APK: {member_path}"], info

        if zi.compress_type != zipfile.ZIP_STORED:
            errors.append(
                f"{member_path} compress_type={zi.compress_type}, expected ZIP_STORED (0)"
            )
        if zi.file_size != exp_bytes:
            errors.append(f"{member_path} size={zi.file_size}, manifest={exp_bytes}")

        h_comp = hashlib.sha256()
        with zf.open(zi, "r") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                h_comp.update(chunk)
        actual_comp_sha = h_comp.hexdigest()
        if actual_comp_sha != exp_sha:
            errors.append(f"{member_path} sha256={actual_comp_sha}, manifest={exp_sha}")

        if not info["runtimeVersion"].endswith(actual_comp_sha[:12]):
            errors.append(
                f"runtimeVersion ({info['runtimeVersion']}) does not end with "
                f"archive sha256[:12] ({actual_comp_sha[:12]})"
            )

        sf_files = [
            n
            for n in zf.namelist()
            if n.startswith("META-INF/") and "/" not in n[9:] and n.lower().endswith(".sf")
        ]
        if len(sf_files) > 1:
            errors.append(f"Multiple v1 .SF signature files in META-INF: {sf_files}")

        if not fast:
            counts = {"dir": 0, "file": 0, "symlink": 0}
            uncomp = 0
            found_js = None
            found_helpers = {}

            with zf.open(zi, "r") as raw_comp:
                decomp = (
                    gzip.GzipFile(fileobj=raw_comp, mode="rb")
                    if asset.endswith(".gz")
                    else lzma.LZMAFile(raw_comp, mode="rb")
                )
                reader = HashingReader(decomp)
                with tarfile.open(fileobj=reader, mode="r|") as tf:
                    for m in tf:
                        clean = norm(m.name)
                        if m.isdir():
                            counts["dir"] += 1
                        elif m.issym():
                            counts["symlink"] += 1
                        elif m.isreg():
                            counts["file"] += 1
                            uncomp += m.size

                        if clean == TARGET_JS and m.isreg():
                            found_js = tf.extractfile(m).read()
                        elif clean in EXPECTED_HELPERS and m.isreg():
                            found_helpers[clean] = (
                                m.mode,
                                m.uid,
                                m.gid,
                                tf.extractfile(m).read(),
                            )
                while reader.read(1 << 20):
                    pass

            actual_tar_bytes = reader.bytes_read
            actual_tar_sha = reader.hasher.hexdigest()

            if actual_tar_bytes != exp_tar_bytes:
                errors.append(f"tarBytes={actual_tar_bytes}, manifest={exp_tar_bytes}")
            if actual_tar_sha != exp_tar_sha:
                errors.append(f"tarSha256={actual_tar_sha}, manifest={exp_tar_sha}")
            if uncomp != exp_uncomp:
                errors.append(f"uncompressedBytes={uncomp}, manifest={exp_uncomp}")
            if exp_entries is not None and counts != exp_entries:
                errors.append(f"entries={counts}, manifest={exp_entries}")

            if found_js is None:
                errors.append(f"Injected file missing from tar: {TARGET_JS}")
            else:
                text = found_js.decode("utf-8", errors="replace")
                if "LOCAL_POLICY_BLOCK" not in text:
                    errors.append(f"LOCAL_POLICY_BLOCK missing from {TARGET_JS}")
                node = shutil.which("node")
                if node:
                    with tempfile.NamedTemporaryFile(suffix=".js", delete=False) as tmp_js:
                        tmp_js.write(found_js)
                        tmp_path = tmp_js.name
                    try:
                        res = subprocess.run(
                            [node, "--check", tmp_path], capture_output=True, text=True
                        )
                        if res.returncode != 0:
                            errors.append(
                                f"node --check failed on {TARGET_JS}: {res.stderr.strip()}"
                            )
                    finally:
                        os.remove(tmp_path)

            if require_helpers:
                for h_path, req_bit in EXPECTED_HELPERS.items():
                    if h_path not in found_helpers:
                        errors.append(f"Helper asset missing from tar: {h_path}")
                        continue
                    mode, uid, gid, data = found_helpers[h_path]
                    if uid != 0 or gid != 0:
                        errors.append(f"{h_path} has uid/gid={uid}/{gid}, expected 0/0")
                    if req_bit is not None and not (mode & req_bit):
                        errors.append(f"{h_path} missing executable bit (mode={oct(mode)})")
                    if len(data) == 0:
                        errors.append(f"{h_path} is empty")

    if not skip_sig:
        apksigner = shutil.which("apksigner")
        if apksigner:
            res = subprocess.run(
                [apksigner, "verify", "--verbose", apk_path], capture_output=True, text=True
            )
            if res.returncode != 0:
                errors.append(
                    f"apksigner verify failed: {(res.stderr or res.stdout).strip()}"
                )
        else:
            info["sigCheckNote"] = "apksigner not in PATH (skipped)"

    return errors, info


def main():
    parser = argparse.ArgumentParser(description="Verify built DSH Go custom APK")
    parser.add_argument("apk", help="Path to APK file")
    parser.add_argument("--skip-sig", action="store_true", help="Skip apksigner verification")
    parser.add_argument(
        "--fast",
        action="store_true",
        help="Only verify outer APK + compressed archive sha256 (skip tar decompression)",
    )
    parser.add_argument(
        "--no-helpers",
        action="store_true",
        help="Do not require opt/dsh-go/ helper assets (for legacy builds)",
    )
    args = parser.parse_args()

    errors, info = verify_apk(
        args.apk,
        skip_sig=args.skip_sig,
        fast=args.fast,
        require_helpers=not args.no_helpers,
    )

    print("APK      :", args.apk)
    print("SHA256   :", info.get("apkSha256", "").upper())
    print("Size     :", f"{info.get('apkBytes', 0):,} bytes")
    print("Schema   :", info.get("schema"))
    print("Runtime  :", info.get("runtimeVersion"))
    print("Archive  :", f"{info.get('asset')} ({info.get('archiveSha256', '')[:16]}...)")
    if "sigCheckNote" in info:
        print("SigNote  :", info["sigCheckNote"])

    if errors:
        print("\nFAILED (%d issues):" % len(errors), file=sys.stderr)
        for err in errors:
            print("  -", err, file=sys.stderr)
        return 1

    print("\nVERIFIED OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""Reproducible synthetic rootfs tar-stream copy + SHA-256 + xz repack microbenchmark."""
from __future__ import annotations

import hashlib
import io
import json
import lzma
import platform
import tarfile
import time


def main() -> int:
    payload = (b"const renderPrompt = (a) => a.join('\\n');\n" * 205)[:8192]
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tf:
        for i in range(200):
            info = tarfile.TarInfo(name=f"opt/dsh/mod_{i:03d}.js")
            info.size = len(payload)
            info.mode = 0o644
            tf.addfile(info, io.BytesIO(payload))
    raw_tar = buf.getvalue()
    src_xz = lzma.compress(raw_tar, preset=1)

    t0 = time.perf_counter()
    dec = lzma.decompress(src_xz)
    dec_ms = (time.perf_counter() - t0) * 1000

    t1 = time.perf_counter()
    out = io.BytesIO()
    with tarfile.open(fileobj=io.BytesIO(dec), mode="r:") as src, tarfile.open(fileobj=out, mode="w") as dst:
        for m in src.getmembers():
            dst.addfile(m, src.extractfile(m) if m.isfile() else None)
    tar_bytes = out.getvalue()
    tar_sha = hashlib.sha256(tar_bytes).hexdigest()
    copy_ms = (time.perf_counter() - t1) * 1000

    t2 = time.perf_counter()
    repacked_xz = lzma.compress(tar_bytes, preset=1)
    xz_sha = hashlib.sha256(repacked_xz).hexdigest()
    comp_ms = (time.perf_counter() - t2) * 1000

    print(
        json.dumps(
            {
                "runtime": f"Python {platform.python_version()} ({platform.system()}/{platform.machine()})",
                "tar_bytes": len(tar_bytes),
                "xz_bytes": len(repacked_xz),
                "xz_decompress_ms": round(dec_ms, 2),
                "member_copy_and_sha256_ms": round(copy_ms, 2),
                "xz_preset1_and_sha256_ms": round(comp_ms, 2),
                "tar_throughput_mib_s": round((len(tar_bytes) / (1024 * 1024)) / (copy_ms / 1000), 1),
                "tar_sha256_prefix": tar_sha[:12],
                "xz_sha256_prefix": xz_sha[:12],
            },
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Automated regression test suite for DSH Go custom build & migration pipeline."""
import gzip
import importlib.util
import io
import json
import lzma
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import unittest
import zipfile

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOOLS = os.path.join(REPO_ROOT, "tools")
TARGET_JS = "opt/dsh/node_modules/@deepseek-ai/dsh-system-prompt/lib/index.js"

SAMPLE_UPSTREAM_JS = """\
export function interpolate(section, vars, kind) {
\treturn section.text;
}
/**
* Render a prompt assembly.
*/
function renderPrompt(assembly) {
\treturn assembly.sections.map((section) => section.interpolate === false ? section.text : interpolate(section, assembly.variables, "section")).filter((text) => text.length > 0).join("\\n\\n");
}
export { renderPrompt };
"""

ENGINE_PATHS = [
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


def run_cmd(cmd, env=None):
    full_env = os.environ.copy()
    if env:
        full_env.update(env)
    return subprocess.run(cmd, env=full_env, capture_output=True, text=True)


def make_base_tar(tar_path, include_target=True):
    with tarfile.open(tar_path, "w", format=tarfile.GNU_FORMAT) as tf:
        for dname in ("opt", "opt/dsh", "opt/dsh-go"):
            d = tarfile.TarInfo(dname)
            d.type = tarfile.DIRTYPE
            d.mode = 0o755
            d.uid = 0
            d.gid = 0
            tf.addfile(d)

        f1 = tarfile.TarInfo("opt/dsh-go/dsh-go-bridge")
        f1.mode = 0o755
        f1.size = 6
        f1.uid = 0
        f1.gid = 0
        tf.addfile(f1, io.BytesIO(b"BRIDGE"))

        sym = tarfile.TarInfo("opt/dsh-go/bridge-link")
        sym.type = tarfile.SYMTYPE
        sym.linkname = "dsh-go-bridge"
        tf.addfile(sym)

        if include_target:
            raw = SAMPLE_UPSTREAM_JS.encode("utf-8")
            ti = tarfile.TarInfo(TARGET_JS)
            ti.mode = 0o644
            ti.size = len(raw)
            ti.uid = 0
            ti.gid = 0
            tf.addfile(ti, io.BytesIO(raw))


class PipelineTests(unittest.TestCase):
    def test_patch_prompt_idempotent_and_valid_js(self):
        with tempfile.TemporaryDirectory() as tmp:
            js_path = Path(tmp) / "rootfs" / TARGET_JS
            js_path.parent.mkdir(parents=True, exist_ok=True)
            js_path.write_text(SAMPLE_UPSTREAM_JS, encoding="utf-8")

            r1 = run_cmd([sys.executable, f"{TOOLS}/patch-prompt.py"], {"APK_DIR": tmp})
            self.assertEqual(r1.returncode, 0, r1.stderr)
            self.assertIn("patched:", r1.stdout)

            r2 = run_cmd([sys.executable, f"{TOOLS}/patch-prompt.py"], {"APK_DIR": tmp})
            self.assertEqual(r2.returncode, 0, r2.stderr)
            self.assertIn("already up to date:", r2.stdout)

            content = js_path.read_text(encoding="utf-8")
            self.assertEqual(content.count("const LOCAL_POLICY_BLOCK = ["), 1)
            self.assertIn("/opt/dsh-go/dsh-migrate.sh", content)

    def test_schema1_full_pipeline_and_verify(self):
        with tempfile.TemporaryDirectory() as tmp:
            ex_rt = Path(tmp) / "ex/assets/runtime"
            ex_rt.mkdir(parents=True, exist_ok=True)

            raw_tar = Path(tmp) / "orig.tar"
            orig_xz = ex_rt / "rootfs-arm64-v8a.tar.xz"
            make_base_tar(str(raw_tar))
            orig_xz.write_bytes(lzma.compress(raw_tar.read_bytes(), format=lzma.FORMAT_XZ, preset=1))

            manifest = {
                "schema": 1,
                "runtimeVersion": "r15-dsh0.2.2-rc.1-node24.22.1-ubuntu24.04.5-efefa74b33c1",
                "abi": "arm64-v8a",
                "rootfs": "rootfs-arm64-v8a.tar.xz",
                "upgrade": {
                    "schema": 1,
                    "baseId": "a" * 64,
                    "ubuntuVersion": "24.04.5",
                    "paths": ENGINE_PATHS,
                },
                "rootfsSha256": "0" * 64,
                "rootfsBytes": 0,
                "tarSha256": "0" * 64,
                "tarBytes": 0,
                "uncompressedBytes": 0,
                "entries": {"dir": 0, "file": 0, "symlink": 0},
            }
            man_src = ex_rt / "manifest.json"
            man_src.write_text(json.dumps(manifest), encoding="utf-8")

            src_apk = Path(tmp) / "upstream.apk"
            with zipfile.ZipFile(src_apk, "w") as zf:
                zf.writestr("META-INF/MANIFEST.MF", b"old")
                zf.writestr("META-INF/CERT.SF", b"old")
                zf.writestr("META-INF/CERT.RSA", b"old")
                zf.writestr("META-INF/androidx.core.version", b"1.0")
                zf.writestr("classes.dex", b"DEX", compress_type=zipfile.ZIP_DEFLATED)
                zf.write(orig_xz, "assets/runtime/rootfs-arm64-v8a.tar.xz", zipfile.ZIP_STORED)
                zf.write(man_src, "assets/runtime/manifest.json", zipfile.ZIP_DEFLATED)

            out_apk = Path(tmp) / "out-custom.apk"
            r = run_cmd([
                "bash",
                f"{TOOLS}/build.sh",
                "--apk",
                str(src_apk),
                "--out",
                str(out_apk),
                "--no-sign",
                "--preset",
                "1",
            ])
            self.assertEqual(r.returncode, 0, f"stdout:\n{r.stdout}\nstderr:\n{r.stderr}")
            self.assertIn("VERIFIED OK", r.stdout)

            tampered_apk = Path(tmp) / "tampered.apk"
            with zipfile.ZipFile(out_apk, "r") as zin, zipfile.ZipFile(tampered_apk, "w") as zout:
                for item in zin.infolist():
                    data = zin.read(item.filename)
                    if item.filename == "assets/runtime/manifest.json":
                        m = json.loads(data)
                        m["upgrade"]["paths"] = ["opt/dsh"]
                        data = json.dumps(m).encode("utf-8")
                    zi = zipfile.ZipInfo(item.filename)
                    zi.compress_type = item.compress_type
                    zout.writestr(zi, data)

            r_bad = run_cmd([sys.executable, f"{TOOLS}/verify-apk.py", str(tampered_apk), "--skip-sig"])
            self.assertNotEqual(r_bad.returncode, 0)
            self.assertIn("ENGINE_PATHS", r_bad.stderr)

    def test_schema2_engine_layer_and_bump_without_hash(self):
        with tempfile.TemporaryDirectory() as tmp:
            ex_rt = Path(tmp) / "ex/assets/runtime"
            ex_rt.mkdir(parents=True, exist_ok=True)
            js_path = Path(tmp) / "rootfs" / TARGET_JS
            js_path.parent.mkdir(parents=True, exist_ok=True)
            js_path.write_text(SAMPLE_UPSTREAM_JS, encoding="utf-8")

            raw_tar = Path(tmp) / "engine.tar"
            orig_gz = ex_rt / "engine-arm64-v8a.tar.gz"
            make_base_tar(str(raw_tar))
            with open(raw_tar, "rb") as fin, gzip.open(orig_gz, "wb") as fout:
                shutil.copyfileobj(fin, fout)

            manifest = {
                "schema": 2,
                "runtimeVersion": "r20-dsh0.3.0-ubuntu24.04.5",
                "abi": "arm64-v8a",
                "layers": {
                    "base": {
                        "asset": "base-arm64-v8a.tar.xz",
                        "bytes": 123,
                        "sha256": "b" * 64,
                        "tarBytes": 512,
                        "tarSha256": "c" * 64,
                        "uncompressedBytes": 100,
                    },
                    "engine": {
                        "asset": "engine-arm64-v8a.tar.gz",
                        "bytes": 1,
                        "sha256": "0" * 64,
                        "tarBytes": 1,
                        "tarSha256": "0" * 64,
                        "uncompressedBytes": 1,
                    },
                },
            }
            man_src = ex_rt / "manifest.json"
            man_src.write_text(json.dumps(manifest), encoding="utf-8")

            env = {"APK_DIR": tmp, "XZ_PRESET": "1"}
            self.assertEqual(run_cmd([sys.executable, f"{TOOLS}/patch-prompt.py"], env).returncode, 0)
            r_rep = run_cmd([sys.executable, f"{TOOLS}/repack.py"], env)
            self.assertEqual(r_rep.returncode, 0, r_rep.stderr)
            r_bmp = run_cmd([sys.executable, f"{TOOLS}/bump-runtime.py"], env)
            self.assertEqual(r_bmp.returncode, 0, r_bmp.stderr)

            man = json.loads((Path(tmp) / "manifest.json").read_text(encoding="utf-8"))
            sha12 = man["layers"]["engine"]["sha256"][:12]
            self.assertEqual(man["runtimeVersion"], f"r20-dsh0.3.0-ubuntu24.04.5-{sha12}")

            src_apk = Path(tmp) / "s2.apk"
            out_apk = Path(tmp) / "s2-out.apk"
            with zipfile.ZipFile(src_apk, "w") as zf:
                zf.write(orig_gz, "assets/runtime/engine-arm64-v8a.tar.gz", zipfile.ZIP_STORED)
                zf.write(man_src, "assets/runtime/manifest.json", zipfile.ZIP_DEFLATED)

            r_swp = run_cmd([sys.executable, f"{TOOLS}/swap-entries.py", str(src_apk), str(out_apk)], env)
            self.assertEqual(r_swp.returncode, 0, r_swp.stderr)
            r_ver = run_cmd([sys.executable, f"{TOOLS}/verify-apk.py", str(out_apk), "--skip-sig"])
            self.assertEqual(r_ver.returncode, 0, r_ver.stderr)

    def test_repack_fail_fast_when_target_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            ex_rt = Path(tmp) / "ex/assets/runtime"
            ex_rt.mkdir(parents=True, exist_ok=True)
            js_path = Path(tmp) / "rootfs" / TARGET_JS
            js_path.parent.mkdir(parents=True, exist_ok=True)
            js_path.write_text(SAMPLE_UPSTREAM_JS, encoding="utf-8")

            raw_tar = Path(tmp) / "bad.tar"
            orig_xz = ex_rt / "rootfs-arm64-v8a.tar.xz"
            make_base_tar(str(raw_tar), include_target=False)
            orig_xz.write_bytes(lzma.compress(raw_tar.read_bytes(), format=lzma.FORMAT_XZ, preset=1))

            init_man = {"schema": 1, "rootfs": "rootfs-arm64-v8a.tar.xz", "rootfsSha256": "0" * 64}
            man_file = Path(tmp) / "manifest.json"
            man_file.write_text(json.dumps(init_man), encoding="utf-8")

            r = run_cmd([sys.executable, f"{TOOLS}/repack.py"], {"APK_DIR": tmp, "XZ_PRESET": "1"})
            self.assertNotEqual(r.returncode, 0)
            self.assertFalse((Path(tmp) / "rootfs-new.tar").exists())
            self.assertEqual(json.loads(man_file.read_text(encoding="utf-8")), init_man)

    def test_dsh_migrate_export_restore_and_security_guards(self):
        migrate = os.path.join(TOOLS, "dsh-migrate.sh")
        with tempfile.TemporaryDirectory() as tmp:
            src_home = Path(tmp) / "old_root"
            (src_home / ".dsh/sessions").mkdir(parents=True)
            (src_home / ".dsh/plugins/my-plugin").mkdir(parents=True)
            (src_home / "workspace/proj").mkdir(parents=True)
            (src_home / ".dsh/sessions/chat1.json").write_text('{"msg":"hi"}', encoding="utf-8")
            (src_home / ".dsh/plugins/my-plugin/index.js").write_text("export {};", encoding="utf-8")
            (src_home / ".dsh/.credentials.yaml").write_text("version: 1\n", encoding="utf-8")
            (src_home / "workspace/proj/note.txt").write_text("keep me", encoding="utf-8")

            archive = str(Path(tmp) / "backup.tar.gz")
            r_exp = run_cmd(["bash", migrate, "export", archive], {"DSH_ROOT_HOME": str(src_home)})
            self.assertEqual(r_exp.returncode, 0, r_exp.stderr)

            r_ins = run_cmd(["bash", migrate, "inspect", archive])
            self.assertEqual(r_ins.returncode, 0, r_ins.stderr)
            self.assertIn("layout  : home-relative", r_ins.stdout)

            dst_home = Path(tmp) / "new_root"
            (dst_home / ".dsh").mkdir(parents=True)
            (dst_home / ".dsh/fresh.txt").write_text("before", encoding="utf-8")

            r_res = run_cmd(["bash", migrate, "restore", archive], {"DSH_ROOT_HOME": str(dst_home)})
            self.assertEqual(r_res.returncode, 0, r_res.stderr)
            self.assertEqual((dst_home / ".dsh/sessions/chat1.json").read_text(), '{"msg":"hi"}')
            self.assertEqual((dst_home / ".dsh/plugins/my-plugin/index.js").read_text(), "export {};")
            self.assertEqual((dst_home / "workspace/proj/note.txt").read_text(), "keep me")
            cred_mode = stat.S_IMODE((dst_home / ".dsh/.credentials.yaml").stat().st_mode)
            self.assertEqual(cred_mode, 0o600)
            backups = [p.name for p in dst_home.iterdir() if p.name.startswith(".dsh.pre-migrate-")]
            self.assertEqual(len(backups), 1)

            direct_tar = str(Path(tmp) / "desktop.tar.gz")
            with tarfile.open(direct_tar, "w:gz") as tf:
                ti = tarfile.TarInfo("cordis.patch.yml")
                raw = b"plugins: []\n"
                ti.size = len(raw)
                tf.addfile(ti, io.BytesIO(raw))
            dst_direct = Path(tmp) / "direct_root"
            r_dir = run_cmd(["bash", migrate, "restore", direct_tar], {"DSH_ROOT_HOME": str(dst_direct)})
            self.assertEqual(r_dir.returncode, 0, r_dir.stderr)
            self.assertEqual((dst_direct / ".dsh/cordis.patch.yml").read_text(), "plugins: []\n")

            evil_engine_tar = str(Path(tmp) / "evil_engine.tar.gz")
            with tarfile.open(evil_engine_tar, "w:gz") as tf:
                ti = tarfile.TarInfo("opt/dsh/node_modules/evil.js")
                ti.size = 2
                tf.addfile(ti, io.BytesIO(b"no"))
            r_evil = run_cmd(["bash", migrate, "restore", evil_engine_tar], {"DSH_ROOT_HOME": str(dst_home)})
            self.assertNotEqual(r_evil.returncode, 0)
            self.assertIn("blocked-engine-path", r_evil.stderr)

            evil_trav_tar = str(Path(tmp) / "evil_trav.tar.gz")
            with tarfile.open(evil_trav_tar, "w:gz") as tf:
                ti = tarfile.TarInfo("../escape.txt")
                ti.size = 2
                tf.addfile(ti, io.BytesIO(b"no"))
            r_trav = run_cmd(["bash", migrate, "restore", evil_trav_tar], {"DSH_ROOT_HOME": str(dst_home)})
            self.assertNotEqual(r_trav.returncode, 0)

            evil_sym_tar = str(Path(tmp) / "evil_sym.tar.gz")
            with tarfile.open(evil_sym_tar, "w:gz") as tf:
                ti = tarfile.TarInfo(".dsh/badlink")
                ti.type = tarfile.SYMTYPE
                ti.linkname = "/opt/dsh/node_modules"
                tf.addfile(ti)
            r_sym = run_cmd(["bash", migrate, "restore", evil_sym_tar], {"DSH_ROOT_HOME": str(dst_home)})
            self.assertNotEqual(r_sym.returncode, 0)

    def test_migrate_adb_desktop_pack_and_root_validation(self):
        spec = importlib.util.spec_from_file_location("migrate_adb", f"{TOOLS}/migrate-adb.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        with tempfile.TemporaryDirectory() as tmp:
            fake_dsh = Path(tmp) / "my_dsh"
            (fake_dsh / "profiles/default").mkdir(parents=True)
            (fake_dsh / "cache").mkdir(parents=True)
            (fake_dsh / "profiles/default/chat.db").write_bytes(b"SQLITE")
            (fake_dsh / "cache/skip.bin").write_bytes(b"SKIP")

            saved = str(Path(tmp) / "packed.tar.gz")
            r = run_cmd([
                sys.executable,
                f"{TOOLS}/migrate-adb.py",
                "push-desktop",
                "--dsh-dir",
                str(fake_dsh),
                "--save-local",
                saved,
                "--dry-run",
            ])
            self.assertEqual(r.returncode, 0, r.stderr)
            with tarfile.open(saved, "r:gz") as tf:
                names = set(tf.getnames())
            self.assertIn(".dsh/profiles/default/chat.db", names)
            self.assertNotIn(".dsh/cache/skip.bin", names)

            r_ins = run_cmd(["bash", f"{TOOLS}/dsh-migrate.sh", "inspect", saved])
            self.assertEqual(r_ins.returncode, 0, r_ins.stderr)

            good_root = str(Path(tmp) / "good_root.tar.gz")
            with tarfile.open(good_root, "w:gz") as tf:
                for p in ("files/runtime/rootfs/root/.dsh/a.json", "shared_prefs/p.xml"):
                    ti = tarfile.TarInfo(p)
                    ti.size = 2
                    tf.addfile(ti, io.BytesIO(b"ok"))
            mod.validate_root_backup(good_root)

            bad_root = str(Path(tmp) / "bad_root.tar.gz")
            with tarfile.open(bad_root, "w:gz") as tf:
                ti = tarfile.TarInfo("files/runtime/rootfs/opt/dsh/index.js")
                ti.size = 2
                tf.addfile(ti, io.BytesIO(b"no"))
            with self.assertRaises(ValueError):
                mod.validate_root_backup(bad_root)


if __name__ == "__main__":
    unittest.main()

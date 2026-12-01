"""Computer-side ADB migration helper for DSH Go user data.

Transfers conversations, installed plugins, skills, credentials and workspace
between official/other DSH Go builds, desktop DSH (~/.dsh), and custom builds
without ever touching /opt/dsh (the engine layer).

Subcommands:
    push-desktop [--dsh-dir ~/.dsh] [--remote /sdcard/Download/dsh-go-userdata.tar.gz]
        Pack local desktop/CLI ~/.dsh (excluding sockets/cache) and push to phone.
    pull [--remote /sdcard/Download/dsh-go-userdata.tar.gz] [--local ./dsh-go-userdata.tar.gz]
        Pull a backup archive created inside old DSH Go via `dsh-migrate.sh export`.
    push [--local ./dsh-go-userdata.tar.gz] [--remote /sdcard/Download/dsh-go-userdata.tar.gz]
        Push a backup archive back to phone for `dsh-migrate.sh restore`.
    export-root [--local ./dsh-go-root-backup.tar.gz]
        (Rooted phones) Export rootfs/root/.dsh, rootfs/root/workspace, AND
        Android app UI data (shared_prefs, app_flutter) without engine files.
    import-root [--local ./dsh-go-root-backup.tar.gz]
        (Rooted phones) Restore the root backup into the newly installed APK,
        fixing UID/GID ownership while keeping /opt/dsh intact.
"""
import argparse
import os
import shlex
import shutil
import subprocess
import sys
import tarfile
import tempfile

PKG = "io.github.ccch1mneyyy.dsh_app"
APP_DATA = f"/data/data/{PKG}"
DEFAULT_REMOTE = "/sdcard/Download/dsh-go-userdata.tar.gz"
EXCLUDED_NAMES = {"tmp", "cache"}
EXCLUDED_SUFFIXES = (".sock", ".lock")


def adb_cmd(serial, *args):
    adb = shutil.which("adb")
    if not adb:
        raise RuntimeError("`adb` not found in PATH")
    cmd = [adb]
    if serial:
        cmd += ["-s", serial]
    cmd += list(args)
    return cmd


def run(cmd, check=True):
    res = subprocess.run(cmd, capture_output=True, text=True)
    if check and res.returncode != 0:
        raise RuntimeError(
            f"Command failed ({res.returncode}): {' '.join(cmd)}\n"
            f"stdout: {res.stdout}\nstderr: {res.stderr}"
        )
    return res


def pack_desktop_dsh(dsh_dir, out_tar_gz):
    dsh_dir = os.path.abspath(os.path.expanduser(dsh_dir))
    if not os.path.isdir(dsh_dir):
        raise FileNotFoundError(f"DSH directory not found: {dsh_dir}")

    def _filter(ti):
        parts = ti.name.split("/")
        rel_parts = parts[1:] if parts and parts[0] == ".dsh" else parts
        if any(p in EXCLUDED_NAMES for p in rel_parts):
            return None
        if ti.name.endswith(EXCLUDED_SUFFIXES):
            return None
        if ti.issym():
            target = ti.linkname
            if target.startswith(("/opt", "/etc", "/usr", "/bin", "/lib")):
                return None
        ti.uid = 0
        ti.gid = 0
        ti.uname = "root"
        ti.gname = "root"
        return ti

    with tarfile.open(out_tar_gz, "w:gz") as tf:
        tf.add(dsh_dir, arcname=".dsh", filter=_filter)
    with tarfile.open(out_tar_gz, "r:gz") as tf:
        count = sum(1 for _ in tf)
    return count, os.path.getsize(out_tar_gz)


def cmd_push_desktop(args):
    with tempfile.TemporaryDirectory() as tmp:
        local_tar = args.save_local or os.path.join(tmp, "dsh-go-userdata.tar.gz")
        count, size = pack_desktop_dsh(args.dsh_dir, local_tar)
        print(f"packed desktop {args.dsh_dir} -> {local_tar} (entries={count}, bytes={size})")
        if not args.dry_run:
            run(adb_cmd(args.serial, "push", local_tar, args.remote))
            print(f"pushed -> {args.remote}")
            print("next: 在手机 DSH Go 里开启「访问手机文件」，然后运行：")
            print(f"      /opt/dsh-go/dsh-migrate.sh restore {shlex.quote(args.remote)}")
    return 0


def cmd_pull(args):
    run(adb_cmd(args.serial, "pull", args.remote, args.local))
    print(f"pulled {args.remote} -> {args.local} ({os.path.getsize(args.local)} bytes)")
    return 0


def cmd_push(args):
    if not os.path.isfile(args.local):
        raise FileNotFoundError(f"Backup archive not found: {args.local}")
    run(adb_cmd(args.serial, "push", args.local, args.remote))
    print(f"pushed {args.local} -> {args.remote}")
    print("next: 在手机 DSH Go 里开启「访问手机文件」，然后运行：")
    print(f"      /opt/dsh-go/dsh-migrate.sh restore {shlex.quote(args.remote)}")
    return 0


def root_shell(serial, script):
    return run(adb_cmd(serial, "shell", "su", "-c", shlex.quote(script)))


def cmd_export_root(args):
    remote_tmp = "/data/local/tmp/dsh-go-root-backup.tar.gz"
    script = f"""set -e
am force-stop {PKG} || true
cd {APP_DATA}
ITEMS=""
[ -d files/runtime/rootfs/root/.dsh ] && ITEMS="$ITEMS files/runtime/rootfs/root/.dsh"
[ -d files/runtime/rootfs/root/workspace ] && ITEMS="$ITEMS files/runtime/rootfs/root/workspace"
[ -d shared_prefs ] && ITEMS="$ITEMS shared_prefs"
[ -d app_flutter ] && ITEMS="$ITEMS app_flutter"
[ -n "$ITEMS" ] || {{ echo "no user data found under {APP_DATA}" >&2; exit 1; }}
tar --exclude='*.sock' --exclude='*.lock' --exclude='files/runtime/rootfs/root/.dsh/tmp' --exclude='files/runtime/rootfs/root/.dsh/cache' -czf {remote_tmp} $ITEMS
chmod 644 {remote_tmp}
"""
    root_shell(args.serial, script)
    try:
        run(adb_cmd(args.serial, "pull", remote_tmp, args.local))
    finally:
        root_shell(args.serial, f"rm -f {remote_tmp}")
    print(f"exported root backup -> {args.local} ({os.path.getsize(args.local)} bytes)")
    print("next: 卸载旧版 → 安装新版 → 首次打开等引擎解压完成 → 运行 import-root")
    return 0


def validate_root_backup(local_tar):
    allowed_prefixes = (
        "files/runtime/rootfs/root/.dsh",
        "files/runtime/rootfs/root/workspace",
        "shared_prefs",
        "app_flutter",
    )
    with tarfile.open(local_tar, "r:gz") as tf:
        for m in tf:
            name = m.name.lstrip("./").rstrip("/")
            if not name:
                continue
            if m.name.startswith("/") or ".." in name.split("/"):
                raise ValueError(f"Unsafe path in backup: {m.name}")
            if not any(name == p or name.startswith(p + "/") for p in allowed_prefixes):
                raise ValueError(
                    f"Blocked unexpected path (must not touch engine /opt/dsh): {m.name}"
                )


def cmd_import_root(args):
    if not os.path.isfile(args.local):
        raise FileNotFoundError(f"Backup archive not found: {args.local}")
    validate_root_backup(args.local)

    remote_tmp = "/data/local/tmp/dsh-go-root-restore.tar.gz"
    run(adb_cmd(args.serial, "push", args.local, remote_tmp))
    try:
        script = f"""set -e
[ -d {APP_DATA}/files/runtime/rootfs/opt/dsh ] || {{
  echo "请先启动一次新版 DSH Go 等待 rootfs 解压完成后再执行 import-root" >&2
  exit 1
}}
am force-stop {PKG} || true
APP_UID=$(stat -c '%u:%g' {APP_DATA})
tar -xzf {remote_tmp} -C {APP_DATA}
for p in files/runtime/rootfs/root/.dsh files/runtime/rootfs/root/workspace shared_prefs app_flutter; do
  [ -e "{APP_DATA}/$p" ] && chown -R "$APP_UID" "{APP_DATA}/$p"
done
[ -f {APP_DATA}/files/runtime/rootfs/root/.dsh/.credentials.yaml ] && chmod 600 {APP_DATA}/files/runtime/rootfs/root/.dsh/.credentials.yaml
"""
        root_shell(args.serial, script)
    finally:
        root_shell(args.serial, f"rm -f {remote_tmp}")
    print("imported root backup successfully (engine /opt/dsh untouched)")
    print("next: 重新打开 DSH Go，原有对话、插件、工作区和 App 设置均已恢复。")
    return 0


def build_parser():
    p = argparse.ArgumentParser(description="ADB migration helper for DSH Go user data")
    p.add_argument("-s", "--serial", help="ADB device serial (optional)")
    sub = p.add_subparsers(dest="cmd", required=True)

    p_desk = sub.add_parser("push-desktop", help="Pack desktop ~/.dsh and push to phone")
    p_desk.add_argument("--dsh-dir", default="~/.dsh", help="Local ~/.dsh directory")
    p_desk.add_argument("--remote", default=DEFAULT_REMOTE, help="Target path on phone")
    p_desk.add_argument("--save-local", help="Also keep packed tar.gz at this local path")
    p_desk.add_argument("--dry-run", action="store_true", help="Pack only, do not call adb")
    p_desk.set_defaults(func=cmd_push_desktop)

    p_pull = sub.add_parser("pull", help="Pull user data archive from phone")
    p_pull.add_argument("--remote", default=DEFAULT_REMOTE)
    p_pull.add_argument("--local", default="./dsh-go-userdata.tar.gz")
    p_pull.set_defaults(func=cmd_pull)

    p_push = sub.add_parser("push", help="Push user data archive to phone")
    p_push.add_argument("--local", default="./dsh-go-userdata.tar.gz")
    p_push.add_argument("--remote", default=DEFAULT_REMOTE)
    p_push.set_defaults(func=cmd_push)

    p_er = sub.add_parser("export-root", help="(Root) Export full user data + app UI prefs")
    p_er.add_argument("--local", default="./dsh-go-root-backup.tar.gz")
    p_er.set_defaults(func=cmd_export_root)

    p_ir = sub.add_parser("import-root", help="(Root) Restore user data + app UI prefs")
    p_ir.add_argument("--local", default="./dsh-go-root-backup.tar.gz")
    p_ir.set_defaults(func=cmd_import_root)

    return p


def main():
    args = build_parser().parse_args()
    try:
        return args.func(args)
    except Exception as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())

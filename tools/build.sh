#!/usr/bin/env bash
# 一键构建 DSH Go 定制版 APK（解包 → 注入 → 重打 → bump → 换条目 → 对齐 → 签名 → 验包）
#
# 用法：
#   bash tools/build.sh --apk dsh-go-1.6.1-arm64.apk --ks your.jks --ks-alias myalias --out dsh-go-1.6.1-custom.apk
#   bash tools/build.sh --apk dsh-go-1.6.1-arm64.apk --no-sign --out patched.apk
#
# 选项：
#   --apk PATH         上游官方 APK 路径（必填）
#   --out PATH         输出 APK 路径（必填）
#   --ks PATH          签名 keystore 路径（--no-sign 时可省略）
#   --ks-alias NAME    keystore 别名（默认: dshgo）
#   --ks-pass SPEC     传给 apksigner 的 --ks-pass（可选，不传则交互输入）
#   --workdir DIR      构建临时目录（默认自动创建临时目录并在成功后清理）
#   --keep-workdir     保留构建临时目录便于排错
#   --preset N         xz 压缩等级 0-9（默认: 6）
#   --no-sign          跳过 zipalign / apksigner，仅输出未签名 patched APK 并验包
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

APK_IN=""
APK_OUT=""
KS_PATH=""
KS_ALIAS="dshgo"
KS_PASS=""
WORKDIR=""
KEEP_WORKDIR=0
XZ_PRESET="${XZ_PRESET:-6}"
NO_SIGN=0

die() {
  echo "error: $*" >&2
  exit 1
}

find_android_tool() {
  local name="$1"
  if command -v "$name" >/dev/null 2>&1; then
    command -v "$name"
    return 0
  fi
  local sdk candidate
  for sdk in "${ANDROID_HOME:-}" "${ANDROID_SDK_ROOT:-}" "$HOME/Android/Sdk" "/usr/lib/android-sdk"; do
    [[ -n "$sdk" && -d "$sdk/build-tools" ]] || continue
    candidate=$(find "$sdk/build-tools" -maxdepth 2 -type f -name "$name" 2>/dev/null | sort -V | tail -n 1 || true)
    if [[ -n "$candidate" && -x "$candidate" ]]; then
      echo "$candidate"
      return 0
    fi
  done
  return 1
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --apk) APK_IN="$2"; shift 2 ;;
    --out) APK_OUT="$2"; shift 2 ;;
    --ks) KS_PATH="$2"; shift 2 ;;
    --ks-alias) KS_ALIAS="$2"; shift 2 ;;
    --ks-pass) KS_PASS="$2"; shift 2 ;;
    --workdir) WORKDIR="$2"; KEEP_WORKDIR=1; shift 2 ;;
    --keep-workdir) KEEP_WORKDIR=1; shift ;;
    --preset) XZ_PRESET="$2"; shift 2 ;;
    --no-sign) NO_SIGN=1; shift ;;
    -h|--help)
      sed -n '2,18p' "$0" | sed 's/^# \{0,1\}//'
      exit 0
      ;;
    *) die "未知参数: $1" ;;
  esac
done

[[ -n "$APK_IN" ]] || die "请通过 --apk 指定上游 APK"
[[ -f "$APK_IN" ]] || die "找不到上游 APK: $APK_IN"
[[ -n "$APK_OUT" ]] || die "请通过 --out 指定输出 APK 路径"
if [[ $NO_SIGN -eq 0 ]]; then
  [[ -n "$KS_PATH" ]] || die "请通过 --ks 指定签名证书（或加 --no-sign 跳过签名）"
  [[ -f "$KS_PATH" ]] || die "找不到 keystore: $KS_PATH"
fi

APK_IN="$(realpath "$APK_IN")"
mkdir -p "$(dirname "$APK_OUT")"
APK_OUT="$(realpath -m "$APK_OUT")"
[[ -n "$KS_PATH" ]] && KS_PATH="$(realpath "$KS_PATH")"

AUTO_WORKDIR=0
if [[ -z "$WORKDIR" ]]; then
  WORKDIR="$(mktemp -d "${TMPDIR:-/tmp}/dsh-go-build.XXXXXX")"
  AUTO_WORKDIR=1
else
  mkdir -p "$WORKDIR"
fi

cleanup() {
  if [[ $AUTO_WORKDIR -eq 1 && $KEEP_WORKDIR -eq 0 ]]; then
    rm -rf "$WORKDIR"
  fi
}
trap cleanup EXIT

echo "=== [1/6] Unpack runtime assets from APK ==="
unzip -q -o "$APK_IN" "assets/runtime/*" -d "$WORKDIR/ex"
cp "$WORKDIR/ex/assets/runtime/manifest.json" "$WORKDIR/manifest.json"

ARCHIVE_ASSET=$(python3 - "$WORKDIR/manifest.json" <<'PY'
import json, sys
man = json.load(open(sys.argv[1], encoding="utf-8"))
schema = man.get("schema", 1)
if schema == 1:
    print(man.get("rootfs", "rootfs-arm64-v8a.tar.xz"))
elif schema == 2:
    print(man["layers"]["engine"]["asset"])
else:
    raise SystemExit(f"Unsupported schema: {schema}")
PY
)
SRC_ARCHIVE="$WORKDIR/ex/assets/runtime/$ARCHIVE_ASSET"
[[ -f "$SRC_ARCHIVE" ]] || die "APK 中未找到运行环境包: $SRC_ARCHIVE"

TARGET_REL="opt/dsh/node_modules/@deepseek-ai/dsh-system-prompt/lib/index.js"
mkdir -p "$WORKDIR/rootfs/$(dirname "$TARGET_REL")"
python3 - "$SRC_ARCHIVE" "$TARGET_REL" "$WORKDIR/rootfs/$TARGET_REL" <<'PY'
import sys, tarfile
src, target, dst = sys.argv[1], sys.argv[2], sys.argv[3]
mode = "r:gz" if src.endswith(".gz") else "r:xz"
with tarfile.open(src, mode) as tf:
    for m in tf:
        if m.name.lstrip("./") == target and m.isreg():
            with open(dst, "wb") as out:
                out.write(tf.extractfile(m).read())
            sys.exit(0)
raise SystemExit(f"Target not found in archive: {target}")
PY

echo "=== [2/6] Patch system prompt ==="
APK_DIR="$WORKDIR" python3 "$REPO_ROOT/tools/patch-prompt.py"

echo "=== [3/6] Repack archive & sync manifest (XZ_PRESET=$XZ_PRESET) ==="
APK_DIR="$WORKDIR" XZ_PRESET="$XZ_PRESET" python3 "$REPO_ROOT/tools/repack.py"

echo "=== [4/6] Bump runtimeVersion ==="
APK_DIR="$WORKDIR" python3 "$REPO_ROOT/tools/bump-runtime.py"

echo "=== [5/6] Swap APK entries ==="
PATCHED_APK="$WORKDIR/patched.apk"
APK_DIR="$WORKDIR" python3 "$REPO_ROOT/tools/swap-entries.py" "$APK_IN" "$PATCHED_APK"

if [[ $NO_SIGN -eq 1 ]]; then
  mv -f "$PATCHED_APK" "$APK_OUT"
  echo "=== [6/6] Verify unsigned APK ==="
  python3 "$REPO_ROOT/tools/verify-apk.py" "$APK_OUT" --skip-sig
  exit 0
fi

ZIPALIGN="$(find_android_tool zipalign || true)"
APKSIGNER="$(find_android_tool apksigner || true)"
[[ -n "$ZIPALIGN" ]] || die "未找到 zipalign（请安装 Android build-tools 或设置 ANDROID_HOME）"
[[ -n "$APKSIGNER" ]] || die "未找到 apksigner（请安装 Android build-tools 或设置 ANDROID_HOME）"

ALIGNED_APK="$WORKDIR/aligned.apk"
if "$ZIPALIGN" 2>&1 | grep -q -- '-P <pagesize_kb>'; then
  "$ZIPALIGN" -P 16 -f 4 "$PATCHED_APK" "$ALIGNED_APK"
else
  "$ZIPALIGN" -p -f 4 "$PATCHED_APK" "$ALIGNED_APK"
fi

SIGN_ARGS=(sign --ks "$KS_PATH" --ks-key-alias "$KS_ALIAS" --out "$APK_OUT")
[[ -n "$KS_PASS" ]] && SIGN_ARGS+=(--ks-pass "$KS_PASS")
"$APKSIGNER" "${SIGN_ARGS[@]}" "$ALIGNED_APK"

echo "=== [6/6] Verify signed APK ==="
python3 "$REPO_ROOT/tools/verify-apk.py" "$APK_OUT"

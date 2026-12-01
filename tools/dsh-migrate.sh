#!/usr/bin/env bash
# DSH Go 用户数据迁移工具（内置于 /opt/dsh-go/dsh-migrate.sh）
#
# 只导出/还原用户数据（/root/.dsh 对话、插件、技能、配置、凭证 + /root/workspace 工作区），
# 绝对不触碰 /opt/dsh 等引擎代码，确保跨版本迁入用户数据后保留新版引擎层定制。
#
# 用法：
#   dsh-migrate.sh export  [输出路径.tar.gz]
#   dsh-migrate.sh inspect [备份包.tar.gz]
#   dsh-migrate.sh restore [备份包.tar.gz] [--replace] [--dry-run] [--no-backup]
set -euo pipefail

ROOT_HOME="${DSH_ROOT_HOME:-/root}"
DEFAULT_ARCHIVE="${DSH_MIGRATE_ARCHIVE:-/sdcard/Download/dsh-go-userdata.tar.gz}"

usage() {
  sed -n '2,12p' "$0" | sed 's/^# \{0,1\}//'
}

die() {
  echo "error: $*" >&2
  exit 1
}

ensure_parent_writable() {
  local out="$1"
  local dir
  dir="$(dirname "$out")"
  if [[ "$dir" == /sdcard* ]] && [[ ! -d /sdcard ]]; then
    die "/sdcard 未挂载。请先在 DSH Go 里打开「设置 → 权限 → 访问手机文件」后重试。"
  fi
  mkdir -p "$dir"
}

cmd_export() {
  local out="${1:-$DEFAULT_ARCHIVE}"
  ensure_parent_writable "$out"

  local items=()
  [[ -d "$ROOT_HOME/.dsh" ]] && items+=(".dsh")
  [[ -d "$ROOT_HOME/workspace" ]] && items+=("workspace")
  if [[ ${#items[@]} -eq 0 ]]; then
    die "在 $ROOT_HOME 下未找到 .dsh 或 workspace 目录"
  fi

  local tmp_out="${out}.tmp.$$"
  trap 'rm -f "$tmp_out"' EXIT

  tar -C "$ROOT_HOME" \
    --exclude='.dsh/*.sock' \
    --exclude='.dsh/*/*.sock' \
    --exclude='.dsh/tmp' \
    --exclude='.dsh/cache' \
    --exclude='.dsh/logs/*.lock' \
    -czf "$tmp_out" "${items[@]}"

  mv -f "$tmp_out" "$out"
  trap - EXIT

  local bytes count
  bytes=$(wc -c < "$out")
  count=$(tar -tzf "$out" | wc -l)
  echo "exported: $out (entries=$count, bytes=$bytes, roots=${items[*]})"
  echo "hint: 安装新版后打开「访问手机文件」，运行："
  echo "      /opt/dsh-go/dsh-migrate.sh restore \"$out\""
}

inspect_archive() {
  local archive="$1"
  [[ -f "$archive" ]] || die "找不到备份包: $archive"

  local entries
  entries=$(tar -tzf "$archive") || die "无法读取 tar.gz: $archive"
  [[ -n "$entries" ]] || die "备份包为空: $archive"

  local has_home_rel=0
  local has_root_pref=0
  local has_unsafe=0
  local has_engine=0
  local total=0
  local dsh_count=0
  local ws_count=0
  local other_count=0

  while IFS= read -r raw; do
    [[ -z "$raw" ]] && continue
    total=$((total + 1))

    if [[ "$raw" == /* ]] || [[ "$raw" == ".." ]] || [[ "$raw" == ../* ]] || [[ "$raw" == */../* ]] || [[ "$raw" == */.. ]]; then
      echo "unsafe-path: $raw" >&2
      has_unsafe=1
      continue
    fi

    local p="${raw#./}"
    p="${p%/}"
    [[ -z "$p" || "$p" == "." ]] && continue

    case "$p" in
      opt|opt/*|etc|etc/*|usr|usr/*|var|var/*|bin|bin/*|lib|lib/*|sbin|sbin/*)
        echo "blocked-engine-path: $raw" >&2
        has_engine=1
        continue
        ;;
      root/.dsh|root/.dsh/*)
        has_root_pref=1
        dsh_count=$((dsh_count + 1))
        ;;
      root/workspace|root/workspace/*)
        has_root_pref=1
        ws_count=$((ws_count + 1))
        ;;
      root)
        has_root_pref=1
        ;;
      .dsh|.dsh/*)
        has_home_rel=1
        dsh_count=$((dsh_count + 1))
        ;;
      workspace|workspace/*)
        has_home_rel=1
        ws_count=$((ws_count + 1))
        ;;
      *)
        other_count=$((other_count + 1))
        ;;
    esac
  done <<< "$entries"

  if [[ $has_unsafe -ne 0 ]]; then
    die "备份包包含非法路径（绝对路径或 .. 穿越），已拒绝导入"
  fi
  if [[ $has_engine -ne 0 ]]; then
    die "备份包包含引擎/系统路径（opt/etc/usr 等），为保护引擎目录已拒绝直接导入"
  fi

  local layout="unknown"
  if [[ $has_root_pref -ne 0 && $has_home_rel -eq 0 && $other_count -eq 0 ]]; then
    layout="root-prefixed"
  elif [[ $has_home_rel -ne 0 && $has_root_pref -eq 0 && $other_count -eq 0 ]]; then
    layout="home-relative"
  elif [[ $has_home_rel -eq 0 && $has_root_pref -eq 0 && $other_count -gt 0 ]]; then
    layout="dsh-direct"
    dsh_count=$other_count
  else
    die "备份包目录结构混杂（dsh=$dsh_count ws=$ws_count other=$other_count），请确认只打包用户数据目录"
  fi

  printf '%s %d %d %d\n' "$layout" "$total" "$dsh_count" "$ws_count"
}

cmd_inspect() {
  local archive="${1:-$DEFAULT_ARCHIVE}"
  local info layout total dsh_count ws_count
  info=$(inspect_archive "$archive")
  read -r layout total dsh_count ws_count <<< "$info"
  echo "archive : $archive"
  echo "layout  : $layout"
  echo "entries : total=$total dsh=$dsh_count workspace=$ws_count"
  echo "safety  : OK (no engine paths, no path traversal)"
}

cmd_restore() {
  local archive="$DEFAULT_ARCHIVE"
  local replace_mode=0
  local dry_run=0
  local do_backup=1

  while [[ $# -gt 0 ]]; do
    case "$1" in
      --replace) replace_mode=1 ;;
      --dry-run) dry_run=1 ;;
      --no-backup) do_backup=0 ;;
      -h|--help) usage; exit 0 ;;
      -*) die "未知选项: $1" ;;
      *) archive="$1" ;;
    esac
    shift
  done

  local info layout total dsh_count ws_count
  info=$(inspect_archive "$archive")
  read -r layout total dsh_count ws_count <<< "$info"
  echo "verified: layout=$layout total=$total dsh=$dsh_count workspace=$ws_count"

  if [[ $dry_run -ne 0 ]]; then
    echo "dry-run: 校验通过，未写入任何文件"
    return 0
  fi

  mkdir -p "$ROOT_HOME"

  if [[ $do_backup -ne 0 && -d "$ROOT_HOME/.dsh" ]]; then
    local ts bak
    ts=$(date +%Y%m%d-%H%M%S)
    bak="${ROOT_HOME}/.dsh.pre-migrate-${ts}"
    cp -a "$ROOT_HOME/.dsh" "$bak"
    echo "backup  : $bak"
  fi

  if [[ $replace_mode -ne 0 ]]; then
    [[ $dsh_count -gt 0 ]] && rm -rf "$ROOT_HOME/.dsh"
    [[ $ws_count -gt 0 ]] && rm -rf "$ROOT_HOME/workspace"
  fi

  local stage
  stage=$(mktemp -d "${ROOT_HOME}/.migrate-stage.XXXXXX")
  trap 'rm -rf "$stage"' EXIT

  tar -xzf "$archive" -C "$stage" --no-same-owner

  local bad_links
  bad_links=$(find "$stage" -type l -print0 | while IFS= read -r -d '' lnk; do
    target=$(readlink "$lnk")
    case "$target" in
      /opt|/opt/*|/etc|/etc/*|/usr|/usr/*|/bin|/bin/*|/lib|/lib/*)
        printf '%s -> %s\n' "$lnk" "$target"
        ;;
    esac
  done)
  if [[ -n "$bad_links" ]]; then
    echo "$bad_links" >&2
    die "备份包包含指向引擎/系统目录的符号链接，已拒绝导入"
  fi

  case "$layout" in
    home-relative)
      [[ -d "$stage/.dsh" ]] && { mkdir -p "$ROOT_HOME/.dsh"; cp -a "$stage/.dsh/." "$ROOT_HOME/.dsh/"; }
      [[ -d "$stage/workspace" ]] && { mkdir -p "$ROOT_HOME/workspace"; cp -a "$stage/workspace/." "$ROOT_HOME/workspace/"; }
      ;;
    root-prefixed)
      [[ -d "$stage/root/.dsh" ]] && { mkdir -p "$ROOT_HOME/.dsh"; cp -a "$stage/root/.dsh/." "$ROOT_HOME/.dsh/"; }
      [[ -d "$stage/root/workspace" ]] && { mkdir -p "$ROOT_HOME/workspace"; cp -a "$stage/root/workspace/." "$ROOT_HOME/workspace/"; }
      ;;
    dsh-direct)
      mkdir -p "$ROOT_HOME/.dsh"
      cp -a "$stage/." "$ROOT_HOME/.dsh/"
      ;;
  esac

  if [[ -f "$ROOT_HOME/.dsh/.credentials.yaml" ]]; then
    chmod 600 "$ROOT_HOME/.dsh/.credentials.yaml"
  fi
  mkdir -p "$ROOT_HOME/.l2s"

  rm -rf "$stage"
  trap - EXIT

  echo "restored: user data imported into $ROOT_HOME (engine /opt/dsh untouched)"
  echo "next    : 请在 DSH Go「设置 → 本机引擎」里重启引擎，对话、插件与设置即刻生效。"
}

main() {
  local sub="${1:-}"
  case "$sub" in
    export) shift; cmd_export "$@" ;;
    inspect) shift; cmd_inspect "$@" ;;
    restore) shift; cmd_restore "$@" ;;
    -h|--help|"") usage; [[ -n "$sub" ]] && exit 0 || exit 2 ;;
    *) die "未知子命令: $sub (支持: export / inspect / restore)" ;;
  esac
}

main "$@"

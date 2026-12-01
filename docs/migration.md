# 跨版本数据迁移指南（完整保留对话、插件、配置与工作区）

从**官方版**、**其他定制版**或**电脑桌面 / CLI 版**切换到本版时，核心目标是：**把原有的软件数据、对话记录、已装插件、技能、API 凭证和工作区完整迁入，同时只更新引擎层定制，不丢任何用户数据**。

## 数据分布一览

| 数据类别 | 路径 | 跨版本迁移是否保留 |
| --- | --- | --- |
| 对话记录、已装插件、skills、AGENTS.md、引擎配置、API 凭证 | Linux 环境 `/root/.dsh` | **是**（完整迁入） |
| 用户工作区文件 | Linux 环境 `/root/workspace` | **是**（完整迁入） |
| App 壳层 UI 偏好（主题、字号、收藏、主机列表等） | Android `/data/data/.../shared_prefs` & `app_flutter` | 同签名自动保留；跨签名可通过 Root 路线或 App 内「分享配置」迁移 |
| 引擎与运行时目录 | `/opt/dsh`、`/opt/dsh-go`（`ENGINE_PATHS`） | **绝不从旧版覆盖**（保留新版引擎与定制） |

---

## 路线 1：同签名版本升级（最简单，零操作保数据）

如果你手机上已经装的是**同一把签名证书**签出的旧版，直接覆盖安装即可：

```bash
adb install -r dsh-go-1.6.1-jiaren3.apk
```

本版完整保留了上游 `manifest.json` 的 `upgrade.paths`（`ENGINE_PATHS`），所有定制与辅助脚本均位于引擎白名单路径内。App 启动时会自动执行原子引擎升级：**只更新引擎目录，`/root/.dsh` 和 `/root/workspace` 100% 原封不动**。

---

## 路线 2：从官方版 / 其他版本迁入（免 Root，纯手机即可完成）

由于不同签名的同包名 APK 无法直接覆盖安装（卸载旧版会清空 `/data/data/`），利用 DSH Go 自带的「访问手机文件（`/sdcard` 挂载）」即可无损迁移：

### 第 1 步：在旧版导出用户数据

1. 在旧版 DSH Go 里打开 **「设置 → 权限 → 访问手机文件」**（授予存储权限，把手机存储挂载到 `/sdcard`）。
2. 在旧版终端或对话里执行下面这条单行打包命令（**只打包 `/root/.dsh` 和 `/root/workspace`，不触碰 `/opt/dsh`**）：

```bash
tar -C /root \
  --exclude='.dsh/*.sock' --exclude='.dsh/*/*.sock' \
  --exclude='.dsh/tmp' --exclude='.dsh/cache' --exclude='.dsh/logs/*.lock' \
  -czf /sdcard/Download/dsh-go-userdata.tar.gz .dsh workspace
```

> 可选：如需同步部分 App 偏好，可在旧版 **「设置 → 隐私与分享 → 分享配置」** 额外导出一份配置分享文件。

### 第 2 步：卸载旧版 → 安装新版 APK

卸载旧版，安装新版 APK，首次打开等待运行环境解压完成。

### 第 3 步：在新版一键还原（自动保护引擎层）

1. 在新版 DSH Go 里打开 **「设置 → 权限 → 访问手机文件」**。
2. 在终端或对话中执行内置脚本：

```bash
# 先只读校验备份包结构与安全性（可选）
/opt/dsh-go/dsh-migrate.sh inspect /sdcard/Download/dsh-go-userdata.tar.gz

# 一键还原（自动先快照备份当前 .dsh、自动拦截任何引擎路径、自动修复 .credentials.yaml 0600 权限）
/opt/dsh-go/dsh-migrate.sh restore /sdcard/Download/dsh-go-userdata.tar.gz --replace
```

3. 在 App 里打开 **「设置 → 本机引擎」→ 重启引擎**。所有历史对话、已装插件、技能、API Key 与工作区即刻恢复。

> **安全隔离**：`dsh-migrate.sh` 会严格校验归档内所有路径与符号链接，**自动拒绝任何绝对路径、`..` 路径穿越以及指向 `/opt`、`/etc`、`/usr` 等引擎目录的条目**，确保只迁入用户数据。

---

## 路线 3：有 Root 权限的手机（连 App 壳层 UI 设置一起全量迁移）

如果手机已 Root（Magisk / KernelSU / APatch）并连接电脑 ADB：

```bash
# 1. 卸载旧版前，从旧版完整导出（.dsh + workspace + shared_prefs + app_flutter，不含 /opt/dsh）
python3 tools/migrate-adb.py export-root --local ./dsh-go-root-backup.tar.gz

# 2. 卸载旧版 → 安装新版 → 首次打开等引擎解压完成
adb uninstall io.github.ccch1mneyyy.dsh_app
adb install dsh-go-1.6.1-jiaren3.apk

# 3. 一键回灌并自动修复新包 UID/GID 与 .credentials.yaml 0600 权限
python3 tools/migrate-adb.py import-root --local ./dsh-go-root-backup.tar.gz
```

---

## 路线 4：把电脑桌面 / CLI 版 DSH 的数据导入手机

把电脑本机 `~/.dsh`（对话、插件、配置、凭证）打包并推送到手机：

```bash
python3 tools/migrate-adb.py push-desktop --dsh-dir ~/.dsh
```

然后在手机端开启「访问手机文件」并执行：

```bash
/opt/dsh-go/dsh-migrate.sh restore /sdcard/Download/dsh-go-userdata.tar.gz
```

`dsh-migrate.sh` 会自动识别桌面版与手机版的目录布局（`home-relative` / `root-prefixed` / `dsh-direct`），无损导入并重启引擎即生效。

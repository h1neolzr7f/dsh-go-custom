# DSH Go Custom Builder & Migration Kit

[![CI](https://github.com/h1neolzr7f/dsh-go-custom/actions/workflows/ci.yml/badge.svg)](https://github.com/h1neolzr7f/dsh-go-custom/actions/workflows/ci.yml)
基于 [ccch1mneyyy/dsh-Go](https://github.com/ccch1mneyyy/dsh-Go)（AGPL-3.0）的本地定制构建工具链、预编译发行包与跨版本无损用户数据迁移套件：

- **统一系统提示词注入出口**：在 `dsh-system-prompt` 的 `renderPrompt()` 渲染出口注入自定义人格/工作规范，所有预设与子代理一致生效；仓库附带去油腻、自然对话风格的示例人设模板，可自由替换为任意自定义文本。
- **跨版本无损用户数据迁移**：内置 `/opt/dsh-go/dsh-migrate.sh` 与电脑端 `migrate-adb.py`，支持从官方版、其他定制版或电脑桌面 `~/.dsh` 无损迁入对话记录、已装插件、技能、凭证与工作区，**只迁移用户数据，不覆盖引擎层定制**。
- **完整打包与验包流水线**：自动同步 `manifest.json` 校验位，同时兼容上游 `schema: 1`（单包 `rootfs`）与 `schema: 2`（分层 `layers.engine`），内置 `verify-apk.py` 端到端全量验收与自动化回归测试。

## 预编译下载与安装

见 [Releases](../../releases)。当前预编译版本 `v1.6.1-jiaren.3`，产物 `dsh-go-1.6.1-jiaren3.apk`（225.7 MB，arm64-v8a）。

- **同签名覆盖升级**（已装本仓库同证书版本）：直接覆盖安装，**对话、插件、凭证、设置与工作区自动保留**：
  ```bash
  adb install -r dsh-go-1.6.1-jiaren3.apk
  ```
- **从官方版 / 其他版本 / 电脑桌面版迁入**：由于签名证书不同，Android 禁止直接覆盖安装。请按 [docs/migration.md](docs/migration.md) 先在旧版导出用户数据，装完本版后通过内置 `/opt/dsh-go/dsh-migrate.sh` 一键无损还原。

签名证书：`CN=DSH Go Local Patch`（SHA-256 `ff11a1fa...174233`）。

## 自行定制与构建

### 1. 准备自定义提示词

复制示例模板并按需修改（`patches/local-policy-block.md` 已在 `.gitignore` 中忽略，方便保留私人配置）：

```bash
cp patches/local-policy-block.example.md patches/local-policy-block.md
```

如需把额外只读参考文件一并打入镜像的 `/opt/dsh-go/`（属于上游 `ENGINE_PATHS`，同签名升级时自动更新、不碰 `/root`），放到 `patches/extra/` 即可。

### 2. 一键构建、对齐、签名与验包

```bash
# 完整构建 + 16KB/4KB 对齐 + 签名 + 全量 tar/manifest/JS/签名验收
bash tools/build.sh \
  --apk dsh-go-<ver>-arm64.apk \
  --ks your-release.jks \
  --ks-alias your-alias \
  --out dsh-go-<ver>-custom.apk

# 仅输出并验收未签名 APK（不依赖 zipalign / apksigner）
bash tools/build.sh --apk dsh-go-<ver>-arm64.apk --no-sign --out patched.apk
```

### 3. 手动分步流程

```bash
# 1. 解包
unzip dsh-go-<ver>-arm64.apk "assets/runtime/*" -d ex
cp ex/assets/runtime/manifest.json .
mkdir -p rootfs
xz -dc ex/assets/runtime/rootfs-arm64-v8a.tar.xz | tar -xf - -C rootfs

# 2. 注入提示词（幂等，自动跑 node --check 验语法）
python3 tools/patch-prompt.py

# 3. 逐成员重打包并同步 manifest（多线程 xz -T0，默认 XZ_PRESET=6；极速测试可设 XZ_PRESET=1）
python3 tools/repack.py

# 4. 更新 runtimeVersion 触发 App 执行引擎升级
python3 tools/bump-runtime.py

# 5. 替换 APK 内运行时条目（自动剥离旧 v1 签名）+ 对齐 + 签名 + 验收
python3 tools/swap-entries.py dsh-go-<ver>-arm64.apk patched.apk
zipalign -p -f 4 patched.apk aligned.apk
apksigner sign --ks your-release.jks --ks-key-alias your-alias \
  --out dsh-go-<ver>-custom.apk aligned.apk
python3 tools/verify-apk.py dsh-go-<ver>-custom.apk
```

### 4. 运行回归测试

```bash
python3 -m unittest discover -s tests -v
```

## 注意事项

- **请勿卸载重装官方版**：因签名不同，App 内官方更新会因签名冲突无法覆盖安装；切勿手动卸载重装官方版（会清空本地数据）。需要换回官方版或切其他版本前，先用 `/opt/dsh-go/dsh-migrate.sh export` 备份用户数据。
- **备份你的签名证书**：自己签发版本时请对 `.jks` 证书和密码做好异地加密备份，否则丢失证书后无法继续覆盖升级。
- **模拟器限制**：x86_64 主机模拟器上的 arm64 转译层无法让 `libproot.so` 通过 `exec()` 动态链接 `libtalloc.so`，UI 层可在模拟器验，引擎层需真机验证。

## 目录结构

```
.
├── LICENSE
├── README.md
├── docs/
│   ├── architecture.md               渲染出口、manifest 校验位与引擎升级机制说明
│   └── migration.md                  跨版本无损数据迁移指南（同签名 / 免 Root / Root / 桌面版）
├── patches/
│   └── local-policy-block.example.md 示例人设与工作流规范模板（可自由替换）
├── tests/
│   └── test_pipeline.py              构建、验收与数据迁移自动化回归测试
└── tools/
    ├── build.sh                      一键构建、对齐、签名与验包脚本
    ├── patch-prompt.py               幂等注入提示词并校验 JS 语法
    ├── repack.py                     逐成员重打包（兼容 schema 1/2）并同步 manifest
    ├── bump-runtime.py               更新 runtimeVersion 触发增量引擎升级
    ├── swap-entries.py               替换 APK 运行时条目并剥离旧 v1 签名
    ├── verify-apk.py                 APK 端到端完整性、升级安全与签名验收器
    ├── dsh-migrate.sh                内置用户数据迁移脚本（打入 /opt/dsh-go/dsh-migrate.sh）
    └── migrate-adb.py                电脑端 ADB 迁移助手（免 Root / Root / 桌面 ~/.dsh）
```

## 上游与协议

- 上游项目：[ccch1mneyyy/dsh-Go](https://github.com/ccch1mneyyy/dsh-Go)（AGPL-3.0）
- 本仓库脚本与文档遵循 [AGPL-3.0](LICENSE) 开源。

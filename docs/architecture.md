# 架构与打包机制说明

```mermaid
flowchart LR
    APK["Upstream dsh-Go APK"] --> EX["Extract assets/runtime/*"]
    EX --> PP["patch-prompt.py\n(renderPrompt() + node --check)"]
    PP --> RP["repack.py\n(Per-member GNU tar + /opt/dsh-go/* + xz -T0)"]
    RP --> BM["bump-runtime.py\n(5 Manifest Checksums + schema 1/2)"]
    BM --> SW["swap-entries.py + zipalign + apksigner"]
    SW --> VF["verify-apk.py\n(Full tar/manifest/JS/sig gate)"]
```

## 1. 提示词渲染出口

由 [tools/patch-prompt.py](../tools/patch-prompt.py) 幂等注入到运行环境中的：

```
rootfs/opt/dsh/node_modules/@deepseek-ai/dsh-system-prompt/lib/index.js
```

结构如下：

```js
// >>> DSH-GO-CUSTOM-BEGIN
const LOCAL_POLICY_BLOCK = [
  ...
].join("\n");
// <<< DSH-GO-CUSTOM-END

function renderPrompt(assembly) {
  const body = assembly.sections.map(...).join("\n\n");
  return body.length > 0 ? body + "\n\n" + LOCAL_POLICY_BLOCK : LOCAL_POLICY_BLOCK;
}
```

### 为什么选在 `renderPrompt`

`renderPrompt` 由 `dsh-system-prompt` 插件提供，处于各 preset 之上。无论是 `standard`、`ptc`、`cordis`、`minimal` 还是后台子代理，最终都要经过该函数生成系统提示词。因此一份配置即可覆盖所有模式，不需要给每个预设重复维护。

## 2. 去「标签化八股」的提示词编写原则

给模型设定个性化的说话风格时，常见问题是模型反复堆砌外貌标签或刻板口头禅。更自然有效的写法是：

1. **去掉冗长外表描写**：性格靠语气节奏（短句、反问、吐槽、情绪词）表达，不靠反复提及外设零件。
2. **给明确配额与替换示例**：只写"少用"效果有限，直接给出正反对照句式（✗ → ✓），模型更容易稳定落到自然口语。
3. **给可检验标准**：把回复贴给不知道人设背景的旁观者看，对方应只觉得语气鲜活自然，而不该一眼看出套壳模板。
4. **保持事实与工程严谨**：风格仅作用于对话语气，代码、命令、路径、报错和版本号保持绝对准确。

## 3. Manifest 校验位与无损引擎升级

App 启动时会校验 `assets/runtime/manifest.json`，任一字段不符即判定运行环境包损坏；同时通过 `upgrade.paths`（`ENGINE_PATHS`）确保增量升级只替换引擎代码，绝不触碰 `/root/.dsh` 和 `/root/workspace`：

| 字段 | 作用 |
| --- | --- |
| `entries` | `{dir, file, symlink}` 精确计数 |
| `uncompressedBytes` | 常规文件解压总字节数 |
| `tarBytes` / `tarSha256` | 未压缩 GNU tar 流字节数与 SHA-256 |
| `rootfsBytes` / `rootfsSha256` | 压缩后归档字节数与 SHA-256（`schema: 2` 对应 `layers.engine.*`） |
| `runtimeVersion` | 变更后才会触发 App 重新解压 / 执行原子引擎升级 |
| `upgrade.paths` | 上游 `ENGINE_PATHS` 白名单，**必须原样保留**以保障同签名升级零数据丢失 |

## 4. `opt/dsh-go/` 辅助资产机制

[tools/repack.py](../tools/repack.py) 默认将 [tools/dsh-migrate.sh](../tools/dsh-migrate.sh)（以及用户自行放在 `patches/extra/` 下的可选只读文件）打入归档的 `opt/dsh-go/` 目录：

- 严格遵守上游 `archiveNotes`：GNU tar、相对路径无 `./`、`uid/gid=0`、无 setuid/setgid、`parent-before-child` 顺序。
- `opt/dsh-go` 位于上游 `ENGINE_PATHS` 内，因此同签名覆盖升级时会自动刷新这些辅助文件，同时完全保留用户的 `/root/.dsh` 与 `/root/workspace`。

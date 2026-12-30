# 多平台构建方法与发布流程

本文档说明如何通过 **GitHub Actions 全自动 6 平台构建** 以及 **本地单平台构建** 生成 `Gewu WebOS` 桌面安装包。

---

## 1. 整体构建流水线架构

```mermaid
flowchart LR
    A["源工作区<br/>gogobat37/GewuZone"] --> B["stage_workspace.py<br/>生成 workspace.zip + stamp"]
    C["独立运行时源<br/>python-build-standalone & MinGit/系统Git"] --> D["prepare_runtimes.py<br/>按 Target 装配 python + git"]
    B --> E["src-tauri/resources/"]
    D --> E
    E --> F["npx tauri build --target &lt;triple&gt;"]
    F --> G1["macOS: --bundles app + hdiutil create DMG"]
    F --> G2["Windows: --bundles nsis,msi"]
    F --> G3["Linux: --bundles deb,appimage"]
    G1 --> H["upload-artifact (6 targets)"]
    G2 --> H
    G3 --> H
    H --> I["publish-release Job<br/>汇总 10 个安装包 + SHA256SUMS.txt"]
```

核心设计原则：
1. **壳与内容解耦**：Tauri 壳仓库保持极简（约 256 KiB），每次构建动态检出指定版本的 `gogobat37/GewuZone` 打包为 `workspace.zip`。
2. **运行时按目标动态装配**：不将几百 MB 的各平台 Python/Git 二进制提交进 Git，而是在每个平台 Runner 上按 `--target` 精准拉取对应架构版本。
3. **两阶段发布避免并发冲突**：6 个 `build` 矩阵任务各自上传 Artifact，全部通过后由单独的 `publish-release` 任务统一下载、生成 `SHA256SUMS.txt` 并一次性创建/更新 GitHub Release。

---

## 2. GitHub Actions 多平台构建（推荐）

工作流定义位于 [`.github/workflows/release.yml`](../.github/workflows/release.yml)。

### 2.1 触发方式一：手动试跑（生成 Draft 草稿 Release）

适合日常验证、打包特定 `GewuZone` 分支，**不会污染正式 Git Tag**。

- **网页端**：进入仓库 **Actions → Release Multi-Platform Tauri → Run workflow**，可配置参数：
  - `source_ref`：`gogobat37/GewuZone` 的分支或 Tag（默认 `main`）
  - `draft`：是否作为草稿 Release 创建（默认 `true`）
  - `release_tag`：自定义 Release 标签（留空时自动使用 `v<package.json version>-ci.<run_number>`）
- **CLI 方式**：
  ```bash
  gh workflow run release.yml \
    -R gogobat37/gewu-webos-tauri \
    --ref main \
    -f source_ref=main \
    -f draft=true
  ```

### 2.2 触发方式二：正式版本发布（Tag 触发）

1. **三处同步更新版本号**（务必保持完全一致）：
   - `package.json` → `"version"`
   - `src-tauri/tauri.conf.json` → `"version"`
   - `src-tauri/Cargo.toml` → `package.version`
2. 提交变更并推送带 `v` 前缀的标签：
   ```bash
   git add package.json src-tauri/tauri.conf.json src-tauri/Cargo.toml
   git commit -m "chore(release): bump version to 1.2.0"
   git push origin main

   git tag v1.2.0
   git push origin v1.2.0
   ```
3. 推送 `v*` 标签后会自动启动 6 平台编译并在全部通过后**直接发布正式 Release**（非草稿）。

### 2.3 预期产物清单

单次完整构建会在 Release 中产出 **8 个安装包 + 1 个校验文件**：

| 平台 | 文件名模式 |
| :--- | :--- |
| macOS Apple Silicon (`aarch64`) | `Gewu.WebOS_<ver>_aarch64.dmg` |
| macOS Intel (`x86_64`) | `Gewu.WebOS_<ver>_x64.dmg` |
| Windows x64 (`x86_64`) | `Gewu.WebOS_<ver>_x64-setup.exe` |
| Windows ARM64 (`aarch64`) | `Gewu.WebOS_<ver>_arm64-setup.exe` |
| Linux 桌面版（`.deb`） | `Gewu.WebOS_<ver>_amd64.deb`、`Gewu.WebOS_<ver>_arm64.deb` |
| Linux 无桌面版（自解压 `.sh`） | `Gewu.WebOS_<ver>_amd64.sh`、`Gewu.WebOS_<ver>_arm64.sh` |
| SHA-256 校验 | `SHA256SUMS.txt` |

*(注：无图形界面的 Linux 执行 `bash Gewu.WebOS_<ver>_arm64.sh --port 18760` 即可一键解压独立 Python 3.12 + Git + 工作区并后台启动 WebOS，终端会输出浏览器登录 URL 及 `ssh -N -L` 端口转发命令；后续通过 `gewu-webos-server start|status|logs|stop|restart` 管理。)*

---

## 3. 本地构建方法

### 3.1 前置依赖
- Rust Stable 工具链（`rustup` / `cargo`）及对应目标（`rustup target add <target>`）
- Node.js LTS 与 `npm ci`
- Python 3.12+
- Linux 本地编译额外需要系统库：
  ```bash
  sudo apt-get update && sudo apt-get install -y \
    libwebkit2gtk-4.1-dev libayatana-appindicator3-dev librsvg2-dev \
    libxdo-dev patchelf xdg-utils libssl-dev libgtk-3-dev build-essential file git
  ```

### 3.2 本地一键构建（macOS ARM64 示例）

如果 `src-tauri/resources/python` 和 `src-tauri/resources/git` 尚未准备，先运行运行时装配脚本；若本地已就绪可直接跳过第 2 步：

```bash
cd <path-to-app-01-tauri>

# 1. 安装前端/Tauri CLI 依赖
npm ci

# 2. 按目标架构准备独立 Python 3.12 与便携 Git（首次需要联网下载并缓存到 build-cache/）
python3 scripts/prepare_runtimes.py --target aarch64-apple-darwin

# 3. 净室打包源工作区（默认读取 ../app-01，也可用 GEWU_SOURCE_APP 指定）
python3 scripts/stage_workspace.py

# 4. 编译 .app 与 .dmg（务必携带 CI=true 避免 Finder AppleScript 卡死）
CI=true npx tauri build --target aarch64-apple-darwin --bundles app,dmg
```

快速重打（仅修改了 `../app-01` 或 `src-tauri/src`、本地运行时已齐全时）：
```bash
npm run build
```

### 3.3 本地单平台编译后手动补传 Release

如果需要在本机单独编译某个架构（例如在本机 Apple Silicon Mac 上快速出包）并上传到已有 GitHub Release：

```bash
gh release upload <tag> \
  "src-tauri/target/aarch64-apple-darwin/release/bundle/dmg/Gewu WebOS_1.1.0_aarch64.dmg" \
  -R gogobat37/gewu-webos-tauri \
  --clobber
```

---

## 4. 查看与排查 CI 状态常用命令

```bash
# 查看最近构建列表
gh run list -R gogobat37/gewu-webos-tauri --limit 10

# 查看某次运行的各平台状态
gh run view <run-id> -R gogobat37/gewu-webos-tauri

# 仅拉取失败步骤日志
gh run view <run-id> -R gogobat37/gewu-webos-tauri --log-failed | tail -200

# 仅重跑失败的平台（保留已成功平台的产物）
gh run rerun <run-id> --failed -R gogobat37/gewu-webos-tauri

# 下载某个平台的构建产物到本机测试
gh run download <run-id> -R gogobat37/gewu-webos-tauri -n gewu-webos-windows-x86_64 -D ./tmp-dl
```

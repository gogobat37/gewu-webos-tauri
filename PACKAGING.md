# 格物域（Gewu Zone）桌面端（Tauri v2 macOS）打包指南与注意事项

> **完整多平台构建文档（macOS / Windows / Linux x64 & ARM64 + GitHub Actions）请查看 [`docs/`](docs/README.md)**：
> - [多平台构建方法与发布流程](docs/build-and-release.md)
> - [构建脚本与命令使用说明](docs/scripts-reference.md)
> - [跨平台注意事项与避坑清单](docs/troubleshooting-and-notes.md)

本文档保留 `app-01-tauri` 将源工作空间 `../app-01` 打包为独立 macOS 桌面应用（`.app` / `.dmg`）的速查流程、关键机制与历史构建记录。

---

## 1. 打包前置检查

打包前请确认宿主机与源工作空间满足以下条件：

1. **工具链就绪**：
   - Rust / Cargo（用于编译 `src-tauri`，Release 启用了 `lto = true`、`opt-level = "s"`、`strip = true`）
   - Node.js / npm 及已安装依赖（`node_modules/@tauri-apps/cli`）
   - Python 3.9+（运行 `scripts/stage_workspace.py`）
2. **离线内置运行时齐全（架构须匹配 `aarch64-apple-darwin`）**：
   - `src-tauri/resources/python/bin/python3.12`
   - `src-tauri/resources/git/bin/git`
   - 若缺失或跨架构打包（如 Intel `x86_64`），需先替换为目标架构的独立 CPython 与 Git 目录，再调整 `tauri build --target`。
3. **源工作空间自检通过**：
   - 在 `../app-01` 执行 `./gewu.command space doctor`（须 7/7 PASS，零符号链接、零宿主机路径泄露）及关键 WebOS 回归测试。
   - 如本次调整了 `app-01-tauri` 发布版本号，须**三处同步更新**：
     - `package.json`（`version`）
     - `src-tauri/tauri.conf.json`（`version`）
     - `src-tauri/Cargo.toml`（`package.version`）

---

## 2. 标准打包命令

推荐直接使用一键脚本（自动完成暂存 + Release 编译 + `.app`/`.dmg` 生成）：

```sh
cd <path-to-app-01-tauri>
npm run build
```

等价分步命令：

```sh
# 1. 将 ../app-01 净室打包进 src-tauri/resources/workspace.zip 与 workspace-stamp.json
#    （可选：GEWU_SOURCE_APP=/path/to/app-xx 指定自定义源空间目录）
python3 scripts/stage_workspace.py

# 2. 编译并生成 macOS .app 与 .dmg（务必保留 CI=true）
CI=true npx tauri build --target aarch64-apple-darwin --bundles app,dmg
```

产出目录：
- `.app`：`src-tauri/target/aarch64-apple-darwin/release/bundle/macos/Gewu WebOS.app`
- `.dmg`：`src-tauri/target/aarch64-apple-darwin/release/bundle/dmg/Gewu WebOS_<version>_aarch64.dmg`

---

## 3. 核心注意事项与避坑清单

### 3.1 必须先暂存 `workspace.zip`，切勿跳过 `stage_workspace.py`
- 修改 `../app-01` 的任何后端/前端代码后，如果直接运行 `npx tauri build` 而不先执行 `scripts/stage_workspace.py`，打包进去的仍是旧版 `workspace.zip` 与旧 `workspace_sha16`，导致安装后代码不生效。
- 始终通过 `npm run build` 或先运行 `npm run stage` 再构建。

### 3.2 必须携带 `CI=true` 构建 DMG
- macOS 上 `bundle_dmg.sh` 在非 CI 模式下会调用 Finder AppleScript 进行窗口图标排版，在无头终端或未授予「自动化控制 Finder」权限的环境中极易卡死或失败。
- `package.json` 的 `build` 脚本已内置 `CI=true`，手动执行 `tauri build` 时也应保留 `CI=true`。

### 3.3 源工作空间严格禁止符号链接（`.agents/skills` 除外）
- `scripts/stage_workspace.py` 会显式拒绝打包源工作空间内的任何目录/文件符号链接（报错 `Refusing symlink ...`），并自动排除 `.git`、`.runtime`、`.local`、`volumes`、`node_modules`、`target`、`__pycache__`、`.DS_Store`、`.pyc`。
- `.agents/skills/` 中的软链会在暂存阶段自动**物化为真实文件**写入 `workspace.zip`，确保离线解压后 OpenCode 与 WebOS 均能零依赖发现全部技能包。

### 3.4 `AGENTS.md` 在包内会被替换为精简运行态版本
- `scripts/stage_workspace.py` 打包时会将根目录 `AGENTS.md` 替换为脚本内定义的 `RUNTIME_AGENTS_MD`（面向桌面端副驾的精简路由说明），避免将开发态说明带入客户端。
- 若后续新增业务域或调整核心技能路由，记得同步更新 `scripts/stage_workspace.py` 里的 `RUNTIME_AGENTS_MD`。

### 3.5 覆盖升级机制与用户数据保护
- Release 版首次启动或检测到 `workspace-stamp.json` 中的 `workspace_sha16` 变化时，`src-tauri/src/lib.rs` 会自动解压更新 `~/Library/Application Support/com.gewu.app01/workspace/`：
  - **自动替换**：`gewu`、`GewuSpace/`、`GewuWeb/`、各受管业务域程序资产、`.agents/skills/`；
  - **严格保留**：`volumes/`（用户业务数据卷）与 `.runtime/`（含 `.runtime/volumes-config.json` 外部数据卷绑定与 WebOS 设置）。
- **覆盖安装前请先完全退出旧版**：由于应用启用了菜单栏托盘驻留（点窗口关闭按钮只隐藏窗口，不终止后台任务），安装/覆盖新版 `.app` 前，务必先在顶部菜单栏托盘点击 **「完全退出（停止后台任务）」**。

### 3.6 工作空间根目录 vs 业务数据卷目录
- **业务数据卷目录（推荐在界面内修改）**：打开 WebOS 右上角 `⚙ 设置与引擎` 顶部第 1 张卡片 **「工作空间目录、数据卷与空间标识」**，点击 **`📁 选择文件夹…`** 即可将 `<Domain>-data/` 热切换到任意外部目录（如 `app-01-data`、同步盘或外接盘），覆盖升级后仍保留。
- **程序工作空间根目录（`ws_root`）**：
  - Release 包默认指向 `~/Library/Application Support/com.gewu.app01/workspace/`；
  - 高级/开发场景可通过环境变量启动覆盖：`GEWU_APP_WORKSPACE=/path/to/space`（须含 `gewu`）或 `GEWU_APP_DATA_DIR=/path/to/data-dir`；
  - 如需未来在桌面端 GUI 内直接切换多个独立工作空间（多 `ws_root`），需在 `src-tauri` 侧引入 `tauri-plugin-dialog`、在用户配置目录持久化「最近工作空间列表」，并实现切换时优雅重启后端 Sidecar 进程。

### 3.7 外部 AI 引擎 CLI 的 `PATH` 隔离边界
- 为保证内置 Python 3.12 与 Git 优先生效，`src-tauri/src/lib.rs` 构造了受控 `PATH`：
  `resources/git/bin` → `resources/python/bin` → `/usr/bin:/bin:/usr/sbin:/sbin` → `/opt/homebrew/bin:/usr/local/bin` → `$HOME/.opencode/bin:$HOME/.local/bin`。
- 如果本机 `openclaw`、`dsh`、`claude`、`codex` 等外部 CLI 安装在非标准路径（例如 `~/.bun/bin`、`~/.nvm/...` 或 `~/.npm-global/bin`）：
  - 方式一：在 WebOS `⚙ 设置与引擎` 对应引擎卡片中手动填写自定义 CLI 绝对路径；
  - 方式二：在 `src-tauri/src/lib.rs` 的 `path_parts` 中补充对应目录后重新打包。

### 3.8 macOS 代码签名、公证与 Gatekeeper
- 本地默认构建产物为 **`adhoc` 临时签名**（`TeamIdentifier=not set`），在本机可直接运行；
- 分发给其他 Mac 时，首次打开可能被 macOS Gatekeeper 拦截，需：
  - 临时测试：右键应用选择「打开」，或在终端执行：
    ```sh
    xattr -dr com.apple.quarantine "/Applications/Gewu WebOS.app"
    ```
  - 正式对外分发：配置 Apple Developer ID Application 证书（`APPLE_SIGNING_IDENTITY`）并完成 Apple 公证（`APPLE_ID` / `APPLE_PASSWORD` / `APPLE_TEAM_ID` 或 App Store Connect API Key）。

### 3.9 打包后必做冒烟验收清单
每次出包后，建议按以下清单核验（可在临时目录解压测试，不污染本机 `Application Support`）：
1. 核对 `Gewu WebOS.app/Contents/Resources/resources/workspace-stamp.json` 的 `workspace_sha16` 与 `stage_workspace.py` 输出一致；
2. 解压 `workspace.zip` 到临时目录，确认 `.agents/skills/` 全部为实体目录且关键新功能/修复已入包；
3. 使用包内自带 `resources/python/bin/python3.12 -I -X utf8 -B <tmp_ws>/gewu web --desktop --port 0 --idle-sec 0 --exit-on-stdin-eof` 拉起后端，确认 `stderr` 输出 `{"event":"listening", ...}` 握手 JSON；
4. 用握手 URL 换取会话 Cookie 后请求 `/api/harness/settings` 与 `/api/domains/overview`，验证 HTTP 200 及冷/热响应耗时；
5. 记录 `.dmg` 的 SHA-256 校验码备查。

---

## 4. 最近一次构建记录（2026-12-29）

- **版本号**：`1.1.0`（Target：`aarch64-apple-darwin`）
- **暂存快照**：`workspace_sha16 = 6c3193a77d07e0f1`（610 个文件，42 个物化技能包，`workspace.zip = 9.04 MiB`）
- **构建产物**：
  - `Gewu WebOS.app`：`305.36 MiB`（`adhoc` 签名）
  - `Gewu WebOS_1.1.0_aarch64.dmg`：`134.20 MiB`
  - **DMG SHA-256**：`f445c45c7ecd3855154ed764e8a95da42810757a6cbf2170224517cf7435236e`
- **内置运行时离线冒烟实测**：
  - 技能物化：`42` 个技能目录（零符号链接）
  - 启动握手耗时：`2308 ms`
  - `/api/domains/overview`（5 域）：冷启动 **`819 ms`**，热读取 **`9.5 ms`**
  - 已包含 Phase 1–3 全部安全加固、前端/驱动修复、首屏缓存优化，以及设置弹窗置顶的「工作空间与数据卷」卡片及原生文件夹选择器。

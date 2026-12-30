# 跨平台构建注意事项与避坑清单

本文档沉淀 `app-01-tauri` 在本地打包与 GitHub Actions 6 平台构建中验证过的关键注意事项与排错方案。

---

## 1. GitHub Actions 踩坑与解决方案

### 1.1 私有仓库额度限制 vs 公开仓库免费 Runner
- **现象**：私有仓库触发 6 平台构建时，所有任务未进入任何步骤即瞬间失败，Annotation 提示：
  `The job was not started because recent account payments have failed or your spending limit needs to be increased.`
- **原因**：私有仓库使用 GitHub 托管 Runner（尤其是 macOS 10x / Windows 2x 倍率）受账号免费额度与账单消费上限限制；公开仓库使用标准 GitHub 托管 Runner 免费。
- **处理**：
  - Tauri 壳仓库不含业务数据与密钥（且源工作区 `gogobat37/GewuZone` 已公开），推荐使用**公开仓库**跑免费 CI；
  - 若必须使用私有仓库，需先在 GitHub **Settings → Billing & plans** 确认账单正常且调高 Actions Spending Limit。

### 1.2 macOS ARM64 Runner 队列拥堵超时
- **现象**：使用 `macos-latest`（指向 `macos-26`）或 `macos-15` ARM64 池时，任务长时间 `queued`，最终被取消并报：
  `The job was not acquired by Runner of type hosted even after multiple attempts`
- **原因**：GitHub 公共池的 macOS ARM64 资源经常处于容量紧张状态，而 `macos-15-intel` 池通常可立即分配。
- **当前方案**：
  - 在 `.github/workflows/release.yml` 中，**`macos-aarch64` 与 `macos-x86_64` 均运行在 `macos-15-intel` 上**；
  - `macos-aarch64` 通过 `rustup target add aarch64-apple-darwin` + `lipo -thin arm64` + `pip --platform macosx_12_0_arm64` 原生交叉编译出完整 Apple Silicon 产物，彻底绕开 ARM64 队列拥堵；
  - 首次冷编译（无 Rust 缓存 + `lto = true`）在 3 核 Intel VM 上约需 10–12 分钟，命中 `Swatinem/rust-cache@v2` 后会显著缩短。

### 1.3 macOS 15 上 `bundle_dmg.sh` 触发 `DiskArbitration` 超时
- **现象**：Tauri 默认 `--bundles app,dmg` 调用 `bundle_dmg.sh` 挂载临时 HFS+ 镜像后，卸载阶段卡住约 8 分钟并报错：
  `hdiutil: detach: timeout for DiskArbitration expired`
- **原因**：macOS 15（Sequoia）的 Spotlight（`mds_stores`）会自动扫描刚挂载的包含数千个 Python 文件的临时卷，导致卷被占用无法卸载。
- **当前方案**：
  - CI 中 macOS 仅运行 `npx tauri build --target <target> --bundles app` 生成 `.app`；
  - 随后在独立步骤中用 `hdiutil create -volname "Gewu WebOS" -srcfolder dmg-stage -ov -format UDZO <out.dmg>` 直接从暂存目录（含 `Gewu WebOS.app` 与 `/Applications` 软链）封装只读压缩 DMG；
  - 无需挂载/卸载临时卷，杜绝 `DiskArbitration` 锁盘，耗时从 8 分钟降为约 15–30 秒。
- **本地构建注意**：若在本地终端仍使用 `tauri build --bundles app,dmg`，务必保留 `CI=true`，防止 `bundle_dmg.sh` 调用 Finder AppleScript 卡死。

### 1.4 Linux（尤其是 `ubuntu-24.04-arm`）打包 AppImage 必备设置
- **必须设置环境变量**：
  - `NO_STRIP=true`：防止 `linuxdeploy` 旧版 `strip` 在 `ubuntu-24.04-arm` 处理 `.relr.dyn` ELF 段时报错退出；
  - `APPIMAGE_EXTRACT_AND_RUN=1`：避免无 FUSE 或 `libfuse2` 更名为 `libfuse2t64` 导致的 AppImage 工具无法启动。
- **系统依赖包选择**：
  - Tauri v2 必须安装 `libwebkit2gtk-4.1-dev`（非 v1 的 `4.0`）；
  - 托盘图标依赖统一安装 `libayatana-appindicator3-dev`（不要与旧版 `libappindicator3-dev` 同时安装，以免在 Ubuntu 24.04 上冲突）；
  - Linux x64 优先使用 `ubuntu-22.04` 构建，可获得更低的 glibc 基线，提升跨发行版兼容性。

---

## 2. 跨平台运行时与代码注意事项

### 2.1 Windows 兼容与启动排查要点（已在 `lib.rs` 与 `gewu_daemon.py` 适配）
- **禁止顶层无保护 Unix 专属导入**：`GewuSpace/services/gewu_daemon.py` 在 `ApprovalConsoleServer.__init__` 阶段即被加载，必须对 `fcntl` 做可选导入并在 `os.name == "nt"` 时改用 `msvcrt.locking`，同时保护 `os.getuid()` / `os.getgid()`，否则 Windows 启动 `gewu web --desktop` 会直接抛出 `ModuleNotFoundError`。
- **Windows `stdin` 同步管道死锁防护**：桌面端通过 `--exit-on-stdin-eof` 监听父进程关闭 `stdin`。在 Windows 上若守护线程直接阻塞在 `sys.stdin.buffer.read(1)`，工作线程调用 `subprocess.run`（未传 `stdin=DEVNULL`）时会与同步匿名管道句柄锁产生内核死锁导致 `/api/domains/overview` 永久卡死。`GewuWeb/gewu_web.py` 已改用非阻塞 `PeekNamedPipe` 轮询检测管道断开，同时 `web_approvals.py` 与 `gewu_daemon.py` 全部显式传入 `stdin=subprocess.DEVNULL` 与 `CREATE_NO_WINDOW`。
- **Windows 副驾 CLI（`.cmd` 包装脚本）`输入行太长。` 与 GBK 乱码防护**：
  - Windows 上通过 npm 或桌面安装包提供的 `dsh.cmd` / `codex.cmd` / `openclaw.cmd` 等 `.cmd` 脚本经 `cmd.exe` 执行时，存在 8191 字节命令行长度上限、多行换行与 `< >` 尖括号被 shell 破坏的问题，且中文 Windows 下 `cmd.exe` 会以 GBK（CP936）输出 `输入行太长。`（按 UTF-8 解码即显示为 `̫`）。
  - `GewuSpace/services/harness_cli_drivers.py` 已在 Windows 上自动解包 `.cmd`/`.bat` 包装脚本，直接通过 `CreateProcessW` 拉起底层原生 `.exe`（如 `node.exe <cli.js>` 或 `ELECTRON_RUN_AS_NODE=1` 主程序，彻底绕过 `cmd.exe` 且避免黑框闪烁），并将 CLI 输出解码升级为「严格 UTF-8 优先，失败自动回退本机编码（GB18030/CP936）」。
- **剥离 Windows `\\?\` verbatim 路径前缀**：Tauri v2 在 Windows 上 `resource_dir()` / `app_data_dir()` 可能返回 `\\?\C:\...` 前缀路径，`lib.rs` 已通过 `strip_win_verbatim()` 统一剥离，避免 `PATH` 拼接与子进程解析异常。
- **同时捕获 `stdout` 与 `stderr`**：`gewu` 网关的 `_guard_error` JSON 输出到 `stdout`，`lib.rs` 已同时管道收集 `stdout`、`stderr` 与进程退出码，并在启动失败弹窗中展示完整诊断信息。
- **`PATH` 拼接**：必须使用 `std::env::join_paths`（Windows 为 `;`，Unix 为 `:`），不能硬编码 `:`；并保留 `SystemRoot\System32` 及宿主 `PATH` 尾部，确保系统 DLL 与外部 CLI 正常解析。
- **MinGit 架构目录差异**：
  - Windows x64 MinGit 的工具链目录为 `mingw64/`；
  - Windows ARM64 MinGit 的工具链目录为 `clangarm64/`；
  - `src-tauri/src/lib.rs` 中的 `resolve_git_env()` 动态探测 `cmd`、`mingw64/*`、`clangarm64/*`、`libexec/git-core`，仅在目录真实存在时才设置 `GIT_EXEC_PATH` / `GIT_TEMPLATE_DIR`。
- **防止弹出黑框**：Windows 上启动后端 Python 与后台 OpenCode 进程均已附加 `creation_flags(0x0800_0000)`（`CREATE_NO_WINDOW`）。
- **CI 真机冒烟拦截**：`.github/workflows/release.yml` 在 Windows x64 / Windows ARM64 / Linux x64 / Linux ARM64 / macOS x64 原生 Runner 上均会在打包前实际解压 `workspace.zip`、拉起内置 Python 执行 `gewu web --desktop` 并校验 `listening` 握手与 HTTP 200。

### 2.2 各平台安装包体积差异说明
- `prepare_runtimes.py` 对核心包（`PyYAML`、`psutil`）强制要求安装成功，对重型 PDF 布局可选包（`pymupdf`、`pymupdf4llm`、`pymupdf_layout`）采用 `--only-binary=:all:` 尽力安装。
- 不同平台/架构在 PyPI 上预编译 wheel（特别是 `onnxruntime` / `pymupdf_layout`）覆盖度不同，因此不同架构安装包体积会有差异（例如 `macos-x64.dmg` 约 86 MB，`macos-aarch64.dmg` 约 188 MB），属于正常现象。若需在某架构严格包含特定 wheel，需检查对应 PyPI wheel 标签并在 `prepare_runtimes.py` 中显式锁定版本。

### 2.3 修改源工作区后切勿跳过 `stage_workspace.py`
- 本地开发或打包时，修改了 `../app-01` 的任何代码后必须先执行 `npm run stage`（或直接 `npm run build`），否则打入应用的是旧版 `workspace.zip` 与旧 `workspace_sha16`。
- 禁止在源工作区中放置 `.agents/skills` 之外的符号链接，否则 `stage_workspace.py` 会直接拒绝打包。

---

## 3. 安装、升级与分发注意事项

### 3.1 覆盖升级与用户数据保护
- Release 版启动时比对包内 `workspace-stamp.json` 与用户目录 `.tauri-workspace-stamp.json` 的 `workspace_sha16`：
  - 变更时自动更新程序资产（`gewu`、`GewuSpace/`、`GewuWeb/`、业务域程序资产、`.agents/skills/`）；
  - **严格保留** `volumes/`（业务数据卷）和 `.runtime/`（含外部数据卷绑定与 WebOS 配置）。
- **覆盖安装前先完全退出旧版**：由于启用了系统托盘驻留（关窗只隐藏不退出），安装新版前请先在系统托盘右键/点击选择 **「完全退出（停止后台任务）」**。

### 3.2 macOS 代码签名、Bundle 完整性与 Gatekeeper
- **Bundle 级完整签名（CI 已强制校验）**：
  - `lipo -thin` 会使原 Apple 签名失效，`tauri build` 在无 Apple 开发者证书时也仅保留主二进制的 `linker-signed`（会导致 `codesign --verify` 报 `code has no resources but signature indicates they must be present`）。
  - CI 已在封装 DMG 前自动对 `Contents/Resources/` 下全部嵌套 Mach-O（Python / Git / `.dylib` / `.so`）及 `.app` Bundle 执行 `codesign --force --deep --sign -`，并强制通过 **`codesign --verify --deep --strict`**。
- **无 Apple 公证时的浏览器下载隔离（`com.apple.quarantine`）**：
  - 未配置付费 Apple Developer ID 证书与 Apple 公证（Notarization）时，经浏览器从 GitHub 下载的 `.dmg` 会附带 `com.apple.quarantine` 属性，Apple Silicon macOS 13–15+ 仍会提示「已损坏，无法打开」。
  - 拖入「应用程序」后在终端执行一次解除隔离命令即可正常打开：
    ```bash
    xattr -cr "/Applications/Gewu WebOS.app"
    ```
- **正式对外免命令双击即开**：在 GitHub Secrets 配置 Apple 开发者证书与公证凭据：
  - `APPLE_CERTIFICATE`、`APPLE_CERTIFICATE_PASSWORD`、`APPLE_SIGNING_IDENTITY`
  - `APPLE_ID`、`APPLE_PASSWORD`、`APPLE_TEAM_ID`（或 App Store Connect API Key）
- Windows 正式分发如需消除 SmartScreen 提示，需配置 EV/OV 代码签名证书（如 Azure Trusted Signing 或 DigiCert）并接入 Tauri Windows 签名配置。

### 3.3 发版前推荐冒烟验收清单
1. 核对 Release 的 `SHA256SUMS.txt` 与下载安装包哈希一致；
2. 确认 6 个平台产物（10 个安装包）齐全且无异常截断；
3. 在至少一台目标机器（或临时目录）解压/安装后启动应用，验证：
   - 后端握手成功并正常进入 WebOS 界面（无启动报错窗）；
   - 设置弹窗中的工作空间与数据卷配置、技能发现（`.agents/skills`）正常；
   - 托盘「显示」与「完全退出」行为正常且退出后无残留 Python 后台进程。

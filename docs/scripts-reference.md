# 构建脚本与命令使用说明

本仓库包含 2 个核心 Python 构建脚本与一组 `package.json` 快捷命令，用于完成源工作区净室打包与跨平台离线运行时装配。

---

## 1. `scripts/stage_workspace.py`（源工作区净室打包）

### 作用
将 GewuSpace 源工作区（本地 `../app-01` 或 CI 中检出的 `_source_app`）净室压缩为：
- `src-tauri/resources/workspace.zip`
- `src-tauri/resources/workspace-stamp.json`（记录 `workspace_sha16`、`file_count`、`skill_count`、`zip_bytes`，供客户端启动时判断是否需要自动覆盖升级）

### 用法
```bash
# 默认读取 ../app-01
python3 scripts/stage_workspace.py

# 指定自定义源工作区目录（CI 中使用）
GEWU_SOURCE_APP=/path/to/GewuZone python3 scripts/stage_workspace.py
```

### 关键行为
1. **自动排除宿主机/运行态目录**：顶层排除 `.git`、`.runtime`、`.agents`、`.local`、`volumes`、`node_modules`、`target`；全目录排除 `.DS_Store`、`__pycache__`、`.pkg.lock`、`INSTALL_RECEIPT.json`、`*.pyc`、`*.pyo`。
2. **严格拒绝非法符号链接**：工作区正文内若存在除 `.agents/skills` 之外的任意符号链接，脚本会直接以 `Refusing symlink ...` 报错退出。
3. **自动物化技能包**：扫描 `.agents/skills/`（解析软链）并兜底扫描 `<Domain>/skills/*/SKILL.md` 与 `packs/*/SKILL.md`，全部物化为真实文件写入 `workspace.zip` 的 `.agents/skills/`，确保 Windows / Linux / macOS 离线解压后零软链依赖。
4. **替换运行态 `AGENTS.md`**：将根目录开发态 `AGENTS.md` 替换为脚本内定义的精简 `RUNTIME_AGENTS_MD`。新增业务域或核心技能路由变更时，请同步更新该常量。
5. **确定性哈希**：压缩条目统一固定时间戳 `(2026, 1, 1, 0, 0, 0)` 与权限归一化（`0755`/`0644`），保证同一源码树每次生成的 `workspace_sha16` 一致。

---

## 2. `scripts/prepare_runtimes.py`（多平台离线运行时装配）

### 作用
按指定的 Rust Target Triple 自动下载/提取对应架构的独立 **CPython 3.12** 与 **便携 Git**，并安装运行所需 Python 第三方包，最终输出至：
- `src-tauri/resources/python/`
- `src-tauri/resources/git/`

下载的原始压缩包缓存于 `build-cache/`（已加入 `.gitignore`），本地重复执行可直接复用缓存。

### 用法
```bash
python3 scripts/prepare_runtimes.py --target <rust-target-triple>
```

支持的 `--target` 取值：
- `aarch64-apple-darwin`
- `x86_64-apple-darwin`
- `x86_64-pc-windows-msvc`
- `aarch64-pc-windows-msvc`
- `x86_64-unknown-linux-gnu`
- `aarch64-unknown-linux-gnu`

### 可选环境变量
| 变量 | 说明 |
| :--- | :--- |
| `GITHUB_TOKEN` / `GH_TOKEN` | 访问 GitHub Releases 下载独立 Python / MinGit 时附加认证头，避免 CI 遇到匿名限流 |

### 各平台运行时来源与目录布局

#### Python 3.12（全平台统一来源）
- 来源：`astral-sh/python-build-standalone`（当前固定版本 `cpython-3.12.16+20261215-<target>-install_only_stripped.tar.gz`，可在脚本顶部 `PBS_TAG` / `PBS_PY_VER` 升级）。
- 目录布局：
  - Windows：`src-tauri/resources/python/python.exe`
  - macOS / Linux：`src-tauri/resources/python/bin/python3.12`
- 预装依赖分级：
  - **必装（失败即中止）**：`PyYAML>=6.0`、`psutil>=6.0`
  - **可选文档解析（仅安装预编译 wheel，缺失时打印 Warning 并跳过）**：`pymupdf`、`pymupdf4llm`、`pymupdf_layout`
- **macOS 跨架构安装支持**：
  - Intel Runner 构建 `aarch64-apple-darwin`：自动使用 `pip install --target ... --only-binary=:all: --platform macosx_12_0_arm64`
  - Apple Silicon Runner 构建 `x86_64-apple-darwin`：自动使用 `--platform macosx_12_0_x86_64`
- **清理与规范化**：安装后自动删除 `__pycache__` / `*.pyc`，并将 Unix `bin/` 下的软链物化为实体文件，避免桌面打包器因软链报错。

#### 便携 Git（按操作系统装配）
- **Windows x64 / ARM64**：从 `git-for-windows/git` 下载对应架构 `MinGit-<ver>-64-bit.zip` 或 `MinGit-<ver>-arm64.zip`（版本由脚本顶部 `MINGIT_TAG` / `MINGIT_VER` 控制），解压至 `src-tauri/resources/git/`。
  - x64 布局：`cmd/git.exe` + `mingw64/{bin,libexec/git-core,share/git-core/templates}`
  - ARM64 布局：`cmd/git.exe` + `clangarm64/{bin,libexec/git-core,share/git-core/templates}`
- **macOS ARM64 / Intel**：从 `$(xcode-select -p)/usr/` 提取 `bin/git`、15 个核心 `libexec/git-core/*` 辅助程序及 `share/git-core/templates`，并通过 `lipo -thin arm64|x86_64` 裁剪为目标单架构 Mach-O（约 14.5 MiB）。
- **Linux x64 / ARM64**：从构建机系统提取 `/usr/bin/git`、核心 `/usr/lib/git-core/*` 与 `/usr/share/git-core/templates`。

---

## 3. `package.json` 快捷命令

| 命令 | 等价操作 | 适用场景 |
| :--- | :--- | :--- |
| `npm run stage` | `python3 scripts/stage_workspace.py` | 仅刷新 `workspace.zip` 与 `workspace-stamp.json` |
| `npm run prepare-runtimes -- --target <triple>` | `python3 scripts/prepare_runtimes.py --target <triple>` | 准备指定平台的离线 Python + Git |
| `npm run dev` | `tauri dev` | 本地开发模式启动（直接加载兄弟目录 `../app-01`，不解压 `workspace.zip`） |
| `npm run build` | `stage_workspace.py` + `CI=true tauri build --target aarch64-apple-darwin --bundles app,dmg` | macOS Apple Silicon 本地一键打包 |

---

## 4. 关键运行时环境变量（桌面应用启动时）

由 `src-tauri/src/lib.rs` 支持，主要用于调试与高级部署：

| 变量 | 说明 |
| :--- | :--- |
| `GEWU_APP_WORKSPACE` | 覆盖内置解压工作区路径，直接指向宿主机某个含 `gewu` 的目录 |
| `GEWU_APP_DATA_DIR` | 覆盖默认应用数据目录（默认 macOS 为 `~/Library/Application Support/com.gewu.app01/`，Windows 为 `%APPDATA%\com.gewu.app01\`，Linux 为 `$XDG_DATA_HOME/com.gewu.app01/`） |
| `GEWU_OPENCODE_PASSWORD` / `OPENCODE_SERVER_PASSWORD` | 覆盖本地受管 OpenCode 服务认证密码 |

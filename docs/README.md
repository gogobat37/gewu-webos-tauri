# Gewu WebOS（Tauri v2）多平台构建文档中心

本目录维护 `app-01-tauri`（`gogobat37/gewu-webos-tauri`）跨平台桌面端构建、脚本工具、CI/CD 发版与避坑指南。

## 文档索引

| 文档 | 内容摘要 |
| :--- | :--- |
| [build-and-release.md](build-and-release.md) | 6 平台构建架构、本地打包步骤、GitHub Actions 矩阵流水线、Draft 验证与正式 Tag 发版流程 |
| [scripts-reference.md](scripts-reference.md) | `stage_workspace.py`、`prepare_runtimes.py` 及 `package.json` 命令参数、环境变量与产物目录说明 |
| [troubleshooting-and-notes.md](troubleshooting-and-notes.md) | 跨平台实战注意事项、CI 踩坑复盘（macOS DMG / Runner 队列 / Linux ARM64 / Windows MinGit）、签名公证与冒烟清单 |
| [../PACKAGING.md](../PACKAGING.md) | 早期 macOS ARM64 本地打包速查与历史构建记录 |

## 支持的目标矩阵（6 平台 · 8 个安装包）

| 平台标识 | Rust Target Triple | CI Runner | 安装包格式 |
| :--- | :--- | :--- | :--- |
| `macos-aarch64` | `aarch64-apple-darwin` | `macos-15-intel`（交叉编译） | `.dmg`（内置 `.app`） |
| `macos-x86_64` | `x86_64-apple-darwin` | `macos-15-intel` | `.dmg`（内置 `.app`） |
| `windows-x86_64` | `x86_64-pc-windows-msvc` | `windows-latest` | `-setup.exe` (NSIS) |
| `windows-aarch64` | `aarch64-pc-windows-msvc` | `windows-11-arm` | `-setup.exe` (NSIS) |
| `linux-x86_64` | `x86_64-unknown-linux-gnu` | `ubuntu-22.04` | `.deb`（桌面）/ `.sh`（无桌面服务端一键脚本） |
| `linux-aarch64` | `aarch64-unknown-linux-gnu` | `ubuntu-24.04-arm` | `.deb`（桌面）/ `.sh`（无桌面服务端一键脚本） |

## 仓库边界约定

- **本仓库（`gogobat37/gewu-webos-tauri`）**：仅存放 Tauri v2 桌面壳源码、图标、构建脚本、CI 配置与文档；**不提交** `node_modules/`、`src-tauri/target/`、`build-cache/` 及体积较大的动态资源（`src-tauri/resources/{python,git,workspace.zip,workspace-stamp.json}`）。
- **源工作区仓库（`gogobat37/GewuZone` / 本地 `../app-01`）**：受 `strict_root_clean` 空间边界约束独立维护；构建时由 `scripts/stage_workspace.py` 净室打包为 `workspace.zip` 嵌入客户端。

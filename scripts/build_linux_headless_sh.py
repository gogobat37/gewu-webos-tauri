#!/usr/bin/env python3
"""Build a self-extracting headless Linux installer & WebOS launcher (.sh).

Embeds standalone Python 3.12, portable Git, workspace.zip, and workspace-stamp.json
into a single executable .sh bundle for headless Linux servers (no GTK/X11/Wayland needed).
"""
from __future__ import annotations

import argparse
import io
import json
import os
from pathlib import Path
import stat
import tarfile

ARCHIVE_MARKER = "__GEWU_ARCHIVE_BELOW__"

SH_TEMPLATE = r'''#!/usr/bin/env bash
set -euo pipefail

GEWU_VERSION="__VERSION__"
EXPECTED_ARCH="__ARCH__"
PREFIX="${GEWU_HOME:-$HOME/.local/share/gewuzone}"
PORT="${GEWU_PORT:-18760}"
SCRIPTS_DIR=""
MODE="start"

usage() {
  cat <<'EOF'
格物域 (GewuZone) Headless Linux Installer & Launcher (v__VERSION__, __ARCH__)

Usage:
  bash GewuZone___VERSION___linux___ARCH__.sh [options]

Options:
  --prefix <dir>       Install directory (default: ~/.local/share/gewuzone)
  --port <port>        Loopback HTTP port (default: 18760; 0 = random free port)
  --scripts-dir <dir>  Directory to place start_gewu.sh / stop_gewu.sh / restart_gewu.sh
                       (default: current working directory if writable, else <prefix>)
  --foreground         Run server in foreground after install/upgrade
  --install-only       Install/upgrade files without starting the server
  -h, --help           Show this help

After installation, manage the background server anytime with:
  bash start_gewu.sh     # 后台启动（内置端口配置与访问反显提示）
  bash stop_gewu.sh      # 停止后台服务
  bash restart_gewu.sh   # 后台重启服务
  gewu-webos-server start|stop|restart|status|logs|run
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --prefix)
      PREFIX="$2"; shift 2 ;;
    --prefix=*)
      PREFIX="${1#*=}"; shift ;;
    --port)
      PORT="$2"; shift 2 ;;
    --port=*)
      PORT="${1#*=}"; shift ;;
    --scripts-dir)
      SCRIPTS_DIR="$2"; shift 2 ;;
    --scripts-dir=*)
      SCRIPTS_DIR="${1#*=}"; shift ;;
    --foreground)
      MODE="run"; shift ;;
    --install-only)
      MODE="install-only"; shift ;;
    -h|--help)
      usage; exit 0 ;;
    *)
      echo "[error] Unknown option: $1" >&2
      usage >&2
      exit 2 ;;
  esac
done

HOST_UNAME="$(uname -m)"
case "$EXPECTED_ARCH" in
  x64|amd64)
    if [[ "$HOST_UNAME" != "x86_64" && "$HOST_UNAME" != "amd64" ]]; then
      echo "[error] Architecture mismatch: this bundle is for x64 (x86_64), host is $HOST_UNAME" >&2
      exit 1
    fi
    ;;
  arm64)
    if [[ "$HOST_UNAME" != "aarch64" && "$HOST_UNAME" != "arm64" ]]; then
      echo "[error] Architecture mismatch: this bundle is for arm64 (aarch64), host is $HOST_UNAME" >&2
      exit 1
    fi
    ;;
esac

RUNTIME_DIR="$PREFIX/runtime"
WS_DIR="$PREFIX/workspace"
BIN_DIR="$PREFIX/bin"
STATE_DIR="$PREFIX/state"

echo "[1/3] Extracting offline runtime (Python 3.12 + Git + workspace) to $PREFIX ..."
mkdir -p "$PREFIX" "$BIN_DIR" "$STATE_DIR"
TMP_RT="$PREFIX/.runtime-extract.$$"
rm -rf "$TMP_RT"
mkdir -p "$TMP_RT"

ARCHIVE_LINE="$(awk '/^__GEWU_ARCHIVE_BELOW__$/ {print NR + 1; exit 0;}' "$0")"
if [[ -z "$ARCHIVE_LINE" ]]; then
  echo "[error] Corrupted installer: archive marker not found." >&2
  rm -rf "$TMP_RT"
  exit 1
fi
tail -n "+$ARCHIVE_LINE" "$0" | tar -xzf - -C "$TMP_RT"

if [[ -x "$BIN_DIR/gewu-webos-server" ]]; then
  "$BIN_DIR/gewu-webos-server" stop >/dev/null 2>&1 || true
fi

rm -rf "$RUNTIME_DIR"
mv "$TMP_RT" "$RUNTIME_DIR"

PY_EXE="$RUNTIME_DIR/python/bin/python3.12"
if [[ ! -x "$PY_EXE" ]]; then
  PY_EXE="$RUNTIME_DIR/python/bin/python3"
fi
if [[ ! -x "$PY_EXE" ]]; then
  echo "[error] Bundled Python executable not found under $RUNTIME_DIR/python/bin" >&2
  exit 1
fi

echo "[2/3] Syncing GewuSpace workspace (preserving volumes/ and .runtime/) ..."
"$PY_EXE" -I -X utf8 -B - "$RUNTIME_DIR" "$WS_DIR" <<'PYEOF'
import json, os, pathlib, shutil, stat, sys, zipfile

rt_dir = pathlib.Path(sys.argv[1])
ws_dir = pathlib.Path(sys.argv[2])
zip_path = rt_dir / "workspace.zip"
stamp_src = rt_dir / "workspace-stamp.json"
local_stamp = ws_dir / ".tauri-workspace-stamp.json"

def read_sha(p: pathlib.Path) -> str:
    try:
        return str(json.loads(p.read_text("utf-8")).get("workspace_sha16") or "")
    except Exception:
        return ""

target_sha = read_sha(stamp_src)
current_sha = read_sha(local_stamp)
hot_upgraded = (ws_dir / ".runtime/update-service/hot-upgraded.json").is_file()
needs_extract = (not (ws_dir / "gewu").is_file()) or ((not hot_upgraded) and current_sha != target_sha)

ws_dir.mkdir(parents=True, exist_ok=True)
if needs_extract:
    for entry in list(ws_dir.iterdir()):
        if entry.name in ("volumes", ".runtime"):
            continue
        if entry.is_dir() and not entry.is_symlink():
            shutil.rmtree(entry, ignore_errors=True)
        else:
            entry.unlink(missing_ok=True)

    with zipfile.ZipFile(zip_path, "r") as zf:
        for info in zf.infolist():
            name = info.filename
            if name.startswith(("/", "\\")) or ".." in pathlib.PurePosixPath(name).parts:
                raise SystemExit(f"Unsafe zip path: {name}")
            if name.startswith(("volumes/", ".runtime/")) or name in ("volumes", ".runtime"):
                continue
            out = ws_dir / name
            if info.is_dir():
                out.mkdir(parents=True, exist_ok=True)
            else:
                out.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(info, "r") as src, out.open("wb") as dst:
                    shutil.copyfileobj(src, dst)
                mode = (info.external_attr >> 16) & 0o777
                if mode:
                    os.chmod(out, 0o755 if (mode & 0o111) else 0o644)

    shutil.copy2(stamp_src, local_stamp)
    print(f"      Workspace synced (sha16={target_sha})")
else:
    print(f"      Workspace already up to date (sha16={current_sha})")

vol_root = ws_dir / "volumes"
vol_root.mkdir(parents=True, exist_ok=True)
for dom in ("GewuResearch-data", "GewuAudit-data", "GewuForge-data", "GewuProduct-data", "GewuTicket-data", "GewuCompile-data"):
    (vol_root / dom).mkdir(parents=True, exist_ok=True)
PYEOF

PREFIX="$(cd "$PREFIX" && pwd)"
RUNTIME_DIR="$PREFIX/runtime"
WS_DIR="$PREFIX/workspace"
BIN_DIR="$PREFIX/bin"
STATE_DIR="$PREFIX/state"

if [[ -z "$SCRIPTS_DIR" ]]; then
  if [[ -w "$PWD" ]]; then
    SCRIPTS_DIR="$PWD"
  else
    SCRIPTS_DIR="$PREFIX"
  fi
fi
mkdir -p "$SCRIPTS_DIR"
SCRIPTS_DIR="$(cd "$SCRIPTS_DIR" && pwd)"

echo "[3/3] Installing launcher & start/stop/restart helper scripts ..."
cat > "$BIN_DIR/gewu-webos-server" <<EOF
#!/usr/bin/env bash
set -euo pipefail

PREFIX="$PREFIX"
SCRIPTS_DIR="$SCRIPTS_DIR"
RUNTIME_DIR="\$PREFIX/runtime"
WS_DIR="\$PREFIX/workspace"
STATE_DIR="\$PREFIX/state"
PID_FILE="\$STATE_DIR/webos.pid"
URL_FILE="\$STATE_DIR/webos.url"
PORT_FILE="\$STATE_DIR/webos.port"
LOG_FILE="\$STATE_DIR/webos.log"
DEFAULT_PORT="$PORT"

PY_EXE="\$RUNTIME_DIR/python/bin/python3.12"
[[ -x "\$PY_EXE" ]] || PY_EXE="\$RUNTIME_DIR/python/bin/python3"

export PATH="\$RUNTIME_DIR/git/bin:\$RUNTIME_DIR/python/bin:/usr/local/bin:/usr/bin:/bin:\$HOME/.opencode/bin:\$HOME/.local/bin:\$HOME/.bun/bin:\${PATH:-}"
[[ -d "\$RUNTIME_DIR/git/libexec/git-core" ]] && export GIT_EXEC_PATH="\$RUNTIME_DIR/git/libexec/git-core"
[[ -d "\$RUNTIME_DIR/git/share/git-core/templates" ]] && export GIT_TEMPLATE_DIR="\$RUNTIME_DIR/git/share/git-core/templates"
export GIT_CONFIG_NOSYSTEM=1
export PYTHONNOUSERSITE=1
export PYTHONDONTWRITEBYTECODE=1
export PYTHONUTF8=1
export GEWU_WORKSPACE_ROOT="\$WS_DIR"
unset PYTHONPATH PYTHONHOME PYTHONSTARTUP PYTHONUSERBASE LD_PRELOAD LD_LIBRARY_PATH GEWU_ACTOR GEWU_BADGE

is_running() {
  [[ -f "\$PID_FILE" ]] || return 1
  local pid
  pid="\$(cat "\$PID_FILE" 2>/dev/null || true)"
  [[ -n "\$pid" ]] && kill -0 "\$pid" 2>/dev/null
}

detect_host_ip() {
  hostname -I 2>/dev/null | awk '{print \$1}' || echo "<server-ip>"
}

print_access_info() {
  local url="\$1"
  local title="\${2:-格物域 (GewuZone) 后台服务运行中}"
  local pid="\$(cat "\$PID_FILE" 2>/dev/null || echo "-")"
  local port
  port="\$(echo "\$url" | sed -n 's#.*127\.0\.0\.1:\([0-9]*\).*#\1#p')"
  [[ -n "\$port" ]] || port="\$(cat "\$PORT_FILE" 2>/dev/null || echo "\$DEFAULT_PORT")"
  local hip
  hip="\$(detect_host_ip)"
  echo ""
  echo "================================================================"
  echo "  [\${title}]（Linux 无桌面后台模式）"
  echo "----------------------------------------------------------------"
  echo "  运行状态 : RUNNING (PID: \${pid})"
  echo "  监听端口 : 127.0.0.1:\${port}"
  echo "  登录地址 : \${url}"
  echo "  数据目录 : \${WS_DIR}/volumes"
  echo "  日志文件 : \${LOG_FILE}"
  echo "----------------------------------------------------------------"
  echo "  本机浏览器访问方式（在 Mac / Windows 本地终端执行 SSH 转发）："
  echo "    ssh -N -L \${port}:127.0.0.1:\${port} \${USER:-user}@\${hip}"
  echo "  隧道建立后，在本机浏览器打开上方「登录地址」即可使用。"
  echo "----------------------------------------------------------------"
  echo "  快捷启停脚本（已内置端口 \${DEFAULT_PORT}，可直接修改脚本内 PORT）："
  echo "    后台启动 : bash \${SCRIPTS_DIR}/start_gewu.sh"
  echo "    停止服务 : bash \${SCRIPTS_DIR}/stop_gewu.sh"
  echo "    后台重启 : bash \${SCRIPTS_DIR}/restart_gewu.sh"
  echo "    查看状态 : \${PREFIX}/bin/gewu-webos-server status"
  echo "    实时日志 : \${PREFIX}/bin/gewu-webos-server logs"
  echo "================================================================"
}

cmd_start() {
  local port="\$DEFAULT_PORT"
  while [[ \$# -gt 0 ]]; do
    case "\$1" in
      --port) port="\$2"; shift 2 ;;
      --port=*) port="\${1#*=}"; shift ;;
      *) shift ;;
    esac
  done

  if is_running; then
    if [[ -f "\$URL_FILE" ]]; then
      print_access_info "\$(cat "\$URL_FILE")" "格物域 (GewuZone) 已在后台运行（无需重复启动）"
    else
      echo "[格物域] 服务已在后台运行（PID \$(cat "\$PID_FILE")）。"
    fi
    return 0
  fi

  mkdir -p "\$STATE_DIR"
  : > "\$LOG_FILE"
  rm -f "\$URL_FILE" "\$PORT_FILE"

  cd "\$WS_DIR"
  nohup "\$PY_EXE" -I -X utf8 -B "\$WS_DIR/gewu" web --desktop --port "\$port" --idle-sec 0 >>"\$LOG_FILE" 2>&1 </dev/null &
  local pid=\$!
  echo "\$pid" > "\$PID_FILE"

  local url=""
  for _ in \$(seq 1 120); do
    if ! kill -0 "\$pid" 2>/dev/null; then
      echo "[错误] 格物域后台进程异常退出，请查看日志（\$LOG_FILE）：" >&2
      cat "\$LOG_FILE" >&2
      rm -f "\$PID_FILE"
      return 1
    fi
    url="\$("\$PY_EXE" -I -c '
import json, sys
for line in open(sys.argv[1], encoding="utf-8", errors="replace"):
    s = line.strip()
    if s.startswith("{") and "\"listening\"" in s:
        try:
            o = json.loads(s)
            if o.get("event") == "listening" and o.get("url"):
                print(o["url"])
                break
        except Exception:
            pass
' "\$LOG_FILE" 2>/dev/null || true)"
    if [[ -n "\$url" ]]; then
      break
    fi
    sleep 0.25
  done

  if [[ -z "\$url" ]]; then
    echo "[错误] 等待 WebOS 启动握手超时，请查看日志（\$LOG_FILE）：" >&2
    cat "\$LOG_FILE" >&2
    return 1
  fi

  local actual_port
  actual_port="\$(echo "\$url" | sed -n 's#.*127\.0\.0\.1:\([0-9]*\).*#\1#p')"
  [[ -n "\$actual_port" ]] || actual_port="\$port"
  printf '%s\n' "\$actual_port" > "\$PORT_FILE"
  printf '%s\n' "\$url" > "\$URL_FILE"
  chmod 600 "\$URL_FILE" 2>/dev/null || true
  print_access_info "\$url" "格物域 (GewuZone) 后台启动成功"
}

cmd_run() {
  local port="\$DEFAULT_PORT"
  while [[ \$# -gt 0 ]]; do
    case "\$1" in
      --port) port="\$2"; shift 2 ;;
      --port=*) port="\${1#*=}"; shift ;;
      *) shift ;;
    esac
  done
  cd "\$WS_DIR"
  exec "\$PY_EXE" -I -X utf8 -B "\$WS_DIR/gewu" web --desktop --port "\$port" --idle-sec 0
}

cmd_stop() {
  local last_port
  last_port="\$(cat "\$PORT_FILE" 2>/dev/null || echo "\$DEFAULT_PORT")"
  if ! is_running; then
    rm -f "\$PID_FILE"
    echo "[格物域] 当前未检测到运行中的后台服务（默认端口: \${last_port}）。"
    echo "         如需启动请执行：bash \${SCRIPTS_DIR}/start_gewu.sh"
    return 0
  fi
  local pid
  pid="\$(cat "\$PID_FILE")"
  kill "\$pid" 2>/dev/null || true
  for _ in \$(seq 1 40); do
    kill -0 "\$pid" 2>/dev/null || break
    sleep 0.2
  done
  kill -9 "\$pid" 2>/dev/null || true
  rm -f "\$PID_FILE"
  echo "================================================================"
  echo "  [格物域 (GewuZone) 后台服务已停止]"
  echo "----------------------------------------------------------------"
  echo "  原进程 PID : \${pid}"
  echo "  原监听端口 : \${last_port}"
  echo "  重新启动   : bash \${SCRIPTS_DIR}/start_gewu.sh"
  echo "================================================================"
}

cmd_status() {
  if is_running; then
    echo "Status: RUNNING (PID \$(cat "\$PID_FILE"))"
    [[ -f "\$URL_FILE" ]] && print_access_info "\$(cat "\$URL_FILE")" "格物域 (GewuZone) 运行状态"
  else
    echo "Status: STOPPED"
    echo "[格物域] 当前未运行。启动请执行：bash \${SCRIPTS_DIR}/start_gewu.sh"
    return 1
  fi
}

cmd_logs() {
  if [[ -f "\$LOG_FILE" ]]; then
    tail -n 100 -f "\$LOG_FILE"
  else
    echo "[格物域] 暂无日志文件：\$LOG_FILE"
  fi
}

SUB="\${1:-status}"
shift || true
case "\$SUB" in
  start)   cmd_start "\$@" ;;
  run)     cmd_run "\$@" ;;
  stop)    cmd_stop ;;
  restart) cmd_stop; cmd_start "\$@" ;;
  status)  cmd_status ;;
  logs)    cmd_logs ;;
  *)
    echo "Usage: gewu-webos-server {start|run|stop|restart|status|logs} [--port <port>]" >&2
    exit 2 ;;
esac
EOF
chmod 0755 "$BIN_DIR/gewu-webos-server"

cat > "$BIN_DIR/start_gewu.sh" <<EOF
#!/usr/bin/env bash
set -euo pipefail

# ================================================================
# 格物域 (GewuZone) 无桌面版 · 后台启动脚本
# 修改下方 PORT 可更改默认监听端口；也可通过 --port <端口> 临时覆盖
# 用法：bash start_gewu.sh [--port ${PORT}]
# ================================================================
PORT="\${GEWU_PORT:-${PORT}}"
PREFIX="${PREFIX}"
SERVER_BIN="\$PREFIX/bin/gewu-webos-server"

while [[ \$# -gt 0 ]]; do
  case "\$1" in
    --port) PORT="\$2"; shift 2 ;;
    --port=*) PORT="\${1#*=}"; shift ;;
    -h|--help)
      echo "用法：bash \$0 [--port <端口号>]（当前默认端口：\${PORT}）"
      exit 0 ;;
    *)
      echo "[提示] 忽略未知参数：\$1" >&2
      shift ;;
  esac
done

if [[ ! -x "\$SERVER_BIN" ]]; then
  SCRIPT_HOME="\$(cd "\$(dirname "\$0")" && pwd)"
  INSTALLER="\$(find "\$SCRIPT_HOME" -maxdepth 1 -type f -name 'GewuZone_*_linux_*.sh' | head -n 1 || true)"
  if [[ -n "\$INSTALLER" ]]; then
    echo ">>> [格物域] 首次运行，正在通过 \$(basename "\$INSTALLER") 自动安装并在端口 \${PORT} 后台启动..."
    exec bash "\$INSTALLER" --prefix "\$PREFIX" --scripts-dir "\$SCRIPT_HOME" --port "\$PORT"
  fi
  echo "[错误] 未找到已安装的格物域服务程序：\$SERVER_BIN" >&2
  echo "       请先执行安装包：bash GewuZone_${GEWU_VERSION}_linux_${EXPECTED_ARCH}.sh --port \${PORT}" >&2
  exit 1
fi

echo ">>> [格物域] 正在后台启动服务（端口: \${PORT}，安装目录: \${PREFIX}）..."
exec "\$SERVER_BIN" start --port "\$PORT"
EOF
chmod 0755 "$BIN_DIR/start_gewu.sh"

cat > "$BIN_DIR/stop_gewu.sh" <<EOF
#!/usr/bin/env bash
set -euo pipefail

# ================================================================
# 格物域 (GewuZone) 无桌面版 · 停止后台服务脚本
# 用法：bash stop_gewu.sh
# ================================================================
PORT="\${GEWU_PORT:-${PORT}}"
PREFIX="${PREFIX}"
SERVER_BIN="\$PREFIX/bin/gewu-webos-server"

if [[ ! -x "\$SERVER_BIN" ]]; then
  echo "[提示] 未检测到已安装的格物域服务程序（\$SERVER_BIN），无需停止。"
  exit 0
fi

echo ">>> [格物域] 正在停止后台服务（配置端口: \${PORT}）..."
exec "\$SERVER_BIN" stop
EOF
chmod 0755 "$BIN_DIR/stop_gewu.sh"

cat > "$BIN_DIR/restart_gewu.sh" <<EOF
#!/usr/bin/env bash
set -euo pipefail

# ================================================================
# 格物域 (GewuZone) 无桌面版 · 后台重启脚本
# 修改下方 PORT 可更改默认监听端口；也可通过 --port <端口> 临时覆盖
# 用法：bash restart_gewu.sh [--port ${PORT}]
# ================================================================
PORT="\${GEWU_PORT:-${PORT}}"
PREFIX="${PREFIX}"
SERVER_BIN="\$PREFIX/bin/gewu-webos-server"

while [[ \$# -gt 0 ]]; do
  case "\$1" in
    --port) PORT="\$2"; shift 2 ;;
    --port=*) PORT="\${1#*=}"; shift ;;
    -h|--help)
      echo "用法：bash \$0 [--port <端口号>]（当前默认端口：\${PORT}）"
      exit 0 ;;
    *)
      echo "[提示] 忽略未知参数：\$1" >&2
      shift ;;
  esac
done

if [[ ! -x "\$SERVER_BIN" ]]; then
  echo "[错误] 未找到已安装的格物域服务程序：\$SERVER_BIN" >&2
  echo "       请先执行安装包：bash GewuZone_${GEWU_VERSION}_linux_${EXPECTED_ARCH}.sh --port \${PORT}" >&2
  exit 1
fi

echo ">>> [格物域] 正在后台重启服务（端口: \${PORT}，安装目录: \${PREFIX}）..."
exec "\$SERVER_BIN" restart --port "\$PORT"
EOF
chmod 0755 "$BIN_DIR/restart_gewu.sh"

if [[ "$SCRIPTS_DIR" != "$BIN_DIR" ]]; then
  for helper in start_gewu.sh stop_gewu.sh restart_gewu.sh; do
    cp -f "$BIN_DIR/$helper" "$SCRIPTS_DIR/$helper"
    chmod 0755 "$SCRIPTS_DIR/$helper"
  done
fi

if mkdir -p "$HOME/.local/bin" 2>/dev/null; then
  for bin_name in gewu-webos-server start_gewu.sh stop_gewu.sh restart_gewu.sh; do
    ln -sf "$BIN_DIR/$bin_name" "$HOME/.local/bin/$bin_name" 2>/dev/null || true
  done
fi

echo "      已生成快捷启停脚本到：$SCRIPTS_DIR/{start_gewu.sh,stop_gewu.sh,restart_gewu.sh}"

case "$MODE" in
  install-only)
    echo "================================================================"
    echo "  [格物域 (GewuZone) v${GEWU_VERSION} (${EXPECTED_ARCH}) 安装完成]"
    echo "----------------------------------------------------------------"
    echo "  安装目录 : $PREFIX"
    echo "  默认端口 : $PORT"
    echo "  后台启动 : bash $SCRIPTS_DIR/start_gewu.sh"
    echo "  停止服务 : bash $SCRIPTS_DIR/stop_gewu.sh"
    echo "  后台重启 : bash $SCRIPTS_DIR/restart_gewu.sh"
    echo "================================================================"
    ;;
  run)
    exec "$BIN_DIR/gewu-webos-server" run --port "$PORT"
    ;;
  start)
    "$BIN_DIR/gewu-webos-server" start --port "$PORT"
    ;;
esac
exit 0
__GEWU_ARCHIVE_BELOW__
'''


def build_bundle(proj_root: Path, arch: str, version: str, out_path: Path) -> None:
    res_dir = proj_root / "src-tauri" / "resources"
    required = [
        res_dir / "python",
        res_dir / "git",
        res_dir / "workspace.zip",
        res_dir / "workspace-stamp.json",
    ]
    for item in required:
        if not item.exists():
            raise SystemExit(f"Missing required resource for headless Linux bundle: {item}")

    header = (
        SH_TEMPLATE
        .replace("__VERSION__", version)
        .replace("__ARCH__", arch)
    ).encode("utf-8")

    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_tar = out_path.with_suffix(".tar.gz.tmp")
    try:
        with tarfile.open(tmp_tar, "w:gz", compresslevel=6) as tf:
            for item in required:
                tf.add(item, arcname=item.name)

        tmp_sh = out_path.with_suffix(".sh.tmp")
        with tmp_sh.open("wb") as dst, tmp_tar.open("rb") as src:
            dst.write(header)
            while True:
                chunk = src.read(1024 * 1024)
                if not chunk:
                    break
                dst.write(chunk)
        os.chmod(tmp_sh, stat.S_IRWXU | stat.S_IRGRP | stat.S_IXGRP | stat.S_IROTH | stat.S_IXOTH)
        os.replace(tmp_sh, out_path)
    finally:
        tmp_tar.unlink(missing_ok=True)

    size_mb = out_path.stat().st_size / (1024 * 1024)
    print(f"[headless-sh] Built {out_path} ({size_mb:.2f} MiB)")


def main() -> int:
    parser = argparse.ArgumentParser(description="Build self-extracting headless Linux .sh WebOS bundle.")
    parser.add_argument("--arch", required=True, choices=["x64", "amd64", "arm64"])
    parser.add_argument("--version", default="")
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    norm_arch = "x64" if args.arch == "amd64" else args.arch

    proj_root = Path(__file__).resolve().parents[1]
    ver = args.version.strip()
    if not ver:
        ver = str(json.loads((proj_root / "package.json").read_text("utf-8"))["version"])

    build_bundle(proj_root, norm_arch, ver, Path(args.output))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

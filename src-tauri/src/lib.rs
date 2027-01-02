use serde::Deserialize;
use std::ffi::OsString;
use std::fs::{self, File};
use std::io::{self, BufRead, BufReader};
use std::net::{SocketAddr, TcpStream};
#[cfg(target_os = "windows")]
use std::os::windows::process::CommandExt;
use std::path::{Path, PathBuf};
use std::process::{Child, ChildStdin, Command, Stdio};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{mpsc, Arc, Mutex};
use std::time::{Duration, SystemTime, UNIX_EPOCH};
use tauri::menu::{Menu, MenuItem};
use tauri::tray::{MouseButton, MouseButtonState, TrayIconBuilder, TrayIconEvent};
use tauri::webview::PageLoadEvent;
use tauri::{Manager, RunEvent, Url, WebviewUrl, WebviewWindowBuilder, WindowEvent};
use zip::ZipArchive;

#[cfg(target_os = "windows")]
const CREATE_NO_WINDOW: u32 = 0x0800_0000;

#[derive(Deserialize)]
struct Handshake {
    event: String,
    url: String,
    #[serde(default)]
    token: String,
}

#[derive(Deserialize)]
struct WorkspaceStamp {
    workspace_sha16: String,
}

#[derive(Deserialize, Default)]
struct VolumesCfg {
    #[serde(default)]
    volumes_dir: String,
}

fn has_external_volumes_cfg(ws_root: &Path) -> bool {
    let p = ws_root.join(".runtime/volumes-config.json");
    if let Ok(txt) = fs::read_to_string(&p) {
        if let Ok(cfg) = serde_json::from_str::<VolumesCfg>(&txt) {
            let v = cfg.volumes_dir.trim();
            return !v.is_empty() && v != "volumes" && v != "./volumes";
        }
    }
    false
}

#[derive(Deserialize, Default)]
struct OpencodeBridgeCfg {
    #[serde(default)]
    host: String,
    #[serde(default)]
    port: u16,
    #[serde(default)]
    password: String,
}

struct BackendState {
    child: Mutex<Option<Child>>,
    stdin: Mutex<Option<ChildStdin>>,
    opencode_child: Mutex<Option<Child>>,
    quitting: AtomicBool,
}

impl BackendState {
    fn shutdown(&self) {
        if let Ok(mut guard) = self.stdin.lock() {
            let _ = guard.take();
        }
        if let Ok(mut guard) = self.child.lock() {
            if let Some(mut child) = guard.take() {
                for _ in 0..25 {
                    if let Ok(Some(_)) = child.try_wait() {
                        break;
                    }
                    std::thread::sleep(Duration::from_millis(80));
                }
                let _ = child.kill();
                let _ = child.wait();
            }
        }
        if let Ok(mut guard) = self.opencode_child.lock() {
            if let Some(mut child) = guard.take() {
                #[cfg(unix)]
                {
                    let _ = Command::new("/bin/kill")
                        .args(["-TERM", &child.id().to_string()])
                        .stdin(Stdio::null())
                        .stdout(Stdio::null())
                        .stderr(Stdio::null())
                        .status();
                    for _ in 0..20 {
                        if let Ok(Some(_)) = child.try_wait() {
                            break;
                        }
                        std::thread::sleep(Duration::from_millis(80));
                    }
                }
                let _ = child.kill();
                let _ = child.wait();
            }
        }
    }
}

struct RuntimePaths {
    python_exe: PathBuf,
    python_bin: PathBuf,
    git_dir: PathBuf,
    ws_root: PathBuf,
}

fn strip_win_verbatim(p: PathBuf) -> PathBuf {
    #[cfg(target_os = "windows")]
    {
        if let Some(s) = p.to_str() {
            if let Some(rest) = s.strip_prefix(r"\\?\UNC\") {
                return PathBuf::from(format!(r"\\{rest}"));
            }
            if let Some(rest) = s.strip_prefix(r"\\?\") {
                return PathBuf::from(rest);
            }
        }
    }
    p
}

fn find_resource(res_dir: &Path, rel: &str) -> Option<PathBuf> {
    let candidates = [res_dir.join("resources").join(rel), res_dir.join(rel)];
    candidates
        .into_iter()
        .find(|p| p.exists())
        .map(strip_win_verbatim)
}

fn read_stamp(path: &Path) -> Option<String> {
    let txt = fs::read_to_string(path).ok()?;
    let parsed: WorkspaceStamp = serde_json::from_str(&txt).ok()?;
    Some(parsed.workspace_sha16)
}

fn tcp_alive(port: u16) -> bool {
    let addr = SocketAddr::from(([127, 0, 0, 1], port));
    TcpStream::connect_timeout(&addr, Duration::from_millis(200)).is_ok()
}

fn find_opencode_binary(res_dir: &Path) -> Option<PathBuf> {
    #[cfg(target_os = "windows")]
    let bundled_rel = "opencode/opencode.exe";
    #[cfg(not(target_os = "windows"))]
    let bundled_rel = "opencode/opencode";

    if let Some(bundled) = find_resource(res_dir, bundled_rel) {
        if bundled.is_file() {
            return Some(bundled);
        }
    }

    let mut candidates: Vec<PathBuf> = Vec::new();
    #[cfg(target_os = "windows")]
    {
        if let Ok(home) = std::env::var("USERPROFILE") {
            let h = PathBuf::from(home);
            candidates.push(h.join(".opencode\\bin\\opencode.exe"));
            candidates.push(h.join(".local\\bin\\opencode.exe"));
            candidates.push(h.join(".bun\\bin\\opencode.exe"));
        }
        if let Ok(appdata) = std::env::var("APPDATA") {
            let a = PathBuf::from(appdata);
            candidates.push(a.join("npm\\opencode.cmd"));
            candidates.push(a.join("npm\\opencode.exe"));
        }
        if let Ok(path_env) = std::env::var("PATH") {
            for dir in std::env::split_paths(&path_env) {
                candidates.push(dir.join("opencode.exe"));
                candidates.push(dir.join("opencode.cmd"));
            }
        }
    }
    #[cfg(not(target_os = "windows"))]
    {
        candidates.push(PathBuf::from("/opt/homebrew/bin/opencode"));
        candidates.push(PathBuf::from("/usr/local/bin/opencode"));
        if let Ok(home) = std::env::var("HOME") {
            let h = PathBuf::from(home);
            candidates.push(h.join(".opencode/bin/opencode"));
            candidates.push(h.join(".local/bin/opencode"));
            candidates.push(h.join(".bun/bin/opencode"));
        }
        if let Ok(path_env) = std::env::var("PATH") {
            for dir in std::env::split_paths(&path_env) {
                candidates.push(dir.join("opencode"));
            }
        }
    }
    candidates.into_iter().find(|p| p.is_file())
}

fn resolve_git_env(git_dir: &Path) -> (Vec<PathBuf>, Option<PathBuf>, Option<PathBuf>) {
    let mut bins: Vec<PathBuf> = Vec::new();
    #[cfg(target_os = "windows")]
    {
        for sub in ["cmd", "mingw64/bin", "clangarm64/bin", "usr/bin", "bin"] {
            let p = git_dir.join(sub);
            if p.is_dir() {
                bins.push(p);
            }
        }
    }
    #[cfg(not(target_os = "windows"))]
    {
        let p = git_dir.join("bin");
        if p.is_dir() {
            bins.push(p);
        }
    }

    let exec_path = [
        "mingw64/libexec/git-core",
        "clangarm64/libexec/git-core",
        "libexec/git-core",
    ]
    .into_iter()
    .map(|sub| git_dir.join(sub))
    .find(|p| p.is_dir());

    let template_dir = [
        "mingw64/share/git-core/templates",
        "clangarm64/share/git-core/templates",
        "share/git-core/templates",
    ]
    .into_iter()
    .map(|sub| git_dir.join(sub))
    .find(|p| p.is_dir());

    (bins, exec_path, template_dir)
}

fn build_isolated_path(paths: &RuntimePaths, git_bins: &[PathBuf]) -> OsString {
    let mut parts: Vec<PathBuf> = Vec::new();
    for gb in git_bins {
        parts.push(gb.clone());
    }
    parts.push(paths.python_bin.clone());

    #[cfg(target_os = "windows")]
    {
        let sys_root = std::env::var("SystemRoot").unwrap_or_else(|_| r"C:\Windows".to_string());
        let sr = PathBuf::from(&sys_root);
        parts.push(sr.join("System32"));
        parts.push(sr.clone());
        parts.push(sr.join(r"System32\Wbem"));
        parts.push(sr.join(r"System32\WindowsPowerShell\v1.0"));
        if let Ok(home) = std::env::var("USERPROFILE") {
            let h = PathBuf::from(home);
            parts.push(h.join(r".opencode\bin"));
            parts.push(h.join(r".local\bin"));
            parts.push(h.join(r".bun\bin"));
        }
        if let Ok(appdata) = std::env::var("APPDATA") {
            parts.push(PathBuf::from(appdata).join("npm"));
        }
        if let Some(host_path) = std::env::var_os("PATH") {
            for dir in std::env::split_paths(&host_path) {
                if !parts.iter().any(|p| p == &dir) {
                    parts.push(dir);
                }
            }
        }
    }
    #[cfg(not(target_os = "windows"))]
    {
        for p in [
            "/usr/bin",
            "/bin",
            "/usr/sbin",
            "/sbin",
            "/opt/homebrew/bin",
            "/usr/local/bin",
        ] {
            parts.push(PathBuf::from(p));
        }
        if let Ok(home) = std::env::var("HOME") {
            let h = PathBuf::from(home);
            parts.push(h.join(".opencode/bin"));
            parts.push(h.join(".local/bin"));
            parts.push(h.join(".bun/bin"));
        }
    }

    std::env::join_paths(parts).unwrap_or_else(|_| OsString::new())
}

fn generate_ephemeral_password() -> String {
    let nanos = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_nanos())
        .unwrap_or(0);
    let pid = std::process::id() as u128;
    let mut buf = [0u8; 24];
    if let Ok(mut f) = File::open("/dev/urandom") {
        let _ = io::Read::read_exact(&mut f, &mut buf);
    } else {
        for (i, b) in buf.iter_mut().enumerate() {
            *b = ((nanos.wrapping_shr((i % 8) as u32) ^ pid) & 0xff) as u8;
        }
    }
    let mut hex = String::with_capacity(48);
    for b in buf {
        hex.push_str(&format!("{b:02x}"));
    }
    hex
}

fn load_opencode_bridge_cfg(ws_root: &Path) -> OpencodeBridgeCfg {
    let p = ws_root.join(".runtime/opencode-bridge.json");
    if let Ok(txt) = fs::read_to_string(&p) {
        if let Ok(cfg) = serde_json::from_str::<OpencodeBridgeCfg>(&txt) {
            return cfg;
        }
    }
    OpencodeBridgeCfg::default()
}

fn opencode_health_ok(port: u16, pw: &str) -> bool {
    let addr = SocketAddr::from(([127, 0, 0, 1], port));
    let Ok(mut stream) = TcpStream::connect_timeout(&addr, Duration::from_millis(300)) else {
        return false;
    };
    let _ = stream.set_read_timeout(Some(Duration::from_millis(500)));
    let _ = stream.set_write_timeout(Some(Duration::from_millis(500)));
    let mut req = format!(
        "GET /api/info HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nAccept: application/json\r\nConnection: close\r\n"
    );
    if !pw.is_empty() {
        let raw = format!("opencode:{pw}");
        let b64 = base64_encode(raw.as_bytes());
        req.push_str(&format!("Authorization: Basic {b64}\r\n"));
    }
    req.push_str("\r\n");
    if io::Write::write_all(&mut stream, req.as_bytes()).is_err() {
        return false;
    }
    let mut resp = [0u8; 512];
    let Ok(n) = io::Read::read(&mut stream, &mut resp) else {
        return false;
    };
    let head = String::from_utf8_lossy(&resp[..n]);
    let status_ok = head.starts_with("HTTP/1.1 200") || head.starts_with("HTTP/1.0 200");
    status_ok && head.to_ascii_lowercase().contains("application/json")
}

fn base64_encode(input: &[u8]) -> String {
    const TBL: &[u8; 64] = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    let mut out = String::with_capacity((input.len() + 2) / 3 * 4);
    for chunk in input.chunks(3) {
        let b0 = chunk[0] as u32;
        let b1 = if chunk.len() > 1 { chunk[1] as u32 } else { 0 };
        let b2 = if chunk.len() > 2 { chunk[2] as u32 } else { 0 };
        let n = (b0 << 16) | (b1 << 8) | b2;
        out.push(TBL[((n >> 18) & 63) as usize] as char);
        out.push(TBL[((n >> 12) & 63) as usize] as char);
        out.push(if chunk.len() > 1 { TBL[((n >> 6) & 63) as usize] as char } else { '=' });
        out.push(if chunk.len() > 2 { TBL[(n & 63) as usize] as char } else { '=' });
    }
    out
}

fn find_free_local_port(start: u16) -> Option<u16> {
    for p in start..start.saturating_add(30) {
        if std::net::TcpListener::bind(("127.0.0.1", p)).is_ok() {
            return Some(p);
        }
    }
    std::net::TcpListener::bind(("127.0.0.1", 0))
        .ok()
        .and_then(|l| l.local_addr().ok().map(|a| a.port()))
}

fn maybe_start_managed_opencode(
    app: &tauri::App,
    res_dir: &Path,
    paths: &RuntimePaths,
    isolated_path: &OsString,
    git_exec_path: Option<&Path>,
    git_template_dir: Option<&Path>,
) -> Option<(u16, String)> {
    let cfg = load_opencode_bridge_cfg(&paths.ws_root);
    let host = cfg.host.trim().to_ascii_lowercase();
    if !host.is_empty() && host != "127.0.0.1" && host != "localhost" {
        return None;
    }
    let configured_port = if cfg.port > 0 { cfg.port } else { 18771 };
    let env_pw = std::env::var("GEWU_OPENCODE_PASSWORD")
        .or_else(|_| std::env::var("OPENCODE_SERVER_PASSWORD"))
        .ok()
        .map(|s| s.trim().to_string())
        .filter(|s| !s.is_empty());
    let reuse_pw = if !cfg.password.trim().is_empty() {
        cfg.password.trim().to_string()
    } else {
        env_pw.clone().unwrap_or_default()
    };

    // Fast non-blocking check: if OpenCode is already listening and healthy, reuse immediately.
    if tcp_alive(configured_port) {
        if opencode_health_ok(configured_port, &reuse_pw) {
            return Some((configured_port, reuse_pw));
        }
    }

    let oc_bin = find_opencode_binary(res_dir)?;
    let port = if tcp_alive(configured_port) {
        find_free_local_port(configured_port.saturating_add(1))?
    } else {
        configured_port
    };
    let pw = if !reuse_pw.is_empty() {
        reuse_pw
    } else {
        generate_ephemeral_password()
    };

    // Spawn OpenCode asynchronously on a background thread so a slow/broken/hung OpenCode NEVER blocks WebOS launch.
    let app_handle = app.handle().clone();
    let ws_root_bg = paths.ws_root.clone();
    let git_exec_bg = git_exec_path.map(|p| p.to_path_buf());
    let git_tpl_bg = git_template_dir.map(|p| p.to_path_buf());
    let iso_path_bg = isolated_path.clone();
    let pw_bg = pw.clone();
    std::thread::spawn(move || {
        let mut cmd = Command::new(&oc_bin);
        cmd.current_dir(&ws_root_bg)
            .args(["serve", "--hostname", "127.0.0.1", "--port", &port.to_string()])
            .env("PATH", &iso_path_bg)
            .env("GIT_CONFIG_NOSYSTEM", "1")
            .env("OPENCODE_SERVER_PASSWORD", &pw_bg)
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .stderr(Stdio::null());
        if let Some(ref exec_p) = git_exec_bg {
            cmd.env("GIT_EXEC_PATH", exec_p);
        }
        if let Some(ref tpl_p) = git_tpl_bg {
            cmd.env("GIT_TEMPLATE_DIR", tpl_p);
        }
        #[cfg(target_os = "windows")]
        cmd.creation_flags(CREATE_NO_WINDOW);

        if let Ok(child) = cmd.spawn() {
            let state = app_handle.state::<BackendState>();
            *state.opencode_child.lock().unwrap_or_else(|e| e.into_inner()) = Some(child);
        }
    });

    Some((port, pw))
}

fn extract_workspace_zip(zip_path: &Path, ws_dst: &Path) -> Result<(), String> {
    let file = File::open(zip_path).map_err(|e| format!("open workspace.zip failed: {e}"))?;
    let mut archive =
        ZipArchive::new(file).map_err(|e| format!("read workspace.zip failed: {e}"))?;

    // Validate all archive paths up front before mutating existing installation.
    for idx in 0..archive.len() {
        let entry = archive
            .by_index(idx)
            .map_err(|e| format!("zip entry #{idx} error: {e}"))?;
        if entry.enclosed_name().is_none() {
            return Err(format!("unsafe path in workspace.zip: {}", entry.name()));
        }
    }

    fs::create_dir_all(ws_dst).map_err(|e| format!("create workspace dir failed: {e}"))?;

    // Preserve user data volumes and runtime state across upgrades; clean program assets.
    if let Ok(entries) = fs::read_dir(ws_dst) {
        for entry in entries.flatten() {
            let name = entry.file_name();
            let name_s = name.to_string_lossy();
            if name_s == "volumes" || name_s == ".runtime" {
                continue;
            }
            let p = entry.path();
            if p.is_dir() {
                let _ = fs::remove_dir_all(&p);
            } else {
                let _ = fs::remove_file(&p);
            }
        }
    }

    for idx in 0..archive.len() {
        let mut entry = archive
            .by_index(idx)
            .map_err(|e| format!("zip entry #{idx} error: {e}"))?;
        let Some(rel_path) = entry.enclosed_name().map(|p| p.to_path_buf()) else {
            return Err(format!("unsafe path in workspace.zip: {}", entry.name()));
        };
        // Never overwrite preserved user volumes or .runtime config from archive.
        if let Some(first_comp) = rel_path.components().next() {
            let first_s = first_comp.as_os_str().to_string_lossy();
            if first_s == "volumes" || first_s == ".runtime" {
                continue;
            }
        }
        let out_path = ws_dst.join(rel_path);
        if entry.is_dir() {
            fs::create_dir_all(&out_path)
                .map_err(|e| format!("mkdir {} failed: {e}", out_path.display()))?;
        } else {
            if let Some(parent) = out_path.parent() {
                fs::create_dir_all(parent)
                    .map_err(|e| format!("mkdir {} failed: {e}", parent.display()))?;
            }
            let mut out_f = File::create(&out_path)
                .map_err(|e| format!("create {} failed: {e}", out_path.display()))?;
            io::copy(&mut entry, &mut out_f)
                .map_err(|e| format!("extract {} failed: {e}", out_path.display()))?;
            #[cfg(unix)]
            {
                use std::os::unix::fs::PermissionsExt;
                if let Some(mode) = entry.unix_mode() {
                    let perm_bits = if (mode & 0o111) != 0 { 0o755 } else { 0o644 };
                    let _ = fs::set_permissions(&out_path, fs::Permissions::from_mode(perm_bits));
                }
            }
        }
    }

    // Ensure standard domain volume directories exist when using default internal volumes.
    let vol_root = ws_dst.join("volumes");
    fs::create_dir_all(&vol_root).map_err(|e| format!("create volumes dir failed: {e}"))?;
    if !has_external_volumes_cfg(ws_dst) {
        for dom_vol in [
            "GewuResearch-data",
            "GewuAudit-data",
            "GewuForge-data",
            "GewuProduct-data",
            "GewuTicket-data",
            "GewuCompile-data",
        ] {
            let _ = fs::create_dir_all(vol_root.join(dom_vol));
        }
    }
    Ok(())
}

fn ensure_workspace_ready(res_dir: &Path, ws_dst: &Path) -> Result<(), String> {
    let zip_path = find_resource(res_dir, "workspace.zip")
        .ok_or_else(|| format!("missing bundled workspace.zip under {}", res_dir.display()))?;
    let stamp_src = find_resource(res_dir, "workspace-stamp.json").ok_or_else(|| {
        format!(
            "missing bundled workspace-stamp.json under {}",
            res_dir.display()
        )
    })?;
    let target_sha = read_stamp(&stamp_src).ok_or("invalid bundled workspace-stamp.json")?;
    let local_stamp = ws_dst.join(".tauri-workspace-stamp.json");
    let current_sha = read_stamp(&local_stamp);

    let hot_upgraded = ws_dst
        .join(".runtime/update-service/hot-upgraded.json")
        .is_file();
    let needs_extract = !ws_dst.join("gewu").is_file()
        || (!hot_upgraded && current_sha.as_deref() != Some(target_sha.as_str()));
    if needs_extract {
        extract_workspace_zip(&zip_path, ws_dst)?;
        fs::copy(&stamp_src, &local_stamp)
            .map_err(|e| format!("write workspace stamp failed: {e}"))?;
    }
    Ok(())
}

fn resolve_runtime_paths(app: &tauri::App) -> Result<(PathBuf, RuntimePaths), String> {
    let res_dir = strip_win_verbatim(if cfg!(debug_assertions) {
        PathBuf::from(env!("CARGO_MANIFEST_DIR"))
    } else {
        app.path().resource_dir().map_err(|e| e.to_string())?
    });

    let py_dir = find_resource(&res_dir, "python")
        .ok_or_else(|| format!("missing bundled python under {}", res_dir.display()))?;
    let git_dir = find_resource(&res_dir, "git")
        .ok_or_else(|| format!("missing bundled git under {}", res_dir.display()))?;

    #[cfg(target_os = "windows")]
    let (python_bin, python_exe) = if py_dir.join("python.exe").is_file() {
        (py_dir.clone(), py_dir.join("python.exe"))
    } else {
        (py_dir.join("bin"), py_dir.join("bin/python.exe"))
    };
    #[cfg(not(target_os = "windows"))]
    let (python_bin, python_exe) = {
        let bin = py_dir.join("bin");
        let exe = if bin.join("python3.12").is_file() {
            bin.join("python3.12")
        } else {
            bin.join("python3")
        };
        (bin, exe)
    };

    if !python_exe.is_file() {
        return Err(format!(
            "bundled python executable not found: {}",
            python_exe.display()
        ));
    }

    let ws_root = strip_win_verbatim(if let Ok(explicit_ws) = std::env::var("GEWU_APP_WORKSPACE") {
        let p = PathBuf::from(explicit_ws);
        if p.join("gewu").is_file() {
            p
        } else {
            return Err(format!("GEWU_APP_WORKSPACE missing gewu: {}", p.display()));
        }
    } else if cfg!(debug_assertions) {
        PathBuf::from(env!("CARGO_MANIFEST_DIR"))
            .join("../../app-01")
            .canonicalize()
            .map_err(|e| format!("cannot locate sibling ../app-01 in dev mode: {e}"))?
    } else {
        let app_data = strip_win_verbatim(match std::env::var("GEWU_APP_DATA_DIR") {
            Ok(v) if !v.trim().is_empty() => PathBuf::from(v),
            _ => app.path().app_data_dir().map_err(|e| e.to_string())?,
        });
        let ws_dst = app_data.join("workspace");
        ensure_workspace_ready(&res_dir, &ws_dst)?;
        ws_dst
    });

    Ok((
        res_dir,
        RuntimePaths {
            python_exe,
            python_bin,
            git_dir,
            ws_root,
        },
    ))
}

fn spawn_backend(app: &tauri::App) -> Result<Handshake, String> {
    let (res_dir, paths) = resolve_runtime_paths(app)?;
    let gewu_script = paths.ws_root.join("gewu");
    let (git_bins, git_exec_path, git_template_dir) = resolve_git_env(&paths.git_dir);

    // Put isolated bundled git & python FIRST so they always win, while keeping host tool paths
    // at the tail so OpenCode / Codex CLIs remain discoverable.
    let isolated_path = build_isolated_path(&paths, &git_bins);

    let managed_oc = maybe_start_managed_opencode(
        app,
        &res_dir,
        &paths,
        &isolated_path,
        git_exec_path.as_deref(),
        git_template_dir.as_deref(),
    );

    let mut cmd = Command::new(&paths.python_exe);
    cmd.current_dir(&paths.ws_root)
        .args([
            "-I",
            "-X",
            "utf8",
            "-B",
            gewu_script.to_str().ok_or("invalid gewu path")?,
            "web",
            "--desktop",
            "--port",
            "0",
            "--idle-sec",
            "0",
            "--exit-on-stdin-eof",
        ])
        .env("PATH", &isolated_path)
        .env("GIT_CONFIG_NOSYSTEM", "1")
        .env("PYTHONNOUSERSITE", "1")
        .env("PYTHONDONTWRITEBYTECODE", "1")
        .env("PYTHONUTF8", "1")
        .env("GEWU_WORKSPACE_ROOT", &paths.ws_root)
        .env_remove("PYTHONPATH")
        .env_remove("PYTHONHOME")
        .env_remove("PYTHONSTARTUP")
        .env_remove("PYTHONUSERBASE")
        .env_remove("LD_PRELOAD")
        .env_remove("LD_LIBRARY_PATH")
        .env_remove("DYLD_LIBRARY_PATH")
        .env_remove("GEWU_ACTOR")
        .env_remove("GEWU_BADGE")
        .env_remove("OPENCODE_SESSION_ID")
        .env_remove("CLAUDE_SESSION_ID")
        .env_remove("CODEX_THREAD_ID")
        .env_remove("CURSOR_TRACE_ID")
        .env_remove("ANTIGRAVITY_SESSION_ID")
        .env_remove("WINDSURF_SESSION_ID")
        .env_remove("TRAE_SESSION_ID")
        .env_remove("GEWU_SESSION_ID")
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());

    if let Some(ref exec_p) = git_exec_path {
        cmd.env("GIT_EXEC_PATH", exec_p);
    }
    if let Some(ref tpl_p) = git_template_dir {
        cmd.env("GIT_TEMPLATE_DIR", tpl_p);
    }
    #[cfg(target_os = "windows")]
    cmd.creation_flags(CREATE_NO_WINDOW);

    if let Some((oc_port, oc_pw)) = managed_oc {
        cmd.env("GEWU_OPENCODE_HOST", "127.0.0.1")
            .env("GEWU_OPENCODE_PORT", oc_port.to_string());
        if !oc_pw.is_empty() {
            cmd.env("GEWU_OPENCODE_PASSWORD", oc_pw);
        }
    }

    let mut child = cmd
        .spawn()
        .map_err(|e| format!("failed to launch bundled gewu web backend: {e}"))?;
    let stdin = child.stdin.take();
    let stdout = child.stdout.take();
    let stderr = child.stderr.take().ok_or("backend stderr pipe missing")?;

    let state = app.state::<BackendState>();
    *state.stdin.lock().unwrap_or_else(|e| e.into_inner()) = stdin;
    *state.child.lock().unwrap_or_else(|e| e.into_inner()) = Some(child);

    let stdout_logs: Arc<Mutex<Vec<String>>> = Arc::new(Mutex::new(Vec::new()));
    if let Some(out_pipe) = stdout {
        let out_logs_bg = Arc::clone(&stdout_logs);
        std::thread::spawn(move || {
            let reader = BufReader::new(out_pipe);
            for line in reader.lines().map_while(Result::ok) {
                if let Ok(mut buf) = out_logs_bg.lock() {
                    if buf.len() < 40 {
                        buf.push(line);
                    }
                }
            }
        });
    }

    let (tx, rx) = mpsc::channel::<Result<Handshake, String>>();
    let out_logs_err = Arc::clone(&stdout_logs);
    let py_disp = paths.python_exe.display().to_string();
    let ws_disp = paths.ws_root.display().to_string();
    std::thread::spawn(move || {
        let reader = BufReader::new(stderr);
        let mut logs: Vec<String> = Vec::new();
        let mut sent_handshake = false;
        for line in reader.lines().map_while(Result::ok) {
            if !sent_handshake {
                if let Ok(hs) = serde_json::from_str::<Handshake>(&line) {
                    if hs.event == "listening" {
                        let _ = tx.send(Ok(hs));
                        sent_handshake = true;
                        continue;
                    }
                }
                if logs.len() < 40 {
                    logs.push(line);
                }
            }
            // Keep draining stderr until child EOF so Python never hits BrokenPipeError/SIGPIPE.
        }
        if !sent_handshake {
            std::thread::sleep(Duration::from_millis(120));
            let out_lines = out_logs_err
                .lock()
                .map(|v| v.clone())
                .unwrap_or_default();
            let mut sections: Vec<String> = Vec::new();
            if !logs.is_empty() {
                sections.push(format!("[stderr]\n{}", logs.join("\n")));
            }
            if !out_lines.is_empty() {
                sections.push(format!("[stdout]\n{}", out_lines.join("\n")));
            }
            let detail = if sections.is_empty() {
                format!(
                    "后端进程未返回 listening 握手信息即退出。\npython: {py_disp}\nworkspace: {ws_disp}"
                )
            } else {
                sections.join("\n\n")
            };
            let _ = tx.send(Err(detail));
        }
    });

    match rx.recv_timeout(Duration::from_secs(20)) {
        Ok(Ok(hs)) => Ok(hs),
        Ok(Err(e)) => {
            let exit_note = app
                .state::<BackendState>()
                .child
                .lock()
                .ok()
                .and_then(|mut g| g.as_mut().and_then(|c| c.try_wait().ok().flatten()))
                .map(|st| format!("\n[exit_status] {st}"))
                .unwrap_or_default();
            app.state::<BackendState>().shutdown();
            Err(format!("{e}{exit_note}"))
        }
        Err(_) => {
            app.state::<BackendState>().shutdown();
            Err("等待本地 WebOS 内核启动超时（20s）".to_string())
        }
    }
}

fn open_error_window(app: &tauri::App, err_msg: String) -> tauri::Result<()> {
    let win = WebviewWindowBuilder::new(app, "main", WebviewUrl::App("index.html".into()))
        .title("格物 WebOS")
        .inner_size(900.0, 620.0)
        .center()
        .on_page_load(move |w, payload| {
            if matches!(payload.event(), PageLoadEvent::Finished) {
                if let Ok(j) = serde_json::to_string(&err_msg) {
                    let _ = w.eval(&format!(
                        "window.__setBootError && window.__setBootError({j});"
                    ));
                }
            }
        })
        .build()?;
    let _ = win.set_focus();
    Ok(())
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    let app = tauri::Builder::default()
        .manage(BackendState {
            child: Mutex::new(None),
            stdin: Mutex::new(None),
            opencode_child: Mutex::new(None),
            quitting: AtomicBool::new(false),
        })
        .setup(|app| {
            // System tray residency: closing the main window hides it to tray so background & scheduled tasks keep running.
            if let (Ok(show_i), Ok(quit_i)) = (
                MenuItem::with_id(app, "show", "显示格物 WebOS", true, None::<&str>),
                MenuItem::with_id(app, "quit", "完全退出（停止后台任务）", true, None::<&str>),
            ) {
                if let Ok(menu) = Menu::with_items(app, &[&show_i, &quit_i]) {
                    let mut tb = TrayIconBuilder::new()
                        .menu(&menu)
                        .tooltip("格物 WebOS（后台任务运行中）")
                        .show_menu_on_left_click(false)
                        .on_menu_event(|app_h, ev| match ev.id.as_ref() {
                            "show" => {
                                if let Some(w) = app_h.get_webview_window("main") {
                                    let _ = w.show();
                                    let _ = w.unminimize();
                                    let _ = w.set_focus();
                                }
                            }
                            "quit" => {
                                let st = app_h.state::<BackendState>();
                                st.quitting.store(true, Ordering::SeqCst);
                                st.shutdown();
                                app_h.exit(0);
                            }
                            _ => {}
                        })
                        .on_tray_icon_event(|tray, ev| {
                            if let TrayIconEvent::Click {
                                button: MouseButton::Left,
                                button_state: MouseButtonState::Up,
                                ..
                            } = ev
                            {
                                let app_h = tray.app_handle();
                                if let Some(w) = app_h.get_webview_window("main") {
                                    let _ = w.show();
                                    let _ = w.unminimize();
                                    let _ = w.set_focus();
                                }
                            }
                        });
                    #[cfg(target_os = "macos")]
                    {
                        if let Ok(ico) = tauri::image::Image::from_bytes(include_bytes!("../icons/tray-icon@2x.png")) {
                            tb = tb.icon_templated(ico);
                        } else if let Some(ico) = app.default_window_icon().cloned() {
                            tb = tb.icon(ico);
                        }
                    }
                    #[cfg(not(target_os = "macos"))]
                    {
                        if let Some(ico) = app.default_window_icon().cloned() {
                            tb = tb.icon(ico);
                        }
                    }
                    let _ = tb.build(app);
                }
            }

            match spawn_backend(app) {
                Ok(hs) => {
                    let target_url = Url::parse(&hs.url)
                        .map_err(|e| format!("invalid handshake url {}: {e}", hs.url))?;
                    let token_for_retry = hs.token.clone();

                    // Open main window directly at http://127.0.0.1:<port>/?token=<tok> (no tauri:// cross-site hop).
                    // Guard against WKWebView cookie flush timing by verifying exact JSON 401 body & tracking retries in sessionStorage.
                    let win = WebviewWindowBuilder::new(
                        app,
                        "main",
                        WebviewUrl::External(target_url),
                    )
                    .title("格物 WebOS")
                    .inner_size(1400.0, 900.0)
                    .min_inner_size(1024.0, 680.0)
                    .center()
                    .on_page_load(move |w, payload| {
                        if !matches!(payload.event(), PageLoadEvent::Finished) {
                            return;
                        }
                        if token_for_retry.is_empty() {
                            return;
                        }
                        let retry_url = format!("/?token={}", token_for_retry);
                        if let Ok(retry_js) = serde_json::to_string(&retry_url) {
                            let _ = w.eval(&format!(
                                "(function(){{try{{var t=((document.body&&document.body.innerText)||'').trim();if(!t.startsWith('{{'))return;var j=JSON.parse(t);if(j&&j.error_code==='E_WEB_AUTH_REQUIRED'){{var n=Number(sessionStorage.getItem('gewu:auth_retry')||'0');if(n<2){{sessionStorage.setItem('gewu:auth_retry',String(n+1));setTimeout(function(){{window.location.replace({retry_js});}},80);}}}}}}catch(_){{}}}})();"
                            ));
                        }
                    })
                    .build()?;
                    let app_h_close = app.handle().clone();
                    win.on_window_event(move |ev| {
                        if let WindowEvent::CloseRequested { api, .. } = ev {
                            let st = app_h_close.state::<BackendState>();
                            if !st.quitting.load(Ordering::SeqCst) {
                                api.prevent_close();
                                if let Some(w) = app_h_close.get_webview_window("main") {
                                    let _ = w.hide();
                                }
                            }
                        }
                    });
                    let _ = win.set_focus();
                }
                Err(err_msg) => {
                    open_error_window(app, err_msg)?;
                }
            }
            Ok(())
        })
        .build(tauri::generate_context!())
        .expect("error while building Gewu WebOS Tauri application");

    app.run(|app_handle, event| {
        match event {
            #[cfg(target_os = "macos")]
            RunEvent::Reopen {
                has_visible_windows,
                ..
            } => {
                if !has_visible_windows {
                    if let Some(w) = app_handle.get_webview_window("main") {
                        let _ = w.show();
                        let _ = w.unminimize();
                        let _ = w.set_focus();
                    }
                }
            }
            RunEvent::Exit => {
                let st = app_handle.state::<BackendState>();
                st.quitting.store(true, Ordering::SeqCst);
                st.shutdown();
            }
            _ => {}
        }
    });
}

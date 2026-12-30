#!/usr/bin/env python3
"""Prepare target-specific standalone Python 3.12 and portable Git under src-tauri/resources/.

Supports all 6 desktop targets:
  - aarch64-apple-darwin
  - x86_64-apple-darwin
  - x86_64-pc-windows-msvc
  - aarch64-pc-windows-msvc
  - x86_64-unknown-linux-gnu
  - aarch64-unknown-linux-gnu
"""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import platform
import shutil
import stat
import subprocess
import sys
import tarfile
import time
import urllib.error
import urllib.request
import zipfile

PBS_TAG = "20261215"
PBS_PY_VER = "3.12.16"
MINGIT_TAG = "v2.56.1.windows.2"
MINGIT_VER = "2.56.1.2"

REQUIRED_PIP_PACKAGES = [
    "PyYAML>=6.0",
    "psutil>=6.0",
]
OPTIONAL_PIP_PACKAGES = [
    "pymupdf",
    "pymupdf4llm",
    "pymupdf_layout",
]

UNIX_GIT_CORE_HELPERS = [
    "git-credential-osxkeychain",
    "git-http-fetch",
    "git-http-push",
    "git-merge-octopus",
    "git-merge-one-file",
    "git-merge-resolve",
    "git-mergetool",
    "git-mergetool--lib",
    "git-remote-http",
    "git-remote-https",
    "git-sh-i18n",
    "git-sh-i18n--envsubst",
    "git-sh-setup",
    "git-submodule",
    "git-subtree",
]

SUPPORTED_TARGETS = {
    "aarch64-apple-darwin",
    "x86_64-apple-darwin",
    "x86_64-pc-windows-msvc",
    "aarch64-pc-windows-msvc",
    "x86_64-unknown-linux-gnu",
    "aarch64-unknown-linux-gnu",
}


def download_file(url: str, dst: Path, retries: int = 4) -> Path:
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.is_file() and dst.stat().st_size > 1024 * 1024:
        print(f"[cache] Reusing {dst.name}")
        return dst

    tmp = dst.with_suffix(dst.suffix + ".part")
    headers = {"User-Agent": "gewu-webos-ci/1.0"}
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if token and "github.com" in url:
        headers["Authorization"] = f"Bearer {token}"

    for attempt in range(1, retries + 1):
        try:
            print(f"[download] ({attempt}/{retries}) {url}")
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=180) as resp, open(tmp, "wb") as out:
                shutil.copyfileobj(resp, out, length=1024 * 1024)
            os.replace(tmp, dst)
            print(f"[download] Saved {dst.name} ({dst.stat().st_size / (1024 * 1024):.2f} MiB)")
            return dst
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            print(f"[download] Attempt {attempt} failed: {exc}", file=sys.stderr)
            if tmp.exists():
                tmp.unlink(missing_ok=True)
            if attempt == retries:
                raise
            time.sleep(attempt * 3)
    return dst


def safe_rmtree(path: Path) -> None:
    if not path.exists():
        return

    def _on_rm_error(func, p, _exc_info):
        try:
            os.chmod(p, stat.S_IWRITE | stat.S_IREAD)
            func(p)
        except OSError:
            pass

    shutil.rmtree(path, onerror=_on_rm_error)


def cleanup_python_tree(py_dir: Path) -> None:
    for root, dirs, files in os.walk(py_dir):
        for d in list(dirs):
            if d == "__pycache__":
                safe_rmtree(Path(root) / d)
                dirs.remove(d)
        for f in files:
            if f.endswith((".pyc", ".pyo")):
                try:
                    (Path(root) / f).unlink()
                except OSError:
                    pass

    # Materialize simple symlinks in bin/ on Unix so desktop bundlers never break on links.
    bin_dir = py_dir / "bin"
    if bin_dir.is_dir():
        for entry in list(bin_dir.iterdir()):
            if entry.is_symlink():
                target = entry.resolve()
                if target.is_file():
                    entry.unlink()
                    shutil.copy2(target, entry)
                    os.chmod(entry, 0o755)
                else:
                    entry.unlink()


def install_python_packages(py_dir: Path, target: str) -> None:
    is_windows_target = "windows" in target
    host_sys = platform.system().lower()
    host_arch = platform.machine().lower()
    is_macos_cross_x64 = (
        target == "x86_64-apple-darwin"
        and host_sys == "darwin"
        and host_arch in {"arm64", "aarch64"}
    )
    is_macos_cross_arm64 = (
        target == "aarch64-apple-darwin"
        and host_sys == "darwin"
        and host_arch in {"x86_64", "amd64"}
    )

    if is_macos_cross_x64 or is_macos_cross_arm64:
        wheel_platform = "macosx_12_0_x86_64" if is_macos_cross_x64 else "macosx_12_0_arm64"
        site_packages = py_dir / "lib" / "python3.12" / "site-packages"
        site_packages.mkdir(parents=True, exist_ok=True)
        base_cmd = [
            sys.executable,
            "-m",
            "pip",
            "install",
            "--no-cache-dir",
            "--upgrade",
            "--target",
            str(site_packages),
            "--python-version",
            "3.12",
            "--implementation",
            "cp",
            "--abi",
            "cp312",
            "--only-binary=:all:",
            "--platform",
            wheel_platform,
        ]
        print(f"[pip] Cross-installing {wheel_platform} wheels into {site_packages}")
        subprocess.run(base_cmd + REQUIRED_PIP_PACKAGES, check=True)
        for pkg in OPTIONAL_PIP_PACKAGES:
            rc = subprocess.run(base_cmd + [pkg], check=False).returncode
            if rc != 0:
                print(f"[pip] Warning: optional package '{pkg}' unavailable for {target}; skipping.")
        return

    py_exe = py_dir / "python.exe" if is_windows_target else py_dir / "bin" / "python3.12"
    if not py_exe.is_file():
        raise SystemExit(f"Bundled python executable missing: {py_exe}")

    base_cmd = [
        str(py_exe),
        "-I",
        "-m",
        "pip",
        "install",
        "--no-cache-dir",
        "--only-binary=:all:",
    ]
    print(f"[pip] Installing required packages into {py_exe}")
    subprocess.run(base_cmd + REQUIRED_PIP_PACKAGES, check=True)

    for pkg in OPTIONAL_PIP_PACKAGES:
        rc = subprocess.run(base_cmd + [pkg], check=False).returncode
        if rc != 0:
            print(f"[pip] Warning: optional package '{pkg}' unavailable as wheel for {target}; skipping.")


def prepare_python(target: str, cache_dir: Path, dst_python: Path) -> None:
    asset = f"cpython-{PBS_PY_VER}+{PBS_TAG}-{target}-install_only_stripped.tar.gz"
    url = (
        f"https://github.com/astral-sh/python-build-standalone/releases/download/"
        f"{PBS_TAG}/{asset.replace('+', '%2B')}"
    )
    archive_path = download_file(url, cache_dir / asset)

    safe_rmtree(dst_python)
    tmp_extract = dst_python.parent / "_tmp_python_extract"
    safe_rmtree(tmp_extract)
    tmp_extract.mkdir(parents=True, exist_ok=True)

    with tarfile.open(archive_path, "r:gz") as tf:
        tf.extractall(tmp_extract)

    extracted = tmp_extract / "python"
    if not extracted.is_dir():
        raise SystemExit(f"Unexpected python archive layout in {archive_path}")
    shutil.move(str(extracted), str(dst_python))
    safe_rmtree(tmp_extract)

    install_python_packages(dst_python, target)
    cleanup_python_tree(dst_python)
    print(f"[python] Ready at {dst_python}")


def _is_macho_universal(path: Path) -> bool:
    try:
        out = subprocess.check_output(["lipo", "-info", str(path)], text=True, stderr=subprocess.DEVNULL)
        return "Architectures in the fat file" in out
    except Exception:
        return False


def _copy_or_thin_macos(src: Path, dst: Path, lipo_arch: str) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    real_src = src.resolve()
    thinned = False
    if _is_macho_universal(real_src):
        res = subprocess.run(
            ["lipo", "-thin", lipo_arch, str(real_src), "-output", str(dst)],
            check=False,
            stderr=subprocess.PIPE,
            text=True,
        )
        if res.returncode == 0:
            os.chmod(dst, 0o755)
            thinned = True
    if not thinned:
        shutil.copy2(real_src, dst)
        if os.access(real_src, os.X_OK):
            os.chmod(dst, 0o755)
    # lipo -thin invalidates Apple's original signature; re-sign ad-hoc so ARM64 macOS accepts the binary.
    if thinned:
        subprocess.run(
            ["codesign", "--force", "--sign", "-", str(dst)],
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )


def prepare_git_macos(target: str, dst_git: Path) -> None:
    lipo_arch = "arm64" if target.startswith("aarch64") else "x86_64"
    dev_dir = Path(subprocess.check_output(["xcode-select", "-p"], text=True).strip())
    usr_candidates = [
        dev_dir / "usr",
        Path("/Library/Developer/CommandLineTools/usr"),
        Path("/Applications/Xcode.app/Contents/Developer/usr"),
    ]
    git_usr = next((p for p in usr_candidates if (p / "bin/git").is_file()), None)
    if git_usr is None:
        raise SystemExit("Unable to locate Xcode/CLT git under xcode-select path")

    safe_rmtree(dst_git)
    _copy_or_thin_macos(git_usr / "bin/git", dst_git / "bin/git", lipo_arch)

    src_core = git_usr / "libexec/git-core"
    dst_core = dst_git / "libexec/git-core"
    dst_core.mkdir(parents=True, exist_ok=True)
    for helper in UNIX_GIT_CORE_HELPERS:
        cand = src_core / helper
        if cand.exists():
            _copy_or_thin_macos(cand, dst_core / helper, lipo_arch)

    src_tpl = git_usr / "share/git-core/templates"
    if src_tpl.is_dir():
        shutil.copytree(src_tpl, dst_git / "share/git-core/templates", symlinks=False)

    print(f"[git] Ready macOS ({lipo_arch}) portable git at {dst_git}")


def prepare_git_windows(target: str, cache_dir: Path, dst_git: Path) -> None:
    suffix = "arm64" if target.startswith("aarch64") else "64-bit"
    asset = f"MinGit-{MINGIT_VER}-{suffix}.zip"
    url = f"https://github.com/git-for-windows/git/releases/download/{MINGIT_TAG}/{asset}"
    zip_path = download_file(url, cache_dir / asset)

    safe_rmtree(dst_git)
    dst_git.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zip_path, "r") as zf:
        zf.extractall(dst_git)

    git_exe = dst_git / "cmd" / "git.exe"
    if not git_exe.is_file():
        raise SystemExit(f"Expected MinGit cmd/git.exe not found after extracting {asset}")
    print(f"[git] Ready Windows ({suffix}) MinGit at {dst_git}")


def prepare_git_linux(dst_git: Path) -> None:
    git_bin = Path(shutil.which("git") or "/usr/bin/git")
    if not git_bin.is_file():
        raise SystemExit("System git binary not found on Linux runner")

    safe_rmtree(dst_git)
    (dst_git / "bin").mkdir(parents=True, exist_ok=True)
    shutil.copy2(git_bin.resolve(), dst_git / "bin/git")
    os.chmod(dst_git / "bin/git", 0o755)

    src_core = Path("/usr/lib/git-core")
    dst_core = dst_git / "libexec/git-core"
    dst_core.mkdir(parents=True, exist_ok=True)
    if src_core.is_dir():
        for helper in UNIX_GIT_CORE_HELPERS:
            cand = src_core / helper
            if cand.exists():
                real = cand.resolve()
                if real.is_file():
                    shutil.copy2(real, dst_core / helper)
                    if os.access(real, os.X_OK):
                        os.chmod(dst_core / helper, 0o755)

    src_tpl = Path("/usr/share/git-core/templates")
    if src_tpl.is_dir():
        shutil.copytree(src_tpl, dst_git / "share/git-core/templates", symlinks=False)

    print(f"[git] Ready Linux portable git at {dst_git}")


def main() -> int:
    parser = argparse.ArgumentParser(description="Prepare standalone Python & Git resources for Tauri build.")
    parser.add_argument("--target", required=True, choices=sorted(SUPPORTED_TARGETS))
    args = parser.parse_args()

    proj_root = Path(__file__).resolve().parents[1]
    cache_dir = proj_root / "build-cache"
    res_dir = proj_root / "src-tauri" / "resources"

    prepare_python(args.target, cache_dir, res_dir / "python")
    if "apple-darwin" in args.target:
        prepare_git_macos(args.target, res_dir / "git")
    elif "windows" in args.target:
        prepare_git_windows(args.target, cache_dir, res_dir / "git")
    elif "linux" in args.target:
        prepare_git_linux(res_dir / "git")
    else:
        raise SystemExit(f"Unsupported target: {args.target}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())

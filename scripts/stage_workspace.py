#!/usr/bin/env python3
"""Stage clean app-01 workspace into src-tauri/resources/workspace.zip for Tauri bundling.

- Excludes host/runtime state (.git, .runtime, volumes, .local, __pycache__)
- Materializes .agents/skills/* as real files (zero symlinks) so both OpenCode and
  WebOS harness_bridge._discover_workspace_skills() immediately discover all domain & pack skills.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import stat
import zipfile

EXCLUDE_TOP = frozenset({
    ".git",
    ".runtime",
    ".agents",
    ".local",
    "volumes",
    "node_modules",
    "target",
})
EXCLUDE_NAMES = frozenset({
    ".DS_Store",
    "__pycache__",
    ".pkg.lock",
    "INSTALL_RECEIPT.json",
})
EXCLUDE_SUFFIXES = frozenset({".pyc", ".pyo"})


RUNTIME_AGENTS_MD = """# 格物 WebOS 运行空间（极速技能路由指南）

1. **受控网关与直达路径**：所有正式卡片读写、状态流转与门禁核验统一走 `./gewu.command <alias> status | put | query | gate | tool | ops --scope <任务ID>`（首次写操作前若提示签到，执行 `./gewu.command checkin --client opencode`）。Python 脚本统一使用环境自带 `python3`。
2. **严禁源码考古与路径盲搜**：用户消息末尾的 `[格物 WebOS 当前锚定上下文]` 已直接给出当前 `domain`、`scope`、数据卷 `data_root` 与任务目录 `task_dir` 精确路径。**严禁**对 `GewuSpace/tools/`、`.runtime/`、`volumes/` 执行 `ls`/`find`/`grep` 或阅读平台源码猜测机制。
3. **固定任务目录与不移动原则**：
   - 每个任务扁平存放在 `<data_root>/<Domain>-data/<Domain>-YYMM-8hex/`，清单固定为 `MANIFEST-YYMM-8hex.md`（不改目录名与清单名；根据任务与交互将 `title`、`short_title`、`summary`、`tags` 更新入 `MANIFEST` 的 YAML 与正文）。
   - `GewuResearch`（`G01`–`G06` + `G04F`）：`G01-dropzone` → `G02-source`（`SRC`/`INQ`） → `G03-slices` → `G04-atoms`（`ATM`/`SLP`/`FIG`） → `G05-moc`（`MOC`） → `G06-artifacts`（`ART`）。
   - `GewuProduct`（`G01`–`G13`）：`G01-dropzone` → `G02-source` → `G03-slices` → `G04-figures` → `G05-strategy` → `G06-scenario` → `G07-requirement` → `G08-group` → `G09-components` → `G10-pages` → `G11-data-rule` → `G12-prototype` → `G13-spec`。
   - `GewuCompile`（`G01`–`G04`）：`C00-dropzone` → `C01-specs`（`JOB`/`PRF`） → `C02-evidence` → `C03-claims` → `C04-ir` → `C05-emits`。
   - 公共目录：`M01-decision/`、`M02-workbench/`（草稿免检）、`S10-system/`。文档固定 ID 不移动目录，仅通过 `put --id <ID> --set status=<状态>` 修改状态机。
4. **按需即选技能（零冗余思考，按阶段加载 1 个最匹配技能即刻执行）**：
   - **GewuResearch 知识深研**：立项/问询调度 `research-inquiry` · 投递文件入库 `research-intake` · 网页抓取入库 `research-url-ingest` · 语义切片 `research-slice` · 并行原子萃取与 MOC 织网 `research-distill` · 交付报告合成 `research-report` · 图谱循证问答 `research-qa` · 状态/冷冻维护 `research-vfs`。
   - **GewuProduct 产品设计**：总控 `product-playbook` · 对话共创 `product-brief` · 来源入库 `product-intake` · 切片 `product-slice` · 策略/场景 `product-discovery` · 需求 `product-requirement` · 设计系统 `product-system` · 模块/页面/数据建模 `product-modeling` · 交互原型 `product-prototype` · 终审冻结 `product-review-freeze` · 交接导出 `product-handoff`。
   - **GewuCompile 语义编译**：立项与文风契约 `semc-plan` · 大语料采矿与微探针锁骨架 `semc-ir` · 文风投影与导出 `semc-emit`。
   - **协同工单与审计**：`ticket-create` / `ticket-flow` / `ticket-triage` / `ticket-gate` · `audit-run` / `audit-remediate`。
5. **明文选择题规范**：需用户确认方向或取舍时，直接在回复正文中用结构化 Markdown 列出 `A`、`B`、`C` 选项（标明推荐项），禁止调用弹窗控件。
"""


def _add_bytes_to_zip(zf: zipfile.ZipFile, hasher: "hashlib._Hash", rel_posix: str, data: bytes, mode: int = 0o644) -> None:
    zi = zipfile.ZipInfo(rel_posix, date_time=(2026, 1, 1, 0, 0, 0))
    zi.compress_type = zipfile.ZIP_DEFLATED
    zi.external_attr = ((stat.S_IFREG | mode) << 16)
    zf.writestr(zi, data)

    hasher.update(rel_posix.encode("utf-8"))
    hasher.update(b"\x00")
    hasher.update(hashlib.sha256(data).digest())


def _add_file_to_zip(zf: zipfile.ZipFile, hasher: "hashlib._Hash", rel_posix: str, fp: Path) -> None:
    data = fp.read_bytes()
    st = fp.stat()
    mode = stat.S_IMODE(st.st_mode)
    norm_mode = 0o755 if (mode & 0o111) else 0o644
    _add_bytes_to_zip(zf, hasher, rel_posix, data, norm_mode)


def _collect_skills(src_root: Path) -> dict[str, Path]:
    """Collect skill directories from .agents/skills (resolving symlinks) plus fallback domain/pack scans."""
    skills: dict[str, Path] = {}
    ag_skills = src_root / ".agents" / "skills"
    if ag_skills.is_dir():
        for entry in sorted(ag_skills.iterdir()):
            real = entry.resolve()
            if real.is_dir() and (real / "SKILL.md").is_file() and src_root in real.parents:
                skills[entry.name] = real
    # Fallback scan for any online domain skills or shared packs not yet linked in .agents/skills
    for child in sorted(src_root.iterdir()):
        if child.is_dir() and not child.is_symlink() and not child.name.startswith("."):
            sk_dir = child / "skills"
            if sk_dir.is_dir() and (child / "DOMAIN.md").is_file():
                for sk in sorted(sk_dir.iterdir()):
                    if sk.is_dir() and not sk.is_symlink() and (sk / "SKILL.md").is_file():
                        skills.setdefault(sk.name, sk.resolve())
    packs_dir = src_root / "packs"
    if packs_dir.is_dir():
        for pk in sorted(packs_dir.iterdir()):
            if pk.is_dir() and not pk.is_symlink() and (pk / "SKILL.md").is_file():
                skills.setdefault(pk.name, pk.resolve())
    return skills


def stage_workspace(src_root: Path, dst_zip: Path, stamp_file: Path) -> None:
    src_root = src_root.resolve()
    if not (src_root / "gewu").is_file() or not (src_root / "GewuSpace/SPACE.md").is_file():
        raise SystemExit(f"Invalid GewuSpace source directory: {src_root}")

    dst_zip.parent.mkdir(parents=True, exist_ok=True)
    tmp_zip = dst_zip.with_suffix(".zip.tmp")
    hasher = hashlib.sha256()
    file_count = 0

    with zipfile.ZipFile(tmp_zip, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for dirpath, dirnames, filenames in os.walk(src_root, followlinks=False):
            cur = Path(dirpath)
            rel_dir = cur.relative_to(src_root)

            kept_dirs = []
            for d in sorted(dirnames):
                if (rel_dir == Path(".") and d in EXCLUDE_TOP) or d in EXCLUDE_NAMES:
                    continue
                dp = cur / d
                if dp.is_symlink():
                    raise SystemExit(f"Refusing symlink directory in workspace: {dp.relative_to(src_root)}")
                kept_dirs.append(d)
            dirnames[:] = kept_dirs

            for fname in sorted(filenames):
                if fname in EXCLUDE_NAMES or Path(fname).suffix in EXCLUDE_SUFFIXES:
                    continue
                fp = cur / fname
                if fp.is_symlink():
                    raise SystemExit(f"Refusing symlink file in workspace: {fp.relative_to(src_root)}")
                if not fp.is_file():
                    continue
                rel_posix = fp.relative_to(src_root).as_posix()
                if rel_posix == "AGENTS.md":
                    _add_bytes_to_zip(zf, hasher, rel_posix, RUNTIME_AGENTS_MD.encode("utf-8"), 0o644)
                else:
                    _add_file_to_zip(zf, hasher, rel_posix, fp)
                file_count += 1

        # Materialize .agents/skills/<skill-name>/SKILL.md (+ companion docs) as real files (no symlinks)
        skills = _collect_skills(src_root)
        skill_files = 0
        for sk_name, sk_dir in sorted(skills.items()):
            for dirpath, dirnames, filenames in os.walk(sk_dir, followlinks=False):
                cur = Path(dirpath)
                dirnames[:] = [d for d in sorted(dirnames) if d not in EXCLUDE_NAMES and not (cur / d).is_symlink()]
                for fname in sorted(filenames):
                    if fname in EXCLUDE_NAMES or Path(fname).suffix in EXCLUDE_SUFFIXES:
                        continue
                    fp = cur / fname
                    if fp.is_symlink() or not fp.is_file():
                        continue
                    sub = fp.relative_to(sk_dir).as_posix()
                    rel_posix = f".agents/skills/{sk_name}/{sub}"
                    _add_file_to_zip(zf, hasher, rel_posix, fp)
                    file_count += 1
                    skill_files += 1

    os.replace(tmp_zip, dst_zip)
    digest16 = hasher.hexdigest()[:16]
    stamp_file.write_text(
        json.dumps(
            {
                "workspace_sha16": digest16,
                "file_count": file_count,
                "skill_count": len(skills),
                "zip_bytes": dst_zip.stat().st_size,
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    print(
        f"Staged {file_count} files ({len(skills)} materialized skills, {skill_files} skill files) "
        f"-> {dst_zip} ({dst_zip.stat().st_size / (1024 * 1024):.2f} MiB, sha16={digest16})"
    )


def main() -> int:
    proj_root = Path(__file__).resolve().parents[1]
    src_root = Path(os.environ.get("GEWU_SOURCE_APP", str(proj_root.parent / "app-01")))
    res_dir = proj_root / "src-tauri/resources"
    stage_workspace(src_root, res_dir / "workspace.zip", res_dir / "workspace-stamp.json")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""prompt-audit 跨平台全域技能部署腳本。

將技能本體檔案複製同步至本機已安裝之 AI 工具全域技能目錄
（Antigravity、Claude Code、OpenCode、Codex CLI）。
僅使用 Python 3 標準函式庫，防毒相容且無需 .venv。
"""

from __future__ import annotations

import argparse
import hashlib
import shutil
import sys
from pathlib import Path

SKILL_NAME = "prompt-audit"
SKILL_FILES = (
    "SKILL.md",
    "references/spec_baseline.md",
    "scripts/audit_scanner.py",
    "scripts/deploy_skill.py",
)

SOURCE_ROOT = Path(__file__).resolve().parent.parent


def _configure_stdio() -> None:
    """確保 Windows 終端機也能以 UTF-8 輸出中文。"""
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8")
            except OSError:
                pass


def _file_sha256(path: Path) -> str:
    """計算檔案內容 SHA-256。"""
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _target_specs(home: Path) -> dict[str, dict[str, object]]:
    """回傳四家 AI 工具之全域技能目標目錄與存在偵測條件。"""
    return {
        "antigravity": {
            "dest": home / ".gemini" / "config" / "skills" / SKILL_NAME,
            "probes": (
                home / ".gemini" / "config" / "skills",
                home / ".gemini" / "config",
            ),
        },
        "claude": {
            "dest": home / ".claude" / "skills" / SKILL_NAME,
            "probes": (
                home / ".claude" / "skills",
                home / ".claude",
            ),
        },
        "opencode": {
            "dest": home / ".config" / "opencode" / "skills" / SKILL_NAME,
            "probes": (
                home / ".config" / "opencode" / "skills",
                home / ".config" / "opencode",
            ),
        },
        "codex": {
            "dest": home / ".codex" / "skills" / SKILL_NAME,
            "probes": (
                home / ".codex" / "skills",
                home / ".codex",
            ),
        },
    }


def deploy(
    home: Path | None = None,
    source_root: Path | None = None,
    dry_run: bool = False,
    deploy_all: bool = False,
    targets: list[str] | None = None,
) -> dict[str, dict[str, list[str]]]:
    """執行部署並回傳各工具之結果摘要（copied / skipped / missing）。"""
    resolved_home = (home or Path.home()).resolve()
    resolved_src = (source_root or SOURCE_ROOT).resolve()
    specs = _target_specs(resolved_home)

    if targets:
        selected = [t.strip().lower() for t in targets if t.strip()]
        invalid = [t for t in selected if t not in specs]
        if invalid:
            raise ValueError(f"不支援的目標名稱：{', '.join(invalid)}")
    elif deploy_all:
        selected = list(specs.keys())
    else:
        selected = [
            name
            for name, info in specs.items()
            if any(Path(p).exists() for p in info["probes"])  # type: ignore[union-attr]
        ]

    report: dict[str, dict[str, list[str]]] = {}
    for name in selected:
        dest_root = Path(specs[name]["dest"])  # type: ignore[arg-type]
        copied: list[str] = []
        skipped: list[str] = []
        missing: list[str] = []

        for rel in SKILL_FILES:
            src_file = resolved_src / rel
            if not src_file.is_file():
                missing.append(rel)
                continue
            dst_file = dest_root / rel
            if dst_file.is_file() and _file_sha256(src_file) == _file_sha256(dst_file):
                skipped.append(rel)
                continue
            if not dry_run:
                dst_file.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src_file, dst_file)
            copied.append(rel)

        report[name] = {
            "dest": [str(dest_root)],
            "copied": copied,
            "skipped": skipped,
            "missing": missing,
        }
    return report


def main() -> int:
    """CLI 進入點。"""
    _configure_stdio()
    parser = argparse.ArgumentParser(
        description="將 prompt-audit 部署至本機已安裝之 AI 工具全域技能目錄。"
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="僅預覽將部署的目錄與檔案，不實際寫入",
    )
    parser.add_argument(
        "--all",
        action="store_true",
        help="強制建立並同步四家工具（antigravity / claude / opencode / codex）",
    )
    parser.add_argument(
        "--targets",
        default=None,
        help="指定部署目標，以逗號分隔（例：antigravity,opencode）",
    )
    parser.add_argument(
        "--home",
        default=None,
        help="覆寫家目錄路徑（供測試使用）",
    )
    args = parser.parse_args()

    target_list = args.targets.split(",") if args.targets else None
    home_override = Path(args.home).expanduser() if args.home else None
    mode_tag = "[DRY-RUN 預覽]" if args.dry_run else "[部署]"

    try:
        result = deploy(
            home=home_override,
            dry_run=args.dry_run,
            deploy_all=args.all,
            targets=target_list,
        )
    except ValueError as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 1

    if not result:
        print(f"{mode_tag} 未偵測到已安裝之 AI 工具全域目錄（可加 --all 強制建立）。")
        return 0

    for tool, info in result.items():
        dest = info["dest"][0]
        print(f"\n{mode_tag} {tool} -> {dest}")
        for rel in info["copied"]:
            action = "預計複製" if args.dry_run else "已複製"
            print(f"  + {action}: {rel}")
        for rel in info["skipped"]:
            print(f"  = 已為最新（略過）: {rel}")
        for rel in info["missing"]:
            print(f"  ! 來源缺漏: {rel}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())

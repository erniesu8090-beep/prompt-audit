"""Antigravity / AI Agent 提示詞與規則健檢靜態快篩腳本。

自動盤點工作區與全域層級的規則檔（AGENTS.md、GEMINI.md、CLAUDE.md、rules/*.md）
與技能檔（skills/*/SKILL.md），以確定性邏輯檢查：
1. 檔案大小（24,000 bytes 單檔上限）、行數（AGENTS.md 200 行上限）與常駐 Token 預算（20,000 tokens）
2. YAML Frontmatter 語法、trigger 合法性、glob 萬用字元引號與巢狀目錄未註冊陷阱（無聲丟棄檢查）
3. 個人全域規則對齊（單一 always_on 規則合併建議、已知的坑 10 條上限、CLAUDE.md 並存檢查）
4. @[label](path) 與相對檔案連結失效檢查
5. 舊模型高壓贅詞快篩

僅使用 Python 3 標準函式庫，跨平台支援 Windows / Linux / macOS。
"""

from __future__ import annotations

import argparse
from datetime import date
import json
import re
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

SINGLE_FILE_BYTE_CAP = 24_000
SINGLE_FILE_WARN_BYTES = 20_000
DEFAULT_RULES_TOKEN_BUDGET = 20_000
AGENTS_MD_MAX_LINES = 200
KNOWN_PITS_MAX_ITEMS = 10
SKILL_MD_MAX_LINES = 500
DEFAULT_BASELINE_PATH = (
    Path(__file__).resolve().parent.parent / "references" / "spec_baseline.md"
)
BASELINE_DATE_RE = re.compile(
    r"last_verified_date\*{0,2}\s*[:：]\s*\*{0,2}\s*(\d{4}-\d{2}-\d{2})"
)

VALID_TRIGGERS = {"always_on", "model_decision", "glob", "manual"}
CAMEL_CASE_TRIGGERS = {"alwaysOn", "modelDecision", "alwayson", "modeldecision"}
SKILL_NAME_RE = re.compile(r"^[a-z0-9-]+$")

EMBED_LINK_RE = re.compile(r"@\[([^\]]*)\]\(([^)]+)\)")
MD_LINK_RE = re.compile(r"(?<!!)(?<!@)\[([^\]]+)\]\(([^)]+)\)")
FENCED_CODE_RE = re.compile(r"```.*?```|~~~.*?~~~", re.DOTALL)
INLINE_CODE_RE = re.compile(r"`[^`\n]+`")

LEGACY_PATTERNS = [
    ("CRITICAL", re.compile(r"\bCRITICAL\b")),
    ("IMPORTANT", re.compile(r"\bIMPORTANT\b")),
    ("NEVER EVER", re.compile(r"\bNEVER\s+EVER\b")),
    ("YOU MUST", re.compile(r"\bYOU\s+MUST\b")),
    ("MANDATORY", re.compile(r"\bMANDATORY\b")),
    ("務必檢查兩次", re.compile(r"務必檢查兩次")),
    ("絕對不可以", re.compile(r"絕對不可以")),
]

PLACEHOLDER_MARKERS = ("<", ">", "{", "}", "*", "?", "...", "path/to/", "example")
SKILL_IGNORED_SUBDIRS = {
    "examples",
    "references",
    "templates",
    "assets",
    "tests",
    "docs",
    ".git",
    ".github",
    "__pycache__",
    "node_modules",
    ".venv",
}


@dataclass
class Finding:
    """單筆健檢發現項目。"""

    severity: str  # "blocking" | "warning" | "personal_rule" | "suggestion"
    category: str
    file: str
    line: int | None
    message: str


@dataclass
class FileRecord:
    """單一被盤點設定檔的統計資訊。"""

    path: str
    scope: str  # "workspace" | "global"
    kind: str  # "instruction" | "rule" | "skill" | "manifest" | "project_doc"
    agent: str  # "shared" | "antigravity" | "claude" | "opencode"
    bytes_size: int
    expanded_bytes: int
    lines: int
    est_tokens: int
    trigger: str | None = None
    counts_toward_agy_budget: bool = False
    frontmatter: dict[str, Any] = field(default_factory=dict)


@dataclass
class LegacyHit:
    """舊模型高壓贅詞命中的行資訊。"""

    file: str
    line: int
    keyword: str
    snippet: str


@dataclass
class AuditSummary:
    """整體快篩彙整結果。"""

    workspace: str
    repo_root: str
    baseline_path: str = ""
    baseline_exists: bool = False
    baseline_last_verified: str | None = None
    baseline_days_ago: int | None = None
    scanned_files: list[FileRecord] = field(default_factory=list)
    findings: list[Finding] = field(default_factory=list)
    legacy_hits: list[LegacyHit] = field(default_factory=list)
    agy_always_on_bytes: int = 0
    agy_always_on_est_tokens: int = 0
    agy_budget_percent: float = 0.0


def _configure_stdio() -> None:
    """確保 Windows 終端機也能以 UTF-8 輸出中文。"""
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8")
            except OSError:
                pass


def _estimate_tokens(text: str) -> int:
    """以中英混合字元特徵估算 Token 數（僅供預算參考）。"""
    cjk_count = sum(1 for ch in text if "\u4e00" <= ch <= "\u9fff")
    other_count = len(text) - cjk_count
    return max(1, int(round(cjk_count * 1.2 + other_count / 4.0))) if text else 0


def _find_repo_root(start: Path) -> Path:
    """從起始路徑往上尋找含 .git 的專案根目錄；找不到時回傳起始目錄。"""
    current = start.resolve()
    for candidate in (current, *current.parents):
        if (candidate / ".git").exists():
            return candidate
    return current


def _dir_chain(repo_root: Path, workspace: Path) -> list[Path]:
    """回傳從 repo_root 到 workspace 的有序目錄清單（由上而下、去重）。"""
    repo_resolved = repo_root.resolve()
    ws_resolved = workspace.resolve()
    if ws_resolved == repo_resolved:
        return [ws_resolved]
    try:
        rel = ws_resolved.relative_to(repo_resolved)
    except ValueError:
        return [ws_resolved]
    chain = [repo_resolved]
    cur = repo_resolved
    for part in rel.parts:
        cur = cur / part
        chain.append(cur)
    return chain


def _read_utf8(path: Path) -> tuple[str, int, bool]:
    """讀取 UTF-8 文字檔，回傳 (文字內容, 位元組數, 是否出現編碼替換)。"""
    raw = path.read_bytes()
    try:
        return raw.decode("utf-8-sig"), len(raw), False
    except UnicodeDecodeError:
        return raw.decode("utf-8-sig", errors="replace"), len(raw), True


def _parse_frontmatter(text: str) -> dict[str, Any]:
    """純標準庫解析檔案開頭的 YAML frontmatter。"""
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return {"has_frontmatter": False, "valid": False, "fields": {}, "raw_lines": {}}

    end_idx: int | None = None
    for idx in range(1, len(lines)):
        if lines[idx].strip() == "---":
            end_idx = idx
            break

    if end_idx is None:
        return {
            "has_frontmatter": True,
            "valid": False,
            "error": "Frontmatter 開頭有 --- 但找不到結尾 ---",
            "fields": {},
            "raw_lines": {},
        }

    fm_lines = lines[1:end_idx]
    fields: dict[str, Any] = {}
    raw_lines: dict[str, tuple[int, str]] = {}

    i = 0
    while i < len(fm_lines):
        line = fm_lines[i]
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            i += 1
            continue

        match = re.match(r"^([A-Za-z0-9_-]+)\s*:\s*(.*)$", line)
        if not match:
            i += 1
            continue

        key = match.group(1)
        val_raw = match.group(2).strip()
        line_no = i + 2  # 1-based line index in original file
        raw_lines[key] = (line_no, val_raw)

        # 多行區塊純量（>、>-、|、|-）
        if val_raw in (">", ">-", "|", "|-"):
            block_parts: list[str] = []
            j = i + 1
            while j < len(fm_lines):
                next_line = fm_lines[j]
                if next_line.startswith((" ", "\t")) or not next_line.strip():
                    block_parts.append(next_line.strip())
                    j += 1
                else:
                    break
            fields[key] = " ".join(p for p in block_parts if p).strip()
            i = j
            continue

        # YAML 陣列項目（key: 空白後接多行 - item）
        if val_raw == "":
            list_items: list[str] = []
            j = i + 1
            while j < len(fm_lines):
                next_line = fm_lines[j]
                item_match = re.match(r"^\s*-\s+(.*)$", next_line)
                if item_match:
                    list_items.append(_strip_quotes(item_match.group(1).strip()))
                    j += 1
                elif not next_line.strip():
                    j += 1
                else:
                    break
            if list_items:
                fields[key] = list_items
                i = j
                continue

        fields[key] = _strip_quotes(val_raw)
        i += 1

    return {
        "has_frontmatter": True,
        "valid": True,
        "end_line": end_idx + 1,
        "fields": fields,
        "raw_lines": raw_lines,
    }


def _strip_quotes(value: str) -> str:
    """移除成對單引號或雙引號。"""
    if len(value) >= 2 and (
        (value[0] == '"' and value[-1] == '"')
        or (value[0] == "'" and value[-1] == "'")
    ):
        return value[1:-1]
    return value


def _strip_code_preserving_lines(text: str) -> str:
    """移除 fenced code blocks 與 inline code，但保留換行數量以維持行號正確。"""

    def _replace_block(match: re.Match[str]) -> str:
        newlines = match.group(0).count("\n")
        return "\n" * newlines

    without_fenced = FENCED_CODE_RE.sub(_replace_block, text)
    return INLINE_CODE_RE.sub("", without_fenced)


def _is_placeholder_or_external(target: str) -> bool:
    """判斷連結目標是否為 URL、錨點或抽象佔位符。"""
    low = target.lower().strip()
    if not low:
        return True
    if low.startswith(("http://", "https://", "mailto:", "#", "conversation://")):
        return True
    return any(marker in low for marker in PLACEHOLDER_MARKERS)


def _resolve_target_path(
    raw_target: str, source_file: Path, workspace_root: Path
) -> Path | None:
    """將規則或技能內文中的相對／家目錄／file:// 路徑解析為本機 Path。"""
    target = raw_target.strip().strip("<>")
    # 移除 Markdown 行號錨點（例如 file.md#L10-L20）
    if "#" in target:
        target = target.split("#", 1)[0]
    if not target or _is_placeholder_or_external(target):
        return None

    if target.startswith("file:///"):
        local = target[len("file:///") :]
        return Path(local)
    if target.startswith("~/") or target.startswith("~\\"):
        return Path.home() / target[2:]

    candidate_rel = (source_file.parent / target).resolve()
    if candidate_rel.exists():
        return candidate_rel

    candidate_ws = (workspace_root / target).resolve()
    if candidate_ws.exists():
        return candidate_ws

    return candidate_rel


def _check_links_and_embeds(
    text: str,
    file_path: Path,
    workspace_root: Path,
    findings: list[Finding],
) -> int:
    """檢查 @[label](path) 與相對檔案連結是否存在，並計算展開後的額外位元組數。"""
    extra_bytes = 0
    cleaned = _strip_code_preserving_lines(text)
    file_str = str(file_path)

    for line_idx, line in enumerate(cleaned.splitlines(), start=1):
        for match in EMBED_LINK_RE.finditer(line):
            raw_target = match.group(2)
            if _is_placeholder_or_external(raw_target):
                continue
            resolved = _resolve_target_path(raw_target, file_path, workspace_root)
            if resolved is None:
                continue
            if not resolved.exists():
                findings.append(
                    Finding(
                        severity="warning",
                        category="stale_path",
                        file=file_str,
                        line=line_idx,
                        message=f"@[...]({raw_target}) 指向的路徑不存在（預期：{resolved}）",
                    )
                )
            elif resolved.is_file():
                try:
                    extra_bytes += resolved.stat().st_size
                except OSError:
                    pass

        for match in MD_LINK_RE.finditer(line):
            raw_target = match.group(2)
            if _is_placeholder_or_external(raw_target):
                continue
            resolved = _resolve_target_path(raw_target, file_path, workspace_root)
            if resolved is None:
                continue
            if not resolved.exists():
                findings.append(
                    Finding(
                        severity="warning",
                        category="stale_path",
                        file=file_str,
                        line=line_idx,
                        message=f"Markdown 連結 ({raw_target}) 指向的路徑不存在（預期：{resolved}）",
                    )
                )

    return extra_bytes


def _scan_legacy_patterns(
    text: str, file_path: Path, legacy_hits: list[LegacyHit]
) -> None:
    """在非程式碼區段掃描常見舊模型高壓字眼。"""
    cleaned = _strip_code_preserving_lines(text)
    file_str = str(file_path)
    for line_idx, line in enumerate(cleaned.splitlines(), start=1):
        stripped = line.strip()
        if not stripped:
            continue
        for label, pattern in LEGACY_PATTERNS:
            if pattern.search(line):
                snippet = stripped[:100] + ("..." if len(stripped) > 100 else "")
                legacy_hits.append(
                    LegacyHit(
                        file=file_str,
                        line=line_idx,
                        keyword=label,
                        snippet=snippet,
                    )
                )
                break


def _count_known_pits(text: str) -> int:
    """統計 AGENTS.md 中「已知的坑」區塊內的項目數。"""
    lines = text.splitlines()
    in_section = False
    count = 0
    for line in lines:
        heading = re.match(r"^(#{1,4})\s+(.*)$", line.strip())
        if heading:
            title = heading.group(2)
            if "已知的坑" in title:
                in_section = True
                continue
            elif in_section:
                break
        if in_section and re.match(r"^(\s*[-*]|\s*\d+\.)\s+", line):
            count += 1
    return count


def _load_registered_entries(manifest_path: Path) -> list[str]:
    """讀取 rules.json / skills.json 中註冊的 entries path 清單。"""
    if not manifest_path.is_file():
        return []
    try:
        data = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError):
        return []
    entries = data.get("entries")
    if not isinstance(entries, list):
        return []
    paths: list[str] = []
    for item in entries:
        if isinstance(item, dict) and isinstance(item.get("path"), str):
            paths.append(item["path"].replace("\\", "/").strip("/"))
    return paths


def _is_subpath_registered(
    md_file: Path, base_dir: Path, registered_entries: list[str]
) -> bool:
    """檢查巢狀子目錄中的檔案是否已被 rules.json / skills.json 註冊。"""
    if not registered_entries:
        return False
    rel_parent = md_file.parent.relative_to(base_dir).as_posix()
    full_posix = md_file.parent.as_posix()
    for entry in registered_entries:
        if rel_parent == entry or rel_parent.startswith(entry + "/"):
            return True
        if full_posix.endswith("/" + entry) or full_posix == entry:
            return True
    return False


def _audit_instruction_file(
    path: Path,
    scope: str,
    agent: str,
    workspace_root: Path,
    summary: AuditSummary,
) -> None:
    """檢查 AGENTS.md / GEMINI.md / CLAUDE.md / CLAUDE.local.md 等常駐檔。"""
    text, bytes_size, bad_utf8 = _read_utf8(path)
    lines = text.splitlines()
    line_count = len(lines)
    fm = _parse_frontmatter(text)
    file_str = str(path)

    if bad_utf8:
        summary.findings.append(
            Finding(
                severity="warning",
                category="encoding",
                file=file_str,
                line=None,
                message="檔案非標準 UTF-8 編碼（部分字元讀取時被替換）",
            )
        )

    extra_bytes = _check_links_and_embeds(text, path, workspace_root, summary.findings)
    expanded_bytes = bytes_size + extra_bytes
    est_tokens = _estimate_tokens(text)

    if path.name in ("AGENTS.md", "GEMINI.md") and fm.get("has_frontmatter"):
        summary.findings.append(
            Finding(
                severity="blocking",
                category="frontmatter_in_standalone",
                file=file_str,
                line=1,
                message=f"獨立的 {path.name} 不支援 YAML frontmatter，請移除開頭 --- 區塊改為純 Markdown",
            )
        )

    counts_toward_agy = agent in ("shared", "antigravity")
    if counts_toward_agy:
        if expanded_bytes > SINGLE_FILE_BYTE_CAP:
            summary.findings.append(
                Finding(
                    severity="blocking",
                    category="file_size_cap",
                    file=file_str,
                    line=None,
                    message=f"展開後大小達 {expanded_bytes:,} bytes，超過 Antigravity 單檔 24,000 bytes 上限，超標內容會被截斷",
                )
            )
        elif expanded_bytes >= SINGLE_FILE_WARN_BYTES:
            summary.findings.append(
                Finding(
                    severity="warning",
                    category="file_size_warn",
                    file=file_str,
                    line=None,
                    message=f"展開後大小達 {expanded_bytes:,} bytes，已接近 Antigravity 單檔 24,000 bytes 上限",
                )
            )

    if scope == "workspace" and path.name == "AGENTS.md":
        if line_count > AGENTS_MD_MAX_LINES:
            summary.findings.append(
                Finding(
                    severity="personal_rule",
                    category="agents_line_limit",
                    file=file_str,
                    line=None,
                    message=f"專案 AGENTS.md 共 {line_count} 行，超過個人全域規則建議上限（{AGENTS_MD_MAX_LINES} 行內）",
                )
            )
        pits_count = _count_known_pits(text)
        if pits_count > KNOWN_PITS_MAX_ITEMS:
            summary.findings.append(
                Finding(
                    severity="personal_rule",
                    category="known_pits_limit",
                    file=file_str,
                    line=None,
                    message=f"「已知的坑」共 {pits_count} 條，超過個人全域規則建議上限（{KNOWN_PITS_MAX_ITEMS} 條內）",
                )
            )

    _scan_legacy_patterns(text, path, summary.legacy_hits)

    summary.scanned_files.append(
        FileRecord(
            path=file_str,
            scope=scope,
            kind="instruction",
            agent=agent,
            bytes_size=bytes_size,
            expanded_bytes=expanded_bytes,
            lines=line_count,
            est_tokens=est_tokens,
            trigger="always_on",
            counts_toward_agy_budget=counts_toward_agy,
            frontmatter=fm.get("fields", {}),
        )
    )


def _audit_rules_dir(
    rules_dir: Path,
    scope: str,
    agent: str,
    manifest_entries: list[str],
    workspace_root: Path,
    summary: AuditSummary,
) -> None:
    """檢查 rules 目錄下的模組化規則檔（含巢狀子目錄檢查）。"""
    if not rules_dir.is_dir():
        return

    md_files = sorted(rules_dir.rglob("*.md"))
    agy_always_on_files: list[Path] = []

    for md_file in md_files:
        text, bytes_size, bad_utf8 = _read_utf8(md_file)
        line_count = len(text.splitlines())
        fm = _parse_frontmatter(text)
        fields = fm.get("fields", {})
        raw_lines = fm.get("raw_lines", {})
        file_str = str(md_file)

        if bad_utf8:
            summary.findings.append(
                Finding(
                    severity="warning",
                    category="encoding",
                    file=file_str,
                    line=None,
                    message="檔案非標準 UTF-8 編碼",
                )
            )

        is_nested = md_file.parent.resolve() != rules_dir.resolve()
        if is_nested and agent == "antigravity":
            if not _is_subpath_registered(md_file, rules_dir, manifest_entries):
                summary.findings.append(
                    Finding(
                        severity="blocking",
                        category="nested_rule_ignored",
                        file=file_str,
                        line=None,
                        message="規則位於子資料夾內且未註冊於 rules.json，Antigravity 預設僅掃描第一層，此檔將被忽略",
                    )
                )

        trigger: str | None = None
        if agent == "antigravity":
            if not fm.get("has_frontmatter"):
                summary.findings.append(
                    Finding(
                        severity="blocking",
                        category="missing_frontmatter",
                        file=file_str,
                        line=1,
                        message="缺少 YAML frontmatter，Antigravity 會無聲丟棄此規則檔",
                    )
                )
            elif not fm.get("valid"):
                summary.findings.append(
                    Finding(
                        severity="blocking",
                        category="invalid_frontmatter",
                        file=file_str,
                        line=1,
                        message=fm.get("error", "YAML frontmatter 格式錯誤"),
                    )
                )
            else:
                trigger_val = fields.get("trigger")
                trigger_line = raw_lines.get("trigger", (1, ""))[0]
                if not isinstance(trigger_val, str) or trigger_val not in VALID_TRIGGERS:
                    hint = (
                        "（偵測到駝峰命名，必須改為底線小寫如 always_on / model_decision）"
                        if isinstance(trigger_val, str) and trigger_val in CAMEL_CASE_TRIGGERS
                        else ""
                    )
                    summary.findings.append(
                        Finding(
                            severity="blocking",
                            category="invalid_trigger",
                            file=file_str,
                            line=trigger_line,
                            message=f"trigger 欄位值 '{trigger_val}' 無效{hint}；合法值僅限 always_on、model_decision、glob、manual",
                        )
                    )
                else:
                    trigger = trigger_val
                    if trigger == "always_on":
                        agy_always_on_files.append(md_file)
                    elif trigger == "model_decision":
                        desc = fields.get("description", "")
                        if not isinstance(desc, str) or not desc.strip():
                            summary.findings.append(
                                Finding(
                                    severity="blocking",
                                    category="missing_description",
                                    file=file_str,
                                    line=trigger_line,
                                    message="trigger 為 model_decision 時必須填寫 description，否則模型無法判斷何時觸發",
                                )
                            )
                    elif trigger == "glob":
                        glob_key = (
                            "globs"
                            if "globs" in fields
                            else ("glob" if "glob" in fields else None)
                        )
                        if glob_key is None or not str(fields.get(glob_key, "")).strip():
                            summary.findings.append(
                                Finding(
                                    severity="blocking",
                                    category="missing_globs",
                                    file=file_str,
                                    line=trigger_line,
                                    message="trigger 為 glob 時必須填寫 globs 欄位",
                                )
                            )
                        else:
                            g_line, g_raw = raw_lines[glob_key]
                            if g_raw.startswith("*") and not (
                                (g_raw.startswith('"') and g_raw.endswith('"'))
                                or (g_raw.startswith("'") and g_raw.endswith("'"))
                            ):
                                summary.findings.append(
                                    Finding(
                                        severity="blocking",
                                        category="unquoted_glob",
                                        file=file_str,
                                        line=g_line,
                                        message=f"{glob_key} 值以 * 開頭卻未加引號（{g_raw}），YAML 會誤判為別名錨點並導致整份規則被無聲丟棄",
                                    )
                                )

        extra_bytes = _check_links_and_embeds(
            text, md_file, workspace_root, summary.findings
        )
        expanded_bytes = bytes_size + extra_bytes
        if agent == "antigravity" and expanded_bytes > SINGLE_FILE_BYTE_CAP:
            summary.findings.append(
                Finding(
                    severity="blocking",
                    category="file_size_cap",
                    file=file_str,
                    line=None,
                    message=f"展開後大小達 {expanded_bytes:,} bytes，超過單檔 24,000 bytes 上限",
                )
            )

        _scan_legacy_patterns(text, md_file, summary.legacy_hits)

        counts_toward_agy = agent == "antigravity" and trigger == "always_on"
        summary.scanned_files.append(
            FileRecord(
                path=file_str,
                scope=scope,
                kind="rule",
                agent=agent,
                bytes_size=bytes_size,
                expanded_bytes=expanded_bytes,
                lines=line_count,
                est_tokens=_estimate_tokens(text),
                trigger=trigger,
                counts_toward_agy_budget=counts_toward_agy,
                frontmatter=fields,
            )
        )

    if scope == "workspace" and len(md_files) == 1 and len(agy_always_on_files) == 1:
        summary.findings.append(
            Finding(
                severity="personal_rule",
                category="single_always_on_rule",
                file=str(agy_always_on_files[0]),
                line=None,
                message="發現單一且為 always_on 的專案規則檔；依個人全域規則第 5 節，建議併入專案根目錄 AGENTS.md 後刪除此檔",
            )
        )


def _audit_skills_dir(
    skills_dir: Path,
    scope: str,
    agent: str,
    manifest_entries: list[str],
    workspace_root: Path,
    summary: AuditSummary,
) -> None:
    """檢查 skills 目錄下的 SKILL.md 檔案。"""
    if not skills_dir.is_dir():
        return

    skill_files = sorted(skills_dir.rglob("SKILL.md"))
    for skill_file in skill_files:
        rel_parts = skill_file.relative_to(skills_dir).parts
        # 略過單一技能內部的範例／參考／環境子目錄（除非已在 skills.json 明確註冊）
        if len(rel_parts) > 2 and any(part in SKILL_IGNORED_SUBDIRS for part in rel_parts[1:-1]):
            if not _is_subpath_registered(skill_file, skills_dir, manifest_entries):
                continue

        text, bytes_size, bad_utf8 = _read_utf8(skill_file)
        line_count = len(text.splitlines())
        fm = _parse_frontmatter(text)
        fields = fm.get("fields", {})
        file_str = str(skill_file)
        folder_name = skill_file.parent.name

        if bad_utf8:
            summary.findings.append(
                Finding(
                    severity="warning",
                    category="encoding",
                    file=file_str,
                    line=None,
                    message="檔案非標準 UTF-8 編碼",
                )
            )

        # 檢查深度（標準為 skills/<name>/SKILL.md）
        if len(rel_parts) > 2:
            if not _is_subpath_registered(skill_file, skills_dir, manifest_entries):
                summary.findings.append(
                    Finding(
                        severity="blocking",
                        category="nested_skill_ignored",
                        file=file_str,
                        line=None,
                        message="技能位於深層子目錄且未註冊於 skills.json，系統預設僅掃描第一層技能資料夾",
                    )
                )

        if not fm.get("has_frontmatter") or not fm.get("valid"):
            summary.findings.append(
                Finding(
                    severity="blocking",
                    category="skill_invalid_frontmatter",
                    file=file_str,
                    line=1,
                    message=fm.get("error", "SKILL.md 缺少合法的 YAML frontmatter（需含 name 與 description）"),
                )
            )
        else:
            name_val = fields.get("name")
            desc_val = fields.get("description")
            if not isinstance(name_val, str) or not name_val.strip():
                summary.findings.append(
                    Finding(
                        severity="blocking",
                        category="skill_missing_name",
                        file=file_str,
                        line=1,
                        message="SKILL.md 缺少必填的 name 欄位",
                    )
                )
            else:
                if not SKILL_NAME_RE.match(name_val.strip()):
                    summary.findings.append(
                        Finding(
                            severity="warning",
                            category="skill_name_format",
                            file=file_str,
                            line=2,
                            message=f"技能 name '{name_val}' 建議僅使用小寫英文、數字與連字號",
                        )
                    )
                if name_val.strip() != folder_name:
                    summary.findings.append(
                        Finding(
                            severity="warning",
                            category="skill_name_mismatch",
                            file=file_str,
                            line=2,
                            message=f"技能 name '{name_val}' 與所在資料夾名稱 '{folder_name}' 不一致",
                        )
                    )

            if not isinstance(desc_val, str) or not desc_val.strip():
                summary.findings.append(
                    Finding(
                        severity="blocking",
                        category="skill_missing_description",
                        file=file_str,
                        line=1,
                        message="SKILL.md 缺少必填的 description 欄位，模型將無法判斷觸發時機",
                    )
                )

        if line_count > SKILL_MD_MAX_LINES:
            summary.findings.append(
                Finding(
                    severity="suggestion",
                    category="skill_too_long",
                    file=file_str,
                    line=None,
                    message=f"SKILL.md 共 {line_count} 行，超過 {SKILL_MD_MAX_LINES} 行建議上限，可將詳細參考資料移至 references/",
                )
            )

        _check_links_and_embeds(text, skill_file, workspace_root, summary.findings)
        _scan_legacy_patterns(text, skill_file, summary.legacy_hits)

        summary.scanned_files.append(
            FileRecord(
                path=file_str,
                scope=scope,
                kind="skill",
                agent=agent,
                bytes_size=bytes_size,
                expanded_bytes=bytes_size,
                lines=line_count,
                est_tokens=_estimate_tokens(text),
                trigger="on_demand",
                counts_toward_agy_budget=False,
                frontmatter=fields,
            )
        )


def _read_baseline_status(
    baseline_path: Path, today: date | None = None
) -> tuple[bool, str | None, int | None]:
    """讀取官方規範基準檔是否存在及其最後查證日期與距今天數。"""
    if not baseline_path.is_file():
        return False, None, None

    text, _, _ = _read_utf8(baseline_path)
    match = BASELINE_DATE_RE.search(text)
    if not match:
        return True, None, None

    date_str = match.group(1)
    try:
        verified_date = date.fromisoformat(date_str)
    except ValueError:
        return True, None, None

    ref_today = today or date.today()
    days_ago = (ref_today - verified_date).days
    return True, date_str, (days_ago if days_ago >= 0 else None)


def run_audit(
    workspace: Path,
    skip_global: bool = False,
    baseline_path: Path | None = None,
) -> AuditSummary:
    """執行工作區與全域設定的靜態健檢掃描。"""
    ws_resolved = workspace.resolve()
    repo_root = _find_repo_root(ws_resolved)
    resolved_baseline = (baseline_path or DEFAULT_BASELINE_PATH).resolve()
    b_exists, b_date, b_days = _read_baseline_status(resolved_baseline)

    summary = AuditSummary(
        workspace=str(ws_resolved),
        repo_root=str(repo_root),
        baseline_path=str(resolved_baseline),
        baseline_exists=b_exists,
        baseline_last_verified=b_date,
        baseline_days_ago=b_days,
    )

    if not b_exists:
        summary.findings.append(
            Finding(
                severity="warning",
                category="baseline_missing",
                file=str(resolved_baseline),
                line=None,
                message="找不到官方規範基準檔（references/spec_baseline.md），請確認技能完整性或重新部署",
            )
        )
    elif not b_date:
        summary.findings.append(
            Finding(
                severity="warning",
                category="baseline_date_missing",
                file=str(resolved_baseline),
                line=None,
                message="基準檔內缺少有效的 last_verified_date（格式應為 YYYY-MM-DD）",
            )
        )

    visited: set[Path] = set()

    def _mark_visited(p: Path) -> bool:
        try:
            rp = p.resolve()
        except OSError:
            rp = p
        if rp in visited:
            return False
        visited.add(rp)
        return True

    # 1. Workspace 層級掃描
    for directory in _dir_chain(repo_root, ws_resolved):
        has_agents_md = (directory / "AGENTS.md").is_file()
        has_claude_md = (directory / "CLAUDE.md").is_file()
        if has_agents_md and has_claude_md:
            summary.findings.append(
                Finding(
                    severity="personal_rule",
                    category="claude_and_agents_coexist",
                    file=str(directory / "CLAUDE.md"),
                    line=None,
                    message="同時存在 CLAUDE.md 與 AGENTS.md（若為自有專案，依個人全域規則第 5 節僅維護 AGENTS.md；fork 他人專案則可保留原 CLAUDE.md）",
                )
            )

        for filename, agent in (
            ("AGENTS.md", "shared"),
            ("GEMINI.md", "antigravity"),
            ("CLAUDE.md", "claude"),
            ("CLAUDE.local.md", "claude"),
        ):
            fpath = directory / filename
            if fpath.is_file() and _mark_visited(fpath):
                _audit_instruction_file(fpath, "workspace", agent, repo_root, summary)

        for dot_name in (".agents", ".agent", "_agents", "_agent"):
            dot_dir = directory / dot_name
            if not dot_dir.is_dir():
                continue
            for filename, agent in (("AGENTS.md", "shared"), ("GEMINI.md", "antigravity")):
                fpath = dot_dir / filename
                if fpath.is_file() and _mark_visited(fpath):
                    _audit_instruction_file(fpath, "workspace", agent, repo_root, summary)

            rules_entries = _load_registered_entries(dot_dir / "rules.json")
            skills_entries = _load_registered_entries(dot_dir / "skills.json")

            rules_dir = dot_dir / "rules"
            if rules_dir.is_dir() and _mark_visited(rules_dir):
                _audit_rules_dir(
                    rules_dir, "workspace", "antigravity", rules_entries, repo_root, summary
                )

            skills_dir = dot_dir / "skills"
            if skills_dir.is_dir() and _mark_visited(skills_dir):
                _audit_skills_dir(
                    skills_dir, "workspace", "antigravity", skills_entries, repo_root, summary
                )

        claude_dir = directory / ".claude"
        if claude_dir.is_dir():
            for filename in ("CLAUDE.md",):
                fpath = claude_dir / filename
                if fpath.is_file() and _mark_visited(fpath):
                    _audit_instruction_file(fpath, "workspace", "claude", repo_root, summary)
            c_rules = claude_dir / "rules"
            if c_rules.is_dir() and _mark_visited(c_rules):
                _audit_rules_dir(c_rules, "workspace", "claude", [], repo_root, summary)
            c_skills = claude_dir / "skills"
            if c_skills.is_dir() and _mark_visited(c_skills):
                _audit_skills_dir(c_skills, "workspace", "claude", [], repo_root, summary)

    # 2. Global 層級掃描
    if not skip_global:
        home = Path.home()
        global_instructions = [
            (home / ".gemini" / "AGENTS.md", "shared"),
            (home / ".gemini" / "GEMINI.md", "antigravity"),
            (home / ".gemini" / "config" / "AGENTS.md", "shared"),
            (home / ".gemini" / "config" / "GEMINI.md", "antigravity"),
            (home / ".claude" / "CLAUDE.md", "claude"),
            (home / ".claude" / "AGENTS.md", "claude"),
            (home / ".config" / "opencode" / "AGENTS.md", "opencode"),
        ]
        for fpath, agent in global_instructions:
            if fpath.is_file() and _mark_visited(fpath):
                _audit_instruction_file(fpath, "global", agent, repo_root, summary)

        gemini_cfg = home / ".gemini" / "config"
        if gemini_cfg.is_dir():
            g_rules_entries = _load_registered_entries(gemini_cfg / "rules.json")
            g_skills_entries = _load_registered_entries(gemini_cfg / "skills.json")
            g_rules = gemini_cfg / "rules"
            if g_rules.is_dir() and _mark_visited(g_rules):
                _audit_rules_dir(
                    g_rules, "global", "antigravity", g_rules_entries, repo_root, summary
                )
            g_skills = gemini_cfg / "skills"
            if g_skills.is_dir() and _mark_visited(g_skills):
                _audit_skills_dir(
                    g_skills, "global", "antigravity", g_skills_entries, repo_root, summary
                )

        for agent_name, rules_p, skills_p in (
            ("claude", home / ".claude" / "rules", home / ".claude" / "skills"),
            ("opencode", None, home / ".config" / "opencode" / "skills"),
        ):
            if rules_p and rules_p.is_dir() and _mark_visited(rules_p):
                _audit_rules_dir(rules_p, "global", agent_name, [], repo_root, summary)
            if skills_p and skills_p.is_dir() and _mark_visited(skills_p):
                _audit_skills_dir(skills_p, "global", agent_name, [], repo_root, summary)

    # 3. 彙整 Antigravity 常駐規則預算
    total_bytes = sum(
        rec.expanded_bytes for rec in summary.scanned_files if rec.counts_toward_agy_budget
    )
    total_tokens = sum(
        rec.est_tokens for rec in summary.scanned_files if rec.counts_toward_agy_budget
    )
    summary.agy_always_on_bytes = total_bytes
    summary.agy_always_on_est_tokens = total_tokens
    summary.agy_budget_percent = round(
        (total_tokens / DEFAULT_RULES_TOKEN_BUDGET) * 100.0, 1
    )

    if total_tokens > DEFAULT_RULES_TOKEN_BUDGET:
        summary.findings.append(
            Finding(
                severity="blocking",
                category="rules_budget_exceeded",
                file="(Antigravity Always-On Rules Total)",
                line=None,
                message=f"常駐規則估算共約 {total_tokens:,} tokens，已超過 20,000 tokens 總預算（defaultRulesBudget），大型規則會被降級為路徑指標",
            )
        )
    elif total_tokens >= int(DEFAULT_RULES_TOKEN_BUDGET * 0.8):
        summary.findings.append(
            Finding(
                severity="warning",
                category="rules_budget_warn",
                file="(Antigravity Always-On Rules Total)",
                line=None,
                message=f"常駐規則估算共約 {total_tokens:,} tokens（佔 20,000 tokens 預算之 {summary.agy_budget_percent}%），建議留意精簡",
            )
        )

    return summary


def format_markdown(summary: AuditSummary) -> str:
    """將快篩結果格式化為清晰易讀的 Markdown 報告。"""
    if not summary.baseline_exists:
        baseline_note = f"`{summary.baseline_path}`（**遺失**）"
    elif summary.baseline_last_verified:
        days_text = (
            f"距今 **{summary.baseline_days_ago} 天**"
            if summary.baseline_days_ago is not None
            else "距今天數未知"
        )
        baseline_note = (
            f"`{summary.baseline_path}`（最後查證：`{summary.baseline_last_verified}`，{days_text}）"
        )
    else:
        baseline_note = f"`{summary.baseline_path}`（未標記 `last_verified_date`）"

    lines: list[str] = [
        "# Prompt & Rules 靜態健檢快篩報告",
        "",
        f"- **目標工作區**：`{summary.workspace}`",
        f"- **Git / 專案根目錄**：`{summary.repo_root}`",
        f"- **官方規範基準檔**：{baseline_note}",
        f"- **已盤點檔案數**：`{len(summary.scanned_files)}` 份",
        (
            f"- **Antigravity 常駐規則總大小**：`{summary.agy_always_on_bytes:,} bytes` "
            f"/ 估算約 `{summary.agy_always_on_est_tokens:,} tokens` "
            f"（佔 `20,000 tokens` 預算之 **{summary.agy_budget_percent}%**）"
        ),
        "",
        "## 1. 設定檔盤點清冊",
        "",
        "| 層級 | 類型 | 適用引擎 | 觸發方式 | 行數 | 大小 (Bytes) | 估算 Tokens | 檔案路徑 |",
        "|---|---|---|---|---:|---:|---:|---|",
    ]

    for rec in summary.scanned_files:
        trig = rec.trigger or "-"
        byte_note = (
            f"{rec.bytes_size:,} (展開 {rec.expanded_bytes:,})"
            if rec.expanded_bytes != rec.bytes_size
            else f"{rec.bytes_size:,}"
        )
        lines.append(
            f"| {rec.scope} | {rec.kind} | {rec.agent} | `{trig}` | "
            f"{rec.lines} | {byte_note} | ~{rec.est_tokens:,} | `{rec.path}` |"
        )

    lines.extend(["", "## 2. 靜態檢查發現項目", ""])
    if not summary.findings:
        lines.append("- （無異常發現：YAML 格式、大小上限、路徑引用與個人規則規範皆通過靜態檢查）")
    else:
        severity_label = {
            "blocking": "🔴 阻斷性問題（無聲丟棄 / 截斷 / 超標）",
            "warning": "🟠 警告（接近上限 / 失效路徑 / 格式疑慮）",
            "personal_rule": "🔵 個人規則對齊提醒",
            "suggestion": "⚪ 結構優化建議",
        }
        for sev_key in ("blocking", "warning", "personal_rule", "suggestion"):
            matched = [f for f in summary.findings if f.severity == sev_key]
            if not matched:
                continue
            lines.append(f"### {severity_label[sev_key]}")
            for item in matched:
                loc = f"{item.file}:{item.line}" if item.line else item.file
                lines.append(f"- `{loc}` — {item.message}")
            lines.append("")

    lines.extend(["## 3. 舊模型高壓字眼快篩（非程式碼區塊）", ""])
    if not summary.legacy_hits:
        lines.append("- （未偵測到全大寫 `CRITICAL`、`IMPORTANT`、`NEVER EVER` 等高壓冗詞）")
    else:
        lines.append(
            f"共偵測到 `{len(summary.legacy_hits)}` 處可能屬舊模型高壓或強化語氣的用詞（請由 AI 依語意判斷是否需要瘦身）："
        )
        lines.append("")
        for hit in summary.legacy_hits:
            lines.append(f"- `{hit.file}:{hit.line}` [`{hit.keyword}`] {hit.snippet}")

    return "\n".join(lines)


def main() -> int:
    """CLI 進入點。"""
    _configure_stdio()
    parser = argparse.ArgumentParser(
        description="針對 Antigravity / AI Agent 規則與技能設定檔執行靜態健檢快篩。"
    )
    parser.add_argument(
        "--workspace",
        default=".",
        help="目標工作區路徑（預設為目前目錄）",
    )
    parser.add_argument(
        "--skip-global",
        action="store_true",
        help="僅掃描工作區，略過使用者家目錄的全域設定",
    )
    parser.add_argument(
        "--baseline",
        default=None,
        help="指定官方規範基準檔路徑（預設讀取同技能下的 references/spec_baseline.md）",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="改以 JSON 格式輸出完整掃描結果",
    )
    args = parser.parse_args()

    ws = Path(args.workspace).expanduser()
    if not ws.exists():
        print(f"[ERROR] 找不到指定工作區：{ws}", file=sys.stderr)
        return 1

    baseline_arg = Path(args.baseline).expanduser() if args.baseline else None
    summary = run_audit(ws, skip_global=args.skip_global, baseline_path=baseline_arg)
    if args.json:
        payload = {
            "workspace": summary.workspace,
            "repo_root": summary.repo_root,
            "baseline_path": summary.baseline_path,
            "baseline_exists": summary.baseline_exists,
            "baseline_last_verified": summary.baseline_last_verified,
            "baseline_days_ago": summary.baseline_days_ago,
            "agy_always_on_bytes": summary.agy_always_on_bytes,
            "agy_always_on_est_tokens": summary.agy_always_on_est_tokens,
            "agy_budget_percent": summary.agy_budget_percent,
            "scanned_files": [asdict(f) for f in summary.scanned_files],
            "findings": [asdict(f) for f in summary.findings],
            "legacy_hits": [asdict(h) for h in summary.legacy_hits],
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(format_markdown(summary))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

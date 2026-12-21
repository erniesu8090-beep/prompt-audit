"""Antigravity / AI Agent 提示詞與規則健檢靜態快篩腳本。

自動盤點工作區與全域層級的規則檔（AGENTS.md、GEMINI.md、CLAUDE.md、rules/*.md）
與技能檔（skills/*/SKILL.md），以確定性邏輯檢查：
1. 檔案大小（Antigravity 24,000 bytes / Codex 32 KiB 上限）、行數（AGENTS.md 200 行上限）與常駐 Token 預算（20,000 tokens）
2. YAML Frontmatter 語法、trigger 合法性、glob 萬用字元引號、巢狀目錄未註冊陷阱與舊 Workflows 殘留檢查
3. 個人全域規則對齊（單一 always_on 規則合併建議、已知的坑 10 條上限、CLAUDE.md 並存檢查、跨引擎同步差異）
4. @[label](path)、相對檔案連結與 opencode.jsonc instructions 路徑有效性檢查（嚴禁輸出機密欄位）
5. 舊模型高壓贅詞快篩（排除 GitHub Markdown Alert 標記）
6. 唯讀安全語法修復預覽（--fix-preview）與單檔 HTML 視覺化報告（--html）

僅使用 Python 3 標準函式庫，跨平台支援 Windows / Linux / macOS。
"""

from __future__ import annotations

import argparse
from datetime import date
import difflib
import hashlib
import html
import json
import re
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

SINGLE_FILE_BYTE_CAP = 24_000
SINGLE_FILE_WARN_BYTES = 20_000
DEFAULT_RULES_TOKEN_BUDGET = 20_000
CODEX_DOC_MAX_BYTES = 32_768
CODEX_DOC_WARN_BYTES = int(CODEX_DOC_MAX_BYTES * 0.85)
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
CAMEL_CASE_TRIGGER_MAP = {
    "alwaysOn": "always_on",
    "modelDecision": "model_decision",
    "alwayson": "always_on",
    "modeldecision": "model_decision",
}
CAMEL_CASE_TRIGGERS = set(CAMEL_CASE_TRIGGER_MAP.keys())
SKILL_NAME_RE = re.compile(r"^[a-z0-9-]+$")

EMBED_LINK_RE = re.compile(r"@\[([^\]]*)\]\(([^)]+)\)")
MD_LINK_RE = re.compile(r"(?<!!)(?<!@)\[([^\]]+)\]\(([^)]+)\)")
FENCED_CODE_RE = re.compile(r"```.*?```|~~~.*?~~~", re.DOTALL)
INLINE_CODE_RE = re.compile(r"`[^`\n]+`")
GITHUB_ALERT_RE = re.compile(r"\[!(?:IMPORTANT|NOTE|TIP|WARNING|CAUTION)\]")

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
    agent: str  # "shared" | "antigravity" | "claude" | "opencode" | "codex"
    bytes_size: int
    expanded_bytes: int
    lines: int
    est_tokens: int
    trigger: str | None = None
    counts_toward_agy_budget: bool = False
    frontmatter: dict[str, Any] = field(default_factory=dict)
    sha256: str = ""
    skill_name: str | None = None


@dataclass
class FixPreview:
    """唯讀安全語法修復的 Unified Diff 預覽。"""

    file: str
    category: str
    description: str
    diff: str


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
    fix_previews: list[FixPreview] = field(default_factory=list)
    agy_always_on_bytes: int = 0
    agy_always_on_est_tokens: int = 0
    agy_budget_percent: float = 0.0
    codex_total_bytes: int = 0
    codex_budget_percent: float = 0.0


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


def _text_sha256(text: str) -> str:
    """將換行正規化為 LF 後計算短 SHA-256 雜湊（12 碼），避免跨平台換行假漂移。"""
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:12]


def _scan_legacy_patterns(
    text: str, file_path: Path, legacy_hits: list[LegacyHit]
) -> None:
    """在非程式碼區段掃描常見舊模型高壓字眼（排除 GitHub Markdown Alert 標記）。"""
    cleaned = _strip_code_preserving_lines(text)
    file_str = str(file_path)
    for line_idx, line in enumerate(cleaned.splitlines(), start=1):
        stripped = line.strip()
        if not stripped:
            continue
        sanitized = GITHUB_ALERT_RE.sub("", line)
        for label, pattern in LEGACY_PATTERNS:
            if pattern.search(sanitized):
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
            sha256=_text_sha256(text),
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
                sha256=_text_sha256(text),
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
                sha256=_text_sha256(text),
                skill_name=folder_name,
            )
        )


def _strip_jsonc(text: str) -> str:
    """安全移除 JSONC 的 // 單行註解、/* */ 多行註解與尾逗號，保留字串內的 //。"""
    out: list[str] = []
    i = 0
    n = len(text)
    in_string = False
    escaped = False

    while i < n:
        ch = text[i]
        if in_string:
            out.append(ch)
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
            i += 1
            continue

        if ch == '"':
            in_string = True
            out.append(ch)
            i += 1
            continue

        if ch == "/" and i + 1 < n and text[i + 1] == "/":
            i += 2
            while i < n and text[i] not in ("\n", "\r"):
                i += 1
            continue

        if ch == "/" and i + 1 < n and text[i + 1] == "*":
            i += 2
            while i + 1 < n and not (text[i] == "*" and text[i + 1] == "/"):
                i += 1
            i += 2
            continue

        out.append(ch)
        i += 1

    cleaned = "".join(out)
    # 移除物件/陣列結尾前的多餘逗號（不在字串內）
    result: list[str] = []
    in_string = False
    escaped = False
    m = len(cleaned)
    j = 0
    while j < m:
        ch = cleaned[j]
        if in_string:
            result.append(ch)
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
            j += 1
            continue
        if ch == '"':
            in_string = True
            result.append(ch)
            j += 1
            continue
        if ch == ",":
            k = j + 1
            while k < m and cleaned[k] in (" ", "\t", "\r", "\n"):
                k += 1
            if k < m and cleaned[k] in ("]", "}"):
                j += 1
                continue
        result.append(ch)
        j += 1
    return "".join(result)


def _audit_opencode_config(
    config_path: Path, base_dir: Path, summary: AuditSummary
) -> None:
    """檢查 opencode.jsonc 的 instructions 路徑有效性（嚴禁讀取或輸出其他機密欄位）。"""
    text, _, bad_utf8 = _read_utf8(config_path)
    file_str = str(config_path)
    if bad_utf8:
        summary.findings.append(
            Finding(
                severity="warning",
                category="encoding",
                file=file_str,
                line=None,
                message="opencode.jsonc 非標準 UTF-8 編碼",
            )
        )
    try:
        parsed = json.loads(_strip_jsonc(text))
    except json.JSONDecodeError as exc:
        summary.findings.append(
            Finding(
                severity="warning",
                category="opencode_invalid_jsonc",
                file=file_str,
                line=exc.lineno,
                message=f"opencode.jsonc 解析失敗（第 {exc.lineno} 行）：{exc.msg}",
            )
        )
        return

    if not isinstance(parsed, dict):
        return
    instructions = parsed.get("instructions")
    if not isinstance(instructions, list):
        return

    for entry in instructions:
        if not isinstance(entry, str) or not entry.strip():
            continue
        raw = entry.strip()
        if raw.lower().startswith(("http://", "https://")):
            continue

        if any(ch in raw for ch in ("*", "?", "[")):
            matched = list(base_dir.glob(raw))
            if not matched:
                summary.findings.append(
                    Finding(
                        severity="warning",
                        category="opencode_missing_instruction",
                        file=file_str,
                        line=None,
                        message=f"opencode.jsonc 的 instructions glob 模式 '{raw}' 未匹配到任何檔案（基準目錄：{base_dir}）",
                    )
                )
            continue

        if raw.startswith("~/") or raw.startswith("~\\"):
            candidate = Path.home() / raw[2:]
        else:
            p = Path(raw)
            candidate = p if p.is_absolute() else (base_dir / p)
        if not candidate.exists():
            summary.findings.append(
                Finding(
                    severity="warning",
                    category="opencode_missing_instruction",
                    file=file_str,
                    line=None,
                    message=f"opencode.jsonc 的 instructions 路徑 '{raw}' 不存在（預期：{candidate}）",
                )
            )


def _audit_deprecated_workflows(wf_dir: Path, summary: AuditSummary) -> None:
    """偵測已於 2026-10-19 停用之 Antigravity 舊 Workflows 殘留檔案。"""
    if not wf_dir.is_dir():
        return
    for wf_file in sorted(wf_dir.rglob("*.md")):
        summary.findings.append(
            Finding(
                severity="blocking",
                category="deprecated_workflow",
                file=str(wf_file),
                line=None,
                message="偵測到已停用之舊 Workflows 殘留（Antigravity 已於 2026-10-19 停用），請遷移為 skills/<name>/SKILL.md",
            )
        )


def _check_cross_engine_sync(summary: AuditSummary) -> None:
    """比對全域主檔與同名全域技能的 SHA-256，偵測版本漂移或部分漏裝。"""
    # 1. 全域主檔漂移檢查
    global_mains = [
        rec
        for rec in summary.scanned_files
        if rec.scope == "global"
        and rec.kind == "instruction"
        and Path(rec.path).name in ("GEMINI.md", "CLAUDE.md", "AGENTS.md")
        and rec.sha256
    ]
    if len(global_mains) >= 2:
        unique_hashes = {rec.sha256 for rec in global_mains}
        if len(unique_hashes) > 1:
            detail = "；".join(
                f"{rec.agent}: {Path(rec.path).name} ({rec.bytes_size:,} B, #{rec.sha256[:8]})"
                for rec in global_mains
            )
            summary.findings.append(
                Finding(
                    severity="warning",
                    category="global_instruction_drift",
                    file="(Global Instructions Sync)",
                    line=None,
                    message=f"跨引擎全域主檔內容不一致：{detail}",
                )
            )

    # 2. 全域同名技能內容漂移與漏裝檢查
    global_skills = [
        rec
        for rec in summary.scanned_files
        if rec.scope == "global" and rec.kind == "skill" and rec.skill_name
    ]
    if not global_skills:
        return

    engine_roots = {rec.agent for rec in global_skills if rec.agent != "shared"}
    by_name: dict[str, list[FileRecord]] = {}
    for rec in global_skills:
        assert rec.skill_name is not None
        by_name.setdefault(rec.skill_name, []).append(rec)

    for skill_name, recs in sorted(by_name.items()):
        hashes = {r.sha256 for r in recs if r.sha256}
        if len(hashes) > 1:
            detail = "；".join(f"{r.agent} (#{r.sha256[:8]})" for r in recs)
            summary.findings.append(
                Finding(
                    severity="warning",
                    category="skill_content_drift",
                    file=f"(Skill: {skill_name})",
                    line=None,
                    message=f"同名全域技能 '{skill_name}' 在不同引擎間內容不一致：{detail}",
                )
            )
        elif len(engine_roots) >= 2:
            present = {r.agent for r in recs if r.agent != "shared"}
            if present and present != engine_roots:
                missing = sorted(engine_roots - present)
                summary.findings.append(
                    Finding(
                        severity="suggestion",
                        category="skill_partial_deploy",
                        file=f"(Skill: {skill_name})",
                        line=None,
                        message=(
                            f"全域技能 '{skill_name}' 僅部署於 {', '.join(sorted(present))}"
                            f"（缺少：{', '.join(missing)}）"
                        ),
                    )
                )


def _build_fix_previews(summary: AuditSummary) -> None:
    """針對確定性語法錯誤產出唯讀 Unified Diff 預覽，絕不修改原檔。"""
    seen_targets: set[tuple[str, str]] = set()
    for finding in summary.findings:
        if finding.category not in (
            "frontmatter_in_standalone",
            "invalid_trigger",
            "unquoted_glob",
        ):
            continue
        target_key = (finding.file, finding.category)
        if target_key in seen_targets:
            continue
        fpath = Path(finding.file)
        if not fpath.is_file():
            continue

        raw_text, _, _ = _read_utf8(fpath)
        orig_lines = raw_text.splitlines(keepends=True)
        new_lines = list(orig_lines)
        desc = ""

        if finding.category == "frontmatter_in_standalone":
            fm = _parse_frontmatter(raw_text)
            if not fm.get("has_frontmatter") or not fm.get("valid"):
                continue
            end_line = int(fm.get("end_line", 0))
            if end_line <= 0:
                continue
            trim_idx = end_line
            while trim_idx < len(new_lines) and not new_lines[trim_idx].strip():
                trim_idx += 1
            new_lines = new_lines[trim_idx:]
            desc = f"移除獨立 {fpath.name} 開頭不支援的 YAML frontmatter"

        elif finding.category == "invalid_trigger":
            if not finding.line or finding.line < 1 or finding.line > len(new_lines):
                continue
            old_line = new_lines[finding.line - 1]
            match = re.match(r"^(\s*trigger\s*:\s*)(\S+)(\s*)$", old_line.rstrip("\r\n"))
            if not match:
                continue
            raw_val = _strip_quotes(match.group(2))
            fixed_val = CAMEL_CASE_TRIGGER_MAP.get(raw_val)
            if not fixed_val:
                continue
            eol = "\r\n" if old_line.endswith("\r\n") else ("\n" if old_line.endswith("\n") else "")
            new_lines[finding.line - 1] = f"{match.group(1)}{fixed_val}{match.group(3)}{eol}"
            desc = f"將駝峰命名 trigger '{raw_val}' 修正為 '{fixed_val}'"

        elif finding.category == "unquoted_glob":
            if not finding.line or finding.line < 1 or finding.line > len(new_lines):
                continue
            old_line = new_lines[finding.line - 1]
            match = re.match(r"^(\s*globs?\s*:\s*)(.+?)(\s*)$", old_line.rstrip("\r\n"))
            if not match:
                continue
            val = match.group(2).strip()
            if not val.startswith("*"):
                continue
            eol = "\r\n" if old_line.endswith("\r\n") else ("\n" if old_line.endswith("\n") else "")
            escaped_val = val.replace('"', '\\"')
            new_lines[finding.line - 1] = f'{match.group(1)}"{escaped_val}"{match.group(3)}{eol}'
            desc = f"為以 * 開頭的 glob 值加上雙引號（{val}）"

        if new_lines == orig_lines:
            continue
        diff_text = "".join(
            difflib.unified_diff(
                orig_lines,
                new_lines,
                fromfile=f"a/{fpath.name}",
                tofile=f"b/{fpath.name}",
            )
        )
        if diff_text:
            seen_targets.add(target_key)
            summary.fix_previews.append(
                FixPreview(
                    file=finding.file,
                    category=finding.category,
                    description=desc,
                    diff=diff_text,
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
    build_fixes: bool = False,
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

            wf_dir = dot_dir / "workflows"
            if wf_dir.is_dir() and _mark_visited(wf_dir):
                _audit_deprecated_workflows(wf_dir, summary)

        opencode_cfg = directory / "opencode.jsonc"
        if opencode_cfg.is_file() and _mark_visited(opencode_cfg):
            _audit_opencode_config(opencode_cfg, directory, summary)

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
            (home / ".codex" / "AGENTS.md", "codex"),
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
            g_wf = gemini_cfg / "workflows"
            if g_wf.is_dir() and _mark_visited(g_wf):
                _audit_deprecated_workflows(g_wf, summary)

        agy_global_wf = home / ".gemini" / "antigravity" / "global_workflows"
        if agy_global_wf.is_dir() and _mark_visited(agy_global_wf):
            _audit_deprecated_workflows(agy_global_wf, summary)

        agy_cli_dir = home / ".gemini" / "antigravity-cli"
        if agy_cli_dir.is_dir():
            cli_rules_entries = _load_registered_entries(agy_cli_dir / "rules.json")
            cli_skills_entries = _load_registered_entries(agy_cli_dir / "skills.json")
            cli_rules = agy_cli_dir / "rules"
            if cli_rules.is_dir() and _mark_visited(cli_rules):
                _audit_rules_dir(
                    cli_rules, "global", "antigravity", cli_rules_entries, repo_root, summary
                )
            cli_skills = agy_cli_dir / "skills"
            if cli_skills.is_dir() and _mark_visited(cli_skills):
                _audit_skills_dir(
                    cli_skills, "global", "antigravity", cli_skills_entries, repo_root, summary
                )

        g_opencode_cfg = home / ".config" / "opencode" / "opencode.jsonc"
        if g_opencode_cfg.is_file() and _mark_visited(g_opencode_cfg):
            _audit_opencode_config(g_opencode_cfg, g_opencode_cfg.parent, summary)

        for agent_name, rules_p, skills_p in (
            ("claude", home / ".claude" / "rules", home / ".claude" / "skills"),
            ("opencode", None, home / ".config" / "opencode" / "skills"),
            ("codex", None, home / ".codex" / "skills"),
            ("shared", None, home / ".agents" / "skills"),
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

    # 4. 彙整 Codex CLI 合併規則上限（32 KiB）
    codex_bytes = sum(
        rec.bytes_size
        for rec in summary.scanned_files
        if rec.kind == "instruction"
        and (
            rec.agent == "codex"
            or (rec.scope == "workspace" and Path(rec.path).name == "AGENTS.md")
        )
    )
    summary.codex_total_bytes = codex_bytes
    summary.codex_budget_percent = round(
        (codex_bytes / CODEX_DOC_MAX_BYTES) * 100.0, 1
    )
    if codex_bytes > CODEX_DOC_MAX_BYTES:
        summary.findings.append(
            Finding(
                severity="blocking",
                category="codex_doc_cap",
                file="(Codex Combined AGENTS.md Total)",
                line=None,
                message=f"Codex 合併規則大小達 {codex_bytes:,} bytes，超過預設 32 KiB（32,768 bytes）上限",
            )
        )
    elif codex_bytes >= CODEX_DOC_WARN_BYTES:
        summary.findings.append(
            Finding(
                severity="warning",
                category="codex_doc_warn",
                file="(Codex Combined AGENTS.md Total)",
                line=None,
                message=f"Codex 合併規則大小達 {codex_bytes:,} bytes（佔 32 KiB 上限之 {summary.codex_budget_percent}%），建議適度精簡",
            )
        )

    # 5. 跨引擎同步差異偵測
    _check_cross_engine_sync(summary)

    # 6. 唯讀安全語法修復 Diff 預覽
    if build_fixes:
        _build_fix_previews(summary)

    return summary


def _display_records(
    records: list[FileRecord], merge_skills: bool
) -> list[dict[str, Any]]:
    """準備清冊顯示列；啟用 merge_skills 時將跨引擎完全一致的同名全域技能收斂為單列。"""
    if not merge_skills:
        return [
            {
                "scope": r.scope,
                "kind": r.kind,
                "agent": r.agent,
                "trigger": r.trigger or "-",
                "lines": r.lines,
                "byte_note": (
                    f"{r.bytes_size:,} (展開 {r.expanded_bytes:,})"
                    if r.expanded_bytes != r.bytes_size
                    else f"{r.bytes_size:,}"
                ),
                "est_tokens": r.est_tokens,
                "path": r.path,
            }
            for r in records
        ]

    rows: list[dict[str, Any]] = []
    skill_groups: dict[tuple[str, str], list[FileRecord]] = {}
    group_order: list[tuple[str, str]] = []

    for r in records:
        if r.scope == "global" and r.kind == "skill" and r.skill_name and r.sha256:
            key = (r.skill_name, r.sha256)
            if key not in skill_groups:
                skill_groups[key] = []
                group_order.append(key)
            skill_groups[key].append(r)
        else:
            rows.append(
                {
                    "scope": r.scope,
                    "kind": r.kind,
                    "agent": r.agent,
                    "trigger": r.trigger or "-",
                    "lines": r.lines,
                    "byte_note": (
                        f"{r.bytes_size:,} (展開 {r.expanded_bytes:,})"
                        if r.expanded_bytes != r.bytes_size
                        else f"{r.bytes_size:,}"
                    ),
                    "est_tokens": r.est_tokens,
                    "path": r.path,
                }
            )

    for key in group_order:
        grp = skill_groups[key]
        first = grp[0]
        if len(grp) == 1:
            rows.append(
                {
                    "scope": first.scope,
                    "kind": first.kind,
                    "agent": first.agent,
                    "trigger": first.trigger or "-",
                    "lines": first.lines,
                    "byte_note": f"{first.bytes_size:,}",
                    "est_tokens": first.est_tokens,
                    "path": first.path,
                }
            )
        else:
            agents = ", ".join(sorted({g.agent for g in grp}))
            rows.append(
                {
                    "scope": "global",
                    "kind": "skill",
                    "agent": agents,
                    "trigger": first.trigger or "-",
                    "lines": first.lines,
                    "byte_note": f"{first.bytes_size:,}",
                    "est_tokens": first.est_tokens,
                    "path": f"{key[0]} ({len(grp)} 處一致, #{key[1][:8]})",
                }
            )
    return rows


def format_markdown(
    summary: AuditSummary, merge_skills: bool = True, include_fixes: bool = False
) -> str:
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

    display_rows = _display_records(summary.scanned_files, merge_skills=merge_skills)
    merged_note = (
        f"（顯示 `{len(display_rows)}` 列，已收斂同名一致技能）"
        if merge_skills and len(display_rows) < len(summary.scanned_files)
        else ""
    )

    lines: list[str] = [
        "# Prompt & Rules 靜態健檢快篩報告",
        "",
        f"- **目標工作區**：`{summary.workspace}`",
        f"- **Git / 專案根目錄**：`{summary.repo_root}`",
        f"- **官方規範基準檔**：{baseline_note}",
        f"- **已盤點檔案數**：`{len(summary.scanned_files)}` 份{merged_note}",
        (
            f"- **Antigravity 常駐規則總大小**：`{summary.agy_always_on_bytes:,} bytes` "
            f"/ 估算約 `{summary.agy_always_on_est_tokens:,} tokens` "
            f"（佔 `20,000 tokens` 預算之 **{summary.agy_budget_percent}%**）"
        ),
        (
            f"- **Codex 合併規則大小**：`{summary.codex_total_bytes:,} bytes` "
            f"（佔 `32 KiB / 32,768 bytes` 上限之 **{summary.codex_budget_percent}%**）"
        ),
        "",
        "## 1. 設定檔盤點清冊",
        "",
        "| 層級 | 類型 | 適用引擎 | 觸發方式 | 行數 | 大小 (Bytes) | 估算 Tokens | 檔案路徑 / 技能 |",
        "|---|---|---|---|---:|---:|---:|---|",
    ]

    for row in display_rows:
        lines.append(
            f"| {row['scope']} | {row['kind']} | {row['agent']} | `{row['trigger']}` | "
            f"{row['lines']} | {row['byte_note']} | ~{row['est_tokens']:,} | `{row['path']}` |"
        )

    lines.extend(["", "## 2. 靜態檢查發現項目", ""])
    if not summary.findings:
        lines.append("- （無異常發現：YAML 格式、大小上限、路徑引用、跨引擎同步與個人規則規範皆通過靜態檢查）")
    else:
        severity_label = {
            "blocking": "🔴 阻斷性問題（無聲丟棄 / 舊 Workflows / 截斷超標）",
            "warning": "🟠 警告（接近上限 / 失效路徑 / 跨引擎漂移）",
            "personal_rule": "🔵 個人規則對齊提醒",
            "suggestion": "⚪ 結構優化與同步建議",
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

    lines.extend(["## 3. 舊模型高壓字眼快篩（非程式碼區塊，已排除 GitHub Alert）", ""])
    if not summary.legacy_hits:
        lines.append("- （未偵測到全大寫 `CRITICAL`、`IMPORTANT`、`NEVER EVER` 等高壓冗詞）")
    else:
        lines.append(
            f"共偵測到 `{len(summary.legacy_hits)}` 處可能屬舊模型高壓或強化語氣的用詞（請由 AI 依語意判斷是否需要瘦身）："
        )
        lines.append("")
        for hit in summary.legacy_hits:
            lines.append(f"- `{hit.file}:{hit.line}` [`{hit.keyword}`] {hit.snippet}")

    if include_fixes:
        lines.extend(["", "## 4. 安全語法修復 Diff 預覽（唯讀，未修改原檔）", ""])
        if not summary.fix_previews:
            lines.append("- （目前無可自動產生預覽之確定性語法錯誤）")
        else:
            for fp in summary.fix_previews:
                lines.append(f"### `{fp.file}` — {fp.description}")
                lines.append("```diff")
                lines.append(fp.diff.rstrip("\n"))
                lines.append("```")
                lines.append("")

    return "\n".join(lines)


def format_html(
    summary: AuditSummary, merge_skills: bool = True, include_fixes: bool = False
) -> str:
    """產出零外部依賴、暖米白＋石墨炭灰風格的單檔 HTML 視覺化報告。"""
    esc = html.escape
    display_rows = _display_records(summary.scanned_files, merge_skills=merge_skills)
    counts = {
        sev: sum(1 for f in summary.findings if f.severity == sev)
        for sev in ("blocking", "warning", "personal_rule", "suggestion")
    }
    sev_labels = {
        "blocking": "阻斷性",
        "warning": "警告",
        "personal_rule": "個人規則",
        "suggestion": "建議",
    }

    agy_pct_clamped = min(100.0, max(0.0, summary.agy_budget_percent))
    codex_pct_clamped = min(100.0, max(0.0, summary.codex_budget_percent))
    agy_bar_color = (
        "#B91C1C"
        if summary.agy_budget_percent > 100
        else ("#C2410C" if summary.agy_budget_percent >= 80 else "#0F766E")
    )
    codex_bar_color = (
        "#B91C1C"
        if summary.codex_budget_percent > 100
        else ("#C2410C" if summary.codex_budget_percent >= 85 else "#4D7C0F")
    )

    baseline_text = (
        f"{summary.baseline_last_verified}（距今 {summary.baseline_days_ago} 天）"
        if summary.baseline_exists and summary.baseline_last_verified
        else ("基準檔遺失" if not summary.baseline_exists else "未標記日期")
    )

    findings_html_parts: list[str] = []
    for item in summary.findings:
        loc = f"{item.file}:{item.line}" if item.line else item.file
        search_blob = esc(f"{item.severity} {item.category} {loc} {item.message}".lower())
        findings_html_parts.append(
            f'<div class="finding-card sev-{esc(item.severity)}" data-sev="{esc(item.severity)}" data-text="{search_blob}">'
            f'<div class="finding-meta">'
            f'<span class="tag tag-{esc(item.severity)}">{esc(sev_labels.get(item.severity, item.severity))}</span>'
            f'<code class="loc">{esc(loc)}</code>'
            f"</div>"
            f'<div class="finding-msg">{esc(item.message)}</div>'
            f"</div>"
        )
    findings_html = (
        "\n".join(findings_html_parts)
        if findings_html_parts
        else '<div class="empty-state">無異常發現，所有靜態檢查項目皆通過。</div>'
    )

    table_rows_html = "\n".join(
        f"<tr>"
        f"<td>{esc(r['scope'])}</td>"
        f"<td>{esc(r['kind'])}</td>"
        f"<td>{esc(r['agent'])}</td>"
        f"<td><code>{esc(r['trigger'])}</code></td>"
        f'<td class="num">{r["lines"]}</td>'
        f'<td class="num">{esc(r["byte_note"])}</td>'
        f'<td class="num">~{r["est_tokens"]:,}</td>'
        f'<td><code class="path-cell">{esc(r["path"])}</code></td>'
        f"</tr>"
        for r in display_rows
    )

    legacy_html = (
        "\n".join(
            f'<div class="legacy-item">'
            f'<span class="tag tag-suggestion">{esc(h.keyword)}</span> '
            f'<code class="loc">{esc(h.file)}:{h.line}</code> '
            f'<span class="legacy-snip">{esc(h.snippet)}</span>'
            f"</div>"
            for h in summary.legacy_hits
        )
        if summary.legacy_hits
        else '<div class="empty-state">未偵測到高壓冗詞（已排除 GitHub Markdown Alert）。</div>'
    )

    fixes_section = ""
    if include_fixes:
        if summary.fix_previews:
            fix_cards = "\n".join(
                f'<details class="fix-card">'
                f"<summary><strong>{esc(fp.description)}</strong> — <code>{esc(fp.file)}</code></summary>"
                f'<pre class="diff-view">{esc(fp.diff)}</pre>'
                f"</details>"
                for fp in summary.fix_previews
            )
        else:
            fix_cards = '<div class="empty-state">目前無可自動產生預覽之確定性語法錯誤。</div>'
        fixes_section = f'<section class="panel"><h2>安全語法修復 Diff 預覽（唯讀）</h2>{fix_cards}</section>'

    template = r"""<!DOCTYPE html>
<html lang="zh-Hant">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Prompt Audit 健檢報告</title>
<style>
  :root {
    --bg: #FAF7F2;
    --surface: #F6F4EE;
    --card: #FCFBF8;
    --ink: #1E2022;
    --muted: #5C6166;
    --line: #E5E0D5;
    --red: #B91C1C;
    --orange: #C2410C;
    --teal: #0F766E;
    --moss: #4D7C0F;
    --slate: #475569;
  }
  * { box-sizing: border-box; }
  body {
    margin: 0;
    font-family: "Noto Sans TC", "Microsoft JhengHei", system-ui, -apple-system, sans-serif;
    background-color: var(--bg);
    background-image: radial-gradient(#DED7C8 0.7px, transparent 0.7px);
    background-size: 16px 16px;
    color: var(--ink);
    line-height: 1.5;
  }
  .wrap { max-width: 1180px; margin: 0 auto; padding: 24px 20px 48px; }
  header {
    background: var(--ink);
    color: #FAF7F2;
    padding: 18px 22px;
    border-radius: 6px;
    margin-bottom: 18px;
    display: flex;
    flex-wrap: wrap;
    justify-content: space-between;
    align-items: center;
    gap: 12px;
  }
  header h1 { margin: 0; font-size: 1.25rem; letter-spacing: 0.02em; }
  .header-meta { font-size: 0.85rem; color: #D8D3C8; }
  .kpi-grid {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(170px, 1fr));
    gap: 12px;
    margin-bottom: 16px;
  }
  .kpi {
    background: var(--card);
    border: 1px solid var(--line);
    border-radius: 6px;
    padding: 12px 14px;
  }
  .kpi-label { font-size: 0.78rem; color: var(--muted); }
  .kpi-value { font-size: 1.35rem; font-weight: 700; margin-top: 2px; }
  .kpi.blocking { border-left: 4px solid var(--red); }
  .kpi.warning { border-left: 4px solid var(--orange); }
  .kpi.personal { border-left: 4px solid var(--teal); }
  .kpi.suggestion { border-left: 4px solid var(--moss); }
  .panel {
    background: var(--card);
    border: 1px solid var(--line);
    border-radius: 6px;
    padding: 16px 18px;
    margin-bottom: 16px;
  }
  .panel h2 {
    margin: 0 0 12px;
    font-size: 1.02rem;
    border-bottom: 1px solid var(--line);
    padding-bottom: 6px;
  }
  .meter { margin-bottom: 12px; }
  .meter:last-child { margin-bottom: 0; }
  .meter-head { display: flex; justify-content: space-between; font-size: 0.86rem; margin-bottom: 5px; }
  .meter-track {
    height: 12px;
    background: var(--surface);
    border: 1px solid var(--line);
    border-radius: 4px;
    overflow: hidden;
  }
  .meter-fill { height: 100%; border-radius: 3px; }
  .toolbar { display: flex; flex-wrap: wrap; gap: 8px; margin-bottom: 12px; align-items: center; }
  .filter-btn {
    border: 1px solid var(--line);
    background: var(--surface);
    color: var(--ink);
    padding: 5px 10px;
    border-radius: 4px;
    cursor: pointer;
    font-size: 0.82rem;
  }
  .filter-btn.active { background: var(--ink); color: #FAF7F2; border-color: var(--ink); }
  .search-box {
    margin-left: auto;
    padding: 5px 10px;
    border: 1px solid var(--line);
    border-radius: 4px;
    background: #FFFFFF;
    color: var(--ink);
    font-size: 0.85rem;
    min-width: 210px;
  }
  .finding-card {
    background: var(--surface);
    border: 1px solid var(--line);
    border-radius: 6px;
    padding: 10px 12px;
    margin-bottom: 8px;
  }
  .finding-card.sev-blocking { border-left: 4px solid var(--red); }
  .finding-card.sev-warning { border-left: 4px solid var(--orange); }
  .finding-card.sev-personal_rule { border-left: 4px solid var(--teal); }
  .finding-card.sev-suggestion { border-left: 4px solid var(--moss); }
  .finding-meta { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; margin-bottom: 4px; }
  .finding-msg { font-size: 0.9rem; }
  .tag {
    display: inline-block;
    padding: 1px 7px;
    border-radius: 4px;
    font-size: 0.75rem;
    font-weight: 700;
    color: #FAF7F2;
  }
  .tag-blocking { background: var(--red); }
  .tag-warning { background: var(--orange); }
  .tag-personal_rule { background: var(--teal); }
  .tag-suggestion { background: var(--slate); }
  code { font-family: Consolas, "Cascadia Mono", ui-monospace, monospace; font-size: 0.82rem; }
  .loc { color: var(--muted); word-break: break-all; }
  .table-wrap { overflow-x: auto; }
  table { width: 100%; border-collapse: collapse; font-size: 0.84rem; }
  th, td { border-bottom: 1px solid var(--line); padding: 7px 8px; text-align: left; }
  th { background: var(--surface); font-weight: 700; white-space: nowrap; }
  td.num, th.num { text-align: right; white-space: nowrap; }
  .path-cell { word-break: break-all; }
  .legacy-item { padding: 6px 0; border-bottom: 1px solid var(--line); font-size: 0.85rem; }
  .legacy-item:last-child { border-bottom: none; }
  .legacy-snip { color: var(--muted); }
  .empty-state { color: var(--muted); font-size: 0.9rem; padding: 8px 0; }
  .fix-card {
    border: 1px solid var(--line);
    border-radius: 6px;
    padding: 8px 12px;
    margin-bottom: 10px;
    background: var(--surface);
  }
  .fix-card summary { cursor: pointer; font-size: 0.9rem; }
  .diff-view {
    margin: 10px 0 2px;
    padding: 10px;
    background: #1E2022;
    color: #F6F4EE;
    border-radius: 4px;
    overflow-x: auto;
    font-size: 0.8rem;
  }
</style>
</head>
<body>
<div class="wrap">
  <header>
    <div>
      <h1>Prompt &amp; Rules 靜態健檢報告</h1>
      <div class="header-meta">工作區：__WORKSPACE__</div>
    </div>
    <div class="header-meta">規範基準：__BASELINE__</div>
  </header>

  <div class="kpi-grid">
    <div class="kpi"><div class="kpi-label">已盤點檔案</div><div class="kpi-value">__TOTAL_FILES__</div></div>
    <div class="kpi blocking"><div class="kpi-label">阻斷性問題</div><div class="kpi-value">__CNT_BLOCKING__</div></div>
    <div class="kpi warning"><div class="kpi-label">警告</div><div class="kpi-value">__CNT_WARNING__</div></div>
    <div class="kpi personal"><div class="kpi-label">個人規則提醒</div><div class="kpi-value">__CNT_PERSONAL__</div></div>
    <div class="kpi suggestion"><div class="kpi-label">結構 / 同步建議</div><div class="kpi-value">__CNT_SUGGESTION__</div></div>
  </div>

  <section class="panel">
    <h2>規則預算水位</h2>
    <div class="meter">
      <div class="meter-head">
        <span><strong>Antigravity 常駐規則</strong>（__AGY_BYTES__ bytes）</span>
        <span>估算 ~__AGY_TOKENS__ / 20,000 tokens（__AGY_PCT__%）</span>
      </div>
      <div class="meter-track"><div class="meter-fill" style="width:__AGY_WIDTH__%;background:__AGY_COLOR__;"></div></div>
    </div>
    <div class="meter">
      <div class="meter-head">
        <span><strong>Codex CLI 合併規則</strong></span>
        <span>__CODEX_BYTES__ / 32,768 bytes（__CODEX_PCT__%）</span>
      </div>
      <div class="meter-track"><div class="meter-fill" style="width:__CODEX_WIDTH__%;background:__CODEX_COLOR__;"></div></div>
    </div>
  </section>

  <section class="panel">
    <h2>靜態檢查發現項目</h2>
    <div class="toolbar">
      <button type="button" class="filter-btn active" data-filter="all">全部</button>
      <button type="button" class="filter-btn" data-filter="blocking">阻斷性</button>
      <button type="button" class="filter-btn" data-filter="warning">警告</button>
      <button type="button" class="filter-btn" data-filter="personal_rule">個人規則</button>
      <button type="button" class="filter-btn" data-filter="suggestion">建議</button>
      <input type="search" id="finding-search" class="search-box" placeholder="搜尋路徑或訊息關鍵字...">
    </div>
    <div id="findings-list">
      __FINDINGS_HTML__
    </div>
  </section>

  __FIXES_SECTION__

  <section class="panel">
    <h2>設定檔盤點清冊</h2>
    <div class="table-wrap">
      <table>
        <thead>
          <tr><th>層級</th><th>類型</th><th>適用引擎</th><th>觸發</th><th class="num">行數</th><th class="num">大小 (Bytes)</th><th class="num">估算 Tokens</th><th>檔案路徑 / 技能</th></tr>
        </thead>
        <tbody>
          __TABLE_ROWS__
        </tbody>
      </table>
    </div>
  </section>

  <section class="panel">
    <h2>舊模型高壓字眼快篩（已排除 GitHub Alert）</h2>
    __LEGACY_HTML__
  </section>
</div>
<script>
(function () {
  var activeSev = "all";
  var btns = document.querySelectorAll(".filter-btn");
  var searchInput = document.getElementById("finding-search");
  var cards = document.querySelectorAll(".finding-card");

  function applyFilter() {
    var q = (searchInput.value || "").trim().toLowerCase();
    for (var i = 0; i < cards.length; i++) {
      var card = cards[i];
      var sev = card.getAttribute("data-sev") || "";
      var txt = card.getAttribute("data-text") || "";
      var matchSev = (activeSev === "all" || sev === activeSev);
      var matchTxt = (!q || txt.indexOf(q) !== -1);
      card.style.display = (matchSev && matchTxt) ? "" : "none";
    }
  }

  for (var b = 0; b < btns.length; b++) {
    btns[b].addEventListener("click", function () {
      for (var k = 0; k < btns.length; k++) {
        btns[k].classList.remove("active");
      }
      this.classList.add("active");
      activeSev = this.getAttribute("data-filter") || "all";
      applyFilter();
    });
  }
  searchInput.addEventListener("input", applyFilter);
})();
</script>
</body>
</html>
"""
    replacements = {
        "__WORKSPACE__": esc(summary.workspace),
        "__BASELINE__": esc(baseline_text),
        "__TOTAL_FILES__": str(len(summary.scanned_files)),
        "__CNT_BLOCKING__": str(counts["blocking"]),
        "__CNT_WARNING__": str(counts["warning"]),
        "__CNT_PERSONAL__": str(counts["personal_rule"]),
        "__CNT_SUGGESTION__": str(counts["suggestion"]),
        "__AGY_BYTES__": f"{summary.agy_always_on_bytes:,}",
        "__AGY_TOKENS__": f"{summary.agy_always_on_est_tokens:,}",
        "__AGY_PCT__": str(summary.agy_budget_percent),
        "__AGY_WIDTH__": str(agy_pct_clamped),
        "__AGY_COLOR__": agy_bar_color,
        "__CODEX_BYTES__": f"{summary.codex_total_bytes:,}",
        "__CODEX_PCT__": str(summary.codex_budget_percent),
        "__CODEX_WIDTH__": str(codex_pct_clamped),
        "__CODEX_COLOR__": codex_bar_color,
        "__FINDINGS_HTML__": findings_html,
        "__FIXES_SECTION__": fixes_section,
        "__TABLE_ROWS__": table_rows_html,
        "__LEGACY_HTML__": legacy_html,
    }
    for token, value in replacements.items():
        template = template.replace(token, value)
    return template


def main() -> int:
    """CLI 進入點。"""
    _configure_stdio()
    parser = argparse.ArgumentParser(
        description="針對 Antigravity / Claude Code / OpenCode / Codex 規則與技能設定檔執行靜態健檢快篩。"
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
    parser.add_argument(
        "--html",
        default=None,
        help="將單檔 HTML 視覺化報告輸出至指定路徑",
    )
    parser.add_argument(
        "--fix-preview",
        action="store_true",
        help="針對確定性語法錯誤產出唯讀 Unified Diff 預覽（不修改原檔）",
    )
    parser.add_argument(
        "--no-merge-skills",
        action="store_true",
        help="展開所有引擎的同名技能原始列（預設收斂一致技能）",
    )
    args = parser.parse_args()

    ws = Path(args.workspace).expanduser()
    if not ws.exists():
        print(f"[ERROR] 找不到指定工作區：{ws}", file=sys.stderr)
        return 1

    baseline_arg = Path(args.baseline).expanduser() if args.baseline else None
    summary = run_audit(
        ws,
        skip_global=args.skip_global,
        baseline_path=baseline_arg,
        build_fixes=args.fix_preview,
    )
    merge_skills = not args.no_merge_skills

    if args.html:
        html_path = Path(args.html).expanduser()
        html_path.parent.mkdir(parents=True, exist_ok=True)
        html_content = format_html(
            summary, merge_skills=merge_skills, include_fixes=args.fix_preview
        )
        html_path.write_text(html_content, encoding="utf-8")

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
            "codex_total_bytes": summary.codex_total_bytes,
            "codex_budget_percent": summary.codex_budget_percent,
            "scanned_files": [asdict(f) for f in summary.scanned_files],
            "findings": [asdict(f) for f in summary.findings],
            "legacy_hits": [asdict(h) for h in summary.legacy_hits],
            "fix_previews": [asdict(p) for p in summary.fix_previews],
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(
            format_markdown(
                summary, merge_skills=merge_skills, include_fixes=args.fix_preview
            )
        )
        if args.html:
            print(f"\n[OK] 已輸出單檔 HTML 報告：{Path(args.html).expanduser().resolve()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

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
import difflib
import hashlib
import html
import json
import re
import sys
from dataclasses import asdict, dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any

try:
    import tomllib
except ImportError:
    tomllib = None

SINGLE_FILE_BYTE_CAP = 24_000
SINGLE_FILE_WARN_BYTES = 20_000
DEFAULT_RULES_TOKEN_BUDGET = 20_000
CODEX_DOC_MAX_BYTES = 32_768
CODEX_DOC_WARN_BYTES = int(CODEX_DOC_MAX_BYTES * 0.85)
AGENTS_MD_MAX_LINES = 200
KNOWN_PITS_MAX_ITEMS = 10
SKILL_MD_MAX_LINES = 500
PATCH_EXPIRE_DAYS = 90
MEMORY_STALE_DAYS = 60
EXCLUDED_DIR_NAMES = {
    ".git",
    ".venv",
    "venv",
    "node_modules",
    "backup",
    "backups",
    "dist",
    "build",
    "__pycache__",
    ".ruff_cache",
}
STALE_MEMORY_KEYWORDS = ("install.bat home", "install.bat company")
PATCH_TAG_RE = re.compile(r"\[補丁\s+(\d{4}-\d{2}(?:-\d{2})?)\]")
HARDCODED_MODEL_RE = re.compile(
    r"\b(?:"
    r"Neon\s+(?:Low|Medium|High|Extra\s+High)"
    r"|Orchestrator\s*\([^)]+\)"
    r"|Gemini\s+(?:3\.8|4\s+(?:Argon|Carbon|Hydrogen|Neon)|Helium)(?:\s+(?:Flash|Low|Medium|High|Extra\s+High))?"
    r"|Claude\s+(?:3\.5|3\.7|4(?:\.\d)?)\s+(?:Sonnet|Opus|Haiku)"
    r")\b"
)
TECH_TAG_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("Web/UI", re.compile(r"HTML|CSS|JS|前端|Web|網頁|WebView2|PWA|UI", re.IGNORECASE)),
    ("FastAPI/Flask", re.compile(r"FastAPI|Flask|uvicorn", re.IGNORECASE)),
    ("Gemini API", re.compile(r"Gemini\s*API|GEMINI_API_KEY|genai", re.IGNORECASE)),
    ("Colab", re.compile(r"Colab|google-colab-cli", re.IGNORECASE)),
    ("Cloudflare", re.compile(r"Cloudflare|Workers|Pages", re.IGNORECASE)),
    ("NAS/Docker", re.compile(r"\bNAS\b|Docker|docker-compose|Dockerfile", re.IGNORECASE)),
    ("Android/ADB", re.compile(r"Android|\bADB\b", re.IGNORECASE)),
    ("PDF/Office", re.compile(r"\bPDF\b|Word|Excel|PowerPoint|\.docx|\.xlsx|\.pptx|openpyxl|python-docx", re.IGNORECASE)),
    ("股市交易", re.compile(r"股市|股票|Shioaji|永豐|K線|1\s*分\s*K|交易", re.IGNORECASE)),
]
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
class PatchTagHit:
    """[補丁 YYYY-MM] 補償條文標記。"""

    file: str
    line: int
    tag_date: str
    days_old: int | None
    expired: bool
    snippet: str


@dataclass
class ModelPinHit:
    """寫死特定模型代號或檔位之提醒。"""

    file: str
    line: int
    matched_text: str
    snippet: str


@dataclass
class HarnessLayerItem:
    """Harness 擴充層（Hooks / Plugins / MCP / Memory）單筆盤點紀錄。"""

    layer: str  # "hooks" | "plugins" | "mcp" | "memory"
    scope: str  # "workspace" | "global"
    agent: str  # "antigravity" | "claude" | "opencode" | "shared"
    name: str
    path: str
    status: str  # "ok" | "not_configured" | "warning" | "error" | "stale"
    detail: str


@dataclass
class ProjectOverview:
    """全工作區單一專案摘要（供 --all-projects 模式使用）。"""

    name: str
    rel_path: str
    has_agents_md: bool
    agents_md_lines: int
    known_pits_count: int
    on_demand_plugins: str
    tech_tags: list[str]
    progress_last_modified_days: int | None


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
    patch_hits: list[PatchTagHit] = field(default_factory=list)
    model_pin_hits: list[ModelPinHit] = field(default_factory=list)
    harness_items: list[HarnessLayerItem] = field(default_factory=list)
    project_overviews: list[ProjectOverview] = field(default_factory=list)
    canary_evals_path: str | None = None
    canary_evals_days_ago: int | None = None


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


def _parse_patch_date(date_str: str) -> date | None:
    """解析 [補丁 YYYY-MM] 或 [補丁 YYYY-MM-DD] 為日期物件。"""
    try:
        if len(date_str) == 7:
            return date.fromisoformat(f"{date_str}-01")
        return date.fromisoformat(date_str)
    except ValueError:
        return None


def _is_reference_doc(file_path: Path) -> bool:
    """判斷是否為純查證/基準紀錄檔（避免歷史紀錄觸發寫死模型代號提醒）。"""
    lower_parts = {p.lower() for p in file_path.parts}
    name_lower = file_path.name.lower()
    if name_lower in (
        "spec_baseline.md",
        "04_coding_agent_features_table.md",
        "06_verification_sources.md",
        "progress.md",
    ):
        return True
    return "docs" in lower_parts or "references" in lower_parts


def _scan_subtraction_markers(
    text: str,
    file_path: Path,
    summary: AuditSummary,
    check_model_pins: bool = True,
) -> None:
    """掃描 [補丁 YYYY-MM] 到期標記與寫死特定模型代號之提醒。"""
    cleaned = _strip_code_preserving_lines(text)
    file_str = str(file_path)
    today = date.today()
    skip_model_pins = (not check_model_pins) or _is_reference_doc(file_path)

    for line_idx, line in enumerate(cleaned.splitlines(), start=1):
        stripped = line.strip()
        if not stripped:
            continue
        snippet = stripped[:100] + ("..." if len(stripped) > 100 else "")

        for p_match in PATCH_TAG_RE.finditer(line):
            raw_date = p_match.group(1)
            parsed = _parse_patch_date(raw_date)
            days_old = (today - parsed).days if parsed is not None else None
            expired = days_old is not None and days_old >= PATCH_EXPIRE_DAYS
            summary.patch_hits.append(
                PatchTagHit(
                    file=file_str,
                    line=line_idx,
                    tag_date=raw_date,
                    days_old=days_old,
                    expired=expired,
                    snippet=snippet,
                )
            )
            if expired:
                summary.findings.append(
                    Finding(
                        severity="suggestion",
                        category="patch_tag_expired",
                        file=file_str,
                        line=line_idx,
                        message=(
                            f"偵測到 [補丁 {raw_date}] 已滿 {days_old} 天（>= {PATCH_EXPIRE_DAYS} 天），"
                            "建議透過消融測試評估是否可移除"
                        ),
                    )
                )

        if not skip_model_pins:
            m_match = HARDCODED_MODEL_RE.search(line)
            if m_match:
                matched_text = m_match.group(0)
                summary.model_pin_hits.append(
                    ModelPinHit(
                        file=file_str,
                        line=line_idx,
                        matched_text=matched_text,
                        snippet=snippet,
                    )
                )
                summary.findings.append(
                    Finding(
                        severity="suggestion",
                        category="hardcoded_model_name",
                        file=file_str,
                        line=line_idx,
                        message=(
                            f"偵測到寫死模型代號／檔位 '{matched_text}'，"
                            "模型更迭快，建議評估改指統一對照文件（如 docs/03）以降低維護成本"
                        ),
                    )
                )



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
    _scan_subtraction_markers(text, path, summary, check_model_pins=True)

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
        _scan_subtraction_markers(text, md_file, summary, check_model_pins=True)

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
        _scan_subtraction_markers(text, skill_file, summary, check_model_pins=False)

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


def _file_age_days(path: Path, today: date | None = None) -> int | None:
    """取得檔案最後修改距今天數。"""
    try:
        mtime_date = datetime.fromtimestamp(path.stat().st_mtime).date()
    except OSError:
        return None
    ref = today or date.today()
    return max(0, (ref - mtime_date).days)


def _audit_hooks_json(path: Path, scope: str, agent: str, summary: AuditSummary) -> None:
    """檢查 hooks.json 語法與已設定事件數。"""
    file_str = str(path)
    if not path.is_file():
        summary.harness_items.append(
            HarnessLayerItem(
                layer="hooks",
                scope=scope,
                agent=agent,
                name=path.name,
                path=file_str,
                status="not_configured",
                detail="尚未建立",
            )
        )
        return
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError) as exc:
        summary.findings.append(
            Finding(
                severity="blocking",
                category="hooks_invalid_json",
                file=file_str,
                line=None,
                message=f"hooks.json 解析失敗：{exc}",
            )
        )
        summary.harness_items.append(
            HarnessLayerItem(
                layer="hooks",
                scope=scope,
                agent=agent,
                name=path.name,
                path=file_str,
                status="error",
                detail=f"JSON 解析失敗：{exc}",
            )
        )
        return
    if not isinstance(data, dict):
        summary.harness_items.append(
            HarnessLayerItem(
                layer="hooks",
                scope=scope,
                agent=agent,
                name=path.name,
                path=file_str,
                status="warning",
                detail="頂層非 JSON 物件",
            )
        )
        return
    hook_details: list[str] = []
    for h_name, cfg in data.items():
        if not isinstance(cfg, dict):
            continue
        enabled = cfg.get("enabled", True)
        events = [
            k
            for k in (
                "SessionStart",
                "PreToolUse",
                "PostToolUse",
                "PreInvocation",
                "PostInvocation",
                "Stop",
            )
            if k in cfg
        ]
        state = "開" if enabled else "停"
        hook_details.append(f"{h_name}({state}: {','.join(events) or '無事件'})")
    summary.harness_items.append(
        HarnessLayerItem(
            layer="hooks",
            scope=scope,
            agent=agent,
            name=path.name,
            path=file_str,
            status="ok",
            detail="; ".join(hook_details) if hook_details else "空設定",
        )
    )


def _check_mcp_config_file(path: Path, scope: str, agent: str, summary: AuditSummary) -> None:
    """解析單一 MCP 設定檔，檢查 JSON 與本機啟動路徑是否存在。"""
    file_str = str(path)
    try:
        raw = path.read_text(encoding="utf-8-sig")
        if path.suffix.lower() == ".jsonc":
            raw = _strip_jsonc(raw)
        data = json.loads(raw)
    except (OSError, json.JSONDecodeError) as exc:
        summary.findings.append(
            Finding(
                severity="blocking",
                category="mcp_invalid_json",
                file=file_str,
                line=None,
                message=f"MCP 設定檔解析失敗：{exc}",
            )
        )
        summary.harness_items.append(
            HarnessLayerItem(
                layer="mcp",
                scope=scope,
                agent=agent,
                name=path.name,
                path=file_str,
                status="error",
                detail=f"JSON 解析失敗：{exc}",
            )
        )
        return

    if not isinstance(data, dict):
        return
    servers = data.get("mcpServers") or data.get("mcp") or {}
    if not isinstance(servers, dict) or not servers:
        if path.name != "opencode.jsonc":
            summary.harness_items.append(
                HarnessLayerItem(
                    layer="mcp",
                    scope=scope,
                    agent=agent,
                    name=path.name,
                    path=file_str,
                    status="ok",
                    detail="無獨立 MCP server",
                )
            )
        return

    for s_name, s_cfg in servers.items():
        if not isinstance(s_cfg, dict):
            continue
        cmd = s_cfg.get("command")
        status = "ok"
        detail = f"command={cmd}" if cmd else ("url=" + str(s_cfg.get("url", "unknown")))
        if isinstance(cmd, str) and (("\\" in cmd) or ("/" in cmd)):
            cmd_path = Path(cmd)
            if cmd_path.is_absolute() and not cmd_path.exists():
                status = "warning"
                detail = f"command 指向不存在路徑：{cmd}"
                summary.findings.append(
                    Finding(
                        severity="warning",
                        category="mcp_missing_command",
                        file=file_str,
                        line=None,
                        message=f"MCP server '{s_name}' 的 command 路徑不存在：{cmd}",
                    )
                )
        summary.harness_items.append(
            HarnessLayerItem(
                layer="mcp",
                scope=scope,
                agent=agent,
                name=str(s_name),
                path=file_str,
                status=status,
                detail=detail,
            )
        )


def _audit_codex_config_toml(path: Path, scope: str, summary: AuditSummary) -> None:
    """解析 OpenAI Codex config.toml，檢查棄用鍵與 MCP 設定。"""
    if not path.is_file():
        return
    if tomllib is None:
        summary.harness_items.append(
            HarnessLayerItem(
                layer="mcp",
                scope=scope,
                agent="codex",
                name=path.name,
                path=str(path),
                status="skipped",
                detail="Python 版本 < 3.11，略過 TOML 解析",
            )
        )
        return
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        summary.findings.append(
            Finding(
                severity="warning",
                category="codex_config_invalid",
                file=str(path),
                line=None,
                message=f"Codex config.toml 解析失敗：{exc}",
            )
        )
        return

    if not isinstance(data, dict):
        return

    if "instructions" in data:
        summary.findings.append(
            Finding(
                severity="warning",
                category="codex_deprecated_instructions",
                file=str(path),
                line=None,
                message="Codex config.toml 頂層 instructions 鍵已棄用，請改用 AGENTS.md",
            )
        )

    features = data.get("features")
    if isinstance(features, dict) and "codex_hooks" in features:
        summary.findings.append(
            Finding(
                severity="warning",
                category="codex_deprecated_hooks_flag",
                file=str(path),
                line=None,
                message="Codex config.toml 的 [features].codex_hooks 已棄用，請改用 [features].hooks",
            )
        )

    mcp_servers = data.get("mcp_servers")
    if isinstance(mcp_servers, dict):
        for srv_name, srv_cfg in sorted(mcp_servers.items()):
            detail = "已宣告"
            if isinstance(srv_cfg, dict):
                if srv_cfg.get("command"):
                    detail = f"command={srv_cfg['command']}"
                elif srv_cfg.get("url"):
                    detail = f"url={srv_cfg['url']}"
            summary.harness_items.append(
                HarnessLayerItem(
                    layer="mcp",
                    scope=scope,
                    agent="codex",
                    name=str(srv_name),
                    path=str(path),
                    status="ok",
                    detail=detail,
                )
            )


def _scan_harness_layers(
    ws_resolved: Path,
    repo_root: Path,
    skip_global: bool,
    summary: AuditSummary,
) -> None:
    """盤點 Hooks / Plugins / MCP / Memory 四個擴充層。"""
    today = date.today()

    # 1. Hooks（工作區 + 全域）
    ws_hooks = repo_root / ".agents" / "hooks.json"
    if ws_hooks.is_file():
        _audit_hooks_json(ws_hooks, "workspace", "antigravity", summary)
    ws_codex_hooks = repo_root / ".codex" / "hooks.json"
    if ws_codex_hooks.is_file():
        _audit_hooks_json(ws_codex_hooks, "workspace", "codex", summary)
    if not skip_global:
        home = Path.home()
        _audit_hooks_json(home / ".gemini" / "config" / "hooks.json", "global", "antigravity", summary)
        g_codex_hooks = home / ".codex" / "hooks.json"
        if g_codex_hooks.is_file():
            _audit_hooks_json(g_codex_hooks, "global", "codex", summary)
        claude_settings = home / ".claude" / "settings.json"
        if claude_settings.is_file():
            try:
                cs = json.loads(claude_settings.read_text(encoding="utf-8-sig"))
                if isinstance(cs, dict) and cs.get("hooks"):
                    keys = list(cs["hooks"].keys()) if isinstance(cs["hooks"], dict) else ["configured"]
                    summary.harness_items.append(
                        HarnessLayerItem(
                            layer="hooks",
                            scope="global",
                            agent="claude",
                            name="settings.json#hooks",
                            path=str(claude_settings),
                            status="ok",
                            detail=f"事件：{', '.join(keys)}",
                        )
                    )
                else:
                    summary.harness_items.append(
                        HarnessLayerItem(
                            layer="hooks",
                            scope="global",
                            agent="claude",
                            name="settings.json#hooks",
                            path=str(claude_settings),
                            status="not_configured",
                            detail="未設定 hooks 欄位",
                        )
                    )
            except (OSError, json.JSONDecodeError):
                pass

    # 2. Plugins（全域，僅讀 plugin.json / mcp_config.json，絕不讀 config.json）
    if not skip_global:
        plugins_dir = Path.home() / ".gemini" / "config" / "plugins"
        if plugins_dir.is_dir():
            for p_dir in sorted(d for d in plugins_dir.iterdir() if d.is_dir()):
                p_json = p_dir / "plugin.json"
                mcp_json = p_dir / "mcp_config.json"
                has_mcp = mcp_json.is_file()
                ver = "-"
                display = p_dir.name
                if p_json.is_file():
                    try:
                        pj = json.loads(p_json.read_text(encoding="utf-8-sig"))
                        if isinstance(pj, dict):
                            display = str(pj.get("name") or p_dir.name)
                            ver = str(pj.get("version") or "-")
                            if pj.get("mcpServers"):
                                has_mcp = True
                    except (OSError, json.JSONDecodeError):
                        pass
                detail = f"v{ver}" + ("｜含 MCP" if has_mcp else "")
                summary.harness_items.append(
                    HarnessLayerItem(
                        layer="plugins",
                        scope="global",
                        agent="antigravity",
                        name=display,
                        path=str(p_dir),
                        status="ok",
                        detail=detail,
                    )
                )

    # 3. MCP（工作區根目錄 + 全域，嚴格排除 backup/.venv/node_modules）
    for mcp_name in (".mcp.json", "mcp_config.json"):
        for base in {ws_resolved, repo_root}:
            cand = base / mcp_name
            if cand.is_file() and not any(part.lower() in EXCLUDED_DIR_NAMES for part in cand.parts):
                _check_mcp_config_file(cand, "workspace", "shared", summary)

    ws_codex_cfg = repo_root / ".codex" / "config.toml"
    if ws_codex_cfg.is_file():
        _audit_codex_config_toml(ws_codex_cfg, "workspace", summary)

    if not skip_global:
        home = Path.home()
        g_codex_cfg = home / ".codex" / "config.toml"
        if g_codex_cfg.is_file():
            _audit_codex_config_toml(g_codex_cfg, "global", summary)
        g_mcp = home / ".gemini" / "config" / "mcp_config.json"
        if g_mcp.is_file():
            _check_mcp_config_file(g_mcp, "global", "antigravity", summary)
        mcp_cache = home / ".gemini" / "antigravity" / "mcp"
        if mcp_cache.is_dir():
            names = sorted(d.name for d in mcp_cache.iterdir() if d.is_dir())
            if names:
                summary.harness_items.append(
                    HarnessLayerItem(
                        layer="mcp",
                        scope="global",
                        agent="antigravity",
                        name="mcp-cache",
                        path=str(mcp_cache),
                        status="ok",
                        detail=f"已快取伺服器：{', '.join(names)}",
                    )
                )
        oc_cfg = home / ".config" / "opencode" / "opencode.jsonc"
        if oc_cfg.is_file():
            _check_mcp_config_file(oc_cfg, "global", "opencode", summary)

    # 4. Memory（Claude Code Auto Memory + AGY knowledge）
    if not skip_global:
        home = Path.home()
        claude_projects = home / ".claude" / "projects"
        mem_files: list[Path] = []
        if claude_projects.is_dir():
            for proj_dir in sorted(d for d in claude_projects.iterdir() if d.is_dir()):
                mem_dir = proj_dir / "memory"
                if mem_dir.is_dir():
                    mem_files.extend(sorted(mem_dir.glob("*.md")))
        if not mem_files:
            summary.harness_items.append(
                HarnessLayerItem(
                    layer="memory",
                    scope="global",
                    agent="claude",
                    name="auto-memory",
                    path=str(claude_projects),
                    status="ok",
                    detail="目前無本機 Auto Memory 檔案",
                )
            )
        else:
            for mf in mem_files:
                text, _, _ = _read_utf8(mf)
                line_count = len(text.splitlines())
                age = _file_age_days(mf, today)
                stale_kw = [kw for kw in STALE_MEMORY_KEYWORDS if kw.lower() in text.lower()]
                status = "ok"
                parts = [f"{line_count} 行"]
                if age is not None:
                    parts.append(f"{age} 天前更新")
                if stale_kw:
                    status = "warning"
                    parts.append(f"含過期關鍵字：{', '.join(stale_kw)}")
                    summary.findings.append(
                        Finding(
                            severity="warning",
                            category="memory_stale_keyword",
                            file=str(mf),
                            line=None,
                            message=f"Auto Memory 檔含疑似過期指令關鍵字 ({', '.join(stale_kw)})，建議收編或清理",
                        )
                    )
                elif age is not None and age >= MEMORY_STALE_DAYS:
                    status = "stale"
                    parts.append(f"超過 {MEMORY_STALE_DAYS} 天未更新")
                    summary.findings.append(
                        Finding(
                            severity="suggestion",
                            category="memory_stale_age",
                            file=str(mf),
                            line=None,
                            message=f"Auto Memory 檔已 {age} 天未更新，建議確認是否仍有效或收編進 AGENTS.md",
                        )
                    )
                summary.harness_items.append(
                    HarnessLayerItem(
                        layer="memory",
                        scope="global",
                        agent="claude",
                        name=f"{mf.parent.parent.name}/{mf.name}",
                        path=str(mf),
                        status=status,
                        detail="｜".join(parts),
                    )
                )

        agy_knowledge = home / ".gemini" / "antigravity" / "knowledge"
        if agy_knowledge.is_dir():
            k_items = [p for p in agy_knowledge.rglob("*") if p.is_file() and p.name != "knowledge.lock"]
            if not k_items:
                summary.harness_items.append(
                    HarnessLayerItem(
                        layer="memory",
                        scope="global",
                        agent="antigravity",
                        name="knowledge",
                        path=str(agy_knowledge),
                        status="ok",
                        detail="目前為空（僅含 knowledge.lock）",
                    )
                )
            else:
                summary.harness_items.append(
                    HarnessLayerItem(
                        layer="memory",
                        scope="global",
                        agent="antigravity",
                        name="knowledge",
                        path=str(agy_knowledge),
                        status="warning",
                        detail=f"發現 {len(k_items)} 份知識檔，請留意是否與 AGENTS.md 重複或衝突",
                    )
                )

        codex_dir = home / ".codex"
        codex_mem = codex_dir / "memories"
        if codex_mem.is_dir():
            c_files = [p for p in codex_mem.rglob("*") if p.is_file()]
            stale_cnt = sum(
                1
                for p in c_files
                if (_file_age_days(p, today) or 0) >= MEMORY_STALE_DAYS
            )
            if not c_files:
                summary.harness_items.append(
                    HarnessLayerItem(
                        layer="memory",
                        scope="global",
                        agent="codex",
                        name="memories",
                        path=str(codex_mem),
                        status="ok",
                        detail="目前無跨工作階段記憶檔",
                    )
                )
            else:
                st = "warning" if stale_cnt > 0 else "ok"
                summary.harness_items.append(
                    HarnessLayerItem(
                        layer="memory",
                        scope="global",
                        agent="codex",
                        name="memories",
                        path=str(codex_mem),
                        status=st,
                        detail=f"共 {len(c_files)} 份記憶檔｜其中 {stale_cnt} 份超過 {MEMORY_STALE_DAYS} 天未更新",
                    )
                )
        elif codex_dir.is_dir() and any(
            (codex_dir / fname).is_file()
            for fname in ("config.toml", "AGENTS.md", "AGENTS.override.md", "hooks.json")
        ):
            summary.harness_items.append(
                HarnessLayerItem(
                    layer="memory",
                    scope="global",
                    agent="codex",
                    name="memories",
                    path=str(codex_mem),
                    status="ok",
                    detail="目前無跨工作階段記憶檔",
                )
            )


def _extract_on_demand_plugins(text: str) -> str:
    """從 AGENTS.md 擷取「按需外掛」該行內容。"""
    for line in text.splitlines():
        if "按需外掛" in line:
            cleaned = line.strip().lstrip("-* ").strip()
            return cleaned[:120] + ("..." if len(cleaned) > 120 else "")
    return ""


def _scan_all_projects(ws_root: Path, summary: AuditSummary) -> None:
    """掃描工作區 1～2 層子專案的 AGENTS.md、舊坑、技術棧與 PROGRESS.md 停滯天數。"""
    today = date.today()
    candidate_dirs: list[Path] = []
    for lvl1 in sorted(p for p in ws_root.iterdir() if p.is_dir()):
        if lvl1.name.startswith(".") or lvl1.name.lower() in EXCLUDED_DIR_NAMES:
            continue
        candidate_dirs.append(lvl1)
        for lvl2 in sorted(p for p in lvl1.iterdir() if p.is_dir()):
            if lvl2.name.startswith(".") or lvl2.name.lower() in EXCLUDED_DIR_NAMES:
                continue
            candidate_dirs.append(lvl2)

    seen: set[Path] = set()
    for p_dir in candidate_dirs:
        if p_dir in seen:
            continue
        agents_file = p_dir / "AGENTS.md"
        has_agents = agents_file.is_file()
        has_git = (p_dir / ".git").exists()
        if not has_agents and not has_git:
            continue
        if "templates" in {part.lower() for part in p_dir.relative_to(ws_root).parts}:
            continue
        seen.add(p_dir)

        rel_str = p_dir.relative_to(ws_root).as_posix()
        lines_cnt = 0
        pits_cnt = 0
        on_demand = ""
        tech_tags: list[str] = []
        if has_agents:
            text, _, _ = _read_utf8(agents_file)
            lines_cnt = len(text.splitlines())
            pits_cnt = _count_known_pits(text)
            on_demand = _extract_on_demand_plugins(text)
            for label, pat in TECH_TAG_PATTERNS:
                if pat.search(text):
                    tech_tags.append(label)
            _scan_subtraction_markers(text, agents_file, summary, check_model_pins=True)
            if lines_cnt > AGENTS_MD_MAX_LINES:
                summary.findings.append(
                    Finding(
                        severity="personal_rule",
                        category="agents_line_limit",
                        file=str(agents_file),
                        line=None,
                        message=f"專案 AGENTS.md 共 {lines_cnt} 行，超過 {AGENTS_MD_MAX_LINES} 行上限",
                    )
                )
            if pits_cnt > KNOWN_PITS_MAX_ITEMS:
                summary.findings.append(
                    Finding(
                        severity="personal_rule",
                        category="known_pits_limit",
                        file=str(agents_file),
                        line=None,
                        message=f"「已知的坑」共 {pits_cnt} 條，超過 {KNOWN_PITS_MAX_ITEMS} 條上限",
                    )
                )

        progress_file = p_dir / "PROGRESS.md"
        prog_days = _file_age_days(progress_file, today) if progress_file.is_file() else None

        summary.project_overviews.append(
            ProjectOverview(
                name=p_dir.name,
                rel_path=rel_str,
                has_agents_md=has_agents,
                agents_md_lines=lines_cnt,
                known_pits_count=pits_cnt,
                on_demand_plugins=on_demand,
                tech_tags=tech_tags,
                progress_last_modified_days=prog_days,
            )
        )

    canary_candidates = [ws_root / "ai.agent_rules" / "docs" / "canary_evals.md"]
    if ws_root.is_dir():
        for child in sorted(ws_root.iterdir()):
            if not child.is_dir() or child.name.startswith(".") or child.name.lower() in EXCLUDED_DIR_NAMES:
                continue
            canary_candidates.append(child / "ai.agent_rules" / "docs" / "canary_evals.md")
    for canary_path in canary_candidates:
        if canary_path.is_file():
            summary.canary_evals_path = str(canary_path)
            summary.canary_evals_days_ago = _file_age_days(canary_path, today)
            break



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
    all_projects: bool = False,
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

    # 7. 盤點 Harness 擴充層（Hooks / Plugins / MCP / Memory）
    _scan_harness_layers(ws_resolved, repo_root, skip_global, summary)

    # 8. 全工作區專案園藝與技術棧總覽（選用）
    if all_projects:
        _scan_all_projects(ws_resolved, summary)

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
    parser.add_argument(
        "--all-projects",
        action="store_true",
        help="全工作區模式：掃描 1～2 層子專案的 AGENTS.md、已知的坑、技術棧與 PROGRESS.md 停滯天數",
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
        all_projects=args.all_projects,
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
            "patch_hits": [asdict(p) for p in summary.patch_hits],
            "model_pin_hits": [asdict(m) for m in summary.model_pin_hits],
            "harness_items": [asdict(h) for h in summary.harness_items],
            "project_overviews": [asdict(o) for o in summary.project_overviews],
            "canary_evals_path": summary.canary_evals_path,
            "canary_evals_days_ago": summary.canary_evals_days_ago,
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

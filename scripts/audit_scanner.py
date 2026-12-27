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
CODEX_MAX_BYTES = 32_768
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
    patch_hits: list[PatchTagHit] = field(default_factory=list)
    model_pin_hits: list[ModelPinHit] = field(default_factory=list)
    harness_items: list[HarnessLayerItem] = field(default_factory=list)
    project_overviews: list[ProjectOverview] = field(default_factory=list)
    canary_evals_path: str | None = None
    canary_evals_days_ago: int | None = None
    agy_always_on_bytes: int = 0
    agy_always_on_est_tokens: int = 0
    agy_budget_percent: float = 0.0


def _configure_stdio() -> None:
    """確保 Windows 終端機也能以 UTF-8 輸出中文。"""
    for stream in (sys.stdout, sys.stderr):
        reconf = getattr(stream, "reconfigure", None)
        if callable(reconf):
            try:
                reconf(encoding="utf-8")
            except OSError:
                pass


def _estimate_tokens(text: str) -> int:
    """以中英混合字元特徵估算 Token 數（僅供預算參考）。"""
    cjk_count = sum(1 for ch in text if "\u4e00" <= ch <= "\u9fff")
    other_count = len(text) - cjk_count
    return max(1, round(cjk_count * 1.2 + other_count / 4.0)) if text else 0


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
    if target.startswith(("~/", "~\\")):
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
        if (
            is_nested
            and agent == "antigravity"
            and not _is_subpath_registered(md_file, rules_dir, manifest_entries)
        ):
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
        rel_parts = skill_file.relative_to(skills_dir).parts
        if len(rel_parts) > 2 and not _is_subpath_registered(
            skill_file, skills_dir, manifest_entries
        ):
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

        if agent == "antigravity" and bytes_size > SINGLE_FILE_BYTE_CAP:
            summary.findings.append(
                Finding(
                    severity="blocking",
                    category="skill_file_too_large",
                    file=file_str,
                    line=None,
                    message=f"SKILL.md 大小 {bytes_size:,} bytes，超過 Antigravity / Gemini 單檔 {SINGLE_FILE_BYTE_CAP:,} bytes 上限",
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
            )
        )


def _strip_jsonc_comments(raw: str) -> str:
    """簡易移除 JSONC 單行註解（保留字串內 // 與 /*）。"""
    result: list[str] = []
    in_str = False
    escape = False
    i = 0
    n = len(raw)
    while i < n:
        ch = raw[i]
        if in_str:
            result.append(ch)
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_str = False
            i += 1
            continue
        if ch == '"':
            in_str = True
            result.append(ch)
            i += 1
        elif ch == "/" and i + 1 < n and raw[i + 1] == "/":
            i += 2
            while i < n and raw[i] != "\n":
                i += 1
        elif ch == "/" and i + 1 < n and raw[i + 1] == "*":
            i += 2
            while i + 1 < n and not (raw[i] == "*" and raw[i + 1] == "/"):
                i += 1
            i += 2
        else:
            result.append(ch)
            i += 1
    return "".join(result)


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
            raw = _strip_jsonc_comments(raw)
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
            ("AGENTS.override.md", "codex"),
            ("GEMINI.md", "antigravity"),
            ("CLAUDE.md", "claude"),
            ("CLAUDE.local.md", "claude"),
        ):
            fpath = directory / filename
            if fpath.is_file() and _mark_visited(fpath):
                _audit_instruction_file(fpath, "workspace", agent, repo_root, summary)

        if has_agents_md and (directory / "AGENTS.override.md").is_file():
            summary.findings.append(
                Finding(
                    severity="warning",
                    category="codex_override_shadows_agents",
                    file=str(directory / "AGENTS.override.md"),
                    line=None,
                    message="OpenAI Codex 中同層 AGENTS.override.md 會完全覆蓋 AGENTS.md，請確認是否刻意取代",
                )
            )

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

            workflows_dir = dot_dir / "workflows"
            if workflows_dir.is_dir() and _mark_visited(workflows_dir):
                for wf in sorted(workflows_dir.glob("*.md")):
                    summary.findings.append(
                        Finding(
                            severity="warning",
                            category="deprecated_workflows_dir",
                            file=str(wf),
                            line=None,
                            message="舊版 Antigravity Workflows 已於 2026-10-19 停用，建議改用 /migrate-workflows 遷移至 .agents/skills/",
                        )
                    )

        opencode_skills = directory / ".opencode" / "skills"
        if opencode_skills.is_dir() and _mark_visited(opencode_skills):
            _audit_skills_dir(opencode_skills, "workspace", "opencode", [], repo_root, summary)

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
            (home / ".codex" / "AGENTS.md", "codex"),
            (home / ".codex" / "AGENTS.override.md", "codex"),
            (home / ".config" / "opencode" / "AGENTS.md", "opencode"),
        ]
        for fpath, agent in global_instructions:
            if fpath.is_file() and _mark_visited(fpath):
                _audit_instruction_file(fpath, "global", agent, repo_root, summary)

        if (home / ".codex" / "AGENTS.md").is_file() and (
            home / ".codex" / "AGENTS.override.md"
        ).is_file():
            summary.findings.append(
                Finding(
                    severity="warning",
                    category="codex_override_shadows_agents",
                    file=str(home / ".codex" / "AGENTS.override.md"),
                    line=None,
                    message="OpenAI Codex 全域 ~/.codex/AGENTS.override.md 會完全覆蓋 ~/.codex/AGENTS.md，請確認是否刻意取代",
                )
            )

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
            g_workflows = gemini_cfg / "workflows"
            if g_workflows.is_dir() and _mark_visited(g_workflows):
                for wf in sorted(g_workflows.glob("*.md")):
                    summary.findings.append(
                        Finding(
                            severity="warning",
                            category="deprecated_workflows_dir",
                            file=str(wf),
                            line=None,
                            message="全域舊版 Antigravity Workflows 已於 2026-10-19 停用，建議遷移至全域 skills/ 後移入資源回收桶",
                        )
                    )

        agy_cli_rules = home / ".gemini" / "antigravity-cli" / "rules"
        if agy_cli_rules.is_dir() and _mark_visited(agy_cli_rules):
            _audit_rules_dir(agy_cli_rules, "global", "antigravity", [], repo_root, summary)

        for agent_name, rules_p, skills_p in (
            ("claude", home / ".claude" / "rules", home / ".claude" / "skills"),
            ("shared", None, home / ".agents" / "skills"),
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

    # 3.1 OpenAI Codex 32 KiB 合併指令上限檢查
    codex_chain_bytes = 0
    if not skip_global:
        home = Path.home()
        g_ovr = home / ".codex" / "AGENTS.override.md"
        g_agt = home / ".codex" / "AGENTS.md"
        if g_ovr.is_file():
            codex_chain_bytes += g_ovr.stat().st_size
        elif g_agt.is_file():
            codex_chain_bytes += g_agt.stat().st_size
    for directory in _dir_chain(repo_root, ws_resolved):
        d_ovr = directory / "AGENTS.override.md"
        d_agt = directory / "AGENTS.md"
        if d_ovr.is_file():
            codex_chain_bytes += d_ovr.stat().st_size
        elif d_agt.is_file():
            codex_chain_bytes += d_agt.stat().st_size
    if codex_chain_bytes > CODEX_MAX_BYTES:
        summary.findings.append(
            Finding(
                severity="blocking",
                category="codex_budget_exceeded",
                file="(OpenAI Codex Combined Instructions Total)",
                line=None,
                message=f"Codex 合併指令檔共 {codex_chain_bytes:,} bytes，已超過預設 32 KiB（32,768 bytes）上限，超標內容會被截斷",
            )
        )

    # 4. 盤點 Harness 擴充層（Hooks / Plugins / MCP / Memory）
    _scan_harness_layers(ws_resolved, repo_root, skip_global, summary)

    # 5. 全工作區專案園藝與技術棧總覽（選用）
    if all_projects:
        _scan_all_projects(ws_resolved, summary)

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

    lines.extend(["", "## 4. 規則減法初篩（`[補丁]` 到期與寫死模型代號）", ""])
    if not summary.patch_hits and not summary.model_pin_hits:
        lines.append("- （未偵測到 `[補丁 YYYY-MM]` 標記或寫死模型代號）")
    else:
        if summary.patch_hits:
            lines.append(f"### `[補丁 YYYY-MM]` 標記（滿 {PATCH_EXPIRE_DAYS} 天建議消融複檢）")
            for ph in summary.patch_hits:
                tag = "到期" if ph.expired else "未到期"
                age = f"{ph.days_old} 天" if ph.days_old is not None else "日期不明"
                lines.append(f"- `{ph.file}:{ph.line}` [`{ph.tag_date}` / {age} / {tag}] {ph.snippet}")
            lines.append("")
        if summary.model_pin_hits:
            lines.append("### 疑似寫死模型代號／檔位（`[版本綁死]`）")
            for mh in summary.model_pin_hits:
                lines.append(f"- `{mh.file}:{mh.line}` [`{mh.matched_text}`] {mh.snippet}")

    lines.extend(["", "## 5. Harness 擴充層盤點（Hooks / Plugins / MCP / Memory）", ""])
    if not summary.harness_items:
        lines.append("- （未偵測到擴充層項目或已略過全域掃描）")
    else:
        lines.append("| 層級 | 範圍 | 引擎 | 名稱 | 狀態 | 詳情 |")
        lines.append("|---|---|---|---|---|---|")
        for item in summary.harness_items:
            lines.append(
                f"| {item.layer} | {item.scope} | {item.agent} | `{item.name}` | `{item.status}` | {item.detail} |"
            )
    if summary.canary_evals_path:
        lines.append("")
        lines.append(
            f"- **金絲雀消融題庫**：`{summary.canary_evals_path}`（最後更新：距今 **{summary.canary_evals_days_ago}** 天）"
        )

    if summary.project_overviews:
        lines.extend(["", "## 6. 全工作區專案園藝與技術棧總覽", ""])
        lines.append(
            f"共掃描到 `{len(summary.project_overviews)}` 個專案（已自動排除 `backup/`、`.venv/`、`node_modules/`、`dist/`）："
        )
        lines.append("")
        lines.append("| 專案路徑 | `AGENTS.md` 行數 | 已知的坑 | 技術棧關鍵字 | 已標註按需外掛 | `PROGRESS.md` 更新 |")
        lines.append("|---|---:|---:|---|---|---|")
        for po in summary.project_overviews:
            ag_col = f"{po.agents_md_lines}" if po.has_agents_md else "無"
            pit_col = f"{po.known_pits_count}" if po.has_agents_md else "-"
            tags_col = ", ".join(po.tech_tags) if po.tech_tags else "-"
            plugin_col = po.on_demand_plugins or "-"
            prog_col = (
                f"{po.progress_last_modified_days} 天前"
                if po.progress_last_modified_days is not None
                else "-"
            )
            lines.append(
                f"| `{po.rel_path}` | {ag_col} | {pit_col} | {tags_col} | {plugin_col} | {prog_col} |"
            )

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
    parser.add_argument(
        "--all-projects",
        action="store_true",
        help="全工作區模式：掃描 1～2 層子專案的 AGENTS.md、舊坑、技術棧與 PROGRESS.md 停滯天數",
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
        all_projects=args.all_projects,
    )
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
            "patch_hits": [asdict(p) for p in summary.patch_hits],
            "model_pin_hits": [asdict(m) for m in summary.model_pin_hits],
            "harness_items": [asdict(i) for i in summary.harness_items],
            "project_overviews": [asdict(p) for p in summary.project_overviews],
            "canary_evals_path": summary.canary_evals_path,
            "canary_evals_days_ago": summary.canary_evals_days_ago,
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(format_markdown(summary))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

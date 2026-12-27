# prompt-audit（六層 Harness 總健檢工具）

> 一鍵幫 **Google Antigravity**、**Claude Code**、**OpenAI Codex** 與 **OpenCode** 做 **六層 Harness 總健檢（Rules／Skills／Plugins／Hooks／Memory／MCP）** 的小工具：自動抓出會被系統靜默忽略的語法錯誤、超標截斷、失效路徑、跨引擎同步漂移、重複規則與陳舊記憶，並提供唯讀 Diff 修復預覽、單檔 HTML 視覺化報告、規則減法標籤與全工作區園藝掃描。

平常規則檔與技能檔寫多了，常會遇到「明明有寫規則，AI 卻沒照做」或「上下文默默被吃掉」的問題。`prompt-audit` 採用 **「Python 靜態快篩 ＋ AI 語意減法審查」** 雙軌機制，替工作區與全域六層設定做完整體檢。

---

## 一、快速開始（免安裝額外套件，只要有 Python 3）

### 方式 A：作為 AI 技能使用
將整個 `prompt-audit` 資料夾放到對應工具的全域或專案技能目錄（例如 `~/.gemini/config/skills/prompt-audit`、`~/.claude/skills/prompt-audit` 或 `~/.config/opencode/skills/prompt-audit`），接著在對話中輸入 `/prompt-audit`，或直接請 AI「幫我做六層 Harness 健檢」即可。

### 方式 B：在終端機直接跑靜態快篩
不需要透過 AI 對話，也能隨時執行 [scripts/audit_scanner.py](./scripts/audit_scanner.py)（僅使用 Python 3 標準函式庫，無需建立 `.venv`）：

```bash
# 掃描指定專案工作區 + 本機全域設定（輸出 Markdown 報告）
python scripts/audit_scanner.py --workspace "D:/AI_Workspace/my_project"

# 全工作區模式（掃描 1～2 層子專案的 AGENTS.md、已知的坑、技術棧、按需外掛與 PROGRESS.md 停滯天數）
python scripts/audit_scanner.py --workspace "D:/AI_Workspace" --all-projects

# 僅掃描目前工作區（略過使用者家目錄的全域設定）
python scripts/audit_scanner.py --workspace "." --skip-global

# 指定自訂規範基準檔（預設讀取 references/spec_baseline.md）
python scripts/audit_scanner.py --workspace "." --baseline "./custom_baseline.md"

# 以 JSON 格式輸出供程式或自動化流程讀取
python scripts/audit_scanner.py --workspace "." --json

# 產出唯讀安全語法修復預覽（Unified Diff，不改原檔）
python scripts/audit_scanner.py --workspace "." --fix-preview

# 產出零外部依賴單檔 HTML 視覺化報告
python scripts/audit_scanner.py --workspace "." --html "report.html"

# 跨平台一鍵部署至本機已安裝工具（先 --dry-run 預覽）
python scripts/deploy_skill.py --dry-run
```

---

## 二、專案目錄結構

```text
prompt-audit/
├── SKILL.md                          # 技能主檔（流程規範、卡片詢問與報告格式）
├── README.md                         # 本說明文件
├── AGENTS.md                         # 本專案開發規則與已知的坑
├── PROGRESS.md                       # 跨對話進度交接紀錄
├── docs/
│   └── harness_prompt_audit_guide.md # 六層 Harness 提示詞健檢與治理實戰指南
├── references/
│   └── spec_baseline.md              # 官方硬性規格基準＋跨模型寫法指引（含 last_verified_date）
├── scripts/
│   ├── audit_scanner.py              # 跨平台 Python 靜態快篩腳本（純標準函式庫）
│   └── deploy_skill.py               # 跨平台一鍵部署腳本（支援 --dry-run / --targets）
└── tests/
    └── test_audit_scanner.py         # 自動化單元測試
```

> 完整架構理念、確定性 Hooks、金絲雀消融題庫與定期排程範本，請參閱 [docs/harness_prompt_audit_guide.md](./docs/harness_prompt_audit_guide.md)。

---

## 三、運作方式與檢查維度

本技能採用**「本機基準紀錄檔 ＋ 卡片確認是否聯網重查」**的雙軌機制：
- 執行時，腳本會先讀取 [references/spec_baseline.md](./references/spec_baseline.md) 的 `last_verified_date` 並換算距今天數。
- 在開發機（有外網）環境，AI 會先跳出選擇題卡片顯示距今天數，讓你決定「直接用現有基準健檢（省時）」或「先聯網查證三家最新官方說明並更新基準」；在無外網的管制機環境則自動使用離線基準。
- 健檢項目涵蓋以下面向：
  1. **無聲丟棄、已停用機制與 YAML 語法檢查**：
     - 偵測獨立 `AGENTS.md` / `GEMINI.md` 是否誤加 YAML frontmatter。
     - 驗證 `rules/*.md` 的 `trigger`（`always_on`、`model_decision`、`glob`、`manual`），抓出駝峰命名（如 `alwaysOn`）、漏寫 `description`、`glob` 萬用字元未加引號（如 `globs: *.py` 會被 YAML 解析失敗），以及未註冊於 `rules.json` / `skills.json` 的深層子資料夾檔案（自動略過 `examples/`、`references/` 等非正式技能子目錄）。
     - 對照 `spec_baseline.md` 標記已停用／棄用機制（如舊 Workflows 停用）。
  2. **檔案大小與 Token 預算水位**：
     - 檢查單一規則檔展開 `@[label](path)` 後是否超過 Antigravity `24,000 bytes`（24 KB）截斷上限。
     - 統計所有常駐規則（Global + Workspace `AGENTS.md` / `GEMINI.md` + `always_on`）對 `20,000 tokens` 總預算的估算佔比。
  3. **失效路徑與檔案連結掃描**：
     - 驗證 `@[label](path)` 與相對 Markdown 連結指向的檔案、腳本是否仍存在（自動排除程式碼區塊與佔位符範例）。
  4. **個人專案規則對齊**：
     - 檢查工作區 `AGENTS.md` 是否控制在 `200` 行內、「已知的坑」是否超過 `10` 條，並提醒將單一 `always_on` 規則檔併回 `AGENTS.md`、自有專案不另建 `CLAUDE.md`。
  5. **跨檔矛盾、規則減法標籤與消融測試**：
     - 由腳本初步標記非程式碼區塊內的 `CRITICAL`、`IMPORTANT`、`NEVER EVER` 等高壓字眼，再由 AI 依 `spec_baseline.md` 區分「硬性規格錯誤」與「跨模型瘦身建議」，並比對 Global 與 Workspace 是否有衝突或重複規範。
     - 針對疑似可淘汰規則標註四類減法標籤：`[Harness 重疊]`、`[版本綁死]`、`[可升級為 Hook]`、`[補丁 YYYY-MM]`（滿 `90` 天自動列入消融複檢候選），搭配金絲雀消融測試（暫時移除該條後開新對話連測 2 次確認穩過）安全刪除。
  6. **六層擴充盤點（Hooks／Plugins／MCP／Memory）**：
     - 盤點 `hooks.json` 語法與拖慢風險、MCP 設定路徑有效性與常開外掛重複宣告，以及 Claude Code Auto Memory（`~/.claude/projects/*/memory/`）與 Antigravity `knowledge/` 超過 `60` 天的陳舊殘留項目，引導收編進 Git 規則檔後兩段式清理。

---

## 四、搭配指令建議（依介面環境區分）

- **Antigravity CLI (`agy`)**：可先輸入 `/context` 檢視即時視窗佔用；核准修改 `SKILL.md` 後執行 `/skills reload` 立即生效。
- **Antigravity 桌面版 / IDE**：可搭配 `usage-monitor` 外掛（MCP `get_conversation_usage` 或側欄面板）確認實際常駐規則佔比與壓縮水位；修改 `SKILL.md` 後於下一輪對話自動生效。
- **日常單條修正**：在 Antigravity 對話中若僅需更新單條剛發生的過時規則，可直接使用官方內建 `/learn` 指令產出 `learning_proposal.md` 提案。

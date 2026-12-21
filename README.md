# prompt-audit（提示詞與規則健檢工具）

> 一鍵幫 **Google Antigravity**、**Claude Code**、**OpenCode** 與 **OpenAI Codex CLI** 做提示詞與規則檔健檢的小工具：自動抓出會被系統靜默忽略的語法錯誤、舊 Workflows 殘留、超標截斷、失效路徑、跨引擎同步漂移與重複規則，先產出包含 Diff 的健檢報告（支援單檔 HTML 視覺化），經你確認後才會改檔。

平常規則檔與技能檔寫多了，常會遇到「明明有寫規則，AI 卻沒照做」、「跨工具版本不一致」或「上下文默默被吃掉」的問題。`prompt-audit` 採用 **「Python 靜態快篩 ＋ AI 語意審查」** 雙軌機制，替工作區與全域設定做完整體檢。

---

## 一、快速開始（免安裝額外套件，只要有 Python 3.11+）

### 方式 A：一鍵部署為全域 AI 技能
執行純 Python 部署腳本 [scripts/deploy_skill.py](./scripts/deploy_skill.py)，自動偵測本機已安裝的工具目錄（Antigravity、Claude Code、OpenCode、Codex）並同步技能本體：

```bash
# 先預覽將部署哪些工具與檔案（不實際寫入）
py -3.11 scripts/deploy_skill.py --dry-run

# 實際部署至本機已存在的 AI 工具全域技能目錄
py -3.11 scripts/deploy_skill.py

# 強制建立並同步四家工具
py -3.11 scripts/deploy_skill.py --all
```

部署完成後，在對話中輸入 `/prompt-audit`，或直接請 AI「幫我做提示詞與規則健檢」即可。

### 方式 B：在終端機直接跑靜態快篩
不需要透過 AI 對話，也能隨時執行 [scripts/audit_scanner.py](./scripts/audit_scanner.py)（僅使用 Python 3 標準函式庫，無需建立 `.venv`）：

```bash
# 掃描指定專案工作區 + 本機全域設定（輸出 Markdown 報告，預設收斂同名一致技能）
py -3.11 scripts/audit_scanner.py --workspace "D:/AI_Workspace/my_project"

# 產出單檔 HTML 視覺化報告 + 唯讀修復 Diff 預覽（不修改原檔）
py -3.11 scripts/audit_scanner.py --workspace "." --fix-preview --html "./audit_report.html"

# 僅掃描目前工作區（略過使用者家目錄的全域設定）
py -3.11 scripts/audit_scanner.py --workspace "." --skip-global

# 展開所有引擎的同名技能原始列（不合併一致技能）
py -3.11 scripts/audit_scanner.py --workspace "." --no-merge-skills

# 指定自訂規範基準檔（預設讀取 references/spec_baseline.md）
py -3.11 scripts/audit_scanner.py --workspace "." --baseline "./custom_baseline.md"

# 以 JSON 格式輸出供程式或自動化流程讀取
py -3.11 scripts/audit_scanner.py --workspace "." --json
```

### 執行自動化單元測試

```bash
py -3.11 -m unittest discover -s tests -v
```

---

## 二、專案目錄結構

```text
prompt-audit/
├── AGENTS.md                     # AI 規則與技術約束（開發與接手用）
├── PROGRESS.md                   # 進度交接與實測紀錄
├── SKILL.md                      # 技能主檔（流程規範、卡片詢問與報告格式）
├── README.md                     # 本說明文件
├── references/
│   └── spec_baseline.md          # 四家官方規格基準＋跨模型寫法指引（含 last_verified_date）
├── scripts/
│   ├── audit_scanner.py          # 跨平台 Python 靜態快篩與 HTML/Diff 報告腳本（純標準庫）
│   └── deploy_skill.py           # 跨平台全域技能部署腳本（純標準庫）
└── tests/
    └── test_audit_scanner.py     # 標準庫 unittest 單元測試
```

---

## 三、運作方式與檢查維度

本技能採用**「本機基準紀錄檔 ＋ 卡片確認是否聯網重查」**的雙軌機制：
- 執行時，腳本會先讀取 [references/spec_baseline.md](./references/spec_baseline.md) 的 `last_verified_date` 並換算距今天數。
- 在開發機（有外網）環境，AI 會先跳出選擇題卡片顯示距今天數，讓你決定「直接用現有基準健檢（省時）」或「先聯網查證最新官方說明並更新基準」；在無外網的管制機環境則自動使用離線基準。
- 健檢項目涵蓋六大面向：
  1. **無聲丟棄、舊 Workflows 殘留與 YAML 語法檢查**：
     - 偵測獨立 `AGENTS.md` / `GEMINI.md` 是否誤加 YAML frontmatter。
     - 驗證 `rules/*.md` 的 `trigger`（`always_on`、`model_decision`、`glob`、`manual`），抓出駝峰命名（如 `alwaysOn`）、漏寫 `description`、`glob` 萬用字元未加引號，以及未註冊於 `rules.json` / `skills.json` 的深層子資料夾檔案（含 `~/.gemini/antigravity-cli/`）。
     - 自動偵測工作區 `.agents/workflows/` 等與全域舊 Workflows 目錄的 `.md` 殘留檔。
  2. **檔案大小與雙引擎預算水位**：
     - **Antigravity**：檢查單一規則檔展開 `@[label](path)` 後是否超過 `24,000 bytes` 截斷上限，並統計常駐規則對 `20,000 tokens` 總預算的佔比。
     - **Codex CLI**：統計全域 `~/.codex/AGENTS.md` 與工作區 `AGENTS.md` 合併大小對 `32 KiB`（`32,768 bytes`）上限的佔比。
  3. **失效路徑與 `opencode.jsonc` 安全檢查**：
     - 驗證 `@[label](path)`、相對 Markdown 連結與 `opencode.jsonc` 的 `instructions` 陣列路徑／glob（安全移除 JSONC 註解與尾逗號，保留 URL 字串，**嚴禁輸出 `provider`、`apiKey` 等機密欄位**）。
  4. **跨引擎同步差異偵測與清冊收斂**：
     - 正規化換行後比對 SHA-256，偵測全域主檔漂移（`global_instruction_drift`）、同名技能內容漂移（`skill_content_drift`）與部分引擎漏裝（`skill_partial_deploy`）。
     - 盤點清冊預設將跨引擎內容一致的同名全域技能合併為單列。
  5. **個人專案規則對齊**：
     - 檢查工作區 `AGENTS.md` 是否控制在 `200` 行內、「已知的坑」是否超過 `10` 條，並提醒將單一 `always_on` 規則檔併回 `AGENTS.md`、自有專案不另建 `CLAUDE.md`。
  6. **跨模型寫法指引與唯讀修復預覽**：
     - 初步標記非程式碼區塊內的 `CRITICAL`、`IMPORTANT`、`NEVER EVER` 等高壓字眼（自動排除 `> [!IMPORTANT]` 等 GitHub Markdown Alert）。
     - 搭配 `--fix-preview` 產生確定性語法錯誤之 Unified Diff 預覽，搭配 `--html` 輸出暖米白＋石墨炭灰風格單檔 HTML 互動報告。

---

## 四、搭配指令建議（依介面環境區分）

- **Antigravity CLI (`agy`)**：可先輸入 `/context` 檢視即時視窗佔用；核准修改 `SKILL.md` 後執行 `/skills reload` 立即生效。
- **Antigravity 桌面版 / IDE**：若要查看對話實際 Context Token 水位，可搭配全域技能 `context-usage`；修改 `SKILL.md` 後於下一輪對話自動生效。
- **日常單條修正**：在 Antigravity 對話中若僅需更新單條剛發生的過時規則，可直接使用官方內建 `/learn` 指令產出 `learning_proposal.md` 提案。

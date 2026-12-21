# Prompt Audit 規範基準與跨模型寫法指引

> 本檔為 `prompt-audit` 的本機離線基準（Single Source of Truth），供日常健檢快速讀取；管制機亦可透過 Git 與部署腳本取得最新版。
> 更新基準時，請先查證官方文件或 Changelog，只更新有變動的項目與日期；查不到或受限於搜尋快取時誠實標註，不憑記憶推論。

- **last_verified_date**: 2026-12-21

## 各工具官方來源與最近查證日

| 工具 | 官方文件與更新追蹤網址 | 最近查證日 |
|---|---|---|
| **Antigravity (`agy`)** | [Docs](https://antigravity.google/docs/) / [Rules](https://antigravity.google/docs/rules/) / [Skills](https://antigravity.google/docs/skills) / [Changelog](https://antigravity.google/changelog) | 2026-12-21（搜尋摘要查證） |
| **Claude Code** | [Memory](https://code.claude.com/docs/en/memory) / [Skills](https://code.claude.com/docs/en/skills) / [Commands](https://code.claude.com/docs/en/commands) | 2026-12-21（搜尋摘要查證） |
| **OpenCode V2** | [Instructions](https://opencode.ai/v2/docs/instructions/) / [Config](https://opencode.ai/v2/docs/config/) / [Skills](https://opencode.ai/v2/docs/skills/) | 2026-12-21（搜尋摘要查證） |
| **OpenAI Codex CLI** | [AGENTS.md Guide](https://developers.openai.com/codex/guides/agents-md) | 2026-12-21（搜尋摘要查證） |

---

## 一、官方硬性規格基準（Hard Specs）

> 若未來線上查證發現下列上限、欄位名稱或棄用行為有變動，除更新本檔外，請同步提醒更新 `scripts/audit_scanner.py` 的對應常數與檢查邏輯。

### 1. Antigravity (`agy`)
- **常駐主檔格式**：獨立 `AGENTS.md`、`GEMINI.md` 必須為純 Markdown，**不支援**開頭 `---` YAML frontmatter。
- **模組化規則 (`rules/*.md`)**：
  - 位置：工作區 `.agents/rules/*.md`、全域 `~/.gemini/config/rules/*.md`（CLI 另讀 `~/.gemini/antigravity-cli/rules/*.md`）。
  - 必填 YAML frontmatter `trigger`：`always_on`、`model_decision`、`glob`、`manual`（避免駝峰命名如 `alwaysOn`、`modelDecision`）。
  - `trigger: model_decision` 必填清楚的 `description`。
  - `trigger: glob` 必填 `globs`（或 `glob`），以 `*` 開頭的萬用字元務必加引號（如 `globs: "*.py"`），否則 YAML 解析失敗會靜默丟棄整份規則。
- **巢狀目錄限制**：`rules/` 與 `skills/` 預設只掃描第一層；深層子目錄須註冊於同層 `rules.json` / `skills.json` 的 `entries`，否則會被忽略。
- **容量與預算上限**：
  - 單一規則檔展開 `@[label](path)` 後上限 **`24,000 bytes`**，超過依行邊界截斷。
  - 全域規則、`AGENTS.md`、`GEMINI.md` 與 `trigger: always_on` 規則共享 **`20,000 tokens`** 常駐預算（`defaultRulesBudget`），超標時系統會將最大檔案降級為路徑指標。
- **已停用／棄用機制**：
  - **舊 Workflows 已於 2026-10-19 起停止運作**：若專案 `.agents/workflows/`（含 `.agent/`、`_agents/`、`_agent/`）或全域 `~/.gemini/config/workflows/`、`~/.gemini/antigravity/global_workflows/` 仍殘留 `.md` 檔，應使用 `/migrate-workflows` 遷移為 `.agents/skills/<name>/SKILL.md`。
- **Skills (`SKILL.md`)**：
  - 必填 `name`（建議小寫英文、數字與連字號，且與資料夾名稱一致）與 `description`（含觸發時機）；主檔建議維持在 500 行內，詳細參考資料放 `references/`。

### 2. Claude Code
- **規則檔相容性**：v2.1.277+ 原生讀取 `AGENTS.md`，但路徑上只要有 `CLAUDE.md`、`.claude/CLAUDE.md` 或 `CLAUDE.local.md`，所有 `AGENTS.md` 會被全部跳過（`~/.claude/CLAUDE.md` 除外），除非於 `~/.claude/settings.json` 設定 `instructionFiles: "claude-md-and-agents-md"`。
- **容量與結構**：建議每份規則檔維持 `200` 行內；隨需載入規則（子資料夾 `CLAUDE.md`、`paths` 限定規則）自 v2.1.309 起單檔字元上限為 `40,000` 字元（200K 視窗），超過只取開頭。
- **Auto Memory (`MEMORY.md`)**：啟動時僅載入 `MEMORY.md` 索引前 **`200` 行或 `25 KB`**，作為目錄索引按需讀取細節。
- **模組化規則與技能**：`.claude/rules/*.md`（遞迴掃描，`paths` 限定）與 `.claude/skills/<name>/SKILL.md`。
- **內建健檢對應**：`/doctor prompt-audit`（別名 `/checkup prompt-audit`，v2.1.283+）。

### 3. OpenCode V2
- **規則檔格式**：以 `AGENTS.md` 為主（註：搜尋摘要顯示部分文件稱找不到 `AGENTS.md` 時可能回退 `CLAUDE.md`，但 V2 官方規範明訂不依賴 `CLAUDE.md`，建議跨工具專案統一維護 `AGENTS.md`）。
- **目錄搜尋範圍**：從工作區往上只找到家目錄；位於家目錄以外的工作區（如 Windows 的 `D:\AI_Workspace`）需於 `~/.config/opencode/opencode.jsonc` 的 `instructions` 明確指定路徑，不支援 `@` 語法展開。
- **Skills 相容性**：支援 `~/.config/opencode/skills/`、`.opencode/skills/<id>/SKILL.md`，並相容讀取 `.claude/skills/` 與 `.agents/skills/`。
- **設定檔安全提示**：健檢 `opencode.jsonc` 時僅檢查 `instructions` 陣列之路徑有效性，**絕不可讀取後輸出 `provider`、`apiKey` 等機密欄位**。

### 4. OpenAI Codex CLI
- **規則檔位置**：全域 `~/.codex/AGENTS.md`，專案由工作區往上掃描至 Git 根目錄的 `AGENTS.md`。
- **合併大小上限**：規則合併預設上限 **`32 KiB`（`32,768 bytes`）**，超過會影響規則完整載入；建議保持精簡、將多步驟 SOP 移入 Skills。
- **Skills 相容性**：全域 `~/.codex/skills/`、`~/.agents/skills/` 與專案 `.agents/skills/<name>/SKILL.md`，採漸進式載入（啟動先讀 `name` 與 `description`，觸發時才載入全文）。

---

## 二、跨模型寫法變遷指引（Model Guidance）

> 本節整理隨模型世代演進形成的實務共識，**非官方硬性規範或每日公告**；健檢時只作為瘦身與可讀性建議，不列為阻斷性錯誤。

1. **淘汰舊模型高壓贅詞**：
   - 早期模型常需靠全大寫 `CRITICAL`、`IMPORTANT`、`NEVER EVER`、`YOU MUST`、`MANDATORY` 或中文「務必檢查兩次」「絕對不可以」來強化服從；現代主力模型已能理解平實條件，過度高壓反而容易造成死板誤判與浪費常駐 Token。
   - 掃描器會自動排除 GitHub Markdown Alert 標記（如 `> [!IMPORTANT]`、`> [!NOTE]`），避免誤報。
   - **改寫原則**：改成「具體可驗證的行為條件＋簡短原因（Why）」，並把無法驗證的模糊形容詞（如「請妥善排版」）換成明確標準。
2. **在規則前端明確點名工具**：
   - 當某條規則需要特定工具配合（例如先呼叫提問卡片 `ask_question` / `AskUserQuestion` / `question`），直接點名工具名稱比只寫「有疑問請先問我」更穩定。
3. **漸進式揭露（Progressive Disclosure）**：
   - 每次對話都會載入的常駐檔（`AGENTS.md` / `always_on`）應保持精簡（個人專案規則建議 200 行內、「已知的坑」10 條內）。
   - 多步驟 SOP、外部範例、長篇查表移入按需載入的 `skills/<name>/SKILL.md` 與 `references/`，減少常駐注意力稀釋。

---

## 三、定期更新基準時的查證限制與注意事項

- **搜尋快取延遲**：`search_web` 依賴搜尋引擎索引，可能抓不到「當天剛發布」的細微改動；本次 `2026-12-21` 查證係透過搜尋摘要核對，若需確認最新細項改動，請於開發機檢視各家固定文件頁與 Changelog，若無法讀取或網站採動態渲染，須在報告中誠實標示限制。
- **跨工具同步提醒**：本專案已內建 [deploy_skill.py](../scripts/deploy_skill.py)，更新本檔後可執行部署腳本一鍵同步至本機已安裝的四家 AI 工具全域技能目錄；若從已部署目錄直接修改，務必回寫本倉庫母本以免下次部署被覆蓋。

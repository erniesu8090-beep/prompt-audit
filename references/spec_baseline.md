# Prompt Audit 規範基準與跨模型寫法指引

> 本檔為 `prompt-audit` 的本機離線基準（Single Source of Truth），供日常健檢快速讀取；管制機亦可透過 Git 與全域部署腳本取得最新版。
> 更新基準時，請先查證官方文件或 Changelog，只更新有變動的項目與日期；查不到或受限於搜尋快取時誠實標註，不憑記憶推論。

- **last_verified_date**: 2026-12-27

## 各工具官方來源與最近查證日

| 工具 | 官方文件與更新追蹤網址 | 最近查證日 |
|---|---|---|
| **Antigravity (`agy`)** | [Docs](https://antigravity.google/docs/) / [Rules](https://antigravity.google/docs/rules/) / [Skills](https://antigravity.google/docs/skills) / [Changelog](https://antigravity.google/docs/changelog/) | 2026-12-20 |
| **Claude Code** | [Memory](https://code.claude.com/docs/en/memory) / [Skills](https://code.claude.com/docs/en/skills) / [Commands](https://code.claude.com/docs/en/commands) / [Changelog](https://code.claude.com/docs/en/changelog) | 2026-12-20 |
| **OpenCode V2** | [Instructions](https://opencode.ai/docs/instructions/) / [Config](https://opencode.ai/docs/config/) / [Skills](https://opencode.ai/docs/skills/) | 2026-12-20 |
| **OpenAI Codex** | [Docs](https://developers.openai.com/codex) / [Releases](https://github.com/openai/codex/releases) | 2026-12-27 |

---

## 一、官方硬性規格基準（Hard Specs）

> 若未來線上查證發現下列上限、欄位名稱或棄用行為有變動，除更新本檔外，請同步提醒更新 `scripts/audit_scanner.py` 的對應常數與檢查邏輯。

### 1. Antigravity (`agy`)
- **常駐主檔格式**：獨立 `AGENTS.md`、`GEMINI.md` 之 YAML frontmatter 為選填（僅擷取開頭 `description` 或 `summary`，不修改檔案內容）；建議維持純 Markdown 即可。
- **模組化規則 (`rules/*.md`)**：
  - 位置：工作區 `.agents/rules/*.md`、全域 `~/.gemini/config/rules/*.md`（CLI 另讀 `~/.gemini/antigravity-cli/rules/*.md`）。
  - 必填 YAML frontmatter `trigger`：`always_on`、`model_decision`、`glob`、`manual`（嚴禁駝峰命名如 `alwaysOn`、`modelDecision`）。
  - `trigger: model_decision` 必填清楚的 `description`。
  - `trigger: glob` 必填 `globs`（或 `glob`），以 `*` 開頭的萬用字元務必加引號（如 `globs: "*.py"`），否則 YAML 解析失敗會靜默丟棄整份規則。
- **巢狀目錄限制**：`rules/` 與 `skills/` 預設只掃描第一層；深層子目錄須註冊於同層 `rules.json` / `skills.json` 的 `entries`，否則會被忽略。
- **容量與預算上限**：
  - 單一規則檔展開 `@[label](path)` 後上限 **`24,000 bytes`**，超過依行邊界截斷。
  - 全域規則、`AGENTS.md`、`GEMINI.md` 與 `trigger: always_on` 規則共享 **`20,000 tokens`** 常駐預算（`defaultRulesBudget`），超標時系統會將最大檔案降級為路徑指標。
- **已停用／棄用機制**：
  - **舊 Workflows 已於 2026-10-19 起停止運作**：應使用 `/migrate-workflows` 遷移為 `.agents/skills/<name>/SKILL.md`（動態編排可改用 v2.32.0 Dynamic Workflows）。
- **版本新機制備註（v2.39.0～v2.42.0，2026-12-20 查證）**：v2.36.0 新增 `~/.agents/skills` 全域探索（同名時 `~/.gemini` 優先）；v2.39.0 整併權限預設為 `Request Review`／`Auto`／`Turbo` 並新增本地對話 Fork；v2.42.0 新增執行端／平行子代理高效率模型選項與互動式自動化卡片；24,000 bytes 單檔與 20,000 tokens 總預算規格維持不變。
- **Skills (`SKILL.md`)**：
  - 必填 `name`（建議小寫英文、數字與連字號，且與資料夾名稱一致）與 `description`（含觸發時機）；主檔建議維持在 500 行內，詳細參考資料放 `references/`。

### 2. Claude Code
- **規則檔相容性**：v2.1.277+ 原生讀取 `AGENTS.md`，但路徑上只要有 `CLAUDE.md`、`.claude/CLAUDE.md` 或 `CLAUDE.local.md`，所有 `AGENTS.md` 會被全部跳過（`~/.claude/CLAUDE.md` 除外），除非於 `~/.claude/settings.json` 設定 `instructionFiles: "claude-md-and-agents-md"`。
- **容量與結構**：建議每份規則檔維持 `200` 行內；隨需載入規則（子資料夾 `CLAUDE.md`、`paths` 限定規則）自 v2.1.309 起單檔字元上限為 `40,000` 字元（200K 視窗；1M 視窗為 `150K～200K` 字元），超過只取開頭。
- **Auto Memory (`MEMORY.md`)**：啟動時僅載入 `MEMORY.md` 索引前 **`200` 行或 `25 KB`**，作為目錄索引按需讀取細節。
- **模組化規則與技能**：`.claude/rules/*.md`（遞迴掃描，`paths` 限定）與 `.claude/skills/<name>/SKILL.md`（v2.1.326 起啟動會檢查 `--allowedTools`／`--disallowedTools`／`--tools` 不完整規則；v2.1.328～329 Code Mode 下 `PreToolUse` 阻擋需明定 `"onFailure": "block"`；v2.1.330 排程／`/loop` 最長延至 30 天；v2.1.332 新增 MCP server skills 與 `PreSkillShellCommand`，`v2.1.353` 轉為 GA；v2.1.335 新增 `Interrupt` hook；v2.1.336 支援 Remote Control Team Approvals；`v2.1.345` Breaking Change：Auto 模式不再套用 `sandbox.autoAllowBashIfSandboxed`，且呼叫提問工具後中止同回合後續動作；`v2.1.347` Breaking Change：設定 `CLAUDE_CONFIG_DIR` 時不再自動載入預設 `~/.claude` 規則、`Bash(rm *)` 放行不再涵蓋 `xargs`；`v2.1.349` 子代理預設並發上限提至 64（≤4GB 記憶體為 32）；`v2.1.352` 新增 `/code-review --stack` 與 MCP 工具參數級 `deny`/`ask`）。
- **內建健檢對應**：`/doctor prompt-audit`（別名 `/checkup prompt-audit`，v2.1.283+）；v2.1.335 新增 `/claude-api harness-audit`（健檢自訂 Agent Harness 程式碼）。

### 3. OpenCode V2
- **規則檔格式**：以 `AGENTS.md` 為主，目錄缺 `AGENTS.md` 時會回退讀取 `CLAUDE.md`（兩者並存時 `AGENTS.md` 永遠優先），全域缺 `~/.config/opencode/AGENTS.md` 時回退 `~/.claude/CLAUDE.md`；可用 `OPENCODE_DISABLE_CLAUDE_CODE_PROMPT=1` 跳過所有 `CLAUDE.md`，或 `OPENCODE_DISABLE_CLAUDE_CODE=1` 同時跳過 `CLAUDE.md` 與 `.claude` skills。
- **目錄搜尋範圍**：從工作區往上只找到家目錄；位於家目錄以外的工作區（如其他磁碟根目錄下的專案）需於 `~/.config/opencode/opencode.jsonc` 的 `instructions` 明確指定路徑，不支援 `@` 語法展開。
- **動態指令與快取優化（v2.2.0～v2.6.5）**：支援插件動態 Session Instructions API（`ctx.session.instructions.entry.put/list/remove`）增量附加不破系統 Prompt Cache，並優化 leading developer message 快取與自訂 cache TTL；v2.4.0～v2.4.4 新增 `/automation`、外掛 `options.codemode` 改物件格式並棄用頂層 `options.pinned`、HTTP hooks 自訂回應；v2.4.5 新增 Resilient MCP Servers 與 Desktop Question UI 預設啟用；v2.6.0～v2.6.5 Desktop/Web 遷移至 Rune 與 Psychoscript GUI Plugin SDK，`AGENTS.md` 與 `permissions` 規則機制無破壞性異動（官網連結已統一為 `/docs/`，原 `/v2/docs/` 已重導向至 `/docs/`）。
- **Skills 相容性**：支援 `~/.config/opencode/skills/`、`.opencode/skills/<id>/SKILL.md`，並相容讀取 `.claude/skills/` 與 `.agents/skills/`。

### 4. OpenAI Codex
- **規則檔與合併上限**：全域 `~/.codex/AGENTS.md`（同層若有 `AGENTS.override.md` 會完全覆蓋）；專案由 Git 根目錄一路串接至目前工作目錄的 `AGENTS.md`／`AGENTS.override.md`。預設合併總上限 **`32 KiB`（`32,768 bytes`）**，由 `config.toml` 的 `project_doc_max_bytes` 控制，超標會截斷；舊版在 `config.toml` 頂層寫 `instructions` 已棄用。
- **Skills**：專案 `.agents/skills/<name>/SKILL.md`、全域 `~/.agents/skills/<name>/SKILL.md`（漸進式載入，可透過 `[features].omit_skill_descriptions` 調整）。
- **Config / Subagents / Plugins**：全域 `~/.codex/config.toml`（支援 `CODEX_HOME` 環境變數）與受信任專案 `.codex/config.toml`；子代理定義於 `~/.codex/agents/*.toml` 與 `.codex/agents/*.toml`。
- **Hooks**：`~/.codex/hooks.json` 或 `.codex/hooks.json`（由 `config.toml` `[features].hooks` 啟用，舊 `[features].codex_hooks` 已棄用；非受管本地 Hook 需經信任確認）。
- **Memory**：存放於 `CODEX_HOME` 狀態目錄（如 `~/.codex/memories/`），偏向跨工作階段累積紀錄；須與靜態常駐的 `AGENTS.md` 分清邊界。
- **MCP**：宣告於 `~/.codex/config.toml` 或 `.codex/config.toml` 的 `[mcp_servers.<name>]`（支援 `stdio`、Streamable HTTP）。

---

## 二、跨模型寫法變遷指引（Model Guidance）

> 本節整理隨模型世代演進形成的實務共識，**非官方硬性規範或每日公告**；健檢時只作為瘦身與可讀性建議，不列為阻斷性錯誤。

1. **淘汰舊模型高壓贅詞**：
   - 早期模型常需靠全大寫 `CRITICAL`、`IMPORTANT`、`NEVER EVER`、`YOU MUST`、`MANDATORY` 或中文「務必檢查兩次」「絕對不可以」來強化服從；現代主力模型已能理解平實條件，過度高壓反而容易造成死板誤判與浪費常駐 Token。
   - **改寫原則**：改成「具體可驗證的行為條件＋簡短原因（Why）」，並把無法驗證的模糊形容詞（如「請妥善排版」）換成明確標準。
2. **在規則前端明確點名工具**：
   - 當某條規則需要特定工具配合（例如先呼叫提問卡片 `ask_question` / `AskUserQuestion` / `question`），直接點名工具名稱比只寫「有疑問請先問我」更穩定。
3. **漸進式揭露（Progressive Disclosure）**：
   - 每次對話都會載入的常駐檔（`AGENTS.md` / `always_on`）應保持精簡（個人專案規則建議 200 行內、「已知的坑」10 條內）。
   - 多步驟 SOP、外部範例、長篇查表移入按需載入的 `skills/<name>/SKILL.md` 與 `references/`，減少常駐注意力稀釋。
4. **為刪除而設計（`[補丁 YYYY-MM]` 標記與定期消融）**：
   - 因特定模型或工具暫時缺陷而加上的補償條文，於句尾標註 `[補丁 YYYY-MM]`；滿 `90` 天由月度巡檢提醒評估，經金絲雀消融實測移除後仍穩定即可刪除。
5. **確定性護欄優先（Hooks > Rules）與 Memory 單一來源**：
   - 零容忍紅線（如 `git push` 確認、敏感檔保護）優先交給確定性 `hooks.json` 攔截，不單靠文字規則約束。
   - 本機私有 Auto Memory 易隨時間過期或與 `AGENTS.md` 衝突，有價值經驗須定期收編進 Git 控管規則檔後清理舊記憶。

---

## 三、定期更新基準時的查證限制與注意事項

- **搜尋快取延遲**：`search_web` 依賴搜尋引擎索引，可能抓不到「當天剛發布」的細微改動；需要確認最新異動時，請優先檢視各家 Changelog 或固定文件頁，若無法讀取或網站採動態渲染，須在報告中誠實標示限制。
- **跨工具同步提醒**：本專案已內建 [deploy_skill.py](../scripts/deploy_skill.py)，更新本檔後可執行部署腳本一鍵同步至本機已安裝的 AI 工具全域技能目錄；若從已部署目錄（例如 `~/.gemini/config/skills/prompt-audit/references/spec_baseline.md`）直接修改，務必回寫工作區母本（`附屬軟件/prompt-audit/references/spec_baseline.md`）再重新同步，以免下次部署被舊版覆蓋。

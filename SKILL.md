---
name: prompt-audit
description: >-
  針對 Google Antigravity (agy)、Claude Code、OpenCode 與 OpenAI Codex CLI 的工作區與全域設定（AGENTS.md、GEMINI.md、CLAUDE.md、.agents/rules/、.agents/skills/、~/.gemini/config/、~/.codex/、opencode.jsonc）執行完整的提示詞與規則健檢（Prompt Audit）。當使用者輸入 /prompt-audit，或要求檢查規則、診斷規則或技能為何沒觸發、找出失效路徑或跨引擎同步漂移、清理舊 Workflows 殘留或舊模型高壓贅詞、對齊個人專案規則上限，或優化常駐 Context Token 預算時務必載入並執行。
---

# Prompt Audit（提示詞與規則健檢）

自動化盤點工作區（Workspace）與全域（Global）規則及技能設定檔，結合**靜態快篩腳本**、**本機規範基準檔（可選聯網更新）**與**語意審查**，找出被系統無聲丟棄的語法錯誤、失效路徑、舊 Workflows 殘留、跨引擎同步漂移、針對舊模型撰寫的高壓冗詞，以及超出上限的常駐設定，並產出含具體 Diff 的健檢報告（支援單檔 HTML 視覺化報告與唯讀修復 Diff 預覽）。

> **核心原則：先報告、後修改。** 健檢的第一步是產出完整報告與 Diff 供使用者審閱；在獲得使用者明確確認前，不直接更動任何業務規則與技能檔（僅在使用者於第 2 步選擇「更新規範基準」時，才先行更新 `references/spec_baseline.md`）。

## 執行流程

### 1. 執行靜態快篩腳本（確定性檢查）

先執行本技能附帶的跨平台 Python 腳本 [audit_scanner.py](./scripts/audit_scanner.py)（僅使用 Python 3.11+ 標準函式庫，無需 `.venv`），自動精算所有檔案的 Byte 大小、行數、YAML 表頭語法、路徑有效性、跨引擎 SHA-256 同步差異，以及基準檔 [spec_baseline.md](./references/spec_baseline.md) 的最後查證日期與距今天數：

```bash
python "<本技能所在目錄>/scripts/audit_scanner.py" --workspace "<當前工作區路徑>"
```

- 常用選用參數：
  - `--skip-global`：只檢查目前工作區，略過使用者家目錄的全域設定。
  - `--baseline "<路徑>"`：指定自訂的規範基準檔路徑（預設讀取同技能下的 `references/spec_baseline.md`）。
  - `--json`：改以 JSON 格式輸出原始掃描結果供後續處理。
  - `--html "<路徑>"`：輸出零外部依賴、暖米白＋石墨炭灰風格的單檔 HTML 視覺化報告（含雙引擎預算水位條與即時篩選）。
  - `--fix-preview`：針對確定性語法錯誤（獨立主檔誤加 frontmatter、駝峰 `trigger`、`glob` 萬用字元漏引號）產出 Unified Diff 預覽，**不修改原檔**。
  - `--no-merge-skills`：展開所有引擎的同名技能原始列（預設會將跨引擎內容一致的同名全域技能合併為單列）。
- **部署同步腳本**：在專案倉庫更新本技能後，可用 [deploy_skill.py](./scripts/deploy_skill.py) 一鍵同步至本機已安裝的 AI 工具全域技能目錄（支援 `--dry-run`、`--all`、`--targets`）。
- **補充檢查對話實際 Context 水位**：
  - 在 **Antigravity CLI (`agy`)** 環境，可搭配執行 `/context` 檢視視覺化 Token 分配。
  - 在 **Antigravity 桌面版 / IDE** 環境，可搭配全域技能 `context-usage` 解析 `transcript.jsonl`，確認實際常駐規則佔比與壓縮水位。

### 2. 檢查基準紀錄檔並由卡片確認是否聯網更新

讀取 [spec_baseline.md](./references/spec_baseline.md) 與第 1 步輸出的基準最後查證日期（`last_verified_date`）及距今天數：

- **一般有外網環境（開發機／個人電腦）**：呼叫互動式選擇題工具（Antigravity：`ask_question`；Claude Code：`AskUserQuestion`；OpenCode：`question`），在題目中明確告知「目前基準最後查證日為 `YYYY-MM-DD`（距今 N 天）」，請使用者選擇：
  1. `(Recommended) 直接以現有基準進行健檢` — 省時且省 Token，適合無重大改版時的日常快速檢查。
  2. `先聯網查證最新官方說明並更新基準，再繼續健檢` — 透過搜尋與官方頁面核對四家最新規範與棄用異動，更新 `references/spec_baseline.md` 後再進行比對。
- **無外網／受限環境（如 `THIS MACHINE: controlled` 管制機）**：不跳出聯網選項，直接於開頭說明採用離線基準（最後查證：`YYYY-MM-DD`）並繼續第 3 步。
- **若使用者選擇「先聯網查證並更新基準」**：
  - 依 `spec_baseline.md` 所列之 Antigravity、Claude Code、OpenCode、Codex 官方網址與 Changelog 逐項核對（只改有變動項目與日期；若搜尋引擎快取未涵蓋當天公告或網頁無法讀取，須誠實標註查證限制，**不可憑記憶推測**）。
  - 若發現硬性上限、YAML 欄位或棄用關鍵字已變更，在後續健檢報告中同時提示需更新 [audit_scanner.py](./scripts/audit_scanner.py) 的對應檢查邏輯。
  - 若目前編輯的是已部署至全域目錄的 `spec_baseline.md`，提醒使用者回寫母本庫並重跑 `scripts/deploy_skill.py` 同步各工具目錄。

### 3. 複核語法、無聲丟棄與硬性上限

依據快篩腳本結果與 [spec_baseline.md](./references/spec_baseline.md) 的「官方硬性規格基準」，逐一複核下列阻斷性問題：

- **常駐主檔不應有 Frontmatter**：確認獨立的 `AGENTS.md` 與 `GEMINI.md` 為純 Markdown 格式，不可誤加 `---` YAML frontmatter。
- **模組化規則 YAML 與無聲丟棄檢查**：`rules/*.md` 格式錯誤時系統會直接忽略且不顯示錯誤訊息：
  - `trigger` 必須嚴格為 `always_on`、`model_decision`、`glob` 或 `manual`（抓出誤寫為 `alwaysOn`、`modelDecision` 等駝峰命名）。
  - `trigger: model_decision` 必須具備清楚的 `description`。
  - `trigger: glob` 必須具備 `globs`（或 `glob`），且以 `*` 開頭的萬用字元模式務必加上雙引號（如 `globs: "*.py, *_test.py"`），否則 YAML 解析器會誤判為別名錨點而靜默丟棄整份規則。
- **巢狀子目錄掃描陷阱**：Antigravity 預設僅平坦掃描 `rules/` 或 `skills/` 的第一層目錄；若發現深層子資料夾的檔案，確認是否已在同層 `rules.json` 或 `skills.json` 的 `entries` 明確註冊（CLI 亦涵蓋 `~/.gemini/antigravity-cli/`）。
- **硬性大小與預算上限**：
  - **Antigravity**：單一規則檔展開 `@[label](path)` 後上限 `24,000 bytes`（24 KB）；所有常駐規則共享 `20,000 tokens` 預算（`defaultRulesBudget`）。
  - **Codex CLI**：全域 `~/.codex/AGENTS.md` 與工作區 `AGENTS.md` 合併預設上限 `32 KiB`（`32,768 bytes`）。
- **技能檔（`SKILL.md`）格式**：確認具合法 `name`（小寫英文與連字號，且與資料夾同名）與明確包含觸發時機的 `description`；主檔行數建議維持在 `500` 行內。
- **已停用／棄用機制檢查**：腳本會自動偵測工作區（`.agents/workflows/` 等）與全域（`~/.gemini/config/workflows/`、`~/.gemini/antigravity/global_workflows/`）殘留的舊 Workflows `.md` 檔並標記阻斷性問題，應提醒遷移為 `.agents/skills/<name>/SKILL.md`。

### 4. 對齊個人與專案規則結構（避免錯誤拆分）

檢查設定是否符合使用者既定工作流與架構慣例：

- **集中維護專案規則**：專案規則優先集中寫於根目錄 `AGENTS.md`（建議維持 `200` 行以內，其中「已知的坑」區塊維持 `10` 條以內）。
- **不為單一規則拆資料夾**：若專案 `.agents/rules/` 或 `.claude/rules/` 中僅有「單一且永遠套用（`always_on`）」的規則檔，應建議併回專案 `AGENTS.md` 後刪除該獨立檔案。
- **自有專案單一主檔原則**：自有專案只維護 `AGENTS.md`，不另建 `CLAUDE.md` 或 `CLAUDE.local.md`（fork 別人的專案除外）。
- **跨引擎同步一致性**：檢視快篩報告中的 `global_instruction_drift`、`skill_content_drift` 與 `skill_partial_deploy`，確認四家工具的全域規則與同名技能是否漂移或漏裝。

### 5. 語意深度審查：失效路徑、矛盾規則與跨模型寫法指引

讀取快篩標記的檔案與相關規則，進行純靜態腳本無法取代的語意判讀（注意區分「官方硬性錯誤」與 `spec_baseline.md` 中的「跨模型寫法指引建議」）：

- **失效路徑與 `opencode.jsonc` 檢查**：複核規則與 `SKILL.md` 內文提及的腳本路徑、資料夾名稱、測試／啟動指令是否仍存在；腳本會同步驗證 `opencode.jsonc` 的 `instructions` 陣列路徑與 glob（嚴禁輸出任何 `provider` / `apiKey` 等機密欄位）。
- **跨層級矛盾與重複**：比對全域規則與專案 `AGENTS.md`、`rules/*.md` 之間是否有衝突指示，以及是否將全域已定義的通用規範重複貼進專案規則浪費 Token。
- **清理舊模型高壓字眼**：檢視快篩列出的 `CRITICAL`、`IMPORTANT`、`NEVER EVER` 等（已自動排除 `> [!IMPORTANT]` 等 GitHub Alert 標記），依 `spec_baseline.md` 改寫為「具體可驗證的條件＋背後原因說明」。
- **漸進式揭露瘦身**：若 `AGENTS.md` 超過 200 行、Antigravity 常駐規則逼近 20,000 tokens 或 Codex 合併逼近 32 KiB，將多步驟 SOP 拆為按需載入的 `skills/<name>/SKILL.md`。

### 6. 產出結構化健檢報告並等待確認

向使用者輸出清晰、可直接核准套用的健檢報告，報告結構固定如下：

```markdown
# 提示詞與規則健檢報告 (Prompt Audit Report)

## 1. 盤點摘要、規範基準與預算評估
- 規範基準狀態：`spec_baseline.md` 最後查證日（距今 N 天；本次離線沿用／已聯網更新，若有查證受限處一併標註）
- 掃描範圍、檔案數量、Antigravity (20,000 tokens) 與 Codex (32 KiB) 預算佔比

## 2. 阻斷性問題（無聲丟棄、語法錯誤、舊 Workflows 殘留與超標截斷）
- [檔案路徑:行號] 問題原因與建議修正 Diff（若啟用 `--fix-preview` 可直接附上 Unified Diff）

## 3. 失效路徑、跨引擎同步漂移與重複規則
- [檔案路徑:行號] 找不到之路徑、`opencode.jsonc` 缺漏、跨引擎漂移／漏裝或衝突說明與修正 Diff

## 4. 跨模型寫法瘦身、漸進式載入與個人規則對齊建議
- [檔案路徑:行號] 建議精簡之高壓冗詞、改寫範例，以及規則整併或 Skill 拆分建議

## 5. 下一步確認
請確認要套用上述哪些項目的修改（例如回覆「全部套用」或「僅套用第 2、3 項」）。
```

收到使用者明確回覆要套用的項目後，再依序修改對應檔案；若本次異動包含任何 `SKILL.md`：
- **Antigravity CLI (`agy`)**：提醒使用者執行 `/skills reload` 立即載入更新。
- **Antigravity 桌面版 / IDE**：說明新設定將於下一輪對話自動載入生效。

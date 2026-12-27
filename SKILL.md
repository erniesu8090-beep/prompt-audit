---
name: prompt-audit
description: "針對 Google Antigravity (agy)、Claude Code、OpenAI Codex 與 OpenCode 執行六層 Harness 總健檢（Rules／Skills／Plugins／Hooks／Memory／MCP），涵蓋語法與無聲丟棄、失效路徑、減法評估（[補丁 YYYY-MM]／[版本綁死]／[Harness 重疊]）、全工作區專案園藝與常駐 Context Token 預算。當使用者輸入 /prompt-audit，或要求檢查規則、盤點 Hooks/MCP/Plugins/Memory、診斷規則為何沒觸發、清理過時補丁與高壓贅詞或優化 Token 預算時務必載入並執行。"
---

# Prompt Audit（六層 Harness 總健檢）

自動化盤點工作區（Workspace）與全域（Global）之 **Rules／Skills／Plugins／Hooks／Memory／MCP** 六層設定，結合**靜態快篩腳本**、**本機規範基準檔（可選聯網更新）**與**語意減法審查**，找出被系統無聲丟棄的語法錯誤、失效路徑、官方棄用機制、跨層級矛盾或重複段落、過期補丁與高壓冗詞、超出上限的常駐設定，以及過時 Memory／MCP 異常，並產出含具體 Diff 的健檢報告。

> **核心原則：先報告、後修改。** 健檢的第一步是產出完整報告與 Diff 供使用者審閱；在獲得使用者明確確認前，不直接更動任何業務規則與技能檔（僅在使用者於第 2 步選擇「更新規範基準」時，才先行更新 `references/spec_baseline.md`）。

## 執行流程

### 1. 執行靜態快篩腳本（確定性檢查）

先執行本技能附帶的跨平台 Python 腳本 [audit_scanner.py](./scripts/audit_scanner.py)（僅使用 Python 標準函式庫，無需 `.venv`；Windows 用 `py -3` 或 `python`，Linux/macOS 用 `python3`），自動精算所有檔案的 Byte 大小、行數、YAML 表頭語法、路徑有效性，以及基準檔 [spec_baseline.md](./references/spec_baseline.md) 的最後查證日期與距今天數：

```bash
python "<本技能所在目錄>/scripts/audit_scanner.py" --workspace "<當前工作區路徑>"
```

- 常用選用參數：
  - `--all-projects`：全工作區模式（掃描 1～2 層子專案的 `AGENTS.md` 行數、已知的坑、技術棧標籤、已標註按需外掛與 `PROGRESS.md` 停滯天數，自動排除 `backup/`、`.venv/`、`node_modules/`、`dist/`）。
  - `--fix-preview`：針對確定性語法錯誤產出唯讀 Unified Diff 預覽（不修改原檔）。
  - `--html "<路徑>"`：將單檔 HTML 視覺化報告輸出至指定路徑（暖米白＋石墨炭灰風格、零外部依賴）。
  - `--no-merge-skills`：展開所有引擎的同名全域技能原始列（預設收斂內容一致的技能）。
  - `--skip-global`：只檢查目前工作區，略過使用者家目錄的全域設定。
  - `--baseline "<路徑>"`：指定自訂的規範基準檔路徑（預設讀取同技能下的 `references/spec_baseline.md`）。
  - `--json`：改以 JSON 格式輸出原始掃描結果供後續處理。
- **跨工具一鍵部署**：修改母本後可執行 `python scripts/deploy_skill.py --dry-run` 預覽，再依需要同步至本機已安裝工具目錄。
- **補充檢查對話實際 Context 水位**：
  - 在 **Antigravity CLI (`agy`)** 環境，可搭配執行 `/context` 檢視視覺化 Token 分配。
  - 在 **Antigravity 桌面版 / IDE** 環境，可搭配 `usage-monitor` 外掛（MCP `get_conversation_usage` 或側欄面板）確認實際常駐規則佔比與壓縮水位。

### 2. 檢查基準紀錄檔並由卡片確認是否聯網更新

讀取 [spec_baseline.md](./references/spec_baseline.md) 與第 1 步輸出的基準最後查證日期（`last_verified_date`）及距今天數：

- **一般有外網環境（開發機／個人電腦）**：呼叫互動式選擇題工具（Antigravity：`ask_question`；Claude Code：`AskUserQuestion`；OpenCode：`question`），在題目中明確告知「目前基準最後查證日為 `YYYY-MM-DD`（距今 N 天）」，請使用者選擇：
  1. `(Recommended) 直接以現有基準進行健檢` — 省時且省 Token，適合無重大改版時的日常快速檢查。
  2. `先聯網查證最新官方說明並更新基準，再繼續健檢` — 透過搜尋與官方頁面核對三家最新規範與棄用異動，更新 `references/spec_baseline.md` 後再進行比對。
- **受限外網環境（如 `THIS MACHINE: controlled` 管制機，防火牆僅於上班時間 `07:30~17:30` 開放部分網域）**：不跳出聯網選項，直接於開頭說明採用離線基準（最後查證：`YYYY-MM-DD`）並繼續第 3 步。
- **若使用者選擇「先聯網查證並更新基準」**：
  - 依 `spec_baseline.md` 所列之 Antigravity、Claude Code、OpenCode 官方網址與 Changelog 逐項核對（只改有變動項目與日期；若搜尋引擎快取未涵蓋當天公告或網頁無法讀取，須誠實標註查證限制，**不可憑記憶推測**）。
  - 若發現硬性上限、YAML 欄位或棄用關鍵字已變更，在後續健檢報告中同時提示需更新 [audit_scanner.py](./scripts/audit_scanner.py) 的對應檢查邏輯。
  - 若目前編輯的是已部署到全域或專案目錄的 `spec_baseline.md`，務必提醒使用者回寫母本 `附屬軟件/prompt-audit/references/spec_baseline.md` 並同步至全域技能目錄（`~/.gemini/config/skills/prompt-audit/`），以免下次同步時被舊版覆蓋。

### 3. 複核語法、無聲丟棄與硬性上限

依據快篩腳本結果與 [spec_baseline.md](./references/spec_baseline.md) 的「官方硬性規格基準」（亦可輔以 Antigravity 內建 `/agy-customizations`），逐一複核下列阻斷性問題：

- **常駐主檔不應有 Frontmatter**：確認獨立的 `AGENTS.md` 與 `GEMINI.md` 為純 Markdown 格式，不可誤加 `---` YAML frontmatter。
- **模組化規則 YAML 與無聲丟棄檢查**：`rules/*.md` 格式錯誤時系統會直接忽略且不顯示錯誤訊息：
  - `trigger` 必須嚴格為 `always_on`、`model_decision`、`glob` 或 `manual`（抓出誤寫為 `alwaysOn`、`modelDecision` 等駝峰命名）。
  - `trigger: model_decision` 必須具備清楚的 `description`。
  - `trigger: glob` 必須具備 `globs`（或 `glob`），且以 `*` 開頭的萬用字元模式務必加上雙引號（如 `globs: "*.py, *_test.py"`），否則 YAML 解析器會誤判為別名錨點而靜默丟棄整份規則。
- **巢狀子目錄掃描陷阱**：Antigravity 預設僅平坦掃描 `rules/` 或 `skills/` 的第一層目錄；若發現深層子資料夾的檔案，確認是否已在同層 `rules.json` 或 `skills.json` 的 `entries` 明確註冊。
- **硬性大小與預算上限**：
  - 單一規則檔展開 `@[label](path)` 後不可超過 `24,000 bytes`（24 KB），超標內容會依行邊界截斷。
  - 所有全域規則、`AGENTS.md`、`GEMINI.md` 與 `trigger: always_on` 規則共享 `20,000 tokens` 常駐預算（`defaultRulesBudget`），超標時系統會將最大檔案降級為路徑指標。
- **技能檔（`SKILL.md`）格式**：確認具合法 `name`（小寫英文與連字號，且與資料夾同名）與明確包含觸發時機的 `description`；主檔行數建議維持在 `500` 行內。
- **已停用／棄用機制檢查**：比對 `spec_baseline.md` 中列出的已停用功能（例如 Antigravity 舊 Workflows 已於 2026-10-19 起停止運作，應遷移為 Skills），檢視設定與說明檔內是否仍殘留舊式教學或路徑。

### 4. 對齊個人與專案規則結構（避免錯誤拆分）

檢查設定是否符合使用者既定工作流與架構慣例：

- **集中維護專案規則**：專案規則優先集中寫於根目錄 `AGENTS.md`（建議維持 `200` 行以內，其中「已知的坑」區塊維持 `10` 條以內）。
- **不為單一規則拆資料夾**：若專案 `.agents/rules/` 或 `.claude/rules/` 中僅有「單一且永遠套用（`always_on`）」的規則檔，應建議併回專案 `AGENTS.md` 後刪除該獨立檔案，而非反過來建議拆散 `AGENTS.md`。
- **自有專案單一主檔原則**：自有專案只維護 `AGENTS.md`，不另建 `CLAUDE.md` 或 `CLAUDE.local.md`（fork 別人的專案除外）。

### 5. 語意深度審查：失效路徑、矛盾規則、減法評估與六層盤點

讀取快篩標記的檔案與相關規則，進行純靜態腳本無法取代的語意判讀（注意區分「官方硬性錯誤」與 `spec_baseline.md` 中的「跨模型寫法指引建議」）：

- **失效路徑與過時指令**：複核規則與 `SKILL.md` 內文中提及的腳本路徑、資料夾名稱、測試／啟動指令（如 `pytest`、`uv`、`.bat` 參數）是否仍在目前專案中真實存在。
- **跨層級矛盾與重複**：由於 Global 與 Workspace 規則採累加注入（Cumulative），比對全域規則與專案 `AGENTS.md`、`rules/*.md` 之間是否有衝突指示，以及是否將全域已定義的通用規範（語言、編碼、`.venv` 等）重複貼進專案規則浪費 Token。
- **清理舊模型高壓字眼**：檢視快篩列出的 `CRITICAL`、`IMPORTANT`、`NEVER EVER`、重複強調語氣或無法驗證的模糊形容詞（例如「請妥善排版」）。依 `spec_baseline.md` 的跨模型寫法指引，將其改寫為「具體可驗證的條件＋背後原因說明」，並將這類建議歸為瘦身／可讀性優化，而非硬性錯誤。
- **規則減法評估（四類標籤）**：對懷疑可刪除或降級的條文標記下列標籤：
  - `[Harness 重疊]`：新版工具／系統提示已內建的行為（例如斜線指令引導或工具預設護欄），無須在常駐規則重複撰寫。
  - `[版本綁死]`：寫死特定模型名稱／檔位（快篩已列出 `model_pin_hits`），建議改指單一對照文件。
  - `[可升級為 Hook]`：需要 100% 攔截、不可只靠文字勸導的紅線（如 `git push`、敏感檔寫入），建議改由 `hooks.json` 硬鎖接管。
  - `[補丁 YYYY-MM]`：因舊模型／工具缺陷所加的補償條文；滿 `90` 天即列入消融測試候選。
- **輕量消融測試指引（Ablation Test）**：準備刪除疑似可移除的規則前，可對照 `ai.agent_rules/docs/canary_evals.md` 或第二層子目錄（如 `附屬軟件/ai.agent_rules/docs/canary_evals.md`，若已建立）開新對話實測：在暫時移除該條規則的情況下連測 2 次（或跨模型各 1 次）仍穩過，即可放心刪除，並同步更新題庫（一進一出）。
- **六層擴充盤點（Hooks / Plugins / MCP / Memory）**：覆核快篩第 5 節輸出——確認 `hooks.json` 語法正常且無多餘拖慢；檢查 MCP 設定無失效啟動路徑且常開外掛未重複；檢查 Claude Code Auto Memory（`~/.claude/projects/*/memory/`）與 AGY `knowledge/` 是否有超過 60 天陳舊項目或過期參數殘留，將有價值經驗收編進 Git 規則檔後兩段式清理。
- **漸進式揭露瘦身**：若 `AGENTS.md` 超過 200 行或常駐規則逼近 20,000 tokens，將多步驟工作流（SOP）或含腳本的工具拆為按需載入的 `.agents/skills/<name>/SKILL.md`；僅在大量且確實依副檔名／領域區分的規範時，才建議設為 `trigger: glob` 或 `trigger: model_decision`。

### 6. 產出結構化健檢報告並等待確認

向使用者輸出清晰、可直接核准套用的健檢報告，報告結構固定如下：

```markdown
# 規則與提示詞健檢報告 (Prompt Audit Report)

## 1. 盤點摘要、規範基準與 Token 預算評估
- 規範基準狀態：`spec_baseline.md` 最後查證日（距今 N 天；本次離線沿用／已聯網更新，若有查證受限處一併標註）
- 掃描範圍、檔案數量與常駐規則佔 20,000 tokens 預算之估算比例

## 2. 阻斷性問題（無聲丟棄、語法錯誤、已停用機制與超標截斷）
- [檔案路徑:行號] 問題原因與建議修正 Diff（若涉腳本常數需同步更新，一併提示）

## 3. 失效路徑、跨檔矛盾與重複規則
- [檔案路徑:行號] 找不到之路徑、指令或跨層級衝突／重複說明與修正 Diff

## 4. 跨模型寫法瘦身、漸進式載入與個人規則對齊建議
- [檔案路徑:行號] 建議精簡之高壓冗詞、改寫範例，以及規則整併或 Skill 拆分建議

## 5. Harness 擴充層盤點（Hooks / Plugins / MCP / Memory）與減法候選
- `[補丁]` 到期、`[版本綁死]`、`[Harness 重疊]`、`[可升級為 Hook]` 候選清單
- Hooks / Plugins / MCP / Memory 狀態與陳舊記憶收編建議（`--all-projects` 另附全工作區園藝摘要）

## 6. 下一步確認
請確認要套用上述哪些項目的修改（例如回覆「全部套用」或「僅套用第 2、3 項」）。
```

收到使用者明確回覆要套用的項目後，再依序修改對應檔案；若本次異動包含任何 `SKILL.md`：
- **Antigravity CLI (`agy`)**：提醒使用者執行 `/skills reload` 立即載入更新。
- **Antigravity 桌面版 / IDE**：說明新設定將於下一輪對話自動載入生效。

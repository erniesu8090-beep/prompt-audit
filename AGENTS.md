> 接手工作前先讀 `PROGRESS.md`。

# prompt-audit 專案規則

## 目標執行環境
- 跨機共用：`home`（住家開發機）、`dev`（公司開發機）、`controlled`（公司管制機）。
- 定位：個人與公司自用主力工具，用於健檢 Antigravity、Claude Code、OpenCode 與 OpenAI Codex CLI 之規則與技能檔（非無 Python 同事機成品）。

## 技術約束與不可更動項
- **零依賴純標準庫**：`scripts/audit_scanner.py`、`scripts/deploy_skill.py` 與 `tests/` 一律只使用 Python 3.11+ 標準函式庫，免建立 `.venv`。
- **管制機防毒相容**：不新增呼 `Shell.Application` 的 `.vbs` 或 `-ExecutionPolicy Bypass` 啟動器；部署腳本維持純 Python。
- **機密保護**：檢查 `opencode.jsonc` 時僅解析 `instructions` 陣列，嚴禁印出、記錄或寫入 `provider`、`apiKey` 等其他欄位。
- **唯讀修復預覽**：`--fix-preview` 僅產生 Unified Diff 預覽，不得直接覆寫使用者原檔。
- **HTML 報表安全與美學**：`--html` 採暖米白底（`#FAF7F2`）＋石墨深炭灰（`#1E2022`）風格、零外部資源，所有動態內容經 `html.escape()` 處理；內嵌 HTML/JS 字串使用 raw string `r"""..."""`。
- **技能同步母本**：本倉庫為 `prompt-audit` 母本；修改 `SKILL.md`、`references/spec_baseline.md` 或 `scripts/` 後，應以 `scripts/deploy_skill.py` 同步至本機已安裝工具目錄。

## 驗證方式
- 單元測試：`py -3.11 -m unittest discover -s tests -v`（exit code 0，全數通過）。
- 實機快篩：`py -3.11 scripts/audit_scanner.py --workspace . --fix-preview`（exit code 0）。
- 部署預覽：`py -3.11 scripts/deploy_skill.py --dry-run`。

## 已知的坑
- **GitHub Alert 誤報**：`> [!IMPORTANT]` 為 Markdown Alert 語法，掃描舊模型高壓字眼時需先以 `GITHUB_ALERT_RE` 剔除，避免誤報。
- **JSONC 註解與網址衝突**：移除 `opencode.jsonc` 註解時不可用簡單 `//.*` 正則，否則會截斷 `"https://..."` 字串；必須使用區分字串內外的掃描器。
- **跨平台換行假漂移**：計算跨引擎 SHA-256 前須將 `\r\n` 正規化為 `\n`，避免 Win/Linux 換行差異被誤判為內容漂移。

# PROGRESS.md — 進度交接紀錄

## 最新狀態（2026-12-27 / `home`）

### 已完成（雙邊整合 `2646cdb` + `ba60721`）
- **核心引擎整合**（[scripts/audit_scanner.py](scripts/audit_scanner.py)）：保留遠端 `ba60721` 的 GitHub Alert 誤報排除、`opencode.jsonc` 機密隔離、跨引擎同步漂移偵測與技能收斂、`--fix-preview` 唯讀預覽、`--html` 暖米白＋石墨炭灰報表，並完整移植六層 Harness 擴充盤點、規則減法初篩（`[補丁 YYYY-MM]`／寫死模型代號）、`--all-projects` 全工作區園藝、兩層 `canary_evals.md` 搜尋與 Codex 相容解析（排除殘留空殼目錄誤報）。
- **文件與指南整合**：更新 `references/spec_baseline.md`（`last_verified_date: 2026-12-27`，含 Claude Code Auto Memory 200 行/25 KB 與 Codex 完整規格）、`SKILL.md`、`README.md`，並納入脫敏版 [docs/harness_prompt_audit_guide.md](docs/harness_prompt_audit_guide.md)。
- **測試擴充**：保留既有 8 個測試，新增兩層 `canary_evals.md`／`--all-projects` 與 `[補丁 YYYY-MM]`／寫死模型代號測試。

---

## 前期狀態（2026-12-21 / `controlled`）

### 已完成
- **規範基準更新**（[references/spec_baseline.md](references/spec_baseline.md)）：
  - `last_verified_date` 更新為 `2026-12-21`（搜尋摘要查證，受搜尋索引快取延遲限制）。
  - 新增 **OpenAI Codex CLI** 硬性規格（`~/.codex/AGENTS.md`、合併上限 `32 KiB / 32,768 bytes`、技能目錄）。
  - Claude Code 補齊 Auto Memory `MEMORY.md` 索引上限（前 200 行或 25 KB）。
- **靜態快篩腳本升級**（[scripts/audit_scanner.py](scripts/audit_scanner.py)）：
  - 修正誤報：排除 `> [!IMPORTANT]` 等 GitHub Markdown Alert 標記。
  - 補齊掃描盲區：Codex CLI 全域主檔／技能與 32 KiB 上限、Antigravity 舊 Workflows 殘留（`.agents/workflows/` 等與全域）、Antigravity CLI（`~/.gemini/antigravity-cli/`）、`opencode.jsonc` 的 `instructions` 驗證（安全移除 JSONC 註解與尾逗號，嚴禁輸出機密欄位）。
  - 跨引擎同步差異偵測：正規化換行後比對 SHA-256，檢出 `global_instruction_drift`、`skill_content_drift`、`skill_partial_deploy`。
  - 清冊收斂：預設合併跨引擎一致的同名全域技能（可加 `--no-merge-skills` 展開）。
  - 體驗升級：新增唯讀 `--fix-preview`（Unified Diff 預覽）與零外部依賴單檔 `--html` 報告（暖米白＋石墨炭灰風格）。
- **跨平台部署腳本**（[scripts/deploy_skill.py](scripts/deploy_skill.py)）：偵測本機已存在工具目錄（Antigravity / Claude / OpenCode / Codex），支援 `--dry-run`、`--all`、`--targets` 與 SHA-256 略過未變更檔。
- **自動化單元測試**（[tests/test_audit_scanner.py](tests/test_audit_scanner.py)）：涵蓋誤報修正、舊 Workflows、`opencode.jsonc` 機密隔離、Codex 上限、跨引擎漂移／收斂、`--fix-preview` 唯讀性、HTML XSS 跳脫與部署邏輯。
- **專案文件**：補齊 `AGENTS.md`、`PROGRESS.md`，同步更新 `SKILL.md` 與 `README.md`。

### 實測發現（本機 `controlled`）
- 本機 `~/.gemini/GEMINI.md` 為 `21,179 bytes`，接近 Antigravity `24,000 bytes` 截斷上限，建議後續於規則母本倉庫 `ai.agent_rules` 評估精簡。
- 本機三家工具（Antigravity / Claude / OpenCode）安裝的全域技能清單不完全一致，新版本掃描器已可自動列出差異。

### 下一步建議
- 於開發機（`home` / `dev`）執行 `git commit` 並依需求透過 GitSync 同步；日後可固定查閱各家官方固定文件頁確認搜尋快取未涵蓋之細項。

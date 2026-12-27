"""prompt-audit 自動化單元測試（純標準庫 unittest）。"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import audit_scanner  # noqa: E402
import deploy_skill  # noqa: E402


class TestAuditScanner(unittest.TestCase):
    """驗證 audit_scanner.py 的誤報修正、盲區補齊、同步偵測與報告輸出。"""

    def _make_baseline(self, root: Path, verified_date: str = "2026-12-21") -> Path:
        ref = root / "spec_baseline.md"
        ref.write_text(f"- **last_verified_date**: {verified_date}\n", encoding="utf-8")
        return ref

    def test_github_alert_not_flagged_but_plain_important_is(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ws = root / "ws"
            ws.mkdir()
            (ws / "AGENTS.md").write_text(
                "# Rules\n\n> [!IMPORTANT]\n> 這是合法的 GitHub Alert。\n\nIMPORTANT: 請檢查這裡。\n",
                encoding="utf-8",
            )
            baseline = self._make_baseline(root)
            with mock.patch("pathlib.Path.home", return_value=root / "home"):
                summary = audit_scanner.run_audit(ws, baseline_path=baseline)
            self.assertEqual(len(summary.legacy_hits), 1)
            self.assertEqual(summary.legacy_hits[0].keyword, "IMPORTANT")
            self.assertEqual(summary.legacy_hits[0].line, 6)

    def test_deprecated_workflows_detected_as_blocking(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ws = root / "ws"
            wf_dir = ws / ".agents" / "workflows"
            wf_dir.mkdir(parents=True)
            (wf_dir / "legacy.md").write_text("# Old workflow\n", encoding="utf-8")
            baseline = self._make_baseline(root)
            with mock.patch("pathlib.Path.home", return_value=root / "home"):
                summary = audit_scanner.run_audit(ws, baseline_path=baseline)
            matched = [f for f in summary.findings if f.category == "deprecated_workflow"]
            self.assertEqual(len(matched), 1)
            self.assertEqual(matched[0].severity, "blocking")

    def test_opencode_jsonc_strips_comments_preserves_urls_and_hides_secrets(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ws = root / "ws"
            ws.mkdir()
            (ws / "docs").mkdir()
            (ws / "docs" / "a.md").write_text("guide\n", encoding="utf-8")
            fake_secret = "sk-FAKE_SECRET_DO_NOT_LEAK_12345"
            (ws / "opencode.jsonc").write_text(
                "{\n"
                '  // 單行註解\n'
                '  "$schema": "https://opencode.ai/config.json",\n'
                "  /* 多行註解 */\n"
                '  "provider": {\n'
                '    "demo": { "options": { "apiKey": "' + fake_secret + '" } }\n'
                "  },\n"
                '  "instructions": [\n'
                '    "docs/*.md",\n'
                '    "https://example.com/remote.md",\n'
                '    "missing/absent.md",\n'
                "  ],\n"
                "}\n",
                encoding="utf-8",
            )
            baseline = self._make_baseline(root)
            with mock.patch("pathlib.Path.home", return_value=root / "home"):
                summary = audit_scanner.run_audit(ws, baseline_path=baseline)

            missing = [f for f in summary.findings if f.category == "opencode_missing_instruction"]
            self.assertEqual(len(missing), 1)
            self.assertIn("missing/absent.md", missing[0].message)

            md = audit_scanner.format_markdown(summary)
            html_out = audit_scanner.format_html(summary)
            json_out = json.dumps(
                [f.__dict__ for f in summary.findings], ensure_ascii=False
            )
            self.assertNotIn(fake_secret, md)
            self.assertNotIn(fake_secret, html_out)
            self.assertNotIn(fake_secret, json_out)

    def test_codex_cap_detection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ws = root / "ws"
            ws.mkdir()
            home = root / "home"
            codex_dir = home / ".codex"
            codex_dir.mkdir(parents=True)
            (codex_dir / "AGENTS.md").write_text("x" * 33_000, encoding="utf-8")
            baseline = self._make_baseline(root)
            with mock.patch("pathlib.Path.home", return_value=home):
                summary = audit_scanner.run_audit(ws, baseline_path=baseline)
            caps = [f for f in summary.findings if f.category == "codex_doc_cap"]
            self.assertEqual(len(caps), 1)
            self.assertEqual(caps[0].severity, "blocking")
            self.assertGreater(summary.codex_total_bytes, 32_768)

    def test_cross_engine_sync_drift_and_skill_merging(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ws = root / "ws"
            ws.mkdir()
            home = root / "home"
            (home / ".gemini").mkdir(parents=True)
            (home / ".claude").mkdir(parents=True)
            (home / ".gemini" / "GEMINI.md").write_text("version A\n", encoding="utf-8")
            (home / ".claude" / "CLAUDE.md").write_text("version B\n", encoding="utf-8")

            # 一致技能（兩家相同）
            for base in (home / ".gemini" / "config" / "skills", home / ".claude" / "skills"):
                sdir = base / "same-skill"
                sdir.mkdir(parents=True)
                (sdir / "SKILL.md").write_text(
                    "---\nname: same-skill\ndescription: demo\n---\nBody\n",
                    encoding="utf-8",
                )

            # 漂移技能（兩家內容不同）
            g_drift = home / ".gemini" / "config" / "skills" / "drift-skill"
            c_drift = home / ".claude" / "skills" / "drift-skill"
            g_drift.mkdir(parents=True)
            c_drift.mkdir(parents=True)
            (g_drift / "SKILL.md").write_text(
                "---\nname: drift-skill\ndescription: v1\n---\nOne\n",
                encoding="utf-8",
            )
            (c_drift / "SKILL.md").write_text(
                "---\nname: drift-skill\ndescription: v2\n---\nTwo\n",
                encoding="utf-8",
            )

            baseline = self._make_baseline(root)
            with mock.patch("pathlib.Path.home", return_value=home):
                summary = audit_scanner.run_audit(ws, baseline_path=baseline)

            cats = {f.category for f in summary.findings}
            self.assertIn("global_instruction_drift", cats)
            self.assertIn("skill_content_drift", cats)

            md_merged = audit_scanner.format_markdown(summary, merge_skills=True)
            md_raw = audit_scanner.format_markdown(summary, merge_skills=False)
            self.assertIn("same-skill (2 處一致", md_merged)
            self.assertNotIn("same-skill (2 處一致", md_raw)

    def test_fix_preview_is_readonly_and_generates_diffs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ws = root / "ws"
            rules_dir = ws / ".agents" / "rules"
            rules_dir.mkdir(parents=True)

            agents_path = ws / "AGENTS.md"
            orig_agents = "---\ntitle: bad\n---\n\n# Hello\n"
            agents_path.write_text(orig_agents, encoding="utf-8")

            camel_path = rules_dir / "camel.md"
            orig_camel = "---\ntrigger: alwaysOn\n---\nBody\n"
            camel_path.write_text(orig_camel, encoding="utf-8")

            glob_path = rules_dir / "glob_rule.md"
            orig_glob = "---\ntrigger: glob\nglobs: *.py\n---\nBody\n"
            glob_path.write_text(orig_glob, encoding="utf-8")

            baseline = self._make_baseline(root)
            with mock.patch("pathlib.Path.home", return_value=root / "home"):
                summary = audit_scanner.run_audit(
                    ws, baseline_path=baseline, build_fixes=True
                )

            cats = {fp.category for fp in summary.fix_previews}
            self.assertEqual(
                cats, {"frontmatter_in_standalone", "invalid_trigger", "unquoted_glob"}
            )
            # 確認原檔未被修改
            self.assertEqual(agents_path.read_text(encoding="utf-8"), orig_agents)
            self.assertEqual(camel_path.read_text(encoding="utf-8"), orig_camel)
            self.assertEqual(glob_path.read_text(encoding="utf-8"), orig_glob)

    def test_html_report_palette_and_xss_escaping(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ws = root / "ws"
            ws.mkdir()
            (ws / "AGENTS.md").write_text(
                "![x](<script>alert(1)</script>)\n", encoding="utf-8"
            )
            summary = audit_scanner.AuditSummary(
                workspace=str(ws),
                repo_root=str(ws),
                baseline_path=str(root / "spec_baseline.md"),
                baseline_exists=True,
                baseline_last_verified="2026-12-21",
                baseline_days_ago=0,
                findings=[
                    audit_scanner.Finding(
                        severity="warning",
                        category="stale_path",
                        file=str(ws / "AGENTS.md"),
                        line=1,
                        message="bad <script>alert(1)</script> path",
                    )
                ],
                agy_always_on_bytes=1200,
                agy_always_on_est_tokens=400,
                agy_budget_percent=2.0,
                codex_total_bytes=1200,
                codex_budget_percent=3.7,
            )
            out = audit_scanner.format_html(summary, include_fixes=True)
            self.assertIn("#FAF7F2", out)
            self.assertIn("20,000 tokens", out)
            self.assertIn("32,768 bytes", out)
            self.assertNotIn("<script>alert(1)</script>", out)
            self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", out)


class TestDeploySkill(unittest.TestCase):
    """驗證 deploy_skill.py 的偵測、--dry-run、排除規則與重複執行略過邏輯。"""

    def test_deploy_detects_existing_and_skips_unchanged(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            (home / ".gemini" / "config" / "skills").mkdir(parents=True)
            (home / ".codex").mkdir(parents=True)

            # 1. dry-run 不得實際寫檔
            dry_res = deploy_skill.deploy(home=home, source_root=REPO_ROOT, dry_run=True)
            self.assertEqual(set(dry_res.keys()), {"antigravity", "codex"})
            self.assertFalse(
                (home / ".gemini" / "config" / "skills" / "prompt-audit").exists()
            )
            self.assertFalse((home / ".claude" / "skills" / "prompt-audit").exists())

            # 2. 實際部署
            res = deploy_skill.deploy(home=home, source_root=REPO_ROOT, dry_run=False)
            self.assertEqual(set(res.keys()), {"antigravity", "codex"})
            for tool, info in res.items():
                dest = Path(info["dest"][0])
                self.assertTrue((dest / "SKILL.md").is_file(), tool)
                self.assertTrue((dest / "references" / "spec_baseline.md").is_file(), tool)
                self.assertTrue((dest / "scripts" / "audit_scanner.py").is_file(), tool)
                self.assertFalse((dest / "tests").exists(), tool)
                self.assertFalse((dest / ".git").exists(), tool)

            # 3. 再次執行時所有檔案應標記為 skipped
            res2 = deploy_skill.deploy(home=home, source_root=REPO_ROOT, dry_run=False)
            for info in res2.values():
                self.assertEqual(info["copied"], [])
                self.assertEqual(len(info["skipped"]), len(deploy_skill.SKILL_FILES))


class TestSixLayerAndSubtraction(unittest.TestCase):
    """驗證兩層 canary_evals.md、--all-projects 與規則減法初篩。"""

    def test_all_projects_finds_nested_canary_evals(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / "workspace"
            canary = ws / "附屬軟件" / "ai.agent_rules" / "docs" / "canary_evals.md"
            canary.parent.mkdir(parents=True)
            canary.write_text("# Canary Evals\n", encoding="utf-8")

            proj = ws / "工具" / "demo_app"
            proj.mkdir(parents=True)
            (proj / "AGENTS.md").write_text("# Demo\n\n## 已知的坑\n- 坑一\n", encoding="utf-8")

            summary = audit_scanner.run_audit(ws, skip_global=True, all_projects=True)
            self.assertEqual(summary.canary_evals_path, str(canary))
            self.assertEqual(summary.canary_evals_days_ago, 0)
            self.assertTrue(any(p.name == "demo_app" for p in summary.project_overviews))

    def test_subtraction_markers_patch_and_model_pin(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / "proj"
            ws.mkdir(parents=True)
            (ws / "AGENTS.md").write_text(
                "# Rules\n- 舊補償條文 [補丁 2025-01]\n- 固定使用 Claude 3.7 Sonnet 處理\n",
                encoding="utf-8",
            )
            summary = audit_scanner.run_audit(ws, skip_global=True)
            self.assertEqual(len(summary.patch_hits), 1)
            self.assertTrue(summary.patch_hits[0].expired)
            self.assertEqual(len(summary.model_pin_hits), 1)


if __name__ == "__main__":
    unittest.main()

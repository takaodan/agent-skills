"""doc-review（技術文書の校閲・推敲）スキルの機械検査スクリプト単体テスト。"""

import importlib.util
import io
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch


def load_scan_docs_module():
    """skills/doc-review/scripts/scan_docs.py を動的に読み込み。"""
    script_path = (
        Path(__file__).resolve().parents[1]
        / "skills"
        / "doc-review"
        / "scripts"
        / "scan_docs.py"
    )
    spec = importlib.util.spec_from_file_location("doc_review_scan_docs", script_path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


scan_docs = load_scan_docs_module()


class DocReviewScanTests(unittest.TestCase):
    def test_detects_personal_paths_without_echoing_sensitive_values(self):
        # 固有パスと識別子を検出しつつ、元の値が検査結果へ再出力されないことを検証
        content = "\n".join(
            [
                "# 手順",
                "OK: `/home/user/app` と `~/.config/example-app/dev.env` を確認する。",
                "NG1: `/home/alice_private/projects/secret` を参照する。",
                "NG2: [メモ](file:///tmp/local-only.md) を開く。",
                "NG3: ホスト custom_login_host へ接続する。",
            ]
        )
        with tempfile.TemporaryDirectory() as directory:
            doc = Path(directory) / "sample.md"
            doc.write_text(content, encoding="utf-8")
            findings = scan_docs.scan_file(
                doc,
                sensitive_tokens=[("実行環境のホスト名", "custom_login_host")],
            )

        rules_by_line = {(item.line, item.rule) for item in findings}
        self.assertIn((3, "personal-path"), rules_by_line)
        self.assertIn((4, "local-file-uri"), rules_by_line)
        self.assertIn((5, "runtime-identifier"), rules_by_line)
        self.assertNotIn((2, "personal-path"), rules_by_line)
        for item in findings:
            self.assertNotIn("alice_private", item.message)
            self.assertNotIn("custom_login_host", item.message)

    def test_overlapping_findings_do_not_echo_sensitive_values(self):
        # 同じ行の別ルールによる固有情報の再出力を防止
        content = "\n".join(
            [
                "[参照](custom_login_host/missing.md)",
                "~~~bash",
                "# /home/alice_private/app を設定する。",
                "# /home/alice_private/app を設定。",
                "~~~",
            ]
        )
        with tempfile.TemporaryDirectory() as directory:
            doc = Path(directory) / "sample.md"
            doc.write_text(content, encoding="utf-8")
            findings = scan_docs.scan_file(
                doc,
                sensitive_tokens=[("実行環境のホスト名", "custom_login_host")],
            )

        rules = {(item.line, item.rule) for item in findings}
        self.assertIn((1, "runtime-identifier"), rules)
        self.assertIn((1, "broken-link"), rules)
        self.assertIn((3, "personal-path"), rules)
        self.assertIn((3, "code-comment-ending"), rules)
        self.assertIn((4, "personal-path"), rules)
        self.assertIn((4, "code-comment-period"), rules)
        for item in findings:
            self.assertNotIn("alice_private", item.message)
            self.assertNotIn("custom_login_host", item.message)

    def test_detects_broken_relative_links_and_ignores_code_spans(self):
        # 実在リンク・コードスパン内ダミー・リンク切れの切り分けを検証
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "exists.md").write_text("# 既存\n", encoding="utf-8")
            doc = root / "guide.md"
            doc.write_text(
                "\n".join(
                    [
                        "正常リンク: [既存](exists.md#section)",
                        "コード内は無視: `[ダミー](missing-in-code.md)`",
                        "リンク切れ: [不在](missing.md)",
                    ]
                ),
                encoding="utf-8",
            )
            findings = scan_docs.scan_file(doc, sensitive_tokens=[])

        broken = [item for item in findings if item.rule == "broken-link"]
        self.assertEqual(len(broken), 1)
        self.assertEqual(broken[0].line, 3)

    def test_detects_code_comment_ending_violations(self):
        # コードブロック内コメントの体言止め規約検査を検証
        content = "\n".join(
            [
                "```bash",
                "# 開発専用トークンを設定",
                "# サービスを再起動する。",
                "./scripts/manage-worker.sh dev restart",
                "```",
            ]
        )
        with tempfile.TemporaryDirectory() as directory:
            doc = Path(directory) / "ops.md"
            doc.write_text(content, encoding="utf-8")
            findings = scan_docs.scan_file(doc, sensitive_tokens=[])

        comment_findings = [item for item in findings if item.rule == "code-comment-ending"]
        self.assertEqual(len(comment_findings), 1)
        self.assertEqual(comment_findings[0].line, 3)

    def test_detects_monotonous_endings_and_long_sentences(self):
        # 同一文末の3連続と長文のP2シグナル抽出を検証
        long_sentence = "あ" * 125 + "。"
        content = "\n".join(
            [
                "設定を読み込む。接続先を検証する。異常時は停止する。",
                "",
                long_sentence,
            ]
        )
        with tempfile.TemporaryDirectory() as directory:
            doc = Path(directory) / "style.md"
            doc.write_text(content, encoding="utf-8")
            findings = scan_docs.scan_file(doc, sensitive_tokens=[])

        rules = {item.rule for item in findings}
        self.assertIn("monotonous-endings", rules)
        self.assertIn("long-sentence", rules)

    def test_skips_ignored_dependency_directories(self):
        # .venv や node_modules 配下の外部Markdownが除外されることを検証
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "README.md").write_text("# 対象\n", encoding="utf-8")
            for ignored in (".git", ".venv", "node_modules"):
                sub = root / ignored
                sub.mkdir()
                (sub / "BROKEN.md").write_text("[不在](no-such.md)\n", encoding="utf-8")

            collected, errors = scan_docs.resolve_markdown_targets([str(root)])

        self.assertEqual(errors, [])
        self.assertEqual([p.name for p in collected], ["README.md"])

    def test_rejects_non_markdown_direct_file_targets(self):
        # .py や .sh を直接指定した場合に検査せず終了コード2を返すことを検証
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            md_file = root / "README.md"
            md_file.write_text("# 概要\n", encoding="utf-8")
            py_file = root / "test_example.py"
            py_file.write_text("PATH = '/home/alice_private/secret'\n", encoding="utf-8")
            sh_file = root / "example.sh"
            sh_file.write_text("#!/bin/sh\n", encoding="utf-8")

            out_buf = io.StringIO()
            err_buf = io.StringIO()
            with patch("sys.stdout", new=out_buf), patch("sys.stderr", new=err_buf):
                code_py = scan_docs.main([str(py_file)])
                code_mixed = scan_docs.main([str(md_file), str(sh_file)])

        self.assertEqual(code_py, 2)
        self.assertEqual(code_mixed, 2)
        self.assertEqual(out_buf.getvalue(), "")
        self.assertIn("Markdown（.md）以外", err_buf.getvalue())

    def test_fails_with_code_2_when_existing_and_missing_files_are_mixed(self):
        # 存在するファイルと存在しないファイルの混在時に終了コード2を返すことを検証
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            existing = root / "README.md"
            existing.write_text("# 概要\n", encoding="utf-8")
            missing = root / "missing.md"

            err_buf = io.StringIO()
            with patch("sys.stdout", new=io.StringIO()), patch("sys.stderr", new=err_buf):
                exit_code = scan_docs.main([str(existing), str(missing)])

        self.assertEqual(exit_code, 2)
        self.assertIn("存在しません", err_buf.getvalue())

    def test_fail_on_controls_exit_code_by_severity(self):
        # --fail-on 指定時の終了コード分岐を検証
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            p2_only = root / "p2.md"
            p2_only.write_text("設定を読み込む。接続先を検証する。異常時は停止する。\n", encoding="utf-8")
            p1_file = root / "p1.md"
            p1_file.write_text("[リンク切れ](missing.md)\n", encoding="utf-8")

            with patch("sys.stdout", new=io.StringIO()):
                code_p2 = scan_docs.main([str(p2_only), "--fail-on", "P0,P1"])
                code_p1 = scan_docs.main([str(p1_file), "--fail-on", "P0,P1"])

        self.assertEqual(code_p2, 0)
        self.assertEqual(code_p1, 1)

    def test_handles_empty_markdown_japanese_paths_and_different_cwd(self):
        # 空ファイル・日本語と空白を含むパス・別作業ディレクトリからの実行を検証
        with tempfile.TemporaryDirectory() as directory, tempfile.TemporaryDirectory() as other_cwd:
            subdir = Path(directory) / "運用 ガイド"
            subdir.mkdir()
            target_ref = subdir / "参照先.md"
            target_ref.write_text("", encoding="utf-8")
            doc = subdir / "手順 書.md"
            doc.write_text("# 手順\n\n詳細は [参照先](参照先.md) を参照。\n", encoding="utf-8")

            previous_cwd = Path.cwd()
            try:
                os.chdir(other_cwd)
                buffer = io.StringIO()
                with patch("sys.stdout", new=buffer):
                    exit_code = scan_docs.main([str(target_ref), str(doc), "--fail-on", "P0,P1"])
            finally:
                os.chdir(previous_cwd)

        self.assertEqual(exit_code, 0)
        self.assertIn("Scanned 2 file(s).", buffer.getvalue())
        self.assertIn("No mechanical issues found.", buffer.getvalue())


if __name__ == "__main__":
    unittest.main()

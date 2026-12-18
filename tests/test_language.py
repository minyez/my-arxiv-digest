"""Offline checks for language selection, saved issues and bilingual output."""

import argparse
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from src import cli


class LanguageTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.path = self.root / "config.toml"
        self.enterContext(mock.patch.dict(os.environ, {"HOME": temp.name}, clear=True))

    def load(self, language):
        template = cli.EXAMPLE_CONFIG.read_text(encoding="utf-8")
        setting = f'language = "{language}"' if language else ""
        self.path.write_text(template.replace('language = "auto"', setting), encoding="utf-8")
        return cli.load_config(str(self.path))[0]

    def test_explicit_language_skips_detection(self):
        with mock.patch.object(cli, "system_language") as detect:
            for language in ("en", "zh"):
                self.assertEqual(self.load(language)["digest"]["language"], language)
            with self.assertRaisesRegex(cli.DigestError, "digest.language"):
                self.load("fr")
            detect.assert_not_called()

    def test_auto_and_omitted_language_follow_the_primary_macos_preference(self):
        with (
            mock.patch.object(sys, "platform", "darwin"),
            mock.patch.object(cli.subprocess, "run") as defaults,
        ):
            defaults.return_value.stdout = '(\n    "en-GB",\n    "zh-Hans"\n)\n'
            self.assertEqual(self.load("auto")["digest"]["language"], "en")
            os.environ["LANG"] = "en_US.UTF-8"
            defaults.return_value.stdout = '("de-DE", "en-US")'
            self.assertEqual(self.load(None)["digest"]["language"], "zh")
            defaults.side_effect = OSError
            self.assertEqual(self.load(None)["digest"]["language"], "en")

    def test_locale_precedence_and_fallback(self):
        with mock.patch.object(sys, "platform", "linux"):
            for language, expected in [
                ("en", "en"), ("en_AU.UTF-8", "en"), ("en-CA", "en"),
                ("fr_FR.UTF-8", "zh"), ("zh_CN", "zh"), ("C", "zh"), ("POSIX", "zh"),
            ]:
                with self.subTest(locale=language):
                    os.environ["LANG"] = language
                    self.assertEqual(cli.system_language(), expected)
            os.environ["LC_MESSAGES"] = "en_GB"
            self.assertEqual(cli.system_language(), "en")
            os.environ["LC_ALL"] = "ja_JP"
            self.assertEqual(cli.system_language(), "zh")
            with mock.patch.dict(os.environ, {}, clear=True), mock.patch.object(
                cli.locale, "getlocale", return_value=(None, None)
            ):
                self.assertEqual(cli.system_language(), "zh")

    def test_english_digest_and_candidates_with_bundled_topics(self):
        cfg = self.load("en")
        cfg["email"]["subject_prefix"] = "arXiv 日报"  # An earlier init wrote this value.
        topics = [cli.follow_topic_spec(cfg), *cfg["topics"]]
        papers = []
        for i, topic in enumerate(topics):
            papers.append({
                "id": str(i), "title": f"Paper {i}", "best_topic": topic["name"], "score": 4,
                "topic_matches": [{"topic": topic["name"], "hits": ["sample"], "score": 4}],
                "followed": i == 0, "followed_authors": ["A. Reader"] if i == 0 else [],
                "revised": i == 0, "updated": "2026-11-02", "primary_category": "cs.AI",
                "links": {"abs": "https://example.org/abs", "pdf": "https://example.org/pdf"},
            })
        stats = {"fetched": 15, "revisions": 2, "api_error": True}
        selected = cli.load_or_build_selection(self.root, papers, cfg)
        self.assertEqual(len(selected), len(topics))
        date = "2026-11-03"
        subject = cli.build_subject(date, selected, cfg)
        text = cli.render_text(date, selected, cfg, stats, "now")
        page = cli.render_html(date, selected, cfg, stats, "now")
        path = self.root / "candidates.md"
        cli.write_candidates_markdown(path, date, papers, cfg, stats)
        candidates = path.read_text(encoding="utf-8")
        self.assertNotRegex(subject + text + page + candidates, r"[\u3400-\u9fff]")
        self.assertTrue(subject.startswith("arXiv Digest"))
        self.assertIn("matching papers (1 revision)", subject)
        self.assertIn('<html lang="en">', page)
        self.assertIn(">Abstract</a>", page)
        for output in (text, page):
            self.assertIn("13 new submissions and 2 revisions", output)
            self.assertIn("RSS", output)
            self.assertIn("Followed author: A. Reader", output)
            self.assertIn("Matched: sample", output)
            self.assertIn("Primary category: cs.AI", output)
        for output in (text, page, candidates):
            self.assertIn("Followed authors", output)
            self.assertIn("Revised", output)

    def test_empty_and_singular_english_issues(self):
        cfg = self.load("en")
        date = "2026-11-03"
        self.assertIn("No matching submissions", cli.build_subject(date, [], cfg))
        for render in (cli.render_html, cli.render_text):
            message = render(date, [], cfg, {"fetched": 1}, "now")
            self.assertIn("Scanned 1 new submission.", message)
            self.assertIn("No submissions matched", message)
        self.assertTrue(cli.build_subject(date, [{}], cfg).endswith("1 matching new submission"))

    def test_language_change_preserves_topic_ids_and_hand_edits(self):
        cfg = self.load("zh")
        topic = cfg["follow"]["topic_name"]
        papers = [
            {"id": str(i), "best_topic": topic, "followed": True, "followed_authors": ["A. Reader"]}
            for i in range(2)
        ]
        saved = {"mode": "auto", "papers": cli.auto_select(papers, cfg)}
        saved["papers"][1].update(reason="我的备注", tldr="My summary")
        path = self.root / "selected.json"
        cli.write_json(path, saved)
        self.assertIn("关注作者", saved["papers"][0]["reason"])
        cfg = self.load("en")
        selected = cli.load_or_build_selection(self.root, papers, cfg)
        self.assertEqual(selected[0]["topic"], topic)
        self.assertEqual(selected[0]["reason"], "Followed author: A. Reader")
        self.assertEqual(selected[1]["reason"], "我的备注")
        self.assertEqual(selected[1]["tldr"], "My summary")
        self.assertEqual(cli.read_json(path, {}), saved)
        manual = [{"id": "0", "topic": "Followed authors", "reason": "My pick"}]
        cfg = self.load("zh")
        item = cli.validate_selection(manual, papers, cfg, path)[0]
        self.assertEqual((item["topic"], item["reason"]), (topic, "My pick"))

    def test_reopening_an_english_selection_in_chinese(self):
        cfg = self.load("en")
        topic = cfg["topics"][0]["name"]
        paper = {
            "id": "1", "title": "Sample", "best_topic": topic, "score": 5,
            "topic_matches": [{"topic": topic, "hits": ["alpha"], "score": 5}],
            "followed": True, "followed_authors": ["A. Reader", "B. Reader"],
            "revised": True, "links": {"abs": "url", "pdf": "url"},
        }
        selected = cli.load_or_build_selection(self.root, [paper], cfg)
        self.assertIn("Followed authors: A. Reader, B. Reader", selected[0]["reason"])
        cfg = self.load("zh")
        selected = cli.load_or_build_selection(self.root, [paper], cfg)
        self.assertEqual(selected[0]["reason"], "关键词命中：alpha；关注作者：A. Reader、B. Reader")
        path = self.root / "candidates.md"
        cli.write_candidates_markdown(path, "2026-11-03", [paper], cfg, {})
        candidates = path.read_text(encoding="utf-8")
        self.assertIn("候选论文", candidates)
        self.assertIn("[修订]", candidates)
        self.assertIn(topic, candidates)

    def test_custom_labels_survive_language_changes_and_html_is_escaped(self):
        cfg = self.load("en")
        cfg["email"]["subject_prefix"] = "My feed"
        cfg["follow"].update(topic_name="课题组 & friends", description="Recent <work>")
        paper = {"topic": "课题组 & friends", "title": "原文", "links": {"abs": "url"}}
        self.assertTrue(cli.build_subject("2026-11-03", [paper], cfg).startswith("My feed "))
        page = cli.render_html("2026-11-03", [paper], cfg, {}, "now")
        self.assertIn("课题组 &amp; friends", page)
        self.assertIn("Recent &lt;work&gt;", page)
        self.assertIn("原文", page)

    def test_test_email_in_both_languages(self):
        args = argparse.Namespace(config=str(self.path), to="reader@example.org", dry_run=False)
        with (
            mock.patch.object(cli, "resolve_credentials", return_value=("", "")),
            mock.patch.object(cli, "send_email") as send,
            mock.patch("builtins.print"),
        ):
            for language, tag, title, recipients in [
                ("en", "en", "Configuration test", "Recipients"),
                ("zh", "zh-CN", "配置测试", "收件人"),
            ]:
                self.load(language)
                cli.cmd_test_email(args)
                _, subject, text, page = send.call_args.args
                self.assertIn(f'<html lang="{tag}">', page)
                for part in (subject, text, page):
                    self.assertIn(title, part)
                for part in (text, page):
                    self.assertIn(recipients, part)
                if language == "en":
                    self.assertNotRegex(subject + text + page, r"[\u3400-\u9fff]")

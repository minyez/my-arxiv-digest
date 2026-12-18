"""Unit tests for my-arxiv-digest.

Run from the project root:

    python3 -m unittest discover -s tests -v
"""

from __future__ import annotations

import datetime as dt
import tempfile
import unittest
from unittest import mock
import xml.etree.ElementTree as ET
from pathlib import Path

from src import cli as ad


def make_cfg(topics: list[dict] | None = None) -> dict:
    cfg = ad.default_config()
    cfg["digest"]["min_score"] = 3
    cfg["digest"]["max_papers"] = 8
    cfg["digest"]["max_per_topic"] = 3
    cfg["digest"]["max_candidates"] = 20
    cfg["digest"]["language"] = "zh"
    cfg["watch_authors"] = []
    cfg["followed_authors"] = []
    cfg["author_rules"] = []
    cfg["topics"] = topics or [
        {
            "name": "Topic A",
            "description": "A",
            "keywords": ["alpha", "title:beta"],
            "exclude": [],
            "authors": [],
            "categories": [],
            "weight": 1.0,
            "min_score": 3,
            "order": 1,
        },
        {
            "name": "Topic B",
            "description": "B",
            "keywords": ["gamma"],
            "exclude": [],
            "authors": [],
            "categories": [],
            "weight": 1.0,
            "min_score": 3,
            "order": 2,
        },
    ]
    return cfg


def make_paper(arxiv_id: str, title: str, abstract: str = "", authors=None, published="2026-11-03T12:00:00Z") -> dict:
    parsed = ad.parse_iso_datetime(published)
    return {
        "id": arxiv_id,
        "title": title,
        "abstract": abstract,
        "authors": authors or ["A. Author"],
        "categories": ["cond-mat.mtrl-sci"],
        "primary_category": "cond-mat.mtrl-sci",
        "published": published,
        "published_ts": parsed.timestamp() if parsed else 0,
        "links": {
            "abs": f"https://arxiv.org/abs/{arxiv_id}",
            "pdf": f"https://arxiv.org/pdf/{arxiv_id}",
            "html": f"https://arxiv.org/html/{arxiv_id}",
        },
    }


class KeywordTests(unittest.TestCase):
    def test_hyphen_and_space_are_equivalent(self):
        _, regex = ad.compile_term("electron-phonon")
        self.assertTrue(regex.search("electron-phonon coupling"))
        self.assertTrue(regex.search("electron phonon coupling"))
        self.assertFalse(regex.search("electrons and phonons"))

    def test_acronym_does_not_match_longer_token(self):
        _, regex = ad.compile_term("GW")
        self.assertTrue(regex.search("GW calculations"))
        self.assertFalse(regex.search("GW170817"))

    def test_title_prefix_only_matches_title(self):
        field, regex = ad.compile_term("title:beta")
        self.assertEqual(field, "title")
        self.assertTrue(regex.search("beta"))
        # field is enforced by score_paper, not by the regex itself

    def test_regex_prefix(self):
        field, regex = ad.compile_term(r"re:g[0-9]w[0-9]")
        self.assertEqual(field, "both")
        self.assertTrue(regex.search("G0W0"))

    def test_empty_keyword_errors(self):
        with self.assertRaises(ad.DigestError):
            ad.compile_term("   ")


class ScoringTests(unittest.TestCase):
    def test_title_hit_scores_four(self):
        cfg = make_cfg()
        paper = make_paper("1", "Alpha and beta")
        match = ad.score_paper(paper, cfg["topics"][0], cfg)
        self.assertIsNotNone(match)
        self.assertEqual(match["score"], 8.0)
        self.assertIn("alpha", match["hits"])
        self.assertIn("beta", match["hits"])

    def test_abstract_only_hit_is_too_weak(self):
        cfg = make_cfg()
        paper = make_paper("1", "Unrelated title", "We mention alpha once.")
        self.assertIsNone(ad.score_paper(paper, cfg["topics"][0], cfg))

    def test_three_abstract_hits_reach_threshold(self):
        cfg = make_cfg()
        cfg["topics"][0]["keywords"] = ["alpha", "beta", "delta"]
        paper = make_paper("1", "Unrelated", "alpha and beta and delta")
        match = ad.score_paper(paper, cfg["topics"][0], cfg)
        self.assertIsNotNone(match)
        self.assertEqual(match["score"], 3.0)

    def test_exclude_drops_match(self):
        cfg = make_cfg()
        cfg["topics"][0]["exclude"] = ["gamma"]
        paper = make_paper("1", "Alpha gamma")
        self.assertIsNone(ad.score_paper(paper, cfg["topics"][0], cfg))

    def test_author_bonus(self):
        cfg = make_cfg()
        cfg["topics"][0]["authors"] = ["Jane Doe"]
        paper = make_paper("1", "Unrelated", "alpha", authors=["Jane Doe", "John Roe"])
        match = ad.score_paper(paper, cfg["topics"][0], cfg)
        self.assertIsNotNone(match)
        self.assertEqual(match["score"], 6.0)
        self.assertIn("author:Jane Doe", match["hits"])

    def test_best_topic_and_multiple_matches(self):
        cfg = make_cfg()
        paper = make_paper("1", "Alpha gamma")
        matched = ad.score_papers([paper], cfg)
        self.assertEqual(len(matched), 1)
        self.assertEqual(matched[0]["best_topic"], "Topic A")
        self.assertEqual(len(matched[0]["topic_matches"]), 2)

    def test_no_match_dropped(self):
        cfg = make_cfg()
        self.assertEqual(ad.score_papers([make_paper("1", "Unrelated")], cfg), [])


class FollowAuthorTests(unittest.TestCase):
    def test_author_only_paper_gets_follow_topic(self):
        cfg = make_cfg()
        cfg["followed_authors"] = ["Jane Doe"]
        paper = make_paper("1", "Unrelated title", "No configured keyword.", authors=["Jane Doe"])
        matched = ad.score_papers([paper], cfg)
        self.assertEqual(len(matched), 1)
        self.assertTrue(matched[0]["followed"])
        self.assertEqual(matched[0]["best_topic"], "关注作者")
        self.assertEqual(matched[0]["score"], 5.0)

    def test_followed_author_with_keyword_stays_in_topic(self):
        cfg = make_cfg()
        cfg["followed_authors"] = ["Jane Doe"]
        paper = make_paper("1", "Alpha result", authors=["Jane Doe"])
        matched = ad.score_papers([paper], cfg)
        self.assertEqual(matched[0]["best_topic"], "Topic A")
        self.assertEqual(matched[0]["score"], 9.0)  # title + author bonus
        self.assertTrue(matched[0]["followed"])

    def test_followed_papers_sort_first(self):
        followed = {"id": "a", "followed": True, "score": 5, "published_ts": 100}
        normal = {"id": "b", "followed": False, "score": 9, "published_ts": 200}
        self.assertEqual(sorted([normal, followed], key=ad._rank_key)[0]["id"], "a")

    def test_no_double_author_bonus(self):
        cfg = make_cfg()
        cfg["topics"][0]["authors"] = ["Jane Doe"]
        cfg["followed_authors"] = ["Jane Doe"]
        paper = make_paper("1", "Alpha", authors=["Jane Doe"])
        matched = ad.score_papers([paper], cfg)
        self.assertEqual(matched[0]["score"], 9.0)

    def test_auto_select_keeps_follow_topic(self):
        cfg = make_cfg()
        cfg["followed_authors"] = ["Jane Doe"]
        papers = [
            make_paper("f1", "Unrelated", authors=["Jane Doe"]),
            make_paper("a1", "Alpha"),
        ]
        selected = ad.auto_select(ad.score_papers(papers, cfg), cfg)
        self.assertEqual(selected[0]["topic"], "关注作者")
        self.assertEqual(selected[0]["id"], "f1")

    def test_render_follow_section(self):
        cfg = make_cfg()
        cfg["followed_authors"] = ["Jane Doe"]
        papers = ad.score_papers(
            [make_paper("f1", "Unrelated", "No keyword.", authors=["Jane Doe"])], cfg
        )
        entries = ad.auto_select(papers, cfg)
        selected = ad.validate_selection({"papers": entries}, papers, cfg, Path("s.json"))
        html = ad.render_html("2026-11-03", selected, cfg, {"fetched": 1}, "now")
        self.assertIn("关注作者", html)
        self.assertIn("★", html)

    def test_authors_file_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "authors.txt"
            lines = [
                "Jane Doe | category=cond-mat.mtrl-sci",
                "John Roe",
                "Jane Doe | coauthor=Jinlong Yang",
            ]
            ad.write_authors_file(path, lines)
            self.assertEqual(ad.read_authors_file(path), lines)
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            rule = ad.parse_author_rule(lines[0])
            self.assertEqual(rule["name"], "Jane Doe")
            self.assertEqual(rule["categories"], ["cond-mat.mtrl-sci"])

    def test_author_rule_filters(self):
        cfg = make_cfg()
        rule = {
            "name": "Jane Doe",
            "source": "file",
            "categories": ["cond-mat.mtrl-sci"],
            "coauthors": ["Jinlong Yang"],
            "exclude_coauthors": [],
            "arxiv_author": None,
            "arxiv_ids": [],
            "arxiv_ok": False,
        }
        cfg["author_rules"] = [rule]
        paper = make_paper("1", "Unrelated", authors=["Jane Doe", "Jinlong Yang"])
        self.assertEqual(ad.matched_followed_authors(paper, cfg), ["Jane Doe"])
        wrong_cat = make_paper("2", "Unrelated", authors=["Jane Doe", "Jinlong Yang"])
        wrong_cat["categories"] = ["cs.LG"]
        wrong_cat["primary_category"] = "cs.LG"
        self.assertEqual(ad.matched_followed_authors(wrong_cat, cfg), [])
        wrong_coauthor = make_paper("3", "Unrelated", authors=["Jane Doe"])
        self.assertEqual(ad.matched_followed_authors(wrong_coauthor, cfg), [])

    def test_arxiv_author_id_is_authoritative(self):
        cfg = make_cfg()
        cfg["author_rules"] = [{
            "name": "Wei Hu",
            "source": "file",
            "categories": [],
            "coauthors": [],
            "exclude_coauthors": [],
            "arxiv_author": "hu_w_1",
            "arxiv_ids": ["2601.00001"],
            "arxiv_ok": True,
        }]
        by_id = make_paper("2601.00001", "Unrelated", authors=["Someone Else"])
        self.assertEqual(ad.matched_followed_authors(by_id, cfg), ["Wei Hu"])
        by_name = make_paper("2601.00002", "Unrelated", authors=["Wei Hu"])
        self.assertEqual(ad.matched_followed_authors(by_name, cfg), [])

    def test_arxiv_author_failure_falls_back_to_filters(self):
        cfg = make_cfg()
        cfg["author_rules"] = [{
            "name": "Wei Hu",
            "source": "file",
            "categories": ["cond-mat.str-el"],
            "coauthors": [],
            "exclude_coauthors": [],
            "arxiv_author": "hu_w_1",
            "arxiv_ids": [],
            "arxiv_ok": False,
        }]
        paper = make_paper("2601.00002", "Unrelated", authors=["Wei Hu"])
        paper["categories"] = ["cond-mat.str-el"]
        paper["primary_category"] = "cond-mat.str-el"
        self.assertEqual(ad.matched_followed_authors(paper, cfg), ["Wei Hu"])

    def test_parse_author_page_ids(self):
        page = '''
        <a href="/abs/2601.00001v2">Paper</a>
        <a href="https://arxiv.org/abs/2601.00002">Paper</a>
        <a href="/abs/2601.00001">Duplicate</a>
        '''
        self.assertEqual(
            ad.parse_author_page_ids(page), ["2601.00001", "2601.00002"]
        )


class SelectionTests(unittest.TestCase):
    def test_round_robin_balances_topics(self):
        cfg = make_cfg()
        papers = []
        for index in range(6):
            papers.append(make_paper(f"a{index}", "Alpha"))
            papers.append(make_paper(f"b{index}", "Gamma"))
        matched = ad.score_papers(papers, cfg)
        selected = ad.auto_select(matched, cfg)
        counts = {}
        for item in selected:
            counts[item["topic"]] = counts.get(item["topic"], 0) + 1
        self.assertEqual(len(selected), 6)  # max_per_topic=3 for each topic
        self.assertEqual(counts, {"Topic A": 3, "Topic B": 3})

    def test_per_topic_cap(self):
        cfg = make_cfg()
        cfg["digest"]["max_papers"] = 10
        cfg["topics"][0]["max_per_topic"] = 1
        cfg["topics"][1]["max_per_topic"] = 1
        papers = [make_paper("a1", "Alpha"), make_paper("a2", "Alpha"), make_paper("b1", "Gamma")]
        selected = ad.auto_select(ad.score_papers(papers, cfg), cfg)
        self.assertEqual(len(selected), 2)

    def test_validate_selection_unknown_id(self):
        cfg = make_cfg()
        papers = ad.score_papers([make_paper("2601.00001", "Alpha")], cfg)
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ad.DigestError):
                ad.validate_selection({"papers": [{"id": "9999.99999"}]}, papers, cfg, Path(tmp) / "selected.json")

    def test_validate_selection_accepts_ids(self):
        cfg = make_cfg()
        papers = ad.score_papers([make_paper("2601.00001", "Alpha")], cfg)
        result = ad.validate_selection({"papers": ["2601.00001"]}, papers, cfg, Path("selected.json"))
        self.assertEqual(result[0]["topic"], "Topic A")
        self.assertTrue(result[0]["reason"])


class RenderTests(unittest.TestCase):
    def test_html_escapes_title(self):
        cfg = make_cfg()
        paper = make_paper("2601.00001", "Alpha <script>alert(1)</script>")
        selected = ad.validate_selection({"papers": [{"id": paper["id"], "topic": "Topic A"}]}, [paper], cfg, Path("s.json"))
        html = ad.render_html("2026-11-03", selected, cfg, {"fetched": 10}, "now")
        self.assertIn("&lt;script&gt;", html)
        self.assertNotIn("<script>alert(1)</script>", html)

    def test_empty_digest(self):
        cfg = make_cfg()
        html = ad.render_html("2026-11-03", [], cfg, {"fetched": 10}, "now")
        self.assertIn("今天没有命中", html)
        text = ad.render_text("2026-11-03", [], cfg, {"fetched": 10}, "now")
        self.assertIn("没有命中", text)

    def test_subject_counts(self):
        cfg = make_cfg()
        self.assertIn("无相关", ad.build_subject("2026-11-03", [], cfg))
        paper = ad.score_papers([make_paper("2601.00001", "Alpha")], cfg)[0]
        selected = ad.validate_selection({"papers": [paper["id"]]}, [paper], cfg, Path("s.json"))
        self.assertIn("1 篇", ad.build_subject("2026-11-03", selected, cfg))


class ShareTests(unittest.TestCase):
    def test_author_count_and_update_date(self):
        names = ["A. Example", "B. Li", "C. Baker", "D. García"]
        for count, expected in [
            (1, "A. Example"),
            (2, "A. Example, B. Li"),
            (3, "A. Example, B. Li, C. Baker"),
            (4, "A. Example, et al."),
        ]:
            with self.subTest(authors=count):
                paper = make_paper("2611.00001", r"An $\alpha$ test", authors=names[:count])
                paper.update(updated="2026-12-02T09:10:11Z", reason="Private note", tldr="My notes")
                self.assertEqual(
                    ad.share_text(paper),
                    f"{expected}\nAn α test\n2026-12-02\nhttps://arxiv.org/abs/2611.00001",
                )

    def test_missing_update_uses_publication_date(self):
        paper = make_paper("2611.00001", "Sample")
        paper.update(authors=[], updated="", links={})
        self.assertEqual(ad.share_text(paper), "Sample\n2026-11-03\nhttps://arxiv.org/abs/2611.00001")

    def test_share_controls_are_localized_and_escape_each_paper(self):
        cfg = make_cfg()
        papers = [
            make_paper("2611.00001", "A & B", authors=["O'Neil"]),
            make_paper("2611.00002", "Title </div><script>bad()</script>"),
        ]
        for paper in papers:
            paper["topic"] = "Topic A"
        for language, label, copied in [("en", "Share", "Copied"), ("zh", "分享", "已复制")]:
            with self.subTest(language=language):
                cfg["digest"]["language"] = language
                page = ad.render_html("2026-12-02", papers, cfg, {}, "now")
                self.assertEqual(page.count('>HTML</a><details class="share">'), 2)
                self.assertEqual(page.count(f'data-copied="{copied}">{label}</summary>'), 2)
                self.assertEqual(page.count("navigator.clipboard.writeText"), 1)
                self.assertIn('class="citation">O&#x27;Neil\nA &amp; B\n', page)
                self.assertIn('class="citation">A. Author\nTitle &lt;/div&gt;', page)
                self.assertNotIn("<script>bad()", page)

    def test_email_keeps_selectable_citation_without_browser_script(self):
        cfg = make_cfg()
        paper = make_paper("2611.00001", "Example")
        paper["topic"] = "Topic A"
        args = mock.Mock(force=False, dry_run=False, to=None)
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(ad, "send_email") as send:
            cfg["digest"]["state_dir"] = tmp
            out = Path(tmp) / "2026-12-02"
            ad._send_selected(cfg, out.name, out, [paper], args)
            local = (out / "digest.html").read_text(encoding="utf-8")
            email = send.call_args.args[3]
        self.assertIn("navigator.clipboard.writeText", local)
        self.assertNotIn("<script", email)
        self.assertIn(ad.share_text(paper), email)


class RevisionTests(unittest.TestCase):
    def test_revision_subject_and_count(self):
        cfg = make_cfg()
        selected = [{"id": "2601.00001", "revised": True}]
        self.assertEqual(ad.revised_count(selected), 1)
        self.assertIn("1 篇修订", ad.build_subject("2026-11-13", selected, cfg))

    def test_merge_prefers_newer_revision(self):
        old = make_paper("2601.00001", "Alpha")
        old.update({"version": "v1", "updated_ts": 1.0})
        new = make_paper("2601.00001", "Alpha revised")
        new.update({"version": "v2", "updated_ts": 2.0, "revised": True, "announce_type": "replace"})
        merged = ad.merge_revisions([old], [new])
        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0]["version"], "v2")
        self.assertTrue(merged[0]["revised"])

    def test_seen_stores_version(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = ad.StateStore(Path(tmp))
            paper = make_paper("2601.00001", "Alpha")
            paper.update({"version": "v2", "updated": "2026-11-12T00:00:00Z"})
            store.mark_seen([paper], "2026-11-13")
            entry = store.load_seen()["seen"][paper["id"]]
            self.assertEqual(entry["version"], "v2")
            self.assertEqual(entry["updated"], "2026-11-12T00:00:00Z")

    def test_rss_fallback_parses_new_and_replacement(self):
        rss = """<?xml version="1.0" encoding="UTF-8"?>
        <rss xmlns:arxiv="http://arxiv.org/schemas/atom"
             xmlns:dc="http://purl.org/dc/elements/1.1/" version="2.0">
          <channel>
            <item>
              <title>Alpha paper</title>
              <link>https://arxiv.org/abs/2612.00001</link>
              <description>arXiv:2612.00001v1 Announce Type: new
Abstract: Alpha abstract.</description>
              <guid>oai:arXiv.org:2612.00001v1</guid>
              <category>cond-mat.str-el</category>
              <pubDate>Tue, 01 Dec 2026 00:00:00 -0500</pubDate>
              <arxiv:announce_type>new</arxiv:announce_type>
              <dc:creator>Jane Doe, John Roe</dc:creator>
            </item>
            <item>
              <title>Beta paper</title>
              <link>https://arxiv.org/abs/2610.00002</link>
              <description>arXiv:2610.00002v2 Announce Type: replace
Abstract: Beta abstract.</description>
              <guid>oai:arXiv.org:2610.00002v2</guid>
              <category>cond-mat.str-el</category>
              <pubDate>Tue, 01 Dec 2026 00:00:00 -0500</pubDate>
              <arxiv:announce_type>replace</arxiv:announce_type>
              <dc:creator>Jane Doe</dc:creator>
            </item>
          </channel>
        </rss>"""
        cfg = make_cfg()
        with mock.patch.object(ad, "_http_get", return_value=rss.encode("utf-8")):
            papers, stats = ad.fetch_rss_papers(cfg)
        by_id = {paper["id"]: paper for paper in papers}
        self.assertEqual(len(papers), 2)
        self.assertEqual(stats["revisions"], 1)
        self.assertEqual(by_id["2612.00001"]["version"], "v1")
        self.assertFalse(by_id["2612.00001"]["revised"])
        self.assertEqual(by_id["2610.00002"]["version"], "v2")
        self.assertTrue(by_id["2610.00002"]["revised"])
        self.assertEqual(by_id["2610.00002"]["abstract"], "Beta abstract.")


class FeedParsingTests(unittest.TestCase):
    XML = """<?xml version="1.0" encoding="UTF-8"?>
    <feed xmlns="http://www.w3.org/2005/Atom" xmlns:arxiv="http://arxiv.org/schemas/atom">
      <entry>
        <id>http://arxiv.org/abs/2611.05339v1</id>
        <title>  A title
          with a newline </title>
        <summary>An abstract.</summary>
        <published>2026-11-03T18:39:34Z</published>
        <updated>2026-11-03T18:39:34Z</updated>
        <author><name>M. L. Whittaker</name></author>
        <category term="cond-mat.mtrl-sci"/>
        <arxiv:primary_category term="cond-mat.mtrl-sci"/>
        <arxiv:comment>10 pages</arxiv:comment>
        <link href="https://arxiv.org/abs/2611.05339v1" rel="alternate"/>
      </entry>
    </feed>"""

    def test_parse_entry(self):
        root = ET.fromstring(self.XML)
        entry = root.find(f"{ad.ATOM}entry")
        paper = ad.parse_arxiv_entry(entry)
        self.assertEqual(paper["id"], "2611.05339")
        self.assertEqual(paper["version"], "v1")
        self.assertEqual(paper["title"], "A title with a newline")
        self.assertEqual(paper["authors"], ["M. L. Whittaker"])
        self.assertEqual(paper["primary_category"], "cond-mat.mtrl-sci")
        self.assertEqual(paper["links"]["pdf"], "https://arxiv.org/pdf/2611.05339")
        self.assertEqual(paper["comment"], "10 pages")


class WindowTests(unittest.TestCase):
    def test_before_announcement_labels_previous_day(self):
        cfg = make_cfg()
        now = dt.datetime(2026, 11, 4, 1, 30, tzinfo=dt.timezone.utc)  # 09:30 Shanghai
        date, start, end = ad.resolve_window(cfg, now=now)
        self.assertEqual(date, "2026-11-03")
        self.assertEqual(end, now)

    def test_after_announcement_labels_today(self):
        cfg = make_cfg()
        now = dt.datetime(2026, 11, 4, 2, 30, tzinfo=dt.timezone.utc)  # 10:30 Shanghai
        date, start, end = ad.resolve_window(cfg, now=now)
        self.assertEqual(date, "2026-11-04")
        self.assertEqual(end, now)
        self.assertEqual((end - start).total_seconds(), 36 * 3600)

    def test_explicit_date_ends_at_announce_hour(self):
        cfg = make_cfg()
        now = dt.datetime(2026, 11, 5, 0, 0, tzinfo=dt.timezone.utc)
        date, start, end = ad.resolve_window(cfg, date="2026-11-04", now=now)
        self.assertEqual(date, "2026-11-04")
        self.assertEqual(end, dt.datetime(2026, 11, 4, 2, 0, tzinfo=dt.timezone.utc))


class UtilityTests(unittest.TestCase):
    def test_env_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "env"
            path.write_text('export FOO=bar\nBAZ="qux"\n# comment\n', encoding="utf-8")
            values = ad.read_env_file(path)
            self.assertEqual(values, {"FOO": "bar", "BAZ": "qux"})

    def test_latex_to_text(self):
        self.assertEqual(ad.latex_to_text(r"$E_\mathrm{op}=λ$"), "E_op=λ")
        self.assertEqual(ad.latex_to_text(r"\textit{GW} and \mathbf q"), "GW and q")
        self.assertEqual(ad.latex_to_text(r"$k_BT^*=(1-c)σ^2/λ$"), "k_BT^*=(1-c)σ^2/λ")
        self.assertNotIn("$", ad.latex_to_text(r"$x$"))

    def test_truncate(self):
        text = "First sentence. Second sentence. Third sentence."
        self.assertTrue(ad.truncate(text, 20).endswith("…"))
        self.assertEqual(ad.truncate("short", 20), "short")

    def test_extract_config_arg(self):
        self.assertEqual(ad.extract_config_arg(["--config", "/tmp/a.toml", "status"]), "/tmp/a.toml")
        self.assertEqual(ad.extract_config_arg(["status", "--config", "/tmp/b.toml"]), "/tmp/b.toml")
        self.assertEqual(ad.extract_config_arg(["--config=/tmp/c.toml", "status"]), "/tmp/c.toml")
        self.assertIsNone(ad.extract_config_arg(["status"]))


if __name__ == "__main__":
    unittest.main()

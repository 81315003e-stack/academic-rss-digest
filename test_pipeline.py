"""Unit tests for Academic RSS Digest pipeline (with mocked network/API calls)."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from fetcher import (
    backfill_abstract,
    extract_doi,
    fetch_new_papers,
    load_seen_papers,
    save_seen_papers,
)
from notifier import format_paper_message, notify_papers
from summarizer import RelevanceResult, SummaryResult, analyze_papers
from zotero_profile import build_interest_profile


class TestZoteroProfile(unittest.TestCase):
    def test_fallback_when_url_missing(self) -> None:
        profile = build_interest_profile(
            research_interests=["LLM in Education", "學習分析"],
            zotero_rss_url=None,
        )
        self.assertFalse(profile["used_zotero"])
        self.assertIn("LLM in Education", profile["profile_text"])
        self.assertIn("學習分析", profile["profile_text"])

    @patch("zotero_profile.requests.get")
    def test_fallback_when_fetch_fails(self, mock_get: MagicMock) -> None:
        mock_get.side_effect = RuntimeError("Network error")
        profile = build_interest_profile(
            research_interests=["AI Education"],
            zotero_rss_url="https://api.zotero.org/users/123/items/top?format=atom",
            zotero_recent_limit=10,
        )
        self.assertFalse(profile["used_zotero"])
        self.assertIn("AI Education", profile["profile_text"])

    @patch("zotero_profile.requests.get")
    def test_zotero_rss_parsing(self, mock_get: MagicMock) -> None:
        atom_xml = b"""<?xml version="1.0" encoding="utf-8"?>
        <feed xmlns="http://www.w3.org/2005/Atom">
          <title>Zotero</title>
          <entry>
            <title>Paper A on LLMs</title>
            <category term="LLM"/>
            <category term="Education"/>
          </entry>
          <entry>
            <title>Paper B on HCI</title>
            <category term="HCI"/>
          </entry>
        </feed>
        """
        mock_resp = MagicMock()
        mock_resp.content = atom_xml
        mock_resp.raise_for_status.return_value = None
        mock_get.return_value = mock_resp

        profile = build_interest_profile(
            research_interests=["Keyword1"],
            zotero_rss_url="https://api.zotero.org/users/123/items/top?format=atom",
            zotero_recent_limit=1,
        )
        self.assertTrue(profile["used_zotero"])
        self.assertEqual(len(profile["zotero_items"]), 1)
        self.assertEqual(profile["zotero_items"][0]["title"], "Paper A on LLMs")
        self.assertIn("LLM", profile["profile_text"])


class TestFetcher(unittest.TestCase):
    def test_extract_doi(self) -> None:
        self.assertEqual(
            extract_doi("https://dl.acm.org/doi/10.1145/3613904.3642111?af=R"),
            "10.1145/3613904.3642111",
        )
        self.assertEqual(
            extract_doi("https://onlinelibrary.wiley.com/doi/10.1111/bjet.13456/full"),
            "10.1111/bjet.13456",
        )
        self.assertIsNone(extract_doi("https://example.com/no-doi-here"))

    @patch("fetcher.requests.get")
    def test_backfill_abstract_crossref_fallback_semantic_scholar(self, mock_get: MagicMock) -> None:
        # CrossRef returns 404, Semantic Scholar returns abstract
        resp_404 = MagicMock(status_code=404)
        resp_s2 = MagicMock(status_code=200)
        resp_s2.json.return_value = {"abstract": "This is a Semantic Scholar abstract."}
        mock_get.side_effect = [resp_404, resp_s2]

        abstract = backfill_abstract("10.1145/1234567")
        self.assertEqual(abstract, "This is a Semantic Scholar abstract.")

    @patch("fetcher.requests.get")
    def test_first_run_limit_and_dedup(self, mock_get: MagicMock) -> None:
        entries_xml = "".join(
            f"""
            <item>
              <title>Paper {i}</title>
              <link>https://example.com/paper/{i}</link>
              <description>This is a detailed abstract for paper {i} that is long enough to avoid backfill.</description>
            </item>
            """
            for i in range(8)
        )
        rss_xml = f"""<?xml version="1.0" encoding="UTF-8"?>
        <rss version="2.0"><channel><title>Test</title>{entries_xml}</channel></rss>
        """.encode("utf-8")

        mock_resp = MagicMock()
        mock_resp.content = rss_xml
        mock_resp.raise_for_status.return_value = None
        mock_get.return_value = mock_resp

        with tempfile.TemporaryDirectory() as tmpdir:
            seen_path = os.path.join(tmpdir, "seen_papers.json")
            feeds = [{"name": "Test Journal", "url": "https://example.com/rss"}]

            # First run: only 5 entries should be fetched
            papers, seen_keys = fetch_new_papers(feeds, seen_file=seen_path, first_run_limit=5)
            self.assertEqual(len(papers), 5)

            for p in papers:
                seen_keys.update(p["dedup_keys"])
            save_seen_papers(seen_path, seen_keys)

            # Second run: seen_papers.json exists, so remaining 3 entries (5, 6, 7) are fetched
            papers_second, _ = fetch_new_papers(feeds, seen_file=seen_path, first_run_limit=5)
            self.assertEqual(len(papers_second), 3)
            self.assertEqual([p["title"] for p in papers_second], ["Paper 5", "Paper 6", "Paper 7"])


class TestSummarizer(unittest.TestCase):
    @patch("summarizer._create_client")
    def test_two_stage_and_title_only_annotation(self, mock_client_factory: MagicMock) -> None:
        mock_client = MagicMock()
        mock_client_factory.return_value = mock_client

        # Paper 1: no abstract, score 4 -> stage 1 + stage 2, must contain （僅依標題推論）
        # Paper 2: has abstract, score 2 -> stage 1 only
        mock_client.models.generate_content.side_effect = [
            SimpleNamespace(parsed=RelevanceResult(score=4, reason="與大型語言模型教學高度相關")),
            SimpleNamespace(
                parsed=SummaryResult(
                    topic="探討 LLM 輔助程式教學成效",
                    method="採用準實驗設計比較學習表現",
                    finding="顯著提升初學者除錯能力",
                )
            ),
            SimpleNamespace(parsed=RelevanceResult(score=2, reason="偏向硬體架構，關聯度低")),
        ]

        papers = [
            {
                "source": "ACM TOCHI",
                "title": "LLM Tutors for CS1",
                "link": "https://example.com/1",
                "abstract": "",
                "dedup_keys": ["link:https://example.com/1"],
            },
            {
                "source": "IEEE",
                "title": "GPU Memory Bandwidth",
                "link": "https://example.com/2",
                "abstract": "We study GPU memory bandwidth optimization in detail.",
                "dedup_keys": ["link:https://example.com/2"],
            },
        ]

        qualified, processed = analyze_papers(
            papers=papers,
            profile_text="LLM in Education",
            gemini_api_key="fake-key",
            min_score=3,
        )
        self.assertEqual(len(qualified), 1)
        self.assertEqual(len(processed), 2)
        self.assertIn("（僅依標題推論）", qualified[0]["reason"])
        self.assertEqual(mock_client.models.generate_content.call_count, 3)


class TestNotifier(unittest.TestCase):
    def test_html_escaping_in_message(self) -> None:
        paper = {
            "source": "ScienceDirect <EdTech>",
            "score": 4,
            "reason": "探討 A & B 的關聯",
            "title": "Using <LLM> & Agents in Education",
            "link": "https://example.com/paper?a=1&b=2",
            "summary": {
                "topic": "研究 <AI> 輔助學習",
                "method": "比較實驗組與對照組",
                "finding": "提升 20% 學習成效",
            },
        }
        msg = format_paper_message(paper)
        self.assertIn("⭐⭐⭐⭐ 4/5", msg)
        self.assertIn("ScienceDirect &lt;EdTech&gt;", msg)
        self.assertIn("A &amp; B", msg)
        self.assertIn("Using &lt;LLM&gt; &amp; Agents in Education", msg)
        self.assertIn('href="https://example.com/paper?a=1&amp;b=2"', msg)

    @patch("notifier.requests.post")
    def test_silent_exit_when_empty(self, mock_post: MagicMock) -> None:
        sent = notify_papers([], bot_token="token", chat_id="123")
        self.assertEqual(sent, 0)
        mock_post.assert_not_called()

    @patch("notifier.time.sleep")
    @patch("notifier.requests.post")
    def test_rate_limit_sleep_between_multiple(
        self, mock_post: MagicMock, mock_sleep: MagicMock
    ) -> None:
        mock_resp = MagicMock(status_code=200)
        mock_resp.json.return_value = {"ok": True}
        mock_post.return_value = mock_resp

        sample_paper = {
            "source": "S",
            "score": 5,
            "reason": "R",
            "title": "T",
            "link": "https://example.com",
            "summary": {"topic": "t", "method": "m", "finding": "f"},
        }
        sent = notify_papers([sample_paper, sample_paper], bot_token="t", chat_id="c")
        self.assertEqual(sent, 2)
        mock_sleep.assert_called_once_with(1.5)


if __name__ == "__main__":
    unittest.main()

"""學術文獻 RSS 抓取、去重與摘要補全模組。

使用 feedparser 解析 config.yaml 中的學術 RSS，透過 seen_papers.json 進行本地去重，
並在缺少摘要時，以正規表達式從連結或欄位提取 DOI，呼叫 CrossRef API 或
Semantic Scholar API 補抓摘要（不直接爬取出版社網頁）。
"""

from __future__ import annotations

import html
import json
import logging
import os
import re
from typing import Any

import feedparser
import requests

logger = logging.getLogger(__name__)

DEFAULT_HEADERS = {
    "User-Agent": "AcademicRSSDigest/1.0 (mailto:academic-rss-digest@example.com)"
}

DOI_PATTERN = re.compile(r"(10\.\d{4,9}/[^\s\"'<>?#]+)")
HTML_TAG_PATTERN = re.compile(r"<[^>]+>")


def clean_text(raw: str | None) -> str:
    """移除 HTML/XML 標籤並正規化空白字元。"""
    if not raw:
        return ""
    text = html.unescape(raw)
    text = HTML_TAG_PATTERN.sub(" ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def extract_doi(text: str | None) -> str | None:
    """使用正規表達式從文字或連結中提取 DOI。"""
    if not text:
        return None
    match = DOI_PATTERN.search(text)
    if not match:
        return None
    doi = match.group(1).rstrip(".,;)/")
    # 移除常見出版社連結尾端可能附帶的路徑字尾（如 /full, /abs, /pdf）
    for suffix in ("/full", "/abs", "/pdf", "/epdf", "/html"):
        if doi.lower().endswith(suffix):
            doi = doi[: -len(suffix)]
    return doi


def extract_doi_from_entry(entry: Any) -> str | None:
    """從 feedparser entry 的各個欄位嘗試提取 DOI。"""
    candidates = [
        entry.get("prism_doi"),
        entry.get("dc_identifier"),
        entry.get("doi"),
        entry.get("link"),
        entry.get("id"),
        entry.get("summary"),
    ]
    for candidate in candidates:
        if isinstance(candidate, str):
            doi = extract_doi(candidate)
            if doi:
                return doi
    return None


def fetch_abstract_from_crossref(doi: str, timeout: int = 10) -> str:
    """呼叫 CrossRef API 補抓文獻摘要。"""
    url = f"https://api.crossref.org/works/{doi}"
    try:
        resp = requests.get(url, headers=DEFAULT_HEADERS, timeout=timeout)
        if resp.status_code != 200:
            return ""
        data = resp.json()
        raw_abstract = data.get("message", {}).get("abstract", "")
        cleaned = clean_text(raw_abstract)
        # 移除常見開頭 "Abstract" 字樣
        cleaned = re.sub(r"^Abstract[:\s]*", "", cleaned, flags=re.IGNORECASE).strip()
        return cleaned
    except Exception as exc:
        logger.debug("CrossRef API 查詢失敗 (DOI: %s): %s", doi, exc)
        return ""


def fetch_abstract_from_semantic_scholar(doi: str, timeout: int = 10) -> str:
    """呼叫 Semantic Scholar API 補抓文獻摘要。"""
    url = f"https://api.semanticscholar.org/graph/v1/paper/DOI:{doi}"
    params = {"fields": "abstract"}
    try:
        resp = requests.get(url, params=params, headers=DEFAULT_HEADERS, timeout=timeout)
        if resp.status_code != 200:
            return ""
        data = resp.json()
        return clean_text(data.get("abstract", ""))
    except Exception as exc:
        logger.debug("Semantic Scholar API 查詢失敗 (DOI: %s): %s", doi, exc)
        return ""


def backfill_abstract(doi: str | None) -> str:
    """依序透過 CrossRef 與 Semantic Scholar API 補抓摘要。"""
    if not doi:
        return ""
    abstract = fetch_abstract_from_crossref(doi)
    if abstract:
        return abstract
    return fetch_abstract_from_semantic_scholar(doi)


def _extract_raw_summary(entry: Any) -> str:
    """從 feedparser entry 提取原始摘要文字。"""
    summary = entry.get("summary") or entry.get("description") or ""
    if not summary and entry.get("content"):
        content_list = entry.get("content")
        if isinstance(content_list, list) and content_list:
            summary = content_list[0].get("value", "")
    return clean_text(summary)


def _needs_abstract_backfill(summary: str) -> bool:
    """判斷 RSS 提供的摘要是否缺少實質內容而需要透過 API 補抓。"""
    if not summary or len(summary) < 50:
        return True
    # ScienceDirect 等 RSS 常僅包含 Publication date / Source / Author(s) 資訊而無摘要
    lower = summary.lower()
    if lower.startswith("publication date:") and "abstract" not in lower:
        return True
    return False


def load_seen_papers(seen_file: str) -> tuple[set[str], bool]:
    """讀取 seen_papers.json。

    回傳 (seen_keys_set, is_first_run)。
    若檔案不存在或紀錄為空，視為首次執行 (is_first_run=True)。
    """
    if not os.path.exists(seen_file):
        return set(), True

    try:
        with open(seen_file, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            keys = set(data.get("seen_keys", []))
        elif isinstance(data, list):
            keys = set(data)
        else:
            keys = set()
        return keys, len(keys) == 0
    except Exception as exc:
        logger.warning("讀取 %s 失敗，將視為首次執行: %s", seen_file, exc)
        return set(), True


def save_seen_papers(seen_file: str, seen_keys: set[str]) -> None:
    """將已處理的文獻鍵值寫回 seen_papers.json。"""
    payload = {"seen_keys": sorted(seen_keys)}
    with open(seen_file, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)


def get_paper_dedup_keys(link: str, doi: str | None) -> list[str]:
    """產生用於去重的唯一鍵值清單（同時支援 DOI 與 Link）。"""
    keys: list[str] = []
    if doi:
        keys.append(f"doi:{doi.lower()}")
    if link:
        keys.append(f"link:{link.strip()}")
    return keys


def fetch_new_papers(
    rss_feeds: list[dict[str, str]],
    seen_file: str = "seen_papers.json",
    first_run_limit: int = 5,
    max_entries_per_feed: int = 10,
    timeout: int = 20,
) -> tuple[list[dict[str, Any]], set[str]]:
    """抓取所有設定的學術 RSS，過濾已處理文獻並補全缺少的摘要。

    回傳 (new_papers, seen_keys)。
    """
    seen_keys, is_first_run = load_seen_papers(seen_file)
    if is_first_run:
        logger.info("偵測到首次執行，每個 RSS Feed 將僅抓取最新 %d 篇進行篩選測試。", first_run_limit)

    new_papers: list[dict[str, Any]] = []
    batch_seen: set[str] = set(seen_keys)

    for feed_cfg in rss_feeds or []:
        source_name = (feed_cfg.get("name") or "未命名來源").strip()
        feed_url = (feed_cfg.get("url") or "").strip()
        if not feed_url:
            continue

        logger.info("正在抓取 RSS: %s (%s)", source_name, feed_url)
        try:
            resp = requests.get(feed_url, headers=DEFAULT_HEADERS, timeout=timeout)
            resp.raise_for_status()
            parsed = feedparser.parse(resp.content)
        except Exception as exc:
            logger.warning("抓取 RSS 失敗 [%s]: %s", source_name, exc)
            continue

        entries = getattr(parsed, "entries", []) or []
        limit = first_run_limit if is_first_run else max_entries_per_feed
        if limit and limit > 0:
            entries = entries[:limit]

        for entry in entries:
            title = clean_text(entry.get("title"))
            link = (entry.get("link") or entry.get("id") or "").strip()
            if not title or not link:
                continue

            doi = extract_doi_from_entry(entry)
            dedup_keys = get_paper_dedup_keys(link, doi)

            if any(k in batch_seen for k in dedup_keys):
                continue

            published = (
                entry.get("published")
                or entry.get("updated")
                or entry.get("dc_date")
                or ""
            ).strip()

            abstract = _extract_raw_summary(entry)
            if _needs_abstract_backfill(abstract) and doi:
                logger.info("文獻缺少摘要，嘗試透過 API 補抓 (DOI: %s)...", doi)
                backfilled = backfill_abstract(doi)
                if backfilled:
                    abstract = backfilled
                elif abstract.lower().startswith("publication date:"):
                    # 若仍無法取得摘要，不把純出版日期 metadata 當作摘要
                    abstract = ""

            if abstract.lower().startswith("publication date:") and not doi:
                abstract = ""

            paper = {
                "source": source_name,
                "title": title,
                "link": link,
                "doi": doi,
                "published": published,
                "abstract": abstract,
                "dedup_keys": dedup_keys,
            }
            new_papers.append(paper)
            batch_seen.update(dedup_keys)

    logger.info("共取得 %d 篇待評估的新文獻。", len(new_papers))
    return new_papers, seen_keys

"""Zotero 興趣輪廓建立模組。

從 Zotero 公開文獻庫或特定 Collection 的 RSS/Atom Feed 抓取近期收藏文獻標題與標籤，
並與 config.yaml 中的 research_interests 結合，建立使用者的研究興趣輪廓。
若未設定 ZOTERO_RSS_URL 或抓取失敗，則自動退回僅使用 research_interests。
"""

from __future__ import annotations

import logging
from typing import Any

import feedparser
import requests

logger = logging.getLogger(__name__)

DEFAULT_HEADERS = {
    "User-Agent": "AcademicRSSDigest/1.0 (Zotero Profile Builder)"
}


def _extract_tags(entry: Any) -> list[str]:
    """從 feedparser entry 中萃取分類標籤 (Tags)。"""
    raw_tags = entry.get("tags") or []
    tags: list[str] = []
    for tag in raw_tags:
        term = (tag.get("term") or tag.get("label") or "").strip()
        if term and term not in tags:
            tags.append(term)
    return tags


def fetch_zotero_recent_items(
    zotero_rss_url: str,
    limit: int = 20,
    timeout: int = 15,
) -> list[dict[str, Any]]:
    """從 Zotero RSS/Atom Feed 抓取最近收藏的文獻標題與標籤。"""
    if not zotero_rss_url or not zotero_rss_url.strip():
        return []

    url = zotero_rss_url.strip()
    try:
        response = requests.get(url, headers=DEFAULT_HEADERS, timeout=timeout)
        response.raise_for_status()
        feed = feedparser.parse(response.content)
    except Exception as exc:
        logger.warning("抓取 Zotero RSS 失敗 (%s)，將退回僅使用關鍵字設定: %s", url, exc)
        return []

    entries = getattr(feed, "entries", []) or []
    if not entries:
        if getattr(feed, "bozo", False):
            logger.warning(
                "解析 Zotero RSS 發生錯誤 (%s): %s",
                url,
                getattr(feed, "bozo_exception", "未知格式錯誤"),
            )
        else:
            logger.warning("Zotero RSS 沒有任何文獻條目 (%s)，將退回僅使用關鍵字設定。", url)
        return []

    items: list[dict[str, Any]] = []
    max_items = max(0, int(limit)) if limit else 20
    for entry in entries[:max_items]:
        title = (entry.get("title") or "").strip()
        if not title:
            continue
        tags = _extract_tags(entry)
        items.append({"title": title, "tags": tags})

    return items


def build_interest_profile(
    research_interests: list[str],
    zotero_rss_url: str | None = None,
    zotero_recent_limit: int = 20,
) -> dict[str, Any]:
    """建立使用者近期研究興趣輪廓。

    回傳包含：
    - keywords: config.yaml 的核心關鍵字清單
    - zotero_items: Zotero 近期文獻清單（若未設定或失敗則為空串列）
    - used_zotero: 是否成功載入 Zotero 文獻
    - profile_text: 供 AI 模型參考的完整文字描述
    """
    keywords = [str(kw).strip() for kw in (research_interests or []) if str(kw).strip()]
    zotero_items: list[dict[str, Any]] = []

    if zotero_rss_url and zotero_rss_url.strip():
        logger.info("正在從 Zotero RSS 建立近期研究興趣輪廓 (上限 %d 篇)...", zotero_recent_limit)
        zotero_items = fetch_zotero_recent_items(
            zotero_rss_url=zotero_rss_url,
            limit=zotero_recent_limit,
        )
        if zotero_items:
            logger.info("成功載入 %d 篇 Zotero 近期文獻。", len(zotero_items))
        else:
            logger.info("未能取得 Zotero 文獻，已自動退回僅使用 config.yaml 研究關鍵字。")
    else:
        logger.info("未設定 ZOTERO_RSS_URL，將僅使用 config.yaml 研究關鍵字作為篩選基準。")

    lines: list[str] = []
    if keywords:
        lines.append("【核心研究關鍵字】")
        for kw in keywords:
            lines.append(f"- {kw}")

    if zotero_items:
        lines.append("")
        lines.append(f"【使用者 Zotero 近期收藏文獻（共 {len(zotero_items)} 篇）】")
        all_tags: list[str] = []
        for idx, item in enumerate(zotero_items, start=1):
            tag_str = f" [標籤: {', '.join(item['tags'])}]" if item["tags"] else ""
            lines.append(f"{idx}. {item['title']}{tag_str}")
            for t in item["tags"]:
                if t not in all_tags:
                    all_tags.append(t)
        if all_tags:
            lines.append("")
            lines.append(f"【Zotero 近期常用標籤】{', '.join(all_tags)}")

    if not lines:
        lines.append("（尚未設定研究關鍵字或 Zotero 文獻，請依一般學術價值評估）")

    return {
        "keywords": keywords,
        "zotero_items": zotero_items,
        "used_zotero": bool(zotero_items),
        "profile_text": "\n".join(lines),
    }

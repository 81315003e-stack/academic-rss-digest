"""學術文獻 RSS 自動化篩選與繁體中文摘要推播主程式。"""

from __future__ import annotations

import logging
import os
import sys
from pathlib import Path
from typing import Any

import yaml
from dotenv import load_dotenv

from fetcher import fetch_new_papers, save_seen_papers
from notifier import notify_papers
from summarizer import analyze_papers
from zotero_profile import build_interest_profile

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("main")

BASE_DIR = Path(__file__).resolve().parent
CONFIG_PATH = BASE_DIR / "config.yaml"
SEEN_FILE_PATH = BASE_DIR / "seen_papers.json"


def load_config(config_path: Path) -> dict[str, Any]:
    """讀取 config.yaml 設定檔。"""
    if not config_path.exists():
        raise FileNotFoundError(f"找不到設定檔: {config_path}")
    with open(config_path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def main() -> int:
    load_dotenv(BASE_DIR / ".env")

    gemini_api_key = os.getenv("GEMINI_API_KEY", "").strip()
    telegram_bot_token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    telegram_chat_id = os.getenv("TELEGRAM_CHAT_ID", "").strip()
    zotero_rss_url = os.getenv("ZOTERO_RSS_URL", "").strip() or None

    missing_vars = [
        name
        for name, val in (
            ("GEMINI_API_KEY", gemini_api_key),
            ("TELEGRAM_BOT_TOKEN", telegram_bot_token),
            ("TELEGRAM_CHAT_ID", telegram_chat_id),
        )
        if not val
    ]
    if missing_vars:
        logger.error("缺少必要環境變數: %s。請檢查 .env 或 GitHub Secrets。", ", ".join(missing_vars))
        return 1

    config = load_config(CONFIG_PATH)
    rss_feeds = config.get("rss_feeds") or []
    research_interests = config.get("research_interests") or []
    filter_settings = config.get("filter_settings") or {}
    min_score = int(filter_settings.get("min_score", 3))
    zotero_recent_limit = int(filter_settings.get("zotero_recent_limit", 20))

    # 1. 建立 Zotero + 關鍵字興趣輪廓
    profile = build_interest_profile(
        research_interests=research_interests,
        zotero_rss_url=zotero_rss_url,
        zotero_recent_limit=zotero_recent_limit,
    )

    # 2. 抓取學術 RSS 與補全摘要
    new_papers, seen_keys = fetch_new_papers(
        rss_feeds=rss_feeds,
        seen_file=str(SEEN_FILE_PATH),
        first_run_limit=5,
    )
    if not new_papers:
        logger.info("目前沒有新的未處理文獻，程式結束。")
        return 0

    # 3. AI 相關度評分與繁體中文摘要
    qualified_papers, processed_papers = analyze_papers(
        papers=new_papers,
        profile_text=profile["profile_text"],
        gemini_api_key=gemini_api_key,
        min_score=min_score,
    )

    # 4. 推播達標文獻至 Telegram（無達標則靜默結束）
    notify_papers(
        papers=qualified_papers,
        bot_token=telegram_bot_token,
        chat_id=telegram_chat_id,
    )

    # 5. 將已處理文獻（包含未達標之低分文獻）寫入 seen_papers.json
    if processed_papers:
        for paper in processed_papers:
            seen_keys.update(paper.get("dedup_keys", []))
        save_seen_papers(str(SEEN_FILE_PATH), seen_keys)
        logger.info("已更新 %s（目前累計 %d 筆去重鍵值）。", SEEN_FILE_PATH.name, len(seen_keys))

    return 0


if __name__ == "__main__":
    sys.exit(main())

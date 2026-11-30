"""Telegram 推播模組。

使用 Telegram Bot API (HTML parse_mode) 發送達標文獻的繁體中文研究摘要，
並對特殊字元進行 HTML 跳脫，多篇發送時加入 1.5 秒間隔以避免觸發速率限制。
"""

from __future__ import annotations

import html
import logging
import time
from typing import Any

import requests

logger = logging.getLogger(__name__)

SEND_INTERVAL_SECONDS = 1.5


def format_paper_message(paper: dict[str, Any]) -> str:
    """將單篇文獻資訊格式化為 Telegram HTML 訊息。"""
    source = html.escape(str(paper.get("source") or "學術資料庫"), quote=False)
    score = int(paper.get("score") or 0)
    stars = "⭐" * max(1, min(5, score))
    reason = html.escape(str(paper.get("reason") or ""), quote=False)
    title = html.escape(str(paper.get("title") or ""), quote=False)
    link = html.escape(str(paper.get("link") or ""), quote=True)

    summary = paper.get("summary") or {}
    topic = html.escape(str(summary.get("topic") or "無"), quote=False)
    method = html.escape(str(summary.get("method") or "無"), quote=False)
    finding = html.escape(str(summary.get("finding") or "無"), quote=False)

    lines = [
        f"<b>【{source}】</b>",
        f"<b>相關度：</b>{stars} {score}/5",
        f"<b>推薦理由：</b>{reason}",
        "",
        f"<b>{title}</b>",
        "",
        f"• <b>研究主題：</b>{topic}",
        f"• <b>研究方法：</b>{method}",
        f"• <b>核心發現：</b>{finding}",
        "",
        f'🔗 <a href="{link}">閱讀原文</a>',
    ]
    return "\n".join(lines)


def send_telegram_message(
    bot_token: str,
    chat_id: str,
    text: str,
    timeout: int = 15,
) -> bool:
    """呼叫 Telegram Bot API 發送單則 HTML 訊息。"""
    url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
    payload = {
        "chat_id": chat_id,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }
    try:
        resp = requests.post(url, json=payload, timeout=timeout)
        if resp.status_code != 200:
            logger.error("Telegram API 回傳錯誤 (%d): %s", resp.status_code, resp.text)
            return False
        data = resp.json()
        if not data.get("ok"):
            logger.error("Telegram 推播失敗: %s", data)
            return False
        return True
    except Exception as exc:
        logger.error("發送 Telegram 訊息時發生例外: %s", exc)
        return False


def notify_papers(
    papers: list[dict[str, Any]],
    bot_token: str,
    chat_id: str,
    interval_seconds: float = SEND_INTERVAL_SECONDS,
) -> int:
    """推播所有達標文獻到 Telegram。

    若無達標文獻則靜默結束不發送任何通知。
    回傳成功發送的訊息數量。
    """
    if not papers:
        logger.info("本次無達標文獻，靜默結束不發送 Telegram 通知。")
        return 0

    sent_count = 0
    for idx, paper in enumerate(papers):
        message = format_paper_message(paper)
        ok = send_telegram_message(bot_token=bot_token, chat_id=chat_id, text=message)
        if ok:
            sent_count += 1
            logger.info("已推播文獻 (%d/%d): %s", idx + 1, len(papers), paper.get("title"))
        else:
            logger.warning("推播失敗 (%d/%d): %s", idx + 1, len(papers), paper.get("title"))

        if idx < len(papers) - 1 and interval_seconds > 0:
            time.sleep(interval_seconds)

    return sent_count

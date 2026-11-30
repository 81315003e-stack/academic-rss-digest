"""AI 相關度評分與繁體中文摘要模組。

使用 Google Gemini API 與 Structured Outputs，
依據「Zotero 近期文獻輪廓 + config.yaml 關鍵字」進行兩階段處理：
1. 批次相關度評分 (1~5 分) 與一句話推薦理由（每批最多 10 篇，大幅節省 API 請求次數）
2. 僅針對分數 >= min_score 的文獻生成三點繁體中文摘要（每點不超過 40 字）
"""

from __future__ import annotations

import logging
import os
import time
from typing import Any, Callable, TypeVar

from google import genai
from google.genai import types
from pydantic import BaseModel, Field

logger = logging.getLogger(__name__)

DEFAULT_MODEL = "gemini-3.5-flash-lite"
BATCH_SIZE = 5
ABSTRACT_SNIPPET_CHARS = 600
T = TypeVar("T")


def _get_model_name() -> str:
    return os.getenv("GEMINI_MODEL", "").strip() or DEFAULT_MODEL


class DailyQuotaExhaustedError(RuntimeError):
    """當觸及 Gemini 每日免費額度上限時拋出，避免無意義重試。"""


class RelevanceResult(BaseModel):
    """單篇文獻相關度評分與推薦理由。"""

    score: int = Field(ge=1, le=5, description="相關度評分，1 到 5 的整數")
    reason: str = Field(description="一句話繁體中文推薦理由")


class BatchRelevanceItem(BaseModel):
    """批次評分中的單筆結果。"""

    index: int = Field(description="文獻編號（從 1 開始）")
    score: int = Field(ge=1, le=5, description="相關度評分，1 到 5 的整數")
    reason: str = Field(description="一句話繁體中文推薦理由")


class BatchRelevanceResult(BaseModel):
    """第一階段：批次相關度評分結果。"""

    items: list[BatchRelevanceItem]


class SummaryResult(BaseModel):
    """第二階段：三點繁體中文研究摘要（每點不超過 40 字）。"""

    topic: str = Field(description="研究主題：探討什麼問題或現象（繁體中文，不超過 40 字）")
    method: str = Field(description="研究方法：採用什麼實驗、模型或資料集（繁體中文，不超過 40 字）")
    finding: str = Field(description="核心發現：最重要的結論或貢獻（繁體中文，不超過 40 字）")


def _create_client(api_key: str) -> genai.Client:
    return genai.Client(
        api_key=api_key,
        http_options=types.HttpOptions(timeout=90_000),
    )


def _is_daily_quota_error(err_msg: str) -> bool:
    return "PerDay" in err_msg or "GenerateRequestsPerDay" in err_msg


def _call_with_retry(fn: Callable[[], T], max_retries: int = 3) -> T:
    """針對暫時性 503/504/429/逾時 錯誤進行重試；若為每日額度耗盡則立即停止。"""
    delays = (3, 8, 15)
    for attempt in range(max_retries + 1):
        try:
            return fn()
        except Exception as exc:
            err_msg = str(exc)
            if _is_daily_quota_error(err_msg):
                raise DailyQuotaExhaustedError(err_msg) from exc
            is_transient = any(
                code in err_msg
                for code in (
                    "503",
                    "UNAVAILABLE",
                    "504",
                    "DEADLINE_EXCEEDED",
                    "429",
                    "RESOURCE_EXHAUSTED",
                    "500",
                    "timed out",
                    "Timeout",
                )
            )
            if not is_transient or attempt >= max_retries:
                raise
            wait_sec = delays[min(attempt, len(delays) - 1)]
            logger.warning("Gemini API 暫時忙碌或逾時，%d 秒後進行第 %d 次重試...", wait_sec, attempt + 1)
            time.sleep(wait_sec)
    raise RuntimeError("Unreachable")


def _build_generation_config(
    model_name: str,
    response_schema: type[BaseModel],
) -> types.GenerateContentConfig:
    kwargs: dict[str, Any] = {
        "response_mime_type": "application/json",
        "response_schema": response_schema,
        "temperature": 0.2,
        "automatic_function_calling": types.AutomaticFunctionCallingConfig(disable=True),
    }
    if "lite" not in model_name.lower():
        kwargs["thinking_config"] = types.ThinkingConfig(thinking_budget=0)
    return types.GenerateContentConfig(**kwargs)


def evaluate_relevance_batch(
    client: genai.Client,
    batch: list[dict[str, Any]],
    profile_text: str,
) -> list[RelevanceResult]:
    """第一階段：批次呼叫 Gemini 評估多篇文獻的相關度分數 (1~5) 與一句話推薦理由。"""
    paper_blocks: list[str] = []
    title_only_flags: list[bool] = []

    for idx, paper in enumerate(batch, start=1):
        title = paper["title"]
        abstract = (paper.get("abstract") or "").strip()
        title_only = not bool(abstract)
        title_only_flags.append(title_only)
        snippet = abstract[:ABSTRACT_SNIPPET_CHARS] + ("..." if len(abstract) > ABSTRACT_SNIPPET_CHARS else "")
        abstract_line = (
            f"摘要：{snippet}"
            if not title_only
            else "摘要：（無可用摘要，請僅依標題推論相關度，並在理由標註「（僅依標題推論）」）"
        )
        paper_blocks.append(
            f"[{idx}] 來源：{paper.get('source', '')}\n標題：{title}\n{abstract_line}"
        )

    papers_text = "\n\n".join(paper_blocks)

    prompt = f"""你是一位專業的學術研究助理。請根據以下「使用者研究興趣輪廓」，逐一評估這 {len(batch)} 篇新發表文獻與使用者研究領域的契合度。

=== 使用者研究興趣輪廓 ===
{profile_text}

=== 待評估文獻清單 ===
{papers_text}

=== 評分標準（1～5 分）===
1 分：完全無關
2 分：略有擦邊但關聯性低
3 分：中等相關，屬於相關領域或可參考的方法
4 分：高度相關，與研究主題或技術高度契合
5 分：極度相關，幾乎直接對應核心研究問題

請以 JSON 格式回傳 `items` 陣列，必須包含全部 {len(batch)} 篇（index 1 到 {len(batch)}）：
- index: 對應的文獻編號整數
- score: 1 到 5 的整數
- reason: 一句話繁體中文推薦理由（精簡扼要）
"""

    model_name = _get_model_name()
    response = _call_with_retry(
        lambda: client.models.generate_content(
            model=model_name,
            contents=prompt,
            config=_build_generation_config(model_name, BatchRelevanceResult),
        )
    )

    parsed: BatchRelevanceResult = response.parsed
    by_index = {item.index: item for item in parsed.items}

    results: list[RelevanceResult] = []
    for idx in range(1, len(batch) + 1):
        item = by_index.get(idx)
        if not item:
            results.append(RelevanceResult(score=1, reason="模型未回傳此篇評分"))
            continue
        score = max(1, min(5, int(item.score)))
        reason = item.reason.strip()
        if title_only_flags[idx - 1] and "僅依標題推論" not in reason:
            reason = f"{reason}（僅依標題推論）"
        results.append(RelevanceResult(score=score, reason=reason))

    return results


def generate_summary(
    client: genai.Client,
    paper: dict[str, Any],
) -> SummaryResult:
    """第二階段：針對達標文獻生成三點繁體中文研究摘要（每點不超過 40 字）。"""
    title = paper["title"]
    abstract = (paper.get("abstract") or "").strip()
    title_only = not bool(abstract)

    abstract_section = (
        f"摘要：{abstract}"
        if not title_only
        else "摘要：（無可用摘要，請僅依標題謹慎推論其研究主題、可能方法與預期貢獻，並於適當處標註「（僅依標題推論）」）"
    )

    prompt = f"""你是一位專業的學術研究助理。請為以下學術文獻撰寫三點「繁體中文」研究摘要。
嚴格要求：
1. 必須使用繁體中文（台灣學術慣用語）。
2. 每一點都必須精簡扼要，嚴格不超過 40 個中文字（含標點符號）。
3. 請直接切入重點，不要重複「研究主題：」等前綴詞。

標題：{title}
{abstract_section}

請以 JSON 格式輸出以下三個欄位：
- topic: 探討什麼問題或現象（不超過 40 字）
- method: 採用什麼實驗、模型或資料集（不超過 40 字）
- finding: 最重要的結論或貢獻（不超過 40 字）
"""

    model_name = _get_model_name()
    response = _call_with_retry(
        lambda: client.models.generate_content(
            model=model_name,
            contents=prompt,
            config=_build_generation_config(model_name, SummaryResult),
        )
    )

    parsed: SummaryResult = response.parsed
    return SummaryResult(
        topic=parsed.topic.strip(),
        method=parsed.method.strip(),
        finding=parsed.finding.strip(),
    )


def analyze_papers(
    papers: list[dict[str, Any]],
    profile_text: str,
    gemini_api_key: str,
    min_score: int = 3,
    batch_size: int = BATCH_SIZE,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """對所有新文獻執行兩階段 AI 評估與摘要。

    回傳 (qualified_papers, processed_papers)：
    - qualified_papers: 分數 >= min_score 且成功生成摘要的文獻清單（待推播）
    - processed_papers: 所有成功完成 AI 評估的文獻（含低分文獻，供寫入 seen_papers.json）
    """
    if not papers:
        return [], []

    client = _create_client(gemini_api_key)
    qualified_papers: list[dict[str, Any]] = []
    processed_papers: list[dict[str, Any]] = []
    quota_exhausted = False

    total = len(papers)
    for start in range(0, total, batch_size):
        if quota_exhausted:
            break

        batch = papers[start : start + batch_size]
        end = start + len(batch)
        logger.info("正在批次評估第 %d～%d 篇文獻（共 %d 篇）...", start + 1, end, total)

        try:
            relevances = evaluate_relevance_batch(client, batch, profile_text)
        except DailyQuotaExhaustedError as exc:
            logger.error("已達 Gemini 每日免費請求上限，停止後續評估並保留已完成進度: %s", exc)
            break
        except Exception as exc:
            logger.error("Gemini 批次評分失敗 (%d～%d): %s", start + 1, end, exc)
            continue

        for paper, relevance in zip(batch, relevances):
            enriched = dict(paper)
            enriched["score"] = relevance.score
            enriched["reason"] = relevance.reason
            enriched["title_only"] = not bool((paper.get("abstract") or "").strip())

            if relevance.score >= min_score:
                logger.info("  -> [%d/5 達標] %s（生成摘要中...）", relevance.score, paper["title"])
                try:
                    summary = generate_summary(client, paper)
                    enriched["summary"] = {
                        "topic": summary.topic,
                        "method": summary.method,
                        "finding": summary.finding,
                    }
                    qualified_papers.append(enriched)
                except DailyQuotaExhaustedError as exc:
                    logger.error("生成摘要時達 Gemini 每日請求上限，停止後續評估: %s", exc)
                    quota_exhausted = True
                    break
                except Exception as exc:
                    logger.error("Gemini 摘要生成失敗 (%s): %s", paper["title"], exc)
                    continue
            else:
                logger.info("  -> [%d/5 未達門檻] %s", relevance.score, paper["title"])

            processed_papers.append(enriched)

        if end < total and not quota_exhausted:
            time.sleep(1.0)

    qualified_papers.sort(key=lambda p: p.get("score", 0), reverse=True)
    return qualified_papers, processed_papers

from __future__ import annotations

import re
from dataclasses import dataclass

DISCORD_MAX_REPLY_CHARS = 1_900
URL_PATTERN = re.compile(r"https?://[^\s]+")


@dataclass(frozen=True)
class FixedFRCReplies:
    no_evidence: str
    document_not_indexed: str
    gemini_timeout: str
    gemini_rate_limited: str
    gemini_auth: str
    gemini_unavailable: str
    cache_or_database_busy: str


FRC_FIXED_REPLIES = FixedFRCReplies(
    no_evidence=(
        "結論：找不到目前官方 Game Manual 的相關證據。\n"
        "相關規則：無。\n"
        "來源：官方賽季 Game Manual。\n"
        "信心程度：低；不自行推測。"
    ),
    document_not_indexed=(
        "結論：目前賽季的 Game Manual 尚未完成索引。\n"
        "相關規則：無。\n"
        "來源：尚無可用的官方文件片段。\n"
        "信心程度：低；請稍後再試。"
    ),
    gemini_timeout=(
        "結論：Gemini 回覆逾時，暫時無法產生答案。\n"
        "相關規則：官方文件已找到，但本次未完成回答。\n"
        "來源：官方賽季 Game Manual。\n"
        "信心程度：不適用；請稍後再試。"
    ),
    gemini_rate_limited=(
        "結論：Gemini 每分鐘或每日額度已達限制。\n"
        "相關規則：官方文件已找到，但本次未完成回答。\n"
        "來源：官方賽季 Game Manual。\n"
        "信心程度：不適用；請稍後再試。"
    ),
    gemini_auth=(
        "結論：Gemini 驗證失敗，暫時無法產生答案。\n"
        "相關規則：無。\n"
        "來源：官方賽季 Game Manual。\n"
        "信心程度：不適用；請通知管理員檢查設定。"
    ),
    gemini_unavailable=(
        "結論：Gemini 暫時無法完成回答。\n"
        "相關規則：已找到官方文件片段，但本次未完成回答。\n"
        "來源：官方賽季 Game Manual／Team Update 合併檔。\n"
        "信心程度：不適用；請稍後再試。"
    ),
    cache_or_database_busy=(
        "結論：規則資料庫暫時忙碌或快取無法使用。\n"
        "相關規則：無。\n"
        "來源：官方賽季 Game Manual。\n"
        "信心程度：不適用；請稍後再試。"
    ),
)


def format_frc_ask_reply(
    user_mention: str,
    question: str,
    answer: str,
) -> str:
    return (
        f"### {user_mention}提問：\n"
        f"{question.strip()}\n\n"
        "### AI 回覆：\n"
        f"{answer.strip()}"
    )


def split_discord_reply(
    text: str,
    *,
    max_chars: int = DISCORD_MAX_REPLY_CHARS,
) -> list[str]:
    text = text.strip()
    if not text:
        return [""]
    if len(text) <= max_chars:
        return [text]

    parts: list[str] = []
    remaining = text
    while remaining:
        if len(remaining) <= max_chars:
            parts.append(remaining)
            break

        cut = remaining.rfind("\n\n", 0, max_chars)
        if cut < 0:
            cut = remaining.rfind("\n", 0, max_chars)
        if cut < 0:
            cut = remaining.rfind(" ", 0, max_chars)
        if cut < 0:
            urls = list(URL_PATTERN.finditer(remaining[:max_chars + 1]))
            protected_cut = max_chars
            if urls:
                last_url = urls[-1]
                if last_url.end() > max_chars and last_url.start() < max_chars:
                    protected_cut = last_url.start()
            cut = protected_cut

        cut = max(1, cut)
        parts.append(remaining[:cut].rstrip())
        remaining = remaining[cut:].lstrip()

    return parts

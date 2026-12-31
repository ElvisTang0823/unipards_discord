from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from typing import Iterable, Mapping

from cogs._config import get_frc_ask_config

FRC_MAX_QUESTION_CHARS = 500
FRC_MAX_CONTEXT_CHARS = 30_000
FRC_MAX_CONTEXT_CHUNKS = 16
FRC_MENTION_PATTERN = re.compile(
    r"<(?:@[!&]?|#)\d+>"
)
FRC_CONTROL_PATTERN = re.compile(
    r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]"
)
FRC_SEARCH_STOPWORDS = {
    "今年", "本季", "賽季", "規則", "問題", "什麼", "甚麼",
    "是", "有", "嗎", "呢", "請問", "查詢", "如何", "可以",
    "是否", "會", "要", "的", "一", "個", "需要", "大概",
    "做", "多厚",
}
FRC_RULE_PATTERN = re.compile(
    r"(?<![A-Za-z0-9])([RCI]\d{1,4})(?![A-Za-z0-9])",
    re.IGNORECASE,
)
FRC_TEAM_UPDATE_PATTERN = re.compile(
    r"(?<![A-Za-z0-9])team\s*updates?\s*#?\s*0*(\d{1,3})(?![0-9])",
    re.IGNORECASE,
)
FRC_SEARCH_SYNONYMS = (
    (
        ("主題", "theme"),
        ("主題", "theme", "rebuilt", "賽季主題", "年度主題"),
    ),
    (
        ("離開", "場地", "field"),
        ("離開", "場地", "離場", "field", "robot", "機器人"),
    ),
    (
        ("得分", "分數", "score"),
        ("得分", "分數", "計分", "score", "points"),
    ),
    (
        ("時間", "秒", "time"),
        ("時間", "秒", "時限", "period", "timeout", "time"),
    ),
    (
        ("bumper", "緩衝器", "保險桿", "防撞"),
        ("bumper", "緩衝器", "保險桿", "厚度", "尺寸", "規格"),
    ),
)


class InvalidFRCQuestion(ValueError):
    pass


@dataclass(frozen=True)
class FRCContextChunk:
    document_id: int
    season: int
    section: str
    section_path: str
    doc_type: str
    rule_number: str | None
    page_number: int
    text: str
    source_url: str


def _format_frc_context_heading(
    season: int,
    doc_type: str,
    page_number: int,
    rule_number: str | None,
) -> str:
    source_name = (
        "Team Update 合併檔"
        if doc_type == "team_update"
        else "Game Manual"
    )
    rule = rule_number.upper() if rule_number else "未標示"
    return f"[{source_name}｜{season}｜p.{page_number}｜{rule}]"


def normalize_frc_question(question: str) -> str:
    normalized = unicodedata.normalize("NFKC", question)
    normalized = FRC_MENTION_PATTERN.sub(" ", normalized)
    normalized = FRC_CONTROL_PATTERN.sub(" ", normalized)
    normalized = " ".join(normalized.split())
    if not normalized:
        raise InvalidFRCQuestion("問題不可為空白或僅包含控制字元")
    if len(normalized) > FRC_MAX_QUESTION_CHARS:
        raise InvalidFRCQuestion(
            f"問題最多只能包含 {FRC_MAX_QUESTION_CHARS} 個字元"
        )
    return normalized


def extract_question_rule_numbers(question: str) -> list[str]:
    return list(
        dict.fromkeys(
            match.group(1).upper()
            for match in FRC_RULE_PATTERN.finditer(question)
        )
    )


def extract_question_team_update_numbers(question: str) -> list[str]:
    return list(
        dict.fromkeys(
            str(int(match.group(1)))
            for match in FRC_TEAM_UPDATE_PATTERN.finditer(question)
        )
    )


def build_frc_search_keywords(question: str) -> str:
    normalized = normalize_frc_question(question)
    content_tokens: list[str] = []
    for token in re.findall(
        r"[A-Za-z0-9\u00c0-\u024f]+|[\u4e00-\u9fff]+",
        normalized,
    ):
        if not re.fullmatch(r"[\u4e00-\u9fff]+", token):
            if len(token) >= 2 and token.casefold() not in FRC_SEARCH_STOPWORDS:
                content_tokens.append(token)
            continue

        remaining = token
        for stopword in sorted(FRC_SEARCH_STOPWORDS, key=len, reverse=True):
            remaining = remaining.replace(stopword, " ")
        for phrase in remaining.split():
            if len(phrase) < 2:
                continue
            content_tokens.append(phrase)
            content_tokens.extend(
                phrase[index:index + 2]
                for index in range(len(phrase) - 1)
            )

    for trigger_terms, expansion_terms in FRC_SEARCH_SYNONYMS:
        if any(term.casefold() in normalized.casefold() for term in trigger_terms):
            content_tokens.extend(expansion_terms)

    if not content_tokens:
        content_tokens = [normalized]

    return " ".join(list(dict.fromkeys(content_tokens))[:40])


def merge_frc_search_results(
    keyword_rows: Iterable[Mapping[str, object]],
    semantic_rows: Iterable[Mapping[str, object]],
    *,
    limit: int,
) -> list[Mapping[str, object]]:
    if limit <= 0:
        return []

    merged: list[Mapping[str, object]] = []
    seen: set[tuple[int, int]] = set()
    sources = (iter(keyword_rows), iter(semantic_rows))
    exhausted = [False, False]

    while len(merged) < limit and not all(exhausted):
        for index, source in enumerate(sources):
            if exhausted[index]:
                continue
            try:
                row = next(source)
            except StopIteration:
                exhausted[index] = True
                continue

            key = (int(row["document_id"]), int(row["sort_index"]))
            if key not in seen:
                merged.append(row)
                seen.add(key)
                if len(merged) >= limit:
                    break

    return merged


def build_frc_context(
    rows: Iterable[Mapping[str, object]],
    *,
    max_chunks: int | None = None,
    max_chars: int = FRC_MAX_CONTEXT_CHARS,
) -> tuple[str, list[FRCContextChunk]]:
    if max_chunks is None:
        max_chunks = get_frc_ask_config().max_context_chunks
    chunks: list[FRCContextChunk] = []
    seen_text: set[str] = set()
    total_chars = 0

    for row in rows:
        if len(chunks) >= max_chunks:
            break

        text = str(row.get("raw_text", "")).strip()
        normalized_text = " ".join(text.split()).casefold()
        if not text or normalized_text in seen_text:
            continue

        heading = _format_frc_context_heading(
            int(row["season"]),
            str(row.get("doc_type", "manual") or "manual"),
            int(row["page_number"]),
            str(row["rule_number"]) if row.get("rule_number") else None,
        )
        overhead = len(heading) + 2
        remaining = max_chars - total_chars - overhead
        if remaining <= 0:
            break
        if len(text) > remaining:
            text = text[:remaining].rstrip()
            if not text:
                break

        chunk = FRCContextChunk(
            document_id=int(row["document_id"]),
            season=int(row["season"]),
            section=str(row.get("section", "") or ""),
            section_path=str(row.get("section_path", "") or ""),
            doc_type=str(row.get("doc_type", "manual") or "manual"),
            rule_number=(
                str(row["rule_number"]).upper()
                if row.get("rule_number")
                else None
            ),
            page_number=int(row["page_number"]),
            text=text,
            source_url=str(row.get("source_url", "") or ""),
        )
        chunks.append(chunk)
        seen_text.add(normalized_text)
        total_chars += len(text) + overhead

    parts: list[str] = []
    for chunk in chunks:
        heading = _format_frc_context_heading(
            chunk.season,
            chunk.doc_type,
            chunk.page_number,
            chunk.rule_number,
        )
        parts.append(f"{heading}\n{chunk.text}")

    return "\n\n".join(parts), chunks

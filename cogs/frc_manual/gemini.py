from __future__ import annotations

import asyncio
import json as stdlib_json
import math
import os
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Mapping, Protocol

import aiohttp

from cogs._config import get_frc_ask_config

GEMINI_MAX_RESPONSE_BYTES = 1024 * 1024
GEMINI_EMBEDDING_BATCH_SIZE = 20
GEMINI_BASE_URL = (
    "https://generativelanguage.googleapis.com/v1beta/models"
)
GEMINI_RETRYABLE_STATUS_CODES = {408, 429, 500, 502, 503, 504}
GEMINI_ANSWER_STYLE = (
    "直接回答並依內容需要完整說明，不必刻意限制句數。"
    "可使用 Markdown（例如粗體或清單）改善可讀性，依內容自然排版。"
    "避免重複描述同一件事；規則編號融入答案。"
    "在相關敘述旁用括號簡短標註最相關來源，例如「(Game Manual, p. 92)」"
    "或「(Team Update, p. 42)」，不要另列來源清單，也不可輸出完整章節路徑。"
)


class GeminiError(RuntimeError):
    pass


class GeminiNoEvidenceError(GeminiError):
    pass


class GeminiTransportError(GeminiError):
    pass


@dataclass(frozen=True)
class GeminiResponse:
    status: int
    payload: Mapping[str, object]
    retry_after: str | None = None


@dataclass(frozen=True)
class GeminiTextResult:
    text: str
    usage_prompt_tokens: int
    usage_output_tokens: int


class GeminiTransport(Protocol):
    async def post(
        self,
        url: str,
        *,
        headers: Mapping[str, str],
        json: Mapping[str, object],
        timeout_seconds: float,
    ) -> GeminiResponse:
        ...


async def read_limited_gemini_body(
    content: aiohttp.StreamReader,
) -> bytes:
    chunks: list[bytes] = []
    total = 0
    async for chunk in content.iter_chunked(64 * 1024):
        total += len(chunk)
        if total > GEMINI_MAX_RESPONSE_BYTES:
            raise GeminiError("Gemini 回應超過大小上限")
        chunks.append(chunk)
    return b"".join(chunks)


class AiohttpGeminiTransport:
    async def post(
        self,
        url: str,
        *,
        headers: Mapping[str, str],
        json: Mapping[str, object],
        timeout_seconds: float,
    ) -> GeminiResponse:
        timeout = aiohttp.ClientTimeout(total=timeout_seconds)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.post(
                url,
                headers=dict(headers),
                json=dict(json),
            ) as response:
                status = response.status
                retry_after = response.headers.get("Retry-After")
                body = await read_limited_gemini_body(response.content)
                if not body:
                    return GeminiResponse(
                        status=status,
                        payload={},
                        retry_after=retry_after,
                    )
                try:
                    payload = stdlib_json.loads(body.decode("utf-8"))
                except (UnicodeDecodeError, stdlib_json.JSONDecodeError) as error:
                    if status != 200:
                        return GeminiResponse(
                            status=status,
                            payload={},
                            retry_after=retry_after,
                        )
                    content_type = response.headers.get("Content-Type", "")
                    raise GeminiError(
                        "Gemini 回應不是有效 JSON "
                        f"（HTTP {status}，"
                        f"Content-Type {content_type or '未提供'}）"
                    ) from error
                if not isinstance(payload, Mapping):
                    raise GeminiError("Gemini 回應結構無效")
                return GeminiResponse(
                    status=status,
                    payload=payload,
                    retry_after=retry_after,
                )


def build_gemini_prompt(
    question: str,
    season: int,
    context: str,
    source_urls: list[str],
) -> str:
    sources = "\n".join(
        dict.fromkeys(
            url
            for url in source_urls
            if url
            and url.casefold().startswith("https://")
        )
    )
    if not context.strip():
        return (
            "你只能回答官方 FRC Game Manual 的規則問題。\n"
            f"賽季：{season}\n"
            f"使用者問題：{question}\n"
            "檔案證據：無相關內容。\n"
            "不得自行補充規則；不得推測。\n"
            f"{GEMINI_ANSWER_STYLE}\n"
            "直接說明目前提供的官方文件沒有找到可確認答案的證據。"
        )

    return (
        "你只能根據以下官方 FRC Game Manual 片段回答規則問題。\n"
        "不得使用未提供的來源，不得推測、不補充規則、不使用歷年規則。\n"
        "明確區分「明確規定」與「推論」。找不到證據時明確說明。\n"
        f"{GEMINI_ANSWER_STYLE}\n"
        f"賽季：{season}\n"
        f"使用者問題：{question}\n\n"
        "Manual 片段：\n"
        f"{context}\n\n"
        "允許的原始來源：\n"
        f"{sources or '無'}\n\n"
        "只根據片段中標示的來源名稱與頁碼引用；不得虛構或推測頁碼。"
    )


def extract_gemini_text(payload: Mapping[str, object]) -> str:
    candidates = payload.get("candidates")
    if not isinstance(candidates, list) or not candidates:
        raise GeminiError("Gemini 回應缺少 candidate")
    first = candidates[0]
    if not isinstance(first, Mapping):
        raise GeminiError("Gemini candidate 結構無效")
    content = first.get("content")
    if not isinstance(content, Mapping):
        raise GeminiError("Gemini 回應缺少內容")
    parts = content.get("parts")
    if not isinstance(parts, list):
        raise GeminiError("Gemini 回應缺少文字片段")

    text_parts = [
        part["text"]
        for part in parts
        if isinstance(part, Mapping)
        and isinstance(part.get("text"), str)
    ]
    text = "".join(text_parts).strip()
    if not text:
        raise GeminiError("Gemini 回應沒有可用文字")
    return text


def parse_usage_tokens(payload: Mapping[str, object]) -> tuple[int, int]:
    usage = payload.get("usageMetadata")
    if not isinstance(usage, Mapping):
        return 0, 0
    prompt_tokens = usage.get("promptTokenCount")
    output_tokens = usage.get("candidatesTokenCount")
    return (
        int(prompt_tokens) if isinstance(prompt_tokens, int) else 0,
        int(output_tokens) if isinstance(output_tokens, int) else 0,
    )


def estimate_prompt_tokens(prompt: str) -> int:
    return max(1, (len(prompt.encode("utf-8")) + 3) // 4)


def parse_embedding_payload(
    payload: object,
    *,
    model: str,
    status: int,
) -> list[float]:
    if not isinstance(payload, dict):
        raise GeminiError(
            f"Gemini Embedding 回應結構無效（模型 {model}，HTTP {status}）"
        )

    embedding = payload.get("embedding")
    if isinstance(embedding, dict):
        values = embedding.get("values")
    else:
        embeddings = payload.get("embeddings")
        if isinstance(embeddings, list) and embeddings:
            first_embedding = embeddings[0]
            values = (
                first_embedding.get("values")
                if isinstance(first_embedding, dict)
                else None
            )
        else:
            values = None

    if not isinstance(values, list):
        raise GeminiError(
            f"Gemini Embedding 回應缺少向量值（模型 {model}，HTTP {status}）"
        )
    try:
        parsed = [float(value) for value in values]
    except (TypeError, ValueError) as error:
        raise GeminiError(
            f"Gemini Embedding 向量值無效（模型 {model}，HTTP {status}）"
        ) from error
    if not parsed or any(not math.isfinite(value) for value in parsed):
        raise GeminiError(
            f"Gemini Embedding 向量值無效（模型 {model}，HTTP {status}）"
        )
    return parsed


def parse_embedding_batch_payload(
    payload: object,
    *,
    model: str,
    status: int,
    expected_count: int,
) -> list[list[float]]:
    if not isinstance(payload, dict):
        raise GeminiError(
            f"Gemini Embedding 批次回應結構無效（模型 {model}，HTTP {status}）"
        )

    embeddings = payload.get("embeddings")
    if not isinstance(embeddings, list) or len(embeddings) != expected_count:
        raise GeminiError(
            "Gemini Embedding 批次回傳數量不一致"
            f"（模型 {model}，HTTP {status}，"
            f"預期 {expected_count}，實際 "
            f"{len(embeddings) if isinstance(embeddings, list) else '無效'}）"
        )
    return [
        parse_embedding_payload(
            {"embedding": embedding},
            model=model,
            status=status,
        )
        for embedding in embeddings
    ]


def extract_embedding_values_fallback(
    body: bytes,
) -> list[float] | None:
    text = body.decode("utf-8-sig", errors="replace")
    text = re.sub(r"\s+", "", text)
    key_match = re.search(r'"values":', text)
    if key_match is None:
        return None
    array_start = text.find("[", key_match.end())
    if array_start < 0:
        return None
    array_end = text.find("]", array_start)
    if array_end < 0:
        return None
    array_text = text[array_start + 1:array_end]
    try:
        values = [
            float(item.strip())
            for item in array_text.split(",")
            if item.strip()
        ]
    except ValueError:
        return None
    return (
        values
        if values and all(math.isfinite(value) for value in values)
        else None
    )


async def embed_text_batch_with_fallback(
    texts: list[str],
    *,
    models: tuple[str, ...],
    api_key: str | None = None,
    timeout_seconds: float = 30.0,
    task: str = "document",
) -> tuple[list[list[float]], str]:
    last_error: GeminiError | None = None
    for model in models:
        try:
            vectors = await embed_text_batch(
                texts,
                model=model,
                api_key=api_key,
                timeout_seconds=timeout_seconds,
                task=task,
            )
            return vectors, model
        except GeminiError as error:
            last_error = error
            continue
    if last_error is not None:
        raise last_error
    raise GeminiError("沒有可用的 Gemini Embedding 模型")


async def embed_texts_with_fallback(
    texts: list[str],
    *,
    models: tuple[str, ...],
    timeout_seconds: float = 30.0,
    task: str = "document",
    batch_size: int = GEMINI_EMBEDDING_BATCH_SIZE,
) -> tuple[list[list[float]], str]:
    if not models:
        raise GeminiError("沒有可用的 Gemini Embedding 模型")
    if not texts:
        return [], models[0]
    if batch_size <= 0:
        raise ValueError("batch_size 必須大於零")

    last_error: GeminiError | None = None
    for model in models:
        vectors: list[list[float]] = []
        try:
            for start in range(0, len(texts), batch_size):
                vectors.extend(
                    await embed_text_batch(
                        texts[start:start + batch_size],
                        model=model,
                        timeout_seconds=timeout_seconds,
                        task=task,
                    )
                )
        except GeminiError as error:
            last_error = error
            continue
        return vectors, model

    if last_error is not None:
        raise last_error
    raise GeminiError("沒有可用的 Gemini Embedding 模型")


async def embed_text_batch(
    texts: list[str],
    *,
    model: str = "gemini-embedding-2",
    api_key: str | None = None,
    timeout_seconds: float = 30.0,
    task: str = "document",
) -> list[list[float]]:
    if not texts:
        return []
    key = (
        api_key
        if api_key is not None
        else os.getenv("GEMINI_API_KEY", "").strip()
    )
    if not key:
        raise GeminiError("缺少 GEMINI_API_KEY")

    requests: list[dict[str, object]] = []
    for text in texts:
        if model == "gemini-embedding-2":
            if task == "query":
                formatted_text = (
                    "task: question answering | query: "
                    f"{text[:8_000]}"
                )
            else:
                formatted_text = (
                    "task: question answering | title: FRC Manual "
                    f"| text: {text[:8_000]}"
                )
        else:
            formatted_text = text[:8_000]

        requests.append(
            {
                "model": f"models/{model}",
                "content": {
                    "parts": [{"text": formatted_text}]
                },
                **(
                    {
                        "taskType": (
                            "RETRIEVAL_QUERY"
                            if task == "query"
                            else "RETRIEVAL_DOCUMENT"
                        )
                    }
                    if model == "gemini-embedding-001"
                    else {}
                ),
            }
        )

    timeout = aiohttp.ClientTimeout(total=timeout_seconds)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        url = f"{GEMINI_BASE_URL}/{model}:batchEmbedContents"
        async with session.post(
            url,
            headers={
                "x-goog-api-key": key,
                "Content-Type": "application/json",
            },
            json={"requests": requests},
        ) as response:
            status = response.status
            content_type = response.headers.get("Content-Type", "")
            body_bytes = await response.read()
            if len(body_bytes) > GEMINI_MAX_RESPONSE_BYTES:
                raise GeminiError("Gemini Embedding 批次回應超過大小上限")
            if status != 200:
                raise GeminiError(
                    "Gemini Embedding 批次回應失敗"
                    f"（模型 {model}，HTTP {status}）"
                )
            try:
                payload = stdlib_json.loads(
                    body_bytes.decode("utf-8-sig").strip()
                )
                return parse_embedding_batch_payload(
                    payload,
                    model=model,
                    status=status,
                    expected_count=len(texts),
                )
            except (
                UnicodeDecodeError,
                stdlib_json.JSONDecodeError,
                GeminiError,
            ) as error:
                values = (
                    extract_embedding_values_fallback(body_bytes)
                    if len(texts) == 1
                    else None
                )
                if values is not None:
                    return [values]
                decoded_preview = body_bytes.decode(
                    "utf-8-sig",
                    errors="replace",
                ).strip()
                preview = body_bytes[:120].decode(
                    "utf-8",
                    errors="replace",
                ).replace("\n", " ").strip()
                raise GeminiError(
                    "Gemini Embedding 批次回應缺少可解析向量"
                    f"（模型 {model}，HTTP {status}"
                    f"，Content-Type {content_type or '未提供'}"
                    f"，長度 {len(body_bytes)} bytes"
                    f"，預期向量數 {len(texts)}"
                    f"，缺右括號 {not decoded_preview.endswith('}')}"
                    f"，缺右中括號 "
                    f"{decoded_preview.count('[') > decoded_preview.count(']')}"
                    f"，前綴 {preview[:80] or '空'}）"
                ) from error


class GeminiClient:
    def __init__(
        self,
        *,
        api_key: str | None = None,
        transport: GeminiTransport | None = None,
        max_retries: int = 2,
        sleep: Callable[[float], Awaitable[None]] | None = None,
    ) -> None:
        self.api_key = (
            api_key
            if api_key is not None
            else os.getenv("GEMINI_API_KEY", "").strip()
        )
        self.transport = transport or AiohttpGeminiTransport()
        self.max_retries = max(0, max_retries)
        self._sleep = sleep or asyncio.sleep

    async def generate(self, prompt: str) -> GeminiTextResult:
        if not self.api_key:
            raise GeminiError("缺少 GEMINI_API_KEY")
        if not prompt.strip():
            raise GeminiError("Gemini prompt 不可為空")

        config = get_frc_ask_config()
        estimated_prompt_tokens = estimate_prompt_tokens(prompt)
        estimated_total = estimated_prompt_tokens + 1024
        if estimated_total > config.max_tpm_estimate:
            raise GeminiError(
                "本次請求可能超過設定的每分鐘 Token 上限"
            )

        headers = {
            "x-goog-api-key": self.api_key,
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        body = {
            "contents": [
                {
                    "role": "user",
                    "parts": [{"text": prompt}],
                }
            ],
            "generationConfig": {
                "temperature": 0.1,
                "maxOutputTokens": 2048,
            },
        }

        last_status_error: GeminiError | None = None
        for model_index, model_name in enumerate(config.models):
            url = f"{GEMINI_BASE_URL}/{model_name}:generateContent"
            for retry_index in range(self.max_retries + 1):
                try:
                    response = await self.transport.post(
                        url,
                        headers=headers,
                        json=body,
                        timeout_seconds=float(config.timeout_seconds),
                    )
                except aiohttp.ClientError as error:
                    last_status_error = GeminiTransportError(
                        "Gemini 網路請求失敗"
                    )
                    if retry_index >= self.max_retries:
                        break
                    await self._sleep(2**retry_index)
                    continue

                if response.status == 200:
                    text = extract_gemini_text(response.payload)
                    prompt_tokens, output_tokens = parse_usage_tokens(
                        response.payload
                    )
                    return GeminiTextResult(
                        text=text,
                        usage_prompt_tokens=prompt_tokens,
                        usage_output_tokens=output_tokens,
                    )

                if response.status in {401, 403}:
                    raise GeminiError(
                        f"Gemini 驗證失敗（HTTP {response.status}）"
                    )

                if response.status == 429:
                    last_status_error = GeminiError(
                        f"Gemini 回應失敗（HTTP {response.status}）"
                    )
                    if model_index < len(config.models) - 1:
                        if response.retry_after:
                            try:
                                wait_seconds = float(response.retry_after)
                            except ValueError:
                                wait_seconds = 0.0
                        else:
                            wait_seconds = 0.0
                        if wait_seconds > 0:
                            await self._sleep(wait_seconds)
                        break
                    if retry_index >= self.max_retries:
                        raise last_status_error
                    if response.retry_after:
                        try:
                            wait_seconds = float(response.retry_after)
                        except ValueError:
                            wait_seconds = 2**retry_index
                    else:
                        wait_seconds = 2**retry_index
                    await self._sleep(wait_seconds)
                    continue

                if (
                    response.status not in GEMINI_RETRYABLE_STATUS_CODES
                    or retry_index >= self.max_retries
                ):
                    raise GeminiError(
                        f"Gemini 回應失敗（HTTP {response.status}）"
                    )
                await self._sleep(2**retry_index)

        if last_status_error is not None:
            raise last_status_error
        raise GeminiError("Gemini 重試次數已用盡")

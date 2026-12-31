import unittest
import json
from collections.abc import AsyncIterator
from unittest.mock import AsyncMock, MagicMock, Mock
from unittest.mock import patch

from cogs._gas_config import CONFIG_VALUES
from cogs.frc_manual.gemini import (
    GEMINI_MAX_RESPONSE_BYTES,
    GeminiClient,
    GeminiError,
    GeminiResponse,
    build_gemini_prompt,
    embed_text_batch,
    embed_texts_with_fallback,
    extract_embedding_values_fallback,
    parse_embedding_batch_payload,
    parse_embedding_payload,
    read_limited_gemini_body,
)


class MockGeminiTransport:
    def __init__(self, responses: list[GeminiResponse]) -> None:
        self.responses = list(responses)
        self.post = AsyncMock(side_effect=self._post)

    async def _post(self, *args: object, **kwargs: object) -> GeminiResponse:
        if not self.responses:
            raise AssertionError("Mock Gemini transport exhausted")
        return self.responses.pop(0)


class FragmentedResponseContent:
    def __init__(self, chunks: list[bytes]) -> None:
        self.chunks = chunks

    async def iter_chunked(self, size: int) -> AsyncIterator[bytes]:
        del size
        for chunk in self.chunks:
            yield chunk


class GeminiEmbeddingPayloadTests(unittest.TestCase):
    def test_large_single_embedding_payload_is_fully_extracted(self) -> None:
        body = (
            '{"embedding":{"values":['
            + ",".join(str(index / 1000) for index in range(3072))
            + ']}}'
        ).encode("utf-8")

        values = extract_embedding_values_fallback(body)

        self.assertIsNotNone(values)
        assert values is not None
        self.assertEqual(len(values), 3072)

    def test_real_embedding_prefix_fallback_extracts_values(self) -> None:
        body = (
            b'{ "embedding": { "values": ['
            b'-0.011364527, 0.017972415, 0.25] } }'
        )

        values = extract_embedding_values_fallback(body)

        self.assertEqual(
            values,
            [-0.011364527, 0.017972415, 0.25],
        )

    def test_truncated_embedding_body_fallback_returns_none(self) -> None:
        body = b'{"embedding":{"values":[-0.02504118,0.020742714'

        values = extract_embedding_values_fallback(body)

        self.assertIsNone(values)

    def test_single_embedding_payload_is_parsed(self) -> None:
        values = parse_embedding_payload(
            {"embedding": {"values": [0.25, -0.5]}},
            model="gemini-embedding-001",
            status=200,
        )
        self.assertEqual(values, [0.25, -0.5])

    def test_batch_embedding_payload_is_parsed(self) -> None:
        values = parse_embedding_payload(
            {"embeddings": [{"values": [0.1, 0.2]}]},
            model="gemini-embedding-2",
            status=200,
        )
        self.assertEqual(values, [0.1, 0.2])

    def test_batch_embedding_payload_parses_each_vector(self) -> None:
        vectors = parse_embedding_batch_payload(
            {
                "embeddings": [
                    {"values": [0.1, 0.2]},
                    {"values": [0.3, 0.4]},
                ]
            },
            model="gemini-embedding-2",
            status=200,
            expected_count=2,
        )

        self.assertEqual(vectors, [[0.1, 0.2], [0.3, 0.4]])


class GeminiPromptTests(unittest.TestCase):
    def test_embedding_payload_supports_embedding_values(self) -> None:
        values = parse_embedding_payload(
            {"embedding": {"values": [0.25, -0.5]}},
            model="gemini-embedding-001",
            status=200,
        )
        self.assertEqual(values, [0.25, -0.5])

    def test_embedding_payload_supports_embeddings_list(self) -> None:
        values = parse_embedding_payload(
            {"embeddings": [{"values": [0.1, 0.2]}]},
            model="gemini-embedding-2",
            status=200,
        )
        self.assertEqual(values, [0.1, 0.2])

    def test_embedding_fallback_parses_pretty_json_values(self) -> None:
        body = json.dumps(
            {
                "embedding": {
                    "values": [-0.02504118, 0.020742714]
                }
            },
            indent=2,
        ).encode("utf-8")
        values = extract_embedding_values_fallback(body)
        self.assertEqual(values, [-0.02504118, 0.020742714])

    def test_prompt_requests_concise_summary_without_citations(self) -> None:
        prompt = build_gemini_prompt(
            "R101 是否允許？",
            2026,
            "[Game Manual｜2026｜p.12｜R101]\n規則文字",
        )

        self.assertIn("使用者問題：R101 是否允許？", prompt)
        self.assertIn("賽季：2026", prompt)
        self.assertIn("直接摘要回答", prompt)
        self.assertIn("避免免責聲明", prompt)
        self.assertIn("清楚標示「推測：」", prompt)
        self.assertIn("清楚以「推測：」標明", prompt)
        self.assertIn("頁碼引用", prompt)
        self.assertNotIn("需區分是否為推論", prompt)
        self.assertNotIn("只根據片段中標示的來源名稱與頁碼引用", prompt)

    def test_no_context_prompt_forbids_guessing(self) -> None:
        prompt = build_gemini_prompt(
            "不存在的規則",
            2026,
            "",
        )

        self.assertIn("檔案證據：無相關內容", prompt)
        self.assertIn("不得自行補充規則", prompt)
        self.assertIn("簡短說明", prompt)


class GeminiClientTests(unittest.IsolatedAsyncioTestCase):
    async def test_embeddings_use_batch_endpoint_and_preserve_task_type(
        self,
    ) -> None:
        response = MagicMock()
        response.status = 200
        response.headers = {"Content-Type": "application/json"}
        response.read = AsyncMock(
            return_value=json.dumps(
                {
                    "embeddings": [
                        {"values": [0.1, 0.2]},
                        {"values": [0.3, 0.4]},
                    ]
                }
            ).encode()
        )
        response.__aenter__ = AsyncMock(return_value=response)
        response.__aexit__ = AsyncMock(return_value=False)

        session = MagicMock()
        session.__aenter__ = AsyncMock(return_value=session)
        session.__aexit__ = AsyncMock(return_value=False)
        session.post = Mock(return_value=response)

        with patch(
            "cogs.frc_manual.gemini.aiohttp.ClientSession",
            return_value=session,
        ):
            vectors = await embed_text_batch(
                ["question one", "question two"],
                model="gemini-embedding-001",
                api_key="test-key",
                task="query",
            )

        self.assertEqual(vectors, [[0.1, 0.2], [0.3, 0.4]])
        request = session.post.call_args
        self.assertIn(":batchEmbedContents", request.args[0])
        self.assertEqual(
            [item["taskType"] for item in request.kwargs["json"]["requests"]],
            ["RETRIEVAL_QUERY", "RETRIEVAL_QUERY"],
        )

    def setUp(self) -> None:
        self.previous = dict(CONFIG_VALUES)
        CONFIG_VALUES.clear()
        CONFIG_VALUES.update(
            {
                "FRC_ASK_MODEL": "gemini-test-model",
                "FRC_ASK_TIMEOUT_SECONDS": "30",
                "FRC_ASK_MAX_TPM_ESTIMATE": "200000",
            }
        )

    def tearDown(self) -> None:
        CONFIG_VALUES.clear()
        CONFIG_VALUES.update(self.previous)

    async def test_response_body_reader_consumes_all_chunks(self) -> None:
        content = FragmentedResponseContent(
            [b'{"candidates":', b'[{"content":', b'{"parts":[]}}]}']
        )

        body = await read_limited_gemini_body(content)  # type: ignore[arg-type]

        self.assertEqual(
            body,
            b'{"candidates":[{"content":{"parts":[]}}]}',
        )

    async def test_response_body_reader_enforces_size_limit(self) -> None:
        content = FragmentedResponseContent(
            [b"x" * (GEMINI_MAX_RESPONSE_BYTES + 1)]
        )

        with self.assertRaisesRegex(GeminiError, "大小上限"):
            await read_limited_gemini_body(content)  # type: ignore[arg-type]

    async def test_missing_api_key_never_calls_transport(self) -> None:
        transport = MockGeminiTransport([])
        client = GeminiClient(api_key="", transport=transport)

        with self.assertRaisesRegex(GeminiError, "GEMINI_API_KEY"):
            await client.generate("測試問題")
        transport.post.assert_not_awaited()

    async def test_success_response_is_parsed(self) -> None:
        transport = MockGeminiTransport(
            [
                GeminiResponse(
                    status=200,
                    payload={
                        "candidates": [
                            {
                                "content": {
                                    "parts": [{"text": "結論：測試回覆"}]
                                }
                            }
                        ],
                        "usageMetadata": {
                            "promptTokenCount": 100,
                            "candidatesTokenCount": 20,
                        },
                    },
                )
            ]
        )
        client = GeminiClient(
            api_key="test-key",
            transport=transport,
            sleep=AsyncMock(),
        )

        result = await client.generate("測試問題")

        self.assertEqual(result.text, "結論：測試回覆")
        self.assertEqual(result.usage_prompt_tokens, 100)
        self.assertEqual(result.usage_output_tokens, 20)
        transport.post.assert_awaited_once()

    async def test_missing_candidate_returns_clear_error(self) -> None:
        transport = MockGeminiTransport(
            [GeminiResponse(status=200, payload={"candidates": []})]
        )
        client = GeminiClient(api_key="test-key", transport=transport)

        with self.assertRaisesRegex(GeminiError, "candidate"):
            await client.generate("測試問題")

    async def test_auth_errors_are_not_retried(self) -> None:
        transport = MockGeminiTransport(
            [GeminiResponse(status=401, payload={"error": {"message": "bad"}})]
        )
        client = GeminiClient(api_key="test-key", transport=transport)

        with self.assertRaisesRegex(GeminiError, "HTTP 401"):
            await client.generate("測試問題")
        transport.post.assert_awaited_once()

    async def test_retry_after_429_is_retried_once(self) -> None:
        transport = MockGeminiTransport(
            [
                GeminiResponse(
                    status=429,
                    payload={"error": {"message": "limited"}},
                    retry_after="0",
                ),
                GeminiResponse(
                    status=200,
                    payload={
                        "candidates": [
                            {"content": {"parts": [{"text": "成功"}]}}
                        ]
                    },
                ),
            ]
        )
        sleep = AsyncMock()
        client = GeminiClient(
            api_key="test-key",
            transport=transport,
            max_retries=1,
            sleep=sleep,
        )

        result = await client.generate("測試問題")

        self.assertEqual(result.text, "成功")
        self.assertEqual(transport.post.await_count, 2)
        sleep.assert_awaited_once_with(0.0)

    async def test_429_falls_back_to_next_model(self) -> None:
        CONFIG_VALUES["FRC_ASK_MODEL"] = (
            "gemini-primary",
            "gemini-fallback",
        )
        transport = MockGeminiTransport(
            [
                GeminiResponse(
                    status=429,
                    payload={"error": {"message": "limited"}},
                    retry_after="0",
                ),
                GeminiResponse(
                    status=200,
                    payload={
                        "candidates": [
                            {"content": {"parts": [{"text": "fallback成功"}]}}
                        ]
                    },
                ),
            ]
        )
        client = GeminiClient(
            api_key="test-key",
            transport=transport,
            sleep=AsyncMock(),
        )

        result = await client.generate("測試問題")

        self.assertEqual(result.text, "fallback成功")
        self.assertEqual(transport.post.await_count, 2)
        first_url = transport.post.await_args_list[0].args[0]
        second_url = transport.post.await_args_list[1].args[0]
        self.assertIn("/gemini-primary:", first_url)
        self.assertIn("/gemini-fallback:", second_url)

    async def test_document_embedding_fallback_restarts_all_batches_on_one_model(self) -> None:
        async def embed_batch(
            texts: list[str],
            *,
            model: str,
            **kwargs: object,
        ) -> list[list[float]]:
            del kwargs
            if model == "primary" and texts[0] == "text-100":
                raise GeminiError("primary unavailable")
            return [[1.0] if model == "primary" else [2.0] for _ in texts]

        with patch(
            "cogs.frc_manual.gemini.embed_text_batch",
            new=AsyncMock(side_effect=embed_batch),
        ) as embed:
            vectors, model = await embed_texts_with_fallback(
                [f"text-{index}" for index in range(101)],
                models=("primary", "fallback"),
                batch_size=100,
            )

        self.assertEqual(model, "fallback")
        self.assertEqual(len(vectors), 101)
        self.assertEqual(set(tuple(vector) for vector in vectors), {(2.0,)})
        self.assertEqual(
            [call.kwargs["model"] for call in embed.await_args_list],
            ["primary", "primary", "fallback", "fallback"],
        )

    async def test_document_embeddings_are_sent_in_small_batches(self) -> None:
        async def embed_batch(
            texts: list[str],
            *,
            model: str,
            **kwargs: object,
        ) -> list[list[float]]:
            del model, kwargs
            return [[1.0] for _ in texts]

        with patch(
            "cogs.frc_manual.gemini.embed_text_batch",
            new=AsyncMock(side_effect=embed_batch),
        ) as embed:
            vectors, _ = await embed_texts_with_fallback(
                [f"text-{index}" for index in range(41)],
                models=("model",),
            )

        self.assertEqual(len(vectors), 41)
        self.assertEqual(
            [len(call.args[0]) for call in embed.await_args_list],
            [20, 20, 1],
        )

    async def test_429_falls_back_to_next_model(self) -> None:
        CONFIG_VALUES["FRC_ASK_MODEL"] = (
            "gemini-primary",
            "gemini-fallback",
        )
        transport = MockGeminiTransport(
            [
                GeminiResponse(
                    status=429,
                    payload={"error": {"message": "limited"}},
                    retry_after="0",
                ),
                GeminiResponse(
                    status=200,
                    payload={
                        "candidates": [
                            {"content": {"parts": [{"text": "fallback成功"}]}}
                        ]
                    },
                ),
            ]
        )
        client = GeminiClient(
            api_key="test-key",
            transport=transport,
            sleep=AsyncMock(),
        )

        result = await client.generate("測試問題")

        self.assertEqual(result.text, "fallback成功")
        self.assertEqual(transport.post.await_count, 2)
        first_url = transport.post.await_args_list[0].args[0]
        second_url = transport.post.await_args_list[1].args[0]
        self.assertIn("/gemini-primary:", first_url)
        self.assertIn("/gemini-fallback:", second_url)


if __name__ == "__main__":
    unittest.main()

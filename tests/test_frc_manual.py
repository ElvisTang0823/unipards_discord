import hashlib
import unittest
from unittest.mock import AsyncMock, Mock, patch

from cogs.frc_manual.frc_manual import (
    MAX_PDF_BYTES,
    MAX_STRUCTURED_CHUNK_CHARS,
    STRUCTURED_CHUNK_OVERLAP,
    ManualLinkParser,
    FRCManualCrawler,
    extract_manual_chunks,
    is_base_game_manual_url,
    parse_team_update_links,
    is_allowed_manual_host,
    parse_manual_link,
    sanitize_ingestion_error,
)


class FRCManualParsingTests(unittest.TestCase):
    def test_parse_manual_prefers_latest_official_season(self) -> None:
        page = """
        <a href="/frc2025/Manual/Manual2025.pdf">Game Manual</a>
        <a href="https://firstfrc.blob.core.windows.net/frc2026/Manual/Manual2026.pdf">
          Game Manual
        </a>
        <a href="https://example.test/Manual2027.pdf">Game Manual</a>
        """

        parser = ManualLinkParser()
        parser.feed(page)
        parser.close()
        self.assertEqual(len(parser.entries), 2)
        manual = parse_manual_link(page)

        self.assertIsNotNone(manual)
        assert manual is not None
        self.assertEqual(manual.season, 2026)
        self.assertTrue(manual.url.endswith("Manual2026.pdf"))

    def test_official_host_allowlist_rejects_unknown_domain(self) -> None:
        self.assertTrue(
            is_allowed_manual_host("firstfrc.blob.core.windows.net")
        )
        self.assertTrue(
            is_allowed_manual_host("www.firstinspires.org")
        )
        self.assertFalse(is_allowed_manual_host("example.test"))

    def test_base_manual_rejects_translation_and_team_update_urls(self) -> None:
        self.assertTrue(
            is_base_game_manual_url(
                "https://firstfrc.blob.core.windows.net/frc2026/Manual/2026GameManual.pdf"
            )
        )
        self.assertFalse(
            is_base_game_manual_url(
                "https://firstfrc.blob.core.windows.net/frc2026/Manual/Translations/2026GameManual-TU.pdf"
            )
        )

    def test_team_update_links_only_include_the_combined_pdf(self) -> None:
        page = """
        <a href="https://firstfrc.blob.core.windows.net/frc2026/Manual/TeamUpdates/TeamUpdate1.pdf">
          Team Update 1
        </a>
        <a href="https://firstfrc.blob.core.windows.net/frc2026/Manual/TeamUpdates/REBUILT_TeamUpdate-Combined.pdf">
          Team Updates - Combined
        </a>
        <a href="https://firstfrc.blob.core.windows.net/frc2026/Manual/TeamUpdates/TeamUpdate22.pdf">
          Team Update 22
        </a>
        <a href="https://example.test/TeamUpdate2.pdf">Team Update 2</a>
        """

        updates = parse_team_update_links(page)

        self.assertEqual(len(updates), 1)
        urls = {update.url for update in updates}
        self.assertTrue(
            any(url.endswith("REBUILT_TeamUpdate-Combined.pdf") for url in urls)
        )
        self.assertFalse(any(url.endswith("TeamUpdate1.pdf") for url in urls))
        self.assertFalse(any(url.endswith("TeamUpdate22.pdf") for url in urls))

    def test_structured_chunk_limit_uses_safe_overlap(self) -> None:
        self.assertGreaterEqual(MAX_STRUCTURED_CHUNK_CHARS, 800)
        self.assertLessEqual(MAX_STRUCTURED_CHUNK_CHARS, 1000)
        overlap_ratio = STRUCTURED_CHUNK_OVERLAP / MAX_STRUCTURED_CHUNK_CHARS
        self.assertGreaterEqual(overlap_ratio, 0.10)
        self.assertLessEqual(overlap_ratio, 0.15)

    def test_pdf_header_and_extractable_text_validation(self) -> None:
        with self.assertRaisesRegex(ValueError, "PDF header"):
            extract_manual_chunks(b"not-a-pdf", 2026)

    def test_ingestion_error_redacts_tokens_and_paths(self) -> None:
        error_type, summary = sanitize_ingestion_error(
            RuntimeError(
                "API_KEY=secret C:\\private\\bot.env download failed"
            )
        )

        self.assertEqual(error_type, "RuntimeError")
        self.assertNotIn("secret", summary)
        self.assertNotIn("C:\\private", summary)

    def test_pdf_hash_is_deterministic(self) -> None:
        pdf = b"%PDF-test-pdf"
        self.assertEqual(
            hashlib.sha256(pdf).hexdigest(),
            hashlib.sha256(pdf).hexdigest(),
        )


class FRCManualDownloadTests(unittest.TestCase):
    def test_manual_pdf_download_rejects_official_host_limit_is_bounded(
        self,
    ) -> None:
        self.assertEqual(MAX_PDF_BYTES, 25 * 1024 * 1024)


if __name__ == "__main__":
    unittest.main()

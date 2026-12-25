import asyncio
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

import pymupdf

ENGINE_DIR = Path(__file__).resolve().parents[1]
if str(ENGINE_DIR) not in sys.path:
    sys.path.insert(0, str(ENGINE_DIR))

import glossary
import rate_limit
import service_options
import structured_reading
import worker


class Wave3EngineTests(unittest.TestCase):
    def test_strip_thinking_handles_unicode_case_expansion(self):
        # Dotted capital I ('\u0130') expands length under .lower(); regex preserves exact index.
        self.assertEqual(structured_reading.strip_thinking("<think>İ</think>XYZ"), "XYZ")
        self.assertEqual(structured_reading.strip_thinking("<THINK>aİb</THINK>\n  <think>c</think>你好"), "你好")
        with self.assertRaises(structured_reading.IncompleteTranslation):
            structured_reading.strip_thinking("<think>unclosed")

    def test_translate_block_retains_existing_and_edited_translation_on_failure(self):
        service = {"model": "gpt-6.3-astra", "baseURL": "https://api.openai.com/v1", "apiKey": "k", "kind": "openai", "provider": "openAI"}
        block = {
            "id": "p00001-b00001",
            "kind": "text",
            "sourceText": "Original English paragraph.",
            "translatedText": "用户手动精修的译文。",
            "status": "translated",
            "editedByUser": True,
            "model": "gpt-6.3-astra",
        }
        with patch.object(structured_reading, "model_text", new=AsyncMock(side_effect=TimeoutError("timeout"))):
            asyncio.run(structured_reading.translate_block(None, block, service, "en", "zh"))
        self.assertEqual(block["status"], "translated")
        self.assertEqual(block["translatedText"], "用户手动精修的译文。")
        self.assertTrue(block["editedByUser"])
        self.assertNotIn("error", block)

    def test_worker_parse_request_accepts_retry_pages_and_combined_retry_blocks(self):
        base = {
            "protocolVersion": 1,
            "jobId": "job-1",
            "attemptId": "att-1",
            "action": "translate",
            "inputPath": str(Path(tempfile.gettempdir()).resolve() / "in.pdf"),
            "outputDirectory": str(Path(tempfile.gettempdir()).resolve() / "out"),
            "readingPath": str(Path(tempfile.gettempdir()).resolve() / "reading.json"),
            "service": {"kind": "openai", "baseURL": "https://example.com/v1", "model": "m", "apiKey": "k", "timeoutSeconds": 30, "concurrency": 2},
        }
        parsed = worker.parse_request(json.dumps({**base, "retryPages": [2, 0]}).encode())
        self.assertEqual(parsed["retryPages"], [0, 2])
        combined = worker.parse_request(json.dumps({**base, "retryPages": [0], "retryBlockIds": ["p00002-b00001"]}).encode())
        self.assertEqual(combined["retryPages"], [0])
        self.assertEqual(combined["retryBlockIds"], ["p00002-b00001"])
        for bad in ({"retryPages": []}, {"retryPages": [True]}, {"retryPages": [-1]}, {"retryPages": [1, 1]},
                    {"retryPages": [0], "appendPages": True, "pages": "1"}):
            with self.subTest(bad=bad), self.assertRaises(worker.WorkerError):
                worker.parse_request(json.dumps({**base, **bad}).encode())

    def test_rate_limit_coordinator_parses_headers_shares_cooldown_and_caps_budget(self):
        now_wall = 1_760_000_000.0
        dt = datetime.fromtimestamp(now_wall + 12.0, tz=timezone.utc)
        self.assertAlmostEqual(rate_limit.parse_retry_after({"Retry-After": format_datetime(dt)}, now_wall=now_wall), 12.0, delta=1.0)
        self.assertAlmostEqual(rate_limit.parse_retry_after({"retry-after-ms": "2500"}), 2.5, delta=0.01)
        self.assertEqual(rate_limit.parse_retry_after({"Retry-After": "9"}), 9.0)

        t = [100.0]
        hard_fail_coord = rate_limit.RateLimitCoordinator(total_budget_s=20.0, hard_fail_s=60.0, clock=lambda: t[0], wall_clock=lambda: now_wall)
        self.assertFalse(hard_fail_coord.record_429({"Retry-After": "120"}, attempt=0))
        self.assertTrue(hard_fail_coord.exhausted)

        coord = rate_limit.RateLimitCoordinator(total_budget_s=20.0, hard_fail_s=60.0, clock=lambda: t[0], wall_clock=lambda: now_wall)
        self.assertTrue(coord.record_429({"Retry-After": "10"}, attempt=0))
        # Second sibling hitting the exact same 10s window adds 0 net wall-clock budget.
        self.assertTrue(coord.record_429({"Retry-After": "10"}, attempt=0))
        self.assertAlmostEqual(coord.spent_budget_s, 10.0, delta=0.01)
        d1 = coord.reserve_send_delay()
        d2 = coord.reserve_send_delay()
        self.assertGreaterEqual(d1, 10.0)
        self.assertGreater(d2, d1)
        # Advancing wall clock past budget rejects further 429 cooldown and latches exhausted.
        t[0] = 111.0
        self.assertFalse(coord.record_429({"Retry-After": "15"}, attempt=1))
        self.assertTrue(coord.exhausted)

    def test_glossary_parse_applies_user_overrides_past_5000_and_prioritizes_document_matches(self):
        lines = [f"term_{i} = builtin_{i}" for i in range(5050)]
        lines.append("term_0 = user_override_0")
        lines.append("custom_tail_term = 用户尾部术语")
        parsed = glossary.parse("\n".join(lines), document_text="This passage discusses term_0 and custom_tail_term.")
        mapping = {src: tgt for src, tgt, _ in parsed}
        self.assertLessEqual(len(parsed), glossary.MAX_ENTRIES)
        self.assertEqual(mapping["term_0"], "user_override_0")
        self.assertEqual(mapping["custom_tail_term"], "用户尾部术语")

    def test_model_capabilities_contract_filters_non_chat_without_blocking_research(self):
        self.assertTrue(service_options.is_chat_model("openAI", "gpt-6.3-astra"))
        self.assertTrue(service_options.is_chat_model("openAI", "gpt-6-research"))
        self.assertFalse(service_options.is_chat_model("openAI", "gpt-4o-search-preview"))
        self.assertFalse(service_options.is_chat_model("openAI", "text-embedding-3-small"))
        self.assertEqual(service_options.openai_reasoning_effort("openAI", "gpt-6.3-astra", "auto"), "low")

    def test_retry_pages_reextracts_failed_page_and_preserves_other_edited_pages(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pdf_path = root / "doc.pdf"
            doc = pymupdf.open()
            for idx in range(2):
                p = doc.new_page(width=400, height=600)
                p.insert_text((40, 80), f"Sample page {idx + 1} content.")
            doc.save(pdf_path)
            doc.close()

            prev_dir = root / "prev"
            prev_dir.mkdir()
            prev_reading = prev_dir / "reading.json"
            prev_artifact = {
                "schemaVersion": 1,
                "artifactType": "structured-reading",
                "sourceSHA256": structured_reading.sha256(pdf_path),
                "pageCount": 2,
                "selectedPages": [1, 2],
                "sourceLanguage": "en",
                "targetLanguage": "zh",
                "translateTables": True,
                "status": "partial",
                "model": "gpt-6.3-astra",
                "parser": {"name": "MinerU", "version": structured_reading.VERSION, "tier": "basic"},
                "pages": [
                    {"pageNumber": 1, "width": 400, "height": 600, "status": "source_fallback", "parseFailed": True, "error": "本页解析未完成", "blocks": []},
                    {"pageNumber": 2, "width": 400, "height": 600, "status": "completed", "blocks": [
                        {"id": "p00002-b00001", "kind": "text", "sourceText": "Sample page 2 content.", "translatedText": "手改第二页", "status": "translated", "editedByUser": True, "bbox": [40, 60, 260, 95]}
                    ]},
                ],
            }
            prev_reading.write_text(json.dumps(prev_artifact), encoding="utf-8")

            out_dir = root / "out"
            out_dir.mkdir()
            emitted = []
            events = type("E", (), {"emit": lambda self, kind, **kw: emitted.append((kind, kw))})()
            request = {
                "jobId": "j1",
                "attemptId": "a2",
                "inputPath": str(pdf_path),
                "outputDirectory": str(out_dir),
                "readingPath": str(prev_reading),
                "sourceLanguage": "en",
                "targetLanguage": "zh",
                "retryPages": [0],
                "service": {"kind": "openai", "provider": "openAI", "baseURL": "https://api.openai.com/v1", "model": "gpt-6.3-astra", "apiKey": "k", "timeoutSeconds": 30, "concurrency": 2, "reasoningEffort": "low"},
            }

            async def fake_parse_pages(source, dimensions, selected, temporary, ev, **kw):
                self.assertEqual(selected, [1])
                return [{
                    "pageNumber": 1, "width": 400, "height": 600, "status": "completed",
                    "blocks": [{"id": "p00001-b00001", "kind": "text", "sourceText": "Sample page 1 content.", "status": "preserved", "bbox": [40, 60, 260, 95]}],
                }]

            with patch.object(structured_reading, "parse_pages", new=fake_parse_pages), \
                 patch.object(structured_reading, "model_text", new=AsyncMock(return_value="第一页已恢复译文")), \
                 patch.object(structured_reading, "review_translations", new=AsyncMock(return_value=None)):
                asyncio.run(structured_reading.translate(request, events))

            result_ev = [kw for kind, kw in emitted if kind == "result"][0]
            saved = json.loads(Path(result_ev["readingPath"]).read_text(encoding="utf-8"))
            self.assertEqual(saved["status"], "completed")
            self.assertEqual(saved["pages"][0]["blocks"][0]["translatedText"], "第一页已恢复译文")
            self.assertEqual(saved["pages"][1]["blocks"][0]["translatedText"], "手改第二页")
            self.assertTrue(saved["pages"][1]["blocks"][0]["editedByUser"])


if __name__ == "__main__":
    unittest.main()

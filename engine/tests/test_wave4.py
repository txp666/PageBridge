import asyncio
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

import httpx
import pymupdf

ENGINE_DIR = Path(__file__).resolve().parents[1]
if str(ENGINE_DIR) not in sys.path:
    sys.path.insert(0, str(ENGINE_DIR))

import rate_limit
import reading_export
import reading_markdown
import structured_reading
import worker


class Wave4EngineTests(unittest.TestCase):
    def _make_pdf(self, path: Path, pages: int = 2, with_toc_and_links: bool = False):
        doc = pymupdf.open()
        for idx in range(pages):
            page = doc.new_page(width=400, height=600)
            page.insert_text((40, 80), f"Sample page {idx + 1} paragraph text.")
            if with_toc_and_links and idx == 0:
                page.insert_link({"kind": pymupdf.LINK_URI, "from": pymupdf.Rect(40, 65, 160, 85), "uri": "https://example.com"})
        if with_toc_and_links:
            doc.set_toc([[1, "Chapter 1", 1], [1, "Chapter 2", min(2, pages)]])
        doc.save(path)
        doc.close()

    def test_retry_pages_migrates_user_edited_blocks_and_preserves_old_page_on_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pdf_path = root / "doc.pdf"
            self._make_pdf(pdf_path, pages=2)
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
                "status": "completed",
                "model": "gpt-6.3-astra",
                "parser": {"name": "MinerU", "version": structured_reading.VERSION, "tier": "basic"},
                "pages": [
                    {
                        "pageNumber": 1, "width": 400, "height": 600, "status": "completed",
                        "blocks": [
                            {"id": "p00001-b00001", "kind": "text", "sourceText": "Sample page 1 paragraph text.",
                             "translatedText": "人工精修第一页", "status": "translated", "editedByUser": True, "bbox": [40, 60, 260, 95]},
                            {"id": "p00001-b00002", "kind": "text", "sourceText": "Unedited second block.",
                             "status": "source_fallback", "error": "timeout", "bbox": [40, 110, 260, 145]},
                        ],
                    },
                    {
                        "pageNumber": 2, "width": 400, "height": 600, "status": "completed",
                        "blocks": [
                            {"id": "p00002-b00001", "kind": "text", "sourceText": "Sample page 2 paragraph text.",
                             "translatedText": "人工精修第二页", "status": "translated", "editedByUser": True, "bbox": [40, 60, 260, 95]},
                        ],
                    },
                ],
            }
            prev_reading.write_text(json.dumps(prev_artifact), encoding="utf-8")

            # Case 1: Re-parse succeeds on page 1 -> edited block migrated & preserved, unedited block translated.
            out1 = root / "out1"
            out1.mkdir()
            emitted1 = []
            events1 = type("E", (), {"emit": lambda self, kind, **kw: emitted1.append((kind, kw))})()
            req1 = {
                "jobId": "j1", "attemptId": "a1", "inputPath": str(pdf_path), "outputDirectory": str(out1),
                "readingPath": str(prev_reading), "sourceLanguage": "en", "targetLanguage": "zh",
                "retryPages": [0],
                "service": {"kind": "openai", "provider": "openAI", "baseURL": "https://api.openai.com/v1",
                            "model": "gpt-6.3-astra", "apiKey": "k", "timeoutSeconds": 30, "concurrency": 2, "reasoningEffort": "low"},
            }

            async def ok_parse(source, dimensions, selected, temporary, ev, **kw):
                return [{
                    "pageNumber": 1, "width": 400, "height": 600, "status": "completed",
                    "blocks": [
                        {"id": "p00001-b00099", "kind": "text", "sourceText": "Sample page 1 paragraph text.", "status": "preserved", "bbox": [40, 60, 260, 95]},
                        {"id": "p00001-b00100", "kind": "text", "sourceText": "Unedited second block.", "status": "preserved", "bbox": [40, 110, 260, 145]},
                    ],
                }]

            with patch.object(structured_reading, "parse_pages", new=ok_parse), \
                 patch.object(structured_reading, "model_text", new=AsyncMock(return_value="第二段新译文")), \
                 patch.object(structured_reading, "review_translations", new=AsyncMock(return_value=None)):
                asyncio.run(structured_reading.translate(req1, events1))

            res1 = [kw for k, kw in emitted1 if k == "result"][0]
            saved1 = json.loads(Path(res1["readingPath"]).read_text(encoding="utf-8"))
            p1_blocks = {b["sourceText"]: b for b in saved1["pages"][0]["blocks"]}
            self.assertEqual(p1_blocks["Sample page 1 paragraph text."]["translatedText"], "人工精修第一页")
            self.assertTrue(p1_blocks["Sample page 1 paragraph text."]["editedByUser"])
            self.assertEqual(p1_blocks["Unedited second block."]["translatedText"], "第二段新译文")

            # Case 2: Re-parse fails on page 2 -> existing valid/edited page 2 is preserved intact.
            out2 = root / "out2"
            out2.mkdir()
            emitted2 = []
            events2 = type("E", (), {"emit": lambda self, kind, **kw: emitted2.append((kind, kw))})()
            req2 = dict(req1, attemptId="a2", outputDirectory=str(out2), retryPages=[1])

            async def failed_parse(source, dimensions, selected, temporary, ev, **kw):
                return [{"pageNumber": 2, "width": 400, "height": 600, "status": "source_fallback", "parseFailed": True, "error": "fail", "blocks": []}]

            with patch.object(structured_reading, "parse_pages", new=failed_parse), \
                 patch.object(structured_reading, "model_text", new=AsyncMock(return_value="不应覆盖")), \
                 patch.object(structured_reading, "review_translations", new=AsyncMock(return_value=None)):
                asyncio.run(structured_reading.translate(req2, events2))

            res2 = [kw for k, kw in emitted2 if k == "result"][0]
            saved2 = json.loads(Path(res2["readingPath"]).read_text(encoding="utf-8"))
            self.assertEqual(saved2["pages"][1]["blocks"][0]["translatedText"], "人工精修第二页")
            self.assertTrue(saved2["pages"][1]["blocks"][0]["editedByUser"])

    def test_candidate_retranslation_skips_review_for_restored_backup_and_preserves_valid_on_echo(self):
        service = {"model": "gpt-6.3-astra", "baseURL": "https://api.openai.com/v1", "apiKey": "k", "kind": "openai", "provider": "openAI"}
        edited_block = {
            "id": "p00001-b00001", "kind": "text", "sourceText": "Original text.",
            "translatedText": "手改原文", "status": "translated", "editedByUser": True, "model": "gpt-6.3-astra",
        }
        machine_block = {
            "id": "p00001-b00002", "kind": "text", "sourceText": "Second sentence.",
            "translatedText": "已有有效机译。", "status": "translated", "model": "gpt-6.3-astra",
        }
        restored = set()
        # First-pass timeout on edited block -> restored and recorded in restored_ids.
        with patch.object(structured_reading, "model_text", new=AsyncMock(side_effect=TimeoutError("timeout"))):
            asyncio.run(structured_reading.translate_block(None, edited_block, service, "en", "zh", restored_ids=restored))
        self.assertIn("p00001-b00001", restored)
        self.assertEqual(edited_block["translatedText"], "手改原文")
        self.assertTrue(edited_block["editedByUser"])

        # Model echoing source text on existing valid machine translation -> preserves old translation!
        with patch.object(structured_reading, "model_text", new=AsyncMock(return_value="Second sentence.")):
            asyncio.run(structured_reading.translate_block(None, machine_block, service, "en", "zh", restored_ids=restored))
        self.assertIn("p00001-b00002", restored)
        self.assertEqual(machine_block["status"], "translated")
        self.assertEqual(machine_block["translatedText"], "已有有效机译。")

        # review_batches skips all restored_ids so proofreading never overwrites them.
        batches = list(structured_reading.review_batches([edited_block, machine_block], skip_ids=restored))
        self.assertEqual(batches, [])

    def test_rate_limit_circuit_breaker_latches_and_emits_rate_limit_paused(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pdf_path = root / "doc.pdf"
            self._make_pdf(pdf_path, pages=1)
            out_dir = root / "out"
            out_dir.mkdir()
            emitted = []
            events = type("E", (), {"emit": lambda self, kind, **kw: emitted.append((kind, kw))})()
            request = {
                "jobId": "j-rl", "attemptId": "a-rl", "inputPath": str(pdf_path), "outputDirectory": str(out_dir),
                "sourceLanguage": "en", "targetLanguage": "zh",
                "service": {"kind": "openai", "provider": "openAI", "baseURL": "https://api.openai.com/v1",
                            "model": "gpt-6.3-astra", "apiKey": "k", "timeoutSeconds": 30, "concurrency": 1, "reasoningEffort": "low"},
            }
            calls = []

            def handler(req: httpx.Request) -> httpx.Response:
                calls.append(req.url)
                return httpx.Response(429, request=req, headers={"Retry-After": "121"})

            transport = httpx.MockTransport(handler)
            fake_client = httpx.AsyncClient(transport=transport)

            async def fake_parse_pages(source, dimensions, selected, temporary, ev, **kw):
                return [{
                    "pageNumber": 1, "width": 400, "height": 600, "status": "completed",
                    "blocks": [
                        {"id": f"p00001-b0000{i}", "kind": "text", "sourceText": f"Paragraph number {i}.", "status": "preserved", "bbox": [40, 40 + i * 40, 320, 70 + i * 40]}
                        for i in range(1, 7)
                    ],
                }]

            with patch.object(structured_reading, "parse_pages", new=fake_parse_pages), \
                 patch.object(worker, "model_client", return_value=fake_client):
                asyncio.run(structured_reading.translate(request, events))

            # Only the very first request hits the API; Retry-After: 121 latches exhausted and blocks 2..6 + review make 0 calls!
            self.assertEqual(len(calls), 1)
            res = [kw for k, kw in emitted if k == "result"][0]
            self.assertTrue(res["rateLimitPaused"])
            self.assertEqual(res["retryAfterSeconds"], 121.0)

    def test_export_side_by_side_pdf_and_structured_markdown_with_notes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pdf_path = root / "paper.pdf"
            self._make_pdf(pdf_path, pages=2, with_toc_and_links=True)
            reading_path = root / "reading.json"
            token = "[[PBM_1_0]]"
            artifact = {
                "schemaVersion": 1,
                "artifactType": "structured-reading",
                "sourceSHA256": structured_reading.sha256(pdf_path),
                "pageCount": 2,
                "selectedPages": [1, 2],
                "sourceLanguage": "en",
                "targetLanguage": "zh",
                "translateTables": True,
                "status": "completed",
                "model": "gpt-6.3-astra",
                "parser": {"name": "MinerU", "version": structured_reading.VERSION, "tier": "basic"},
                "pages": [
                    {
                        "pageNumber": 1, "width": 400, "height": 600, "status": "completed",
                        "blocks": [
                            {"id": "p00001-b00001", "kind": "heading", "sourceText": "Introduction",
                             "translatedText": "引言", "status": "translated", "bbox": [40, 60, 260, 95]},
                            {"id": "p00001-b00002", "kind": "text",
                             "sourceText": "Energy equals $E=mc^2$.",
                             "sourceTemplate": f"Energy equals {token}.",
                             "translatedTemplate": f"能量等于 {token}。",
                             "translatedText": "能量等于 $E=mc^2$。",
                             "inlineMath": [{"token": token, "latex": "E=mc^2", "bbox": [120, 110, 160, 130]}],
                             "status": "translated", "editedByUser": True, "bbox": [40, 105, 320, 145]},
                        ],
                    },
                    {
                        "pageNumber": 2, "width": 400, "height": 600, "status": "completed",
                        "blocks": [
                            {"id": "p00002-b00001", "kind": "table", "sourceType": "native_table",
                             "sourceText": "Metric | Value\nLoss | 0.12", "status": "preserved", "bbox": [40, 60, 320, 140]},
                            {"id": "p00002-b00002", "kind": "text", "sourceType": "table_cell",
                             "sourceText": "Metric", "translatedText": "指标", "status": "translated", "bbox": [40, 60, 140, 90]},
                            {"id": "p00002-b00003", "kind": "text", "sourceText": "Unlocated note.",
                             "translatedText": "未定位段落译文。", "status": "translated"},
                        ],
                    },
                ],
            }
            reading_path.write_text(json.dumps(artifact), encoding="utf-8")

            # 1. Side-by-side 2-up vector bilingual PDF
            sbs_out = root / "paper-sbs.pdf"
            emitted_pdf = []
            ev_pdf = type("E", (), {"emit": lambda self, kind, **kw: emitted_pdf.append((kind, kw))})()
            asyncio.run(reading_export.export({
                "inputPath": str(pdf_path), "readingPath": str(reading_path),
                "outputPath": str(sbs_out), "kind": "bilingual_side_by_side",
            }, ev_pdf))
            res_pdf = [kw for k, kw in emitted_pdf if k == "result"][0]
            self.assertEqual(res_pdf["pageCount"], 2)
            with pymupdf.open(sbs_out) as exported:
                self.assertEqual(exported.page_count, 2)
                self.assertAlmostEqual(exported[0].rect.width, 800.0, delta=1.0)
                self.assertAlmostEqual(exported[0].rect.height, 600.0, delta=1.0)
                # Both left and right halves preserve URI link
                links = exported[0].get_links()
                self.assertGreaterEqual(len(links), 2)
                self.assertTrue(any(l["from"].x0 < 400 for l in links))
                self.assertTrue(any(l["from"].x0 >= 400 for l in links))
                self.assertEqual(exported.get_toc(simple=True), [[1, "Chapter 1", 1], [1, "Chapter 2", 2]])

            # 2. Structured Bilingual Markdown with reading notes
            md_out = root / "paper-bilingual.md"
            emitted_md = []
            ev_md = type("E", (), {"emit": lambda self, kind, **kw: emitted_md.append((kind, kw))})()
            asyncio.run(reading_export.export({
                "inputPath": str(pdf_path), "readingPath": str(reading_path),
                "outputPath": str(md_out), "kind": "markdown_bilingual",
                "documentTitle": "Relativity Paper.pdf",
                "notes": [{"page": 1, "kind": "note", "selectedText": "Energy equals", "note": "关键公式"}],
            }, ev_md))
            content = md_out.read_text(encoding="utf-8")
            self.assertIn("# Relativity Paper", content)
            self.assertIn("### 引言", content)
            self.assertIn("能量等于 $E=mc^2$。", content)
            self.assertNotIn("[[PBM_", content)
            self.assertIn("| Metric | 指标 |", content)
            self.assertIn("未定位段落译文。", content)
            self.assertIn("### 阅读笔记", content)
            self.assertIn("关键公式", content)


if __name__ == "__main__":
    unittest.main()

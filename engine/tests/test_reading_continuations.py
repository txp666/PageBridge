import asyncio
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import AsyncMock, patch

import pymupdf

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import reading_continuations as rc
import structured_reading as reading


def _service():
    return {
        "kind": "openai",
        "provider": "custom",
        "baseURL": "https://api.example.com/v1",
        "model": "test-model",
        "apiKey": "test-key",
        "timeoutSeconds": 60,
        "concurrency": 2,
        "reasoningEffort": "auto",
        "proxyMode": "direct",
        "proxyURL": "",
    }


class ContinuationTests(unittest.TestCase):
    def test_normalized_page_tags_figure_caption_and_continues_prev(self):
        raw = {"pages": [{"page_idx": 0, "blocks": [
            {"type": "image", "bbox": [0.1, 0.05, 0.9, 0.5], "content": [
                {"type": "image_body", "content": ""},
                {"type": "image_caption", "bbox": [0.1, 0.51, 0.9, 0.58], "content": "Figure 3. Phylogenetic tree."},
            ]},
            {"type": "text", "bbox": [0.1, 0.62, 0.48, 0.90], "content": "Moreover, when the transcriptional profile of the middle COP2"},
            {"type": "text", "bbox": [0.52, 0.62, 0.90, 0.90], "continues_prev": True,
             "content": "colony was compared with PAO1 at corresponding growth status, 211 down-regulated genes were detected."},
        ]}]}
        page = reading.normalized_page(raw, 1, 600, 800)
        caption = next(b for b in page["blocks"] if "Figure 3" in b["sourceText"])
        right = next(b for b in page["blocks"] if b["sourceText"].startswith("colony"))
        self.assertEqual(caption.get("sourceType"), "figure_caption")
        self.assertTrue(right.get("continuesPrev"))

    def test_cop2_page5_page6_chain_pairs_cross_column_and_gives_cross_page_context(self):
        page5 = {"pageNumber": 5, "width": 595, "height": 782, "status": "completed", "blocks": [
            {"id": "p00005-b00010", "kind": "text", "status": "preserved", "bbox": [305, 650, 538, 725],
             "sourceText": "RNA-Seq analysis revealed 75 down-regulated genes in the middle colony enriched in nitrogen"},
        ]}
        page6 = {"pageNumber": 6, "width": 595, "height": 782, "status": "completed", "blocks": [
            {"id": "p00006-b00001", "kind": "figure", "status": "preserved", "bbox": [56, 40, 540, 560], "sourceText": ""},
            {"id": "p00006-b00002", "kind": "text", "sourceType": "figure_caption", "status": "preserved",
             "bbox": [56, 567, 540, 601], "sourceText": "Figure 3. Phylogenetic relationships of P. aeruginosa isolates."},
            {"id": "p00006-b00003", "kind": "text", "status": "preserved", "bbox": [56, 614, 290, 716],
             "sourceText": "metabolism (q = 0.0072) and ribosome. Moreover, when the transcriptional profile of the middle COP2"},
            {"id": "p00006-b00004", "kind": "text", "status": "preserved", "bbox": [308, 614, 541, 726],
             "sourceText": "colony was compared with PAO1 at corresponding growth status, 211 down-regulated genes were detected."},
        ]}
        conts = rc.detect_continuations([page5, page6])
        self.assertEqual(len(conts), 2)
        same_page = [c for c in conts if c.same_page]
        cross_page = [c for c in conts if not c.same_page]
        self.assertEqual(len(same_page), 1)
        self.assertEqual((same_page[0].left_id, same_page[0].right_id, same_page[0].confidence),
                         ("p00006-b00003", "p00006-b00004", "joint"))
        self.assertEqual(len(cross_page), 1)
        self.assertEqual((cross_page[0].left_id, cross_page[0].right_id, cross_page[0].confidence),
                         ("p00005-b00010", "p00006-b00003", "context_only"))

        pending = [page5["blocks"][0], page6["blocks"][2], page6["blocks"][3]]
        by_id = {b["id"]: b for p in (page5, page6) for b in p["blocks"]}
        units = rc.plan_translation_units(pending, by_id, conts)
        # Disjoint: page5 block is single unit with next_context; page6 left+right is one joint unit with prev_context.
        self.assertEqual(len(units), 2)
        self.assertEqual([b["id"] for b in units[0].blocks], ["p00005-b00010"])
        self.assertIn("metabolism", units[0].next_context["source"])
        self.assertEqual([b["id"] for b in units[1].blocks], ["p00006-b00003", "p00006-b00004"])
        self.assertIn("nitrogen", units[1].prev_context["source"])

    def test_source_link_downgrades_joint_to_context_only_and_edited_partner_is_protected(self):
        page = {"pageNumber": 6, "width": 595, "height": 782, "status": "completed", "blocks": [
            {"id": "L", "kind": "text", "status": "translated", "editedByUser": True, "translatedText": "手改左栏",
             "bbox": [56, 614, 290, 716], "sourceText": "Moreover, when the transcriptional profile of the middle COP2"},
            {"id": "R", "kind": "text", "status": "preserved", "bbox": [308, 614, 541, 726],
             "sourceText": "colony was compared with PAO1 at corresponding growth status, 211 genes were detected."},
        ]}
        conts_linked = rc.detect_continuations([page], page_links={6: [pymupdf.Rect(60, 620, 120, 635)]})
        self.assertEqual(conts_linked[0].confidence, "context_only")

        conts_clean = rc.detect_continuations([page], page_links={})
        self.assertEqual(conts_clean[0].confidence, "joint")
        by_id = {b["id"]: b for b in page["blocks"]}
        # Even if both were passed, editedByUser prevents joint pairing.
        units = rc.plan_translation_units([page["blocks"][1]], by_id, conts_clean)
        self.assertEqual(len(units), 1)
        self.assertEqual([b["id"] for b in units[0].blocks], ["R"])
        self.assertEqual(units[0].prev_context["translated"], "手改左栏")

    def test_joint_pair_rejects_swapped_pbm_markers_and_falls_back_cleanly(self):
        left = {
            "id": "p00006-b00003", "kind": "text", "status": "preserved", "bbox": [56, 614, 290, 716],
            "sourceText": "metabolism $q = 0.0072$ and moreover when the middle COP2",
            "sourceTemplate": "metabolism [[PBM_left_0001]] and moreover when the middle COP2",
            "inlineMath": [{"token": "[[PBM_left_0001]]", "latex": "q = 0.0072", "bbox": [100, 620, 150, 632]}],
        }
        right = {
            "id": "p00006-b00004", "kind": "text", "status": "preserved", "bbox": [308, 614, 541, 726],
            "sourceText": "colony was compared with PAO1 at $q = 0.0019$ growth status.",
            "sourceTemplate": "colony was compared with PAO1 at [[PBM_right_0001]] growth status.",
            "inlineMath": [{"token": "[[PBM_right_0001]]", "latex": "q = 0.0019", "bbox": [400, 620, 450, 632]}],
        }
        # First two calls (joint attempt + retry) swap tokens across blocks; fallback calls return valid per-block text.
        responses = [
            json.dumps({"translations": [
                {"id": "p00006-b00003", "text": "代谢 [[PBM_right_0001]]，此外当中部 COP2"},
                {"id": "p00006-b00004", "text": "菌落与 PAO1 在 [[PBM_left_0001]] 生长状态下比较。"},
            ]}),
            json.dumps({"translations": [
                {"id": "p00006-b00003", "text": "代谢 [[PBM_right_0001]]，此外当中部 COP2"},
                {"id": "p00006-b00004", "text": "菌落与 PAO1 在 [[PBM_left_0001]] 生长状态下比较。"},
            ]}),
            "代谢 [[PBM_left_0001]]，此外当位于中间的 COP2",
            "菌落与处于 [[PBM_right_0001]] 生长状态的 PAO1 比较。",
        ]

        async def fake_model_text(client, service, messages, *, response_format=None, coordinator=None):
            return responses.pop(0)

        with patch.object(reading, "model_text", side_effect=fake_model_text):
            asyncio.run(reading.translate_continuation_pair(
                None, left, right, _service(), "en", "zh"
            ))
        self.assertEqual(left["status"], "translated")
        self.assertEqual(right["status"], "translated")
        self.assertIn("[[PBM_left_0001]]", left["translatedTemplate"])
        self.assertNotIn("[[PBM_right_0001]]", left["translatedTemplate"])
        self.assertIn("[[PBM_right_0001]]", right["translatedTemplate"])
        self.assertNotIn("[[PBM_left_0001]]", right["translatedTemplate"])

    def test_peripheral_furniture_and_numeric_prose_start_do_not_break_continuations(self):
        page5 = {"pageNumber": 5, "width": 595, "height": 782, "status": "completed", "blocks": [
            {"id": "p5-hdr", "kind": "text", "status": "preserved", "bbox": [56, 28, 300, 38],
             "sourceText": "Pathogens and Disease, 2021, Vol. 79, No. 5"},
            {"id": "p5-end", "kind": "text", "status": "preserved", "bbox": [305, 650, 538, 725],
             "sourceText": "RNA-Seq analysis revealed that among the tested isolates"},
            {"id": "p5-wm", "kind": "text", "status": "preserved", "bbox": [569.1, 131.4, 581.0, 647.7],
             "sourceText": "Downloaded from https://academic.oup.com/femspd by guest"},
        ]}
        page6 = {"pageNumber": 6, "width": 595, "height": 782, "status": "completed", "blocks": [
            {"id": "p6-hdr", "kind": "text", "status": "preserved", "bbox": [56, 28, 300, 38],
             "sourceText": "Pathogens and Disease, 2021, Vol. 79, No. 5"},
            {"id": "p6-fig", "kind": "figure", "status": "preserved", "bbox": [56, 45, 540, 560], "sourceText": ""},
            {"id": "p6-fig-nt", "kind": "text", "sourceType": "native_text", "status": "preserved",
             "bbox": [100, 120, 160, 132], "sourceText": "PAO1"},
            {"id": "p6-cap", "kind": "text", "sourceType": "figure_caption", "status": "preserved",
             "bbox": [56, 567, 540, 601], "sourceText": "Figure 3. Phylogenetic tree."},
            {"id": "p6-start", "kind": "text", "status": "preserved", "bbox": [56, 614, 290, 716],
             "sourceText": "2 strains showed elevated biofilm formation in the middle colony."},
        ]}
        conts = rc.detect_continuations([page5, page6])
        self.assertEqual(len(conts), 1)
        self.assertEqual((conts[0].left_id, conts[0].right_id, conts[0].same_page), ("p5-end", "p6-start", False))
        # detect_continuations must not mutate blocks in place.
        self.assertNotIn("continuesPrev", page6["blocks"][-1])

    def test_review_batches_emits_continues_from_id_only_when_predecessor_is_in_same_batch(self):
        blocks = [
            {"id": "L", "status": "translated", "sourceText": "Moreover, when the COP2", "translatedText": "此外，当 COP2"},
            {"id": "CAP", "status": "translated", "sourceText": "Figure 3. Tree.", "translatedText": "图 3. 树。"},
            {"id": "R", "status": "translated", "sourceText": "colony was tested.", "translatedText": "菌落被测试。"},
        ]
        batches = list(reading.review_batches(blocks, continuation_prev={"R": "L"}))
        self.assertEqual(len(batches), 1)
        items = {item["id"]: item for _, item in batches[0]}
        self.assertEqual(items["R"].get("continuesFromId"), "L")
        self.assertNotIn("continuesPrev", items["R"])

        # Cross-page predecessor not in this page's batch must not emit continuesFromId.
        cross = list(reading.review_batches([blocks[2]], continuation_prev={"R": "P5_END"}))
        self.assertNotIn("continuesFromId", cross[0][0][1])

    def test_joint_pair_rejects_cross_block_number_movement(self):
        left = {"id": "L", "bbox": [56, 614, 290, 716],
                "sourceText": "Moreover, when the transcriptional profile of the middle COP2"}
        right = {"id": "R", "bbox": [308, 614, 541, 726],
                 "sourceText": "colony was compared with PAO1, 211 down-regulated genes were detected."}
        self.assertFalse(reading._validate_continuation_pair(
            left, right, left["sourceText"], right["sourceText"],
            "此外，当检测到211个下调基因的中部COP2",
            "菌落与PAO1比较时发现了下调基因。",
        ))
        self.assertTrue(reading._validate_continuation_pair(
            left, right, left["sourceText"], right["sourceText"],
            "此外，当中部 COP2 菌落的转录谱",
            "与 PAO1 进行比较时，共检测到 211 个下调基因。",
        ))

    def test_extract_page_links_handles_rotated_pages_without_double_rotation(self):
        import tempfile
        with tempfile.TemporaryDirectory() as folder:
            pdf_path = Path(folder) / "rot90.pdf"
            with pymupdf.open() as pdf:
                page = pdf.new_page(width=600, height=800)
                page.set_rotation(90)
                unrotated = pymupdf.Rect(100, 120, 240, 145)
                page.insert_link({"kind": pymupdf.LINK_URI, "from": unrotated, "uri": "https://example.org"})
                displayed = unrotated * page.rotation_matrix
                pdf.save(pdf_path)
            links = rc.extract_page_links(pdf_path, [1])
            self.assertIn(1, links)
            block = {"bbox": [displayed.x0 - 2, displayed.y0 - 2, displayed.x1 + 2, displayed.y1 + 2]}
            self.assertTrue(rc.has_source_link(block, links[1]))

    def test_translate_block_keeps_user_message_pure_and_retries_without_context_on_leak(self):
        block = {
            "id": "p00005-b00015",
            "kind": "text",
            "status": "preserved",
            "sourceText": "In contrast, 75 down-regulated genes were enriched in nitrogen",
        }
        seen_messages = []
        replies = [
            "相比之下，75个下调基因富集于氮\nSource start: 代谢 $(q = 0.0072)$",
            "相比之下，75个下调基因富集于氮",
        ]

        async def fake_model_text(client, service, messages, *, response_format=None, coordinator=None):
            seen_messages.append(messages)
            return replies.pop(0)

        with patch.object(reading, "model_text", side_effect=fake_model_text):
            asyncio.run(reading.translate_block(
                None, block, _service(), "en", "zh",
                next_context={"source": "metabolism (q = 0.0072) and ribosome"},
            ))
        self.assertEqual(len(seen_messages), 2)
        # User message is always strictly the passage itself (no context tags).
        self.assertEqual(seen_messages[0][1]["content"], block["sourceText"])
        self.assertIn("Read-only following fragment", seen_messages[0][0]["content"])
        # Retry drops the boundary context completely.
        self.assertNotIn("Read-only following fragment", seen_messages[1][0]["content"])
        self.assertEqual(block["translatedText"], "相比之下，75个下调基因富集于氮")

        # Legitimate word-to-digit translation ("tenfold" -> "10倍") is accepted when "10" is not in neighbor context.
        self.assertFalse(reading._has_context_leak(
            "产量提高了10倍，涉及氮",
            "yield increased tenfold in nitrogen",
            next_context={"source": "metabolism (q = 0.0072)"},
        ))
        self.assertTrue(reading._has_context_leak(
            "产量提高了10倍，涉及氮代谢 0.0072",
            "yield increased tenfold in nitrogen",
            next_context={"source": "metabolism (q = 0.0072)"},
        ))


if __name__ == "__main__":
    unittest.main()

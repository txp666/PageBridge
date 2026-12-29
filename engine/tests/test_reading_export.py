import asyncio
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import tempfile
import unittest
import uuid

import pymupdf

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from outline_fixture import make_outline_pdf, outline_metadata
from reading_background import add_page_background
from reading_layout import line_right_edges, saved_layouts
import reading_export
from structured_reading import ReadingError, refine_list_geometry

DEMO = Path(__file__).resolve().parents[2] / "demos/pdfs/better-figures.pdf"
CHINESE = re.compile(r"[㐀-鿿]")


class Events:
    result = None

    def emit(self, kind, **fields):
        if kind == "result":
            self.result = fields


def native_blocks(path, number):
    with pymupdf.open(path) as pdf:
        return {"".join(span["text"] for line in block["lines"] for span in line["spans"]): list(block["bbox"])
                for block in pdf[number - 1].get_text("dict")["blocks"] if block["type"] == 0}


def draft(path, pages, folder, digest=None):
    """A committed-shape reading draft whose translated blocks use real native geometry."""
    document_pages = []
    with pymupdf.open(path) as pdf:
        count = pdf.page_count
        for number, blocks in pages.items():
            page = {"pageNumber": number, "width": pdf[number - 1].rect.width, "height": pdf[number - 1].rect.height,
                    "status": "completed", "blocks": [dict(block, id=f"p{number:05d}-b{index:05d}")
                                                      for index, block in enumerate(blocks, 1)]}
            add_page_background(path, page)
            document_pages.append(page)
    reading = Path(folder) / "reading.json"
    reading.write_text(json.dumps({"schemaVersion": 1, "artifactType": "structured-reading",
                                   "sourceSHA256": digest or hashlib.sha256(Path(path).read_bytes()).hexdigest(),
                                   "pageCount": count, "selectedPages": list(pages), "pages": document_pages}))
    return reading


def export(source, reading, output, kind):
    events = Events()
    asyncio.run(reading_export.export({"inputPath": str(source), "readingPath": str(reading),
                                       "outputPath": str(output), "kind": kind}, events))
    return events.result


class ReadingExportTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)

    def test_short_labels_use_column_width_at_their_own_source_size(self):
        source, output = self.root / "labels.pdf", self.root / "translated.pdf"
        rows = [("ID", "样本编号"), ("Collection time", "采样时间")]
        with pymupdf.open() as pdf:
            page = pdf.new_page(width=300, height=200)
            for i, (text, _) in enumerate(rows):
                page.insert_text((38, 50 + 40 * i), text, fontsize=18)
            pdf.save(source)
        boxes = native_blocks(source, 1)
        reading = draft(source, {1: [dict(kind="text", bbox=boxes[src], sourceText=src,
                                          translatedText=target, status="translated") for src, target in rows]}, self.root)
        data = json.loads(reading.read_text())
        meta = data["pages"][0]
        narrow = meta["blocks"][0]
        measured = meta.pop("layoutRightEdges")
        self.assertGreater(measured[narrow["id"]] - narrow["bbox"][0], 4 * 18)
        self.assertLess(narrow["bbox"][2] - narrow["bbox"][0], 24)
        with pymupdf.open(source) as pdf:
            self.assertEqual(saved_layouts(meta, pdf[0])[0], measured)
        reading.write_text(json.dumps(data))  # Older drafts have only source bounds.
        export(source, reading, output, "translated")
        with pymupdf.open(output) as pdf:
            lines = [s for b in pdf[0].get_text("dict")["blocks"] for l in b.get("lines", [])
                     for s in l["spans"] if s["text"].strip()]
            self.assertEqual([s["text"] for s in lines], [target for _, target in rows])
            self.assertAlmostEqual(lines[0]["size"], lines[1]["size"], delta=.1)
            self.assertGreater(lines[0]["size"], 14)
            self.assertAlmostEqual(lines[0]["origin"][0], lines[1]["origin"][0], delta=.01)

    def test_line_extensions_stop_at_occupied_regions_and_visible_rules(self):
        pixmap = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 200, 100), False)
        pixmap.clear_with(255)
        pixmap.set_rect(pymupdf.IRect(76, 40, 78, 55), (80, 20, 0))
        def row(identifier, x0, x1, y, text):
            return dict(id=identifier, kind="text", bbox=[x0, y, x1, y + 12], sourceText=text)
        rows = [row("wide", 10, 160, 5, "A longer label"), row("short", 10, 23, 25, "ID"),
                row("column2", 65, 93, 25, "Day"), row("rule", 10, 29, 40, "Key"),
                row("small", 10, 28, 60, "low"), row("multi", 10, 30, 80, "A\nB")]
        rows[4]["bbox"][3] = 66  # Genuine smaller source type has no aligned peer.
        data = dict(width=200, height=100, blocks=rows, backgroundBlocks=[b["id"] for b in rows])
        edges = line_right_edges(data, pixmap)
        self.assertEqual(edges, {"short": 64, "rule": 76})

    def test_visible_table_grid_preserves_merged_center_left_and_right_aligned_labels(self):
        source, output = self.root / "cells.pdf", self.root / "translated.pdf"
        rows = [("Test schedule", "检验日程", 160, 35, "center"), ("ID", "样本编号", 70, 75, "center"),
                ("Operational condition", "运行", 220, 75, "center"), ("Label", "项目", 18, 115, "left"),
                ("Total", "合计", 302, 115, "right")]
        with pymupdf.open() as pdf:
            page = pdf.new_page(width=320, height=180)
            page.draw_rect((10, 10, 310, 170))
            for y in (50, 90, 130):
                page.draw_line((10, y), (310, y))
            page.draw_line((130, 50), (130, 170))
            for text, _, x, y, anchor in rows:
                width = pymupdf.get_text_length(text, fontsize=12)
                start = x - (width / 2 if anchor == "center" else width if anchor == "right" else 0)
                page.insert_text((start, y), text, fontsize=12)
            page.insert_text((170, 155), "1234", fontsize=12)
            pdf.save(source)
        blocks = [dict(kind="table", sourceType="native_table", sourceText="Measurements", status="preserved",
                       bbox=[10, 10, 310, 170])]
        with pymupdf.open(source) as pdf:
            for text, target, *_ in rows:
                blocks.append(dict(kind="text", sourceType="table_cell", sourceText=text, translatedText=target,
                                   status="translated", bbox=list(pdf[0].search_for(text)[0])))
        reading = draft(source, {1: blocks}, self.root)
        data = json.loads(reading.read_text())
        meta = data["pages"][0]
        placements = meta.pop("cellLayouts")
        with pymupdf.open(source) as pdf:
            self.assertEqual(saved_layouts(meta, pdf[0])[1], placements)
        reading.write_text(json.dumps(data))
        export(source, reading, output, "translated")
        with pymupdf.open(source) as original, pymupdf.open(output) as translated:
            spans = {s["text"]: s for b in translated[0].get_text("dict")["blocks"]
                     for line in b.get("lines", []) for s in line["spans"]}
            for block, (_, target, x, _, anchor) in zip(meta["blocks"][1:], rows):
                plan = placements[block["id"]]
                self.assertEqual(plan["alignment"], anchor)
                rect = pymupdf.Rect(spans[target]["bbox"])
                actual = {"center": (rect.x0 + rect.x1) / 2, "left": rect.x0, "right": rect.x1}[anchor]
                self.assertAlmostEqual(actual, x, delta=1)
            for clip in [(125, 50, 136, 168), (160, 135, 230, 167)]:
                self.assertEqual(original[0].get_pixmap(clip=clip).samples, translated[0].get_pixmap(clip=clip).samples)

    def test_pdf_first_line_follows_the_source_indent(self):
        source = self.root / "indent-source.pdf"
        with pymupdf.open() as pdf:
            pdf.new_page(width=300, height=300)
            pdf.save(source)
        passage = "第一段正文足够长，可以在此栏内自动换行并继续阅读。\n第二段从这里开始。"
        def block(top, text, **fields):
            return dict({"kind": "text", "bbox": [20, top, 180, top + 65], "sourceText": "x",
                         "status": "translated", "translatedText": text}, **fields)
        blocks = [block(10, passage, firstLineIndent=18), block(95, "顶格正文同样可以翻译。"),
                  block(165, "标签", sourceType="table_cell")]
        output = self.root / "translated.pdf"
        export(source, draft(source, {1: blocks}, self.root), output, "translated")
        with pymupdf.open(output) as pdf:
            spans = [line["spans"][0] for item in pdf[0].get_text("dict")["blocks"] for line in item.get("lines", [])]
        self.assertGreater(len(spans), 4)  # At least one line actually wrapped.
        for span in spans:
            first = span["text"].startswith(("第一段", "第二段"))
            self.assertAlmostEqual(span["origin"][0], 38 if first else 20, delta=0.1)

    def test_translated_page_replaces_only_drawn_text_and_keeps_artwork(self):
        native = native_blocks(DEMO, 2)
        heading = next(text for text in native if text.startswith("Rule 5"))
        paragraph = next(text for text in native if text.startswith("Any plotting library"))
        preserved = next(text for text in native if text.startswith("Rule 6"))
        reading = draft(DEMO, {2: [
            {"kind": "heading", "bbox": native[heading], "sourceText": heading, "status": "translated", "translatedText": "规则五：不要相信默认设置"},
            {"kind": "text", "bbox": native[paragraph], "sourceText": paragraph, "status": "translated",
             "translatedText": "任何绘图库或软件都带有一组默认设置。终端用户没有指定任何设置时，就会使用这些默认值。"},
            {"kind": "text", "bbox": native[preserved], "sourceText": preserved, "status": "preserved"},
        ]}, self.root)
        styles = json.loads(reading.read_text())["pages"][0]["blocks"]
        self.assertEqual([block["sourceBold"] for block in styles[:2]], [True, False])
        output = self.root / "translated.pdf"
        export(DEMO, reading, output, "translated")
        with pymupdf.open(DEMO) as original, pymupdf.open(output) as result:
            self.assertEqual(result.page_count, original.page_count)
            text = result[1].get_text()
            self.assertIn("不要相信默认设置", text.replace("\n", ""))
            self.assertIn("任何绘图库", text)
            self.assertNotIn("Trust the Defaults", text.replace("\n", " "))
            self.assertNotIn("Any plotting library", text.replace("\n", " "))
            self.assertIn("Rule 6: Use Color Effectively", text)
            self.assertEqual([info["bbox"] for info in result[1].get_image_info()],
                             [info["bbox"] for info in original[1].get_image_info()])
            self.assertEqual(result[0].get_text(), original[0].get_text())

    def test_bilingual_follows_each_selected_original_with_its_translation(self):
        source = self.root / "source.pdf"
        with pymupdf.open() as pdf:
            for number in range(1, 4):
                page = pdf.new_page()
                page.insert_text((72, 72), f"Source page {number} explains the valve.", fontsize=12)
                # Redaction removes a link over translated text (and left a stale link list behind).
                page.insert_link({"kind": pymupdf.LINK_URI, "from": pymupdf.Rect(72, 60, 200, 76), "uri": "https://example.org/"})
            pdf.save(source)
        blocks = native_blocks(source, 1)
        reading = draft(source, {number: [{"kind": "text", "bbox": next(iter(blocks.values())),
                                           "sourceText": f"Source page {number} explains the valve.",
                                           "status": "translated", "translatedText": f"第 {number} 页说明阀门。"}]
                                 for number in (1, 3)}, self.root)
        output = self.root / "bilingual.pdf"
        export(source, reading, output, "bilingual")
        with pymupdf.open(output) as result:
            texts = [page.get_text() for page in result]
            self.assertEqual([len(page.get_links()) for page in result], [1] * 5)
        self.assertEqual([bool(CHINESE.search(text)) for text in texts], [False, True, False, False, True])
        self.assertEqual([texts[index].strip() for index in (0, 2, 3)],
                         [f"Source page {number} explains the valve." for number in (1, 2, 3)])
        self.assertIn("第 3 页", texts[4])

    def test_hybrid_export_clears_bitmap_words_and_keeps_selectable_translation(self):
        source = self.root / "hybrid.pdf"
        with pymupdf.open() as pdf:
            page = pdf.new_page(width=300, height=180)
            page.insert_text((24, 50), "DISCLAIMER", fontsize=24)
            page.insert_text((24, 95), "Keep this source footer", fontsize=10)
            page.draw_rect(pymupdf.Rect(240, 20, 280, 60), fill=(.2, .7, .3), color=None)
            image = page.get_pixmap(matrix=pymupdf.Matrix(2, 2)).tobytes("png")
            page.insert_image(page.rect, stream=image)
            pdf.save(source)
        native = native_blocks(source, 1)
        text = next(text for text in native if text.startswith("DISCLAIMER"))
        reading = draft(source, {1: [dict(kind="heading", bbox=native[text], sourceText=text,
                                         translatedText="免责声明", status="translated", backgroundColor=[255, 255, 255])]}, self.root)
        metadata = json.loads(reading.read_text())["pages"][0]
        self.assertEqual(metadata.get("backgroundFillBlocks"), [metadata["blocks"][0]["id"]])
        output = self.root / "hybrid-translated.pdf"
        export(source, reading, output, "translated")
        with pymupdf.open(source) as original, pymupdf.open(output) as result:
            self.assertIn("免责声明", result[0].get_text().replace("\n", ""))
            self.assertNotIn("DISCLAIMER", result[0].get_text())
            self.assertIn("Keep this source footer", result[0].get_text())
            before, after = original[0].get_pixmap(), result[0].get_pixmap()
            # The old heading's right-hand letters are outside the short Chinese
            # title. Their pixels must be blank, not merely absent from extraction.
            self.assertEqual(after.color_count(clip=pymupdf.IRect(160, 30, 180, 51)), 1)
            for point in [(250, 30), (30, 90), (30, 10)]:
                self.assertEqual(before.pixel(*point), after.pixel(*point))

    def test_outline_translation_preserves_the_photo_and_shared_form(self):
        artwork = make_outline_pdf(self.root / "outline.pdf", photo=True, extra_font=True)
        source = self.root / "two-page-form.pdf"
        with pymupdf.open(artwork) as graphic, pymupdf.open() as pdf:
            for _ in range(2):
                page = pdf.new_page(width=graphic[0].rect.width, height=graphic[0].rect.height)
                page.show_pdf_page(page.rect, graphic, 0)
            pdf.save(source)
        blocks = outline_metadata(source)["blocks"]
        reading = draft(source, {1: blocks}, self.root)
        page = json.loads(reading.read_text())["pages"][0]
        self.assertEqual(page["backgroundBlocks"], [blocks[0]["id"]])
        output = self.root / "translated.pdf"
        export(source, reading, output, "translated")
        with pymupdf.open(source) as original, pymupdf.open(output) as result:
            self.assertEqual(result.page_count, 2)
            self.assertIn("译文", result[0].get_text())
            self.assertIn("Keep this source footer", result[0].get_text())
            self.assertNotIn("Agi Agi", result[0].get_text())
            self.assertEqual(result[1].get_pixmap().samples, original[1].get_pixmap().samples)
            before, after = original[0].get_pixmap(), result[0].get_pixmap()
            self.assertNotEqual(after.pixel(95, 31), before.pixel(95, 31))
            for point in [(100, 70), (150, 50), (260, 35)]:
                self.assertEqual(after.pixel(*point), before.pixel(*point))

    def test_vector_list_marker_stays_left_of_the_translated_body(self):
        outlined = make_outline_pdf(self.root / "outline.pdf")
        source = self.root / "vector-list.pdf"
        marker = pymupdf.Rect(13, 39, 20, 46)
        with pymupdf.open(outlined) as pdf:
            pdf[0].draw_rect(marker, fill=(0, 0, 0), color=None)
            pdf[0].insert_text((24, 90), "1 Agi Agi")
            pdf.save(source)
        block = dict(outline_metadata(source)["blocks"][0], kind="text", bbox=[12, 28, 100, 56],
                     sourceText="1 Agi Agi", status="preserved")
        numbered = dict(id="p00001-b00002", kind="text", bbox=[12, 75, 100, 94], sourceText="1 Agi Agi")
        refine_list_geometry(source, 1, {"blocks": [block, numbered]})
        self.assertEqual(block["sourceText"], "Agi Agi")
        self.assertEqual(numbered["sourceText"], "1 Agi Agi")
        self.assertAlmostEqual(block["bbox"][0], 24)

        # An existing draft can still have the parser's original, wider box.
        block.update(bbox=[12, 28, 100, 56], status="translated", translatedText="列表译文")
        reading = draft(source, {1: [block]}, self.root)
        page = json.loads(reading.read_text())["pages"][0]
        self.assertAlmostEqual(page["blocks"][0]["bbox"][0], 24)
        self.assertEqual(page["backgroundBlocks"], [block["id"]])
        output = self.root / "translated.pdf"
        export(source, reading, output, "translated")
        with pymupdf.open(source) as original, pymupdf.open(output) as result:
            text_box, = result[0].search_for("列表译文")
            self.assertGreaterEqual(text_box.x0, 24)
            self.assertEqual(result[0].get_pixmap(clip=marker).samples, original[0].get_pixmap(clip=marker).samples)

    def test_offset_glyph_metrics_still_require_matching_visible_lettering(self):
        original = make_outline_pdf(self.root / "outline.pdf", photo=True)
        source = self.root / "offset.pdf"
        with pymupdf.open(original) as pdf:
            font = next(f[0] for f in pdf[0].get_fonts() if f[2] == "Type3")
            for glyph in ("A", "g", "i"):
                program = int(pdf.xref_get_key(font, "CharProcs/" + glyph)[1].split()[0])
                metrics = pdf.xref_stream(program).split()
                for index in (2, 4):
                    metrics[index] = str(float(metrics[index]) + .08).encode()
                pdf.update_stream(program, b" ".join(metrics))
            pdf.save(source)
        block = outline_metadata(source)["blocks"][0]
        reading = draft(source, {1: [block]}, self.root)
        self.assertEqual(json.loads(reading.read_text())["pages"][0]["backgroundBlocks"], [block["id"]])
        output = self.root / "translated.pdf"
        export(source, reading, output, "translated")
        with pymupdf.open(source) as original_pdf, pymupdf.open(output) as result:
            self.assertIn("译文", result[0].get_text())
            self.assertNotIn("Agi Agi", result[0].get_text())
            art = pymupdf.Rect(235, 15, 285, 65)
            self.assertEqual(original_pdf[0].get_pixmap(clip=art).samples, result[0].get_pixmap(clip=art).samples)

    def test_unverified_artwork_stays_on_its_original_page(self):
        source = make_outline_pdf(self.root / "ambiguous.pdf", artwork=True)
        reading = draft(source, {1: outline_metadata(source)["blocks"]}, self.root)
        page = json.loads(reading.read_text())["pages"][0]
        self.assertEqual(page["backgroundBlocks"], [])
        self.assertNotIn("backgroundImage", page)
        output = self.root / "translated.pdf"
        result_event = export(source, reading, output, "translated")
        self.assertEqual(result_event["coverage"]["positionedBlocks"], 0)
        self.assertEqual(result_event["coverage"]["unplacedBlocks"], 1)
        self.assertIn("第 1 页", result_event["message"])
        with pymupdf.open(source) as original, pymupdf.open(output) as result:
            self.assertEqual(result.page_count, original.page_count)
            self.assertEqual(result[0].get_pixmap().samples, original[0].get_pixmap().samples)

    def test_flat_scan_keeps_positioned_translation_and_clears_hidden_ocr(self):
        source = self.root / "scan.pdf"
        with pymupdf.open() as pdf, pymupdf.open() as raster:
            photo = raster.new_page(width=300, height=180)
            photo.insert_text((24, 50), "Scanned paragraph", fontsize=16)
            page = pdf.new_page(width=300, height=180)
            page.insert_image(page.rect, stream=photo.get_pixmap(matrix=pymupdf.Matrix(2, 2)).tobytes("png"))
            page.insert_text((24, 50), "Scanned paragraph", fontsize=16, render_mode=3)
            pdf.save(source)
        box = [22, 30, 185, 56]
        reading = draft(source, {1: [dict(kind="text", bbox=box, sourceText="Scanned paragraph",
                                         status="translated", translatedText="扫描段落")]}, self.root)
        page = json.loads(reading.read_text())["pages"][0]
        self.assertEqual(page["backgroundFillBlocks"], [page["blocks"][0]["id"]])
        output = self.root / "translated.pdf"
        export(source, reading, output, "translated")
        with pymupdf.open(output) as result:
            self.assertIn("扫描段落", result[0].get_text().replace("\n", ""))
            self.assertNotIn("Scanned paragraph", result[0].get_text())
            self.assertEqual(result[0].get_pixmap().color_count(clip=pymupdf.IRect(125, 30, 170, 56)), 1)

    def test_multipage_export_subsets_fonts_once_globally(self):
        from unittest.mock import patch

        source = self.root / "multipage.pdf"
        with pymupdf.open() as pdf:
            for idx in range(3):
                pdf.new_page(width=300, height=200).insert_text((30, 50), f"Page {idx + 1} text", fontsize=14)
            pdf.save(source)
        pages = {}
        for idx in range(1, 4):
            boxes = native_blocks(source, idx)
            src = next(iter(boxes))
            pages[idx] = [dict(kind="text", bbox=boxes[src], sourceText=src,
                               translatedText=f"第 {idx} 页中文译文", status="translated")]
        reading = draft(source, pages, self.root)
        output = self.root / "multipage-out.pdf"
        real_subset = pymupdf.Document.subset_fonts
        calls = 0

        def counting_subset(doc, *args, **kwargs):
            nonlocal calls
            calls += 1
            return real_subset(doc, *args, **kwargs)

        with patch.object(pymupdf.Document, "subset_fonts", counting_subset):
            export(source, reading, output, "translated")
        self.assertEqual(calls, 1)
        with pymupdf.open(output) as result:
            self.assertEqual(result.page_count, 3)
            for idx in range(3):
                self.assertIn(f"第 {idx + 1} 页中文译文", result[idx].get_text().replace("\n", ""))

    def test_draft_of_another_source_is_rejected(self):
        blocks = native_blocks(DEMO, 2)
        text = next(iter(blocks))
        reading = draft(DEMO, {2: [{"kind": "text", "bbox": blocks[text], "sourceText": text, "status": "translated",
                                    "translatedText": "译文"}]}, self.root, digest="0" * 64)
        output = self.root / "translated.pdf"
        with self.assertRaisesRegex(ReadingError, "阅读稿与当前原文不匹配"):
            export(DEMO, reading, output, "translated")
        self.assertEqual(sorted(path.name for path in self.root.iterdir()), ["reading.json"])

    @unittest.skipUnless(hasattr(os, "killpg"), "POSIX process-group signal test; Windows uses stdin cancellation")
    def test_sigterm_during_a_one_page_export_writes_nothing(self):
        # The cancel used to be dispatched only after the export had resumed and saved the file.
        native = native_blocks(DEMO, 2)
        text = next(text for text in native if text.startswith("Any plotting library"))
        reading = draft(DEMO, {2: [{"kind": "text", "bbox": native[text], "sourceText": text, "status": "translated",
                                    "translatedText": "任何绘图库都带有一组默认设置。"}]}, self.root)
        output = self.root / "translated.pdf"
        request = {"protocolVersion": 1, "jobId": str(uuid.uuid4()), "attemptId": str(uuid.uuid4()), "action": "export_reading",
                   "inputPath": str(DEMO), "readingPath": str(reading), "outputPath": str(output), "kind": "translated"}
        process = subprocess.Popen([sys.executable, str(Path(reading_export.__file__).with_name("worker.py"))],
                                   stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, encoding="utf-8")
        try:
            process.stdin.write(json.dumps(request) + "\n")
            process.stdin.flush()
            self.assertEqual(json.loads(process.stdout.readline())["type"], "ready")
            os.killpg(process.pid, signal.SIGTERM)
            stdout = process.communicate(timeout=20)[0]
        finally:
            if process.poll() is None:
                os.killpg(process.pid, signal.SIGKILL)
                process.wait()
        self.assertEqual(process.returncode, 130)
        self.assertEqual(json.loads(stdout.splitlines()[-1])["stage"], "cancelled")
        self.assertFalse(output.exists())


    def test_linear_scientific_math_parser_and_vector_export(self):
        from reading_formulas import linear_math_html, parse_linear_math
        self.assertEqual(parse_linear_math("OD_{600}"), [{"text": "OD", "script": "normal"}, {"text": "600", "script": "sub"}])
        self.assertEqual(linear_math_html("OD_{600}"), "OD<sub>600</sub>")
        self.assertEqual(linear_math_html("10^{-3}"), "10<sup>-3</sup>")
        self.assertEqual(linear_math_html(r"37^{\circ}\mathrm{C}"), "37°C")
        self.assertEqual(linear_math_html(r"10\ \mu\mathrm{l}"), "10 μl")
        self.assertEqual(linear_math_html(r"\mathrm{CO}_{2}"), "CO<sub>2</sub>")
        self.assertEqual(linear_math_html(r"K_D"), "K<sub>D</sub>")
        self.assertEqual(linear_math_html(r"p < 0.05"), "p &lt; 0.05")
        # Complex 2D math must remain None so it stays raster/crop rendered.
        for complex_expr in (r"\frac{a}{b}", r"\sqrt{x+1}", r"\sum_{i=1}^n x_i", r"\hat{\beta}", r"a^{b^c}", r"\unknowncmd{x}"):
            self.assertIsNone(parse_linear_math(complex_expr), complex_expr)
            self.assertIsNone(linear_math_html(complex_expr), complex_expr)

        # Exporting a block with linear inlineMath emits searchable vector HTML (zero formula PNG images).
        source = self.root / "linear-math.pdf"
        with pymupdf.open() as doc:
            page = doc.new_page(width=420, height=200)
            page.insert_text((36, 60), "Optical density OD600 at 37 C.", fontsize=10)
            doc.save(source)
        boxes = native_blocks(source, 1)
        src = next(iter(boxes))
        reading = draft(source, {1: [{
            "kind": "text", "bbox": boxes[src], "sourceText": "Optical density $OD_{600}$ at $37^{\\circ}\\mathrm{C}$.",
            "translatedText": "在 $37^{\\circ}\\mathrm{C}$ 下测得 $OD_{600}$ 光密度。",
            "translatedTemplate": "在 [[PBM_2]] 下测得 [[PBM_1]] 光密度。",
            "inlineMath": [
                {"token": "[[PBM_1]]", "latex": "OD_{600}", "bbox": [110, 48, 140, 62]},
                {"token": "[[PBM_2]]", "latex": r"37^{\circ}\mathrm{C}", "bbox": [155, 48, 178, 62]},
            ],
            "status": "translated",
        }]}, self.root)
        output = self.root / "linear-math-out.pdf"
        export(source, reading, output, "translated")
        with pymupdf.open(output) as out:
            self.assertEqual(len(out[0].get_images(full=True)), 0)
            extracted = out[0].get_text().replace("\n", "")
            self.assertIn("OD", extracted)
            self.assertIn("600", extracted)
            self.assertIn("37°C", extracted)

    def test_block_bottom_edges_stops_before_peer_and_rule(self):
        from reading_layout import block_bottom_edges
        pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 400, 400), False)
        pix.clear_with(255)
        # Draw a dark horizontal rule at y=120 (page y=120 at scale 1.0)
        pix.set_rect(pymupdf.IRect(20, 120, 200, 122), (0, 0, 0))
        page = {
            "width": 400.0, "height": 400.0,
            "backgroundBlocks": ["b1", "b2"],
            "blocks": [
                {"id": "b1", "kind": "text", "bbox": [20, 40, 180, 70], "sourceText": "Paragraph one", "status": "translated"},
                {"id": "b2", "kind": "text", "bbox": [20, 100, 180, 114], "sourceText": "Paragraph two", "status": "translated"},
            ],
        }
        bottoms = block_bottom_edges(page, pix, {})
        self.assertIn("b1", bottoms)
        self.assertLess(bottoms["b1"], 98.0)  # Must leave inter-paragraph gap before b2 (y0=100)
        self.assertIn("b2", bottoms)
        self.assertLessEqual(bottoms["b2"], 120.5)  # Must stop before dark rule at y=120

    def test_bilingual_exports_deduplicate_nested_metadata_and_indexed_images_and_preserve_forward_links(self):
        source = self.root / "nested-images.pdf"
        with pymupdf.open() as doc:
            doc.new_page(width=300, height=300)
            doc.new_page(width=300, height=300)
            p1, p2 = doc[0], doc[1]
            p1.insert_text((24, 40), "Page one heading text.", fontsize=10)
            p2.insert_text((24, 40), "Page two body text.", fontsize=10)
            # Forward internal link on page 1 targeting page 2
            p1.insert_link({"kind": pymupdf.LINK_GOTO, "from": pymupdf.Rect(20, 25, 160, 45), "page": 1, "to": pymupdf.Point(24, 40)})
            # Insert a non-trivial image with BOTH indirect /Metadata stream AND 2-level indirect /ColorSpace -> /Indexed stream
            pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 80, 80), False)
            pix.clear_with(180)
            img_xref = p1.insert_image(pymupdf.Rect(24, 80, 160, 216), pixmap=pix)
            meta_xref = doc.get_new_xref()
            doc.update_object(meta_xref, "<</Type/Metadata/Subtype/XML>>")
            doc.update_stream(meta_xref, b"<x:xmpmeta>shared image metadata payload</x:xmpmeta>")
            doc.xref_set_key(img_xref, "Metadata", f"{meta_xref} 0 R")
            # Also add a 3-level indirect chain on page 2 (Image -> indirect ColorSpace array -> palette stream)
            idx_pix = pymupdf.Pixmap(pymupdf.csGRAY, pymupdf.IRect(0, 0, 32, 32), False)
            idx_pix.clear_with(64)
            idx_img = p2.insert_image(pymupdf.Rect(24, 80, 120, 176), pixmap=idx_pix)
            pal_xref = doc.get_new_xref()
            doc.update_object(pal_xref, "<<>>")
            doc.update_stream(pal_xref, bytes(range(256)) * 3)
            cs_xref = doc.get_new_xref()
            doc.update_object(cs_xref, f"[/Indexed /DeviceRGB 255 {pal_xref} 0 R]")
            doc.xref_set_key(idx_img, "ColorSpace", f"{cs_xref} 0 R")
            p2.insert_text((24, 240), "Indexed image page.", fontsize=9)
            doc.save(source)

        b1 = native_blocks(source, 1)
        b2 = native_blocks(source, 2)
        src1 = next(iter(b1))
        src2 = next(iter(b2))
        reading = draft(source, {
            1: [{"kind": "text", "bbox": b1[src1], "sourceText": src1, "translatedText": "第一页中文标题。", "status": "translated"}],
            2: [{"kind": "text", "bbox": b2[src2], "sourceText": src2, "translatedText": "第二页中文正文。", "status": "translated"}],
        }, self.root)

        for kind in ("bilingual_side_by_side", "bilingual"):
            out_path = self.root / f"dedup-{kind}.pdf"
            export(source, reading, out_path, kind)
            with pymupdf.open(out_path) as out:
                image_xrefs = [x for x in range(1, out.xref_length()) if out.xref_get_key(x, "Subtype") == ("name", "/Image")]
                # Both original and translated sides share the physical image objects (no duplicated pairs).
                self.assertLessEqual(len(image_xrefs), 2, f"{kind}: unexpected image xrefs {image_xrefs}")
                if kind == "bilingual_side_by_side":
                    self.assertEqual(len(out[0].get_image_info()), 2)
                    goto_links = [lnk for lnk in out[0].get_links() if lnk.get("kind") == pymupdf.LINK_GOTO]
                    self.assertGreaterEqual(len(goto_links), 2)
                    self.assertTrue(all(lnk.get("page") == 1 for lnk in goto_links))

    def test_multi_pass_compaction_preserves_distinct_identical_page_link_targets(self):
        # Two identical pages with distinct incoming link targets must not collapse destinations.
        doc = pymupdf.open()
        doc.new_page(width=200, height=200)
        doc.new_page(width=200, height=200)
        doc.new_page(width=200, height=200)
        doc[0].insert_text((20, 40), "Index page", fontsize=10)
        doc[1].insert_text((20, 40), "Identical page", fontsize=10)
        doc[2].insert_text((20, 40), "Identical page", fontsize=10)
        doc[0].insert_link({"kind": pymupdf.LINK_GOTO, "from": pymupdf.Rect(20, 60, 100, 80), "page": 1, "to": pymupdf.Point(20, 40)})
        doc[0].insert_link({"kind": pymupdf.LINK_GOTO, "from": pymupdf.Rect(20, 90, 100, 110), "page": 2, "to": pymupdf.Point(20, 40)})
        out_path = self.root / "distinct-pages.pdf"
        async def noop():
            return None
        asyncio.run(reading_export._save_compacted_pdf(doc, str(out_path), 3, noop))
        doc.close()
        with pymupdf.open(out_path) as check:
            targets = sorted(lnk["page"] for lnk in check[0].get_links() if lnk.get("kind") == pymupdf.LINK_GOTO)
            self.assertEqual(targets, [1, 2])

    def test_linear_math_mineru_space_tokenized_and_extended_symbols(self):
        from reading_formulas import linear_math_html, parse_linear_math

        self.assertEqual(linear_math_html(r"OD_{600}"), "OD<sub>600</sub>")
        self.assertEqual(linear_math_html(r"37^{\circ}\mathrm{C}"), "37°C")
        self.assertEqual(linear_math_html(r"10\ \mu\mathrm{l}"), "10 μl")
        self.assertEqual(linear_math_html(r"\tau   =   1 0 0"), "τ = 100")
        self.assertEqual(linear_math_html(r"- 0 . 5"), "-0.5")
        self.assertEqual(linear_math_html(r"K _ { i n i }"), "K<sub>ini</sub>")
        self.assertEqual(linear_math_html(r"\tau _ { c m l }   =   0 . 5   \pm   0 . 0 5"), "τ<sub>cml</sub> = 0.5 ± 0.05")
        self.assertEqual(linear_math_html(r"c _ { i j }   = \pm 1"), "c<sub>ij</sub> = ±1")
        self.assertEqual(linear_math_html(r"\left| \lambda   -   1 \right|   \leq   0 . 0 1"), "|λ - 1| ≤ 0.01")
        self.assertEqual(linear_math_html(r"C _ { i } ^ { a v g } :   =   0"), "C<sub>i</sub><sup>avg</sup> := 0")
        self.assertEqual(linear_math_html(r"\mathsf { ( T _ { A } = 2 5 ^ { \circ } C ) }"), "(T<sub>A</sub> = 25°C)")
        self.assertEqual(linear_math_html(r"\mathsf { P a d 2 } { \to } \mathsf { V _ { 0 } } ."), "Pad2 → V<sub>0</sub>.")
        self.assertEqual(linear_math_html(r"\langle S \rangle ( T )"), "⟨S⟩(T)")
        self.assertEqual(linear_math_html(r"e.g. $\Theta _ { i } { = } 1$"), "e.g. Θ<sub>i</sub> = 1")
        self.assertEqual(linear_math_html(r"$a = 1$ and $b = 2$"), "a = 1 and b = 2")
        self.assertEqual(linear_math_html(r"\scriptstyle \partial V _ { \mathsf { d d } }"), "∂V<sub>dd</sub>")
        self.assertIsNone(parse_linear_math(r"\frac{a}{b}"))

    def test_cjk_body_uses_airy_145x_leading_and_steps_down_at_full_size_before_shrinking(self):
        from reading_background import explicit_font_weight

        self.assertIs(explicit_font_weight("CILMOA+CaeciliaLTStd-Roman"), False)
        self.assertIs(explicit_font_weight("CILNBB+CaeciliaLTStd-Bold"), True)
        self.assertIs(explicit_font_weight("TimesNewRomanPS-BdMT"), True)
        self.assertIs(explicit_font_weight("TimesNewRomanPS-BoldMT"), True)
        self.assertIs(explicit_font_weight("Times-Roman"), False)
        self.assertIsNone(explicit_font_weight("TimesNewRomanPSMT"))
        self.assertIsNone(explicit_font_weight("AGFCJN+AdvP41461E"))

        # COP2-sized 2-column box (233 x 300 pt) at 7.5 pt should get ~10.88 pt baseline pitch (1.45x).
        source = self.root / "cop2-like.pdf"
        with pymupdf.open() as pdf:
            page = pdf.new_page(width=350, height=400)
            for row in range(28):
                page.insert_text((50, 40 + row * 10.46), "average sequencing depth was x 300-500 and mapping rate", fontsize=7.5)
            pdf.save(source)
        zh_text = ("平均测序深度为300至500倍，COP16和COP2与PAO1基因组的总比对率分别为96.65%和89.24%。" * 6)
        reading = draft(source, {1: [{
            "kind": "text", "bbox": [50, 32, 283, 333], "sourceText": "average sequencing depth " * 25,
            "status": "translated", "translatedText": zh_text, "sourceBold": True,  # stale v0.8.0 bold must be ignored
        }]}, self.root)
        output = self.root / "cop2-like-out.pdf"
        export(source, reading, output, "translated")
        with pymupdf.open(output) as pdf:
            lines = [ln for b in pdf[0].get_text("dict")["blocks"] if b["type"] == 0 for ln in b["lines"]
                     if any(CHINESE.search(s["text"]) for s in ln["spans"])]
            ys = sorted(ln["spans"][0]["origin"][1] for ln in lines)
            sizes = [ln["spans"][0]["size"] for ln in lines]
            deltas = [b - a for a, b in zip(ys, ys[1:]) if b - a > 1.0]
            self.assertGreaterEqual(len(deltas), 4)
            self.assertAlmostEqual(sizes[0], 7.5, delta=0.05)
            self.assertGreaterEqual(min(deltas), 10.6)
            # Stale sourceBold on long prose must not emit synthetic 2 Tr emboldening.
            raw = b"".join(pdf.xref_stream(x) or b"" for x in pdf[0].get_contents())
            for x in pdf[0].get_xobjects():
                raw += pdf.xref_stream(x[0]) or b""
            self.assertEqual(raw.count(b"2 Tr"), 0)

        # Tighter box where 1.45x overflows slightly must step down to 1.34x/1.18x at full 7.5 pt instead of shrinking.
        archive = pymupdf.Archive()
        tight_tiers = [
            reading_export._css({}, 7.5, [255, 255, 255], 0, None, line_height=1.45, paragraph_gap=0.20),
            reading_export._css({}, 7.5, [255, 255, 255], 0, None, line_height=1.34, paragraph_gap=0.12),
            reading_export._css({}, 7.5, [255, 255, 255], 0, None, line_height=1.18, paragraph_gap=0.02),
        ]
        # Tighter box (84 pt) where Tier 1 (1.45x) genuinely overflows must step down at full 7.5 pt instead of shrinking.
        sample_body = "平均测序深度分析显示该菌株具有显著的基因表达差异。" * 7
        tight_box = pymupdf.Rect(0, 0, 180, 84)
        tier1_fit = pymupdf.Story(sample_body, user_css=tight_tiers[0], archive=archive).fit_scale(tight_box, scale_min=1)
        self.assertGreater(tier1_fit.parameter, 1.001)
        _, scale = reading_export._fit_story(sample_body, archive, tight_box, tight_tiers)
        self.assertAlmostEqual(scale, 1.0, places=3)


if __name__ == "__main__":
    unittest.main()

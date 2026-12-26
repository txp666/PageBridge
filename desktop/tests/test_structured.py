import copy
import base64
import json
from pathlib import Path
import sys
import subprocess
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import pymupdf
from pagebridge.core import AppError, DocumentStore, atomic_json, sha256
from pagebridge import structured


class StructuredReadingTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.source = self.root / "original.pdf"
        with pymupdf.open() as pdf:
            for i in range(3):
                pdf.new_page().insert_text((30, 40), f"Source page {i + 1}: 10 mV")
            field = pymupdf.Widget(); field.field_name = "original-field"; field.field_type = pymupdf.PDF_WIDGET_TYPE_TEXT
            field.rect = pymupdf.Rect(30, 60, 120, 90); field.field_value = "kept"
            pdf[0].add_widget(field)
            pdf.save(self.source)
        self.store = DocumentStore(self.root / "library")
        self.doc = self.store.import_pdf(self.source)

    def tearDown(self):
        self.temporary.cleanup()

    def prepare(self, partial=False):
        attempt, directory = self.store.new_attempt(self.doc["id"])
        output = directory / "result"; output.mkdir()
        artifact = dict(schemaVersion=1, artifactType=structured.ARTIFACT_TYPE, sourceSHA256=self.doc["input_sha256"], pageCount=3,
                        sourceLanguage="en", targetLanguage="zh", selectedPages=[2], status="partial" if partial else "completed",
                        pages=[dict(pageNumber=2, width=595, height=842, blocks=[
                            dict(id="p2-b1", kind="text", sourceText="Source page 2: 10 mV", translatedText="第 2 页：10 mV", status="translated", bbox=[25, 20, 200, 60]),
                            dict(id="p2-b2", kind="table", sourceText="MIN TYP MAX", translatedText=None if partial else "最小 典型 最大", status="source_fallback" if partial else "translated", bbox=[30, 60, 200, 120])])])
        atomic_json(output / "reading.json", artifact)
        manifest = dict(protocolVersion=1, jobId="job-1", attemptId=attempt, artifactType=structured.ARTIFACT_TYPE,
                        sourceSHA256=self.doc["input_sha256"], sourcePages=3, readingSHA256=sha256(output / "reading.json"))
        atomic_json(output / "manifest.json", manifest)
        event = dict(type="result", jobId="job-1", attemptId=attempt, artifactType=structured.ARTIFACT_TYPE,
                     readingPath=str(output / "reading.json"), manifestPath=str(output / "manifest.json"), readingSHA256=manifest["readingSHA256"])
        return attempt, event, artifact

    def save_modified(self, event, artifact):
        atomic_json(event["readingPath"], artifact)
        event["readingSHA256"] = sha256(event["readingPath"])
        manifest = json.loads(Path(event["manifestPath"]).read_text()); manifest["readingSHA256"] = event["readingSHA256"]
        atomic_json(event["manifestPath"], manifest)

    def test_partial_commit_restart_and_original_widgets_preserved(self):
        original_hash = sha256(self.doc["input_path"])
        attempt, event, _ = self.prepare(partial=True)
        result = self.store.commit_result(self.doc["id"], attempt, event)
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["reading_failed_blocks"], 1)
        self.assertEqual(sha256(self.doc["input_path"]), original_hash)
        with pymupdf.open(self.doc["input_path"]) as pdf:
            self.assertEqual(next(pdf[0].widgets()).field_value, "kept")
        restored = DocumentStore(self.store.root)
        page = structured.page_result(restored, dict(document_id=self.doc["id"], page=1))
        self.assertEqual(page["blocks"][0]["translatedText"], "第 2 页：10 mV")
        self.assertEqual(page["blocks"][1]["status"], "source_fallback")
        self.assertEqual(structured.page_result(restored, dict(document_id=self.doc["id"], page=0))["page_status"], "not_selected")

    def test_failed_retry_keeps_previous_reading(self):
        attempt, event, _ = self.prepare()
        result = self.store.commit_result(self.doc["id"], attempt, event)
        old_path = result["reading_path"]
        self.store.new_attempt(self.doc["id"])
        self.store.finish_failure(self.doc["id"], "Cancelled", cancelled=True)
        self.assertEqual(self.store.get(self.doc["id"])["reading_path"], old_path)
        self.assertTrue(Path(old_path).exists())
        attempt, event, _ = self.prepare()

        def fail_library_save(path, value):
            if Path(path) == self.store.path:
                raise OSError("disk full")
            return atomic_json(path, value)

        with mock.patch("pagebridge.core.atomic_json", side_effect=fail_library_save):
            with self.assertRaises(OSError):
                self.store.commit_result(self.doc["id"], attempt, event)
        self.assertEqual(self.store.get(self.doc["id"])["reading_path"], old_path)
        self.assertFalse((self.store.root / "documents" / self.doc["id"] / "results" / attempt).exists())

    def test_source_font_size_is_response_only_and_preserves_committed_artifact(self):
        attempt, event, artifact = self.prepare()
        result = self.store.commit_result(self.doc["id"], attempt, event)
        before = Path(result["reading_path"]).read_bytes()
        source_before = sha256(self.doc["input_path"])
        page = structured.page_result(self.store, dict(document_id=self.doc["id"], page=1))
        self.assertAlmostEqual(page["blocks"][0]["sourceFontSize"], 11)
        self.assertNotIn("sourceFontSize", page["blocks"][1])
        self.assertEqual(Path(result["reading_path"]).read_bytes(), before)
        self.assertEqual(sha256(self.doc["input_path"]), source_before)
        self.assertNotIn("sourceFontSize", artifact["pages"][0]["blocks"][0])

    def test_source_font_size_uses_region_and_character_weighted_median(self):
        with pymupdf.open() as pdf:
            page = pdf.new_page()
            page.insert_text((50, 80), "Large", fontsize=48)
            page.insert_text((50, 140), "body text has many more characters", fontsize=12)
            page.insert_text((50, 210), "Annual losses", fontsize=8)
            blocks = [dict(kind="heading", bbox=[40, 20, 580, 96]),
                      dict(kind="text", bbox=[40, 20, 580, 160]),
                      dict(kind="text", sourceType="table_cell", bbox=[40, 190, 250, 220]),
                      dict(kind="text", bbox=None), dict(kind="figure", bbox=[40, 20, 580, 160]),
                      dict(kind="text", bbox=[40, 300, 580, 340], sourceFontSize=99)]
            structured._add_source_font_sizes(page, blocks)
            self.assertEqual([b.get("sourceFontSize") for b in blocks], [48, 12, 8, None, None, None])
            page.set_rotation(90)
            structured._add_source_font_sizes(page, blocks)
            self.assertTrue(all("sourceFontSize" not in b for b in blocks))

    def test_source_font_size_matches_cropped_page_coordinates_and_scan_fallback(self):
        with pymupdf.open() as pdf:
            page = pdf.new_page()
            page.insert_text((100, 140), "Cropped source", fontsize=18)
            page.set_cropbox(pymupdf.Rect(50, 50, 550, 700))
            blocks = [dict(kind="text", bbox=[40, 60, 260, 130])]
            structured._add_source_font_sizes(page, blocks)
            self.assertEqual(blocks[0]["sourceFontSize"], 18)
            blank = pdf.new_page()
            structured._add_source_font_sizes(blank, blocks)
            self.assertNotIn("sourceFontSize", blocks[0])

    def test_failed_page_is_committed_without_hiding_other_pages(self):
        attempt, event, artifact = self.prepare(partial=True)
        artifact["selectedPages"] = [1, 2]
        artifact["pages"].insert(0, dict(pageNumber=1, width=595, height=842, status="source_fallback", error="本页解析未完成。", blocks=[]))
        self.save_modified(event, artifact)
        self.store.commit_result(self.doc["id"], attempt, event)
        first = structured.page_result(self.store, dict(document_id=self.doc["id"], page=0))
        self.assertEqual(first["page_status"], "source_fallback")
        self.assertEqual(len(structured.page_result(self.store, dict(document_id=self.doc["id"], page=1))["blocks"]), 2)

    def test_native_background_survives_commit_restart_without_restoring_old_paths(self):
        attempt, event, artifact = self.prepare()
        with pymupdf.open(self.doc["input_path"]) as pdf:
            png = pdf[1].get_pixmap(matrix=pymupdf.Matrix(.2, .2)).tobytes("png")
        page = artifact["pages"][0]
        page["blocks"][0]["backgroundColor"] = [255, 255, 255]
        page.update(backgroundImage=base64.b64encode(png).decode(), backgroundBlocks=["p2-b1"], backgroundFillBlocks=["p2-b1"],
                    layoutRightEdges={"p2-b1": 260},
                    decorations=[{"unused": "old paths must not be repainted over the clean background"}])
        self.save_modified(event, artifact)
        self.store.commit_result(self.doc["id"], attempt, event)
        reopened = DocumentStore(self.store.root)
        result = structured.page_result(reopened, dict(document_id=self.doc["id"], page=1))
        self.assertEqual(Path(result["backgroundImage"]).read_bytes(), png)
        self.assertTrue(Path(result["backgroundImage"]).is_relative_to(reopened.root / "preview-cache"))
        self.assertEqual(result["backgroundBlocks"], ["p2-b1"])
        self.assertEqual(result["layoutRightEdges"], {"p2-b1": 260})
        self.assertEqual(result["blocks"][0]["bbox"], page["blocks"][0]["bbox"])
        self.assertEqual(structured.committed_artifact(reopened, self.doc["id"])[1]["pages"][0]["backgroundFillBlocks"], ["p2-b1"])
        self.assertIsNone(result["decorationsImage"])
        self.assertIsNone(result["decorations_error"])
        self.assertEqual(sha256(self.source), sha256(self.doc["input_path"]))

    def test_separate_background_is_committed_and_verified_when_read(self):
        attempt, event, artifact = self.prepare()
        with pymupdf.open(self.doc["input_path"]) as pdf:
            png = pdf[1].get_pixmap(matrix=pymupdf.Matrix(.2, .2)).tobytes("png")
        staged = Path(event["readingPath"]).with_name("background-2.png")
        staged.write_bytes(png)
        artifact["pages"][0].update(backgroundSHA256=sha256(staged), backgroundBlocks=["p2-b1"])
        self.save_modified(event, artifact)
        staged.unlink()
        with self.assertRaises(AppError):
            self.store.commit_result(self.doc["id"], attempt, event)
        self.assertIsNone(self.store.get(self.doc["id"]).get("reading_path"))

        staged.write_bytes(png)
        committed = self.store.commit_result(self.doc["id"], attempt, event)
        reopened = DocumentStore(self.store.root)
        request = dict(document_id=self.doc["id"], page=1)
        background = Path(committed["reading_path"]).with_name(staged.name)
        self.assertEqual(structured.page_result(reopened, request)["backgroundImage"], str(background))
        self.assertEqual(background.read_bytes(), png)
        background.write_bytes(png + b"changed")
        with self.assertRaises(AppError):
            structured.page_result(reopened, request)

    def test_background_rejects_invalid_images_and_unknown_block_references(self):
        attempt, event, artifact = self.prepare()
        with pymupdf.open(self.doc["input_path"]) as pdf:
            png = pdf[1].get_pixmap(matrix=pymupdf.Matrix(.1, .1)).tobytes("png")
        for encoded, ids in [(base64.b64encode(b'not a PNG' * 10).decode(), ["p2-b1"]),
                             (base64.b64encode(png).decode(), ["unknown"]),
                             (base64.b64encode(png).decode(), ["p2-b1", "p2-b1"])]:
            with self.subTest(ids=ids):
                artifact["pages"][0].update(backgroundImage=encoded, backgroundBlocks=ids)
                self.save_modified(event, artifact)
                with self.assertRaises(AppError):
                    self.store.commit_result(self.doc["id"], attempt, event)

    def test_background_fills_require_positioned_blocks_and_valid_paper_color(self):
        attempt, event, artifact = self.prepare()
        with pymupdf.open(self.doc["input_path"]) as pdf:
            png = pdf[1].get_pixmap(matrix=pymupdf.Matrix(.1, .1)).tobytes("png")
        page = artifact["pages"][0]
        page.update(backgroundImage=base64.b64encode(png).decode(), backgroundBlocks=["p2-b1"])
        for ids, color in [(["unknown"], [255, 255, 255]), (["p2-b2"], [255, 255, 255]),
                           (["p2-b1", "p2-b1"], [255, 255, 255]), (["p2-b1"], None),
                           (["p2-b1"], [255, -1, 255]), (["p2-b1"], [255, True, 255])]:
            with self.subTest(ids=ids, color=color):
                page["backgroundFillBlocks"] = ids
                page["blocks"][0]["backgroundColor"] = color
                self.save_modified(event, artifact)
                with self.assertRaises(AppError):
                    self.store.commit_result(self.doc["id"], attempt, event)

    def test_parser_code_kind_preserved(self):
        attempt, event, artifact = self.prepare()
        code = '{"greeting": "hello", "items": [1, 2]}\n'
        artifact["pages"][0]["blocks"] = [dict(id="p2-code", kind="code", sourceText=code,
                                              status="preserved", bbox=[25, 20, 200, 60])]
        self.save_modified(event, artifact)
        self.store.commit_result(self.doc["id"], attempt, event)
        page = structured.page_result(self.store, dict(document_id=self.doc["id"], page=1))
        self.assertEqual(page["blocks"][0]["kind"], "code")
        self.assertEqual(page["blocks"][0]["status"], "preserved")
        self.assertEqual(page["blocks"][0]["sourceText"], code)
        self.assertNotIn("translatedText", page["blocks"][0])

    def test_page_response_keeps_background_color_and_unpositioned_text(self):
        attempt, event, artifact = self.prepare()
        artifact["pages"][0]["blocks"][0]["backgroundColor"] = [245, 240, 225]
        artifact["pages"][0]["blocks"][0].update(inlineMath=[dict(token="[[PBM_test_0001]]", latex="x^2", bbox=[40, 20, 55, 30])],
                                                 sourceTemplate="Source [[PBM_test_0001]]", translatedTemplate="译文 [[PBM_test_0001]]")
        artifact["pages"][0]["blocks"][1].pop("bbox")
        self.save_modified(event, artifact)
        self.store.commit_result(self.doc["id"], attempt, event)
        page = structured.page_result(self.store, dict(document_id=self.doc["id"], page=1))
        self.assertEqual((page["width"], page["height"]), (595, 842))
        self.assertEqual(page["blocks"][0]["backgroundColor"], [245, 240, 225])
        self.assertEqual(page["blocks"][0]["inlineMath"][0]["latex"], "x^2")
        self.assertEqual(page["blocks"][0]["translatedTemplate"], "译文 [[PBM_test_0001]]")
        self.assertNotIn("bbox", page["blocks"][1])
        self.assertEqual(page["blocks"][1]["translatedText"], "最小 典型 最大")
        untranslated = structured.page_result(self.store, dict(document_id=self.doc["id"], page=2))
        self.assertEqual(untranslated["page_status"], "not_selected")
        self.assertEqual((untranslated["width"], untranslated["height"]), (595, 842))
        self.assertEqual(untranslated["decorations"], [])
        self.assertIsNone(untranslated["decorationsImage"])

    def test_stroke_restore_uses_original_pixels_without_rectangle_fill(self):
        source = self.root / "border.pdf"
        with pymupdf.open(self.source) as pdf:
            pdf[1].draw_rect(pymupdf.Rect(20, 20, 200, 100), color=(1, 0, 0), width=.6)
            pdf.save(source)
        self.doc = self.store.import_pdf(source)
        attempt, event, artifact = self.prepare()
        decoration = dict(commands=[dict(op="M", points=[20, 20]), dict(op="L", points=[200, 20]),
                                    dict(op="L", points=[200, 100]), dict(op="L", points=[20, 100]), dict(op="Z", points=[])],
                          width=.6, dash=[], dashPhase=0, lineCap=0, lineJoin=0, color=[0, 0, 255], opacity=.5)
        artifact["pages"][0]["decorations"] = [decoration]
        self.save_modified(event, artifact); self.store.commit_result(self.doc["id"], attempt, event)
        result = structured.page_result(self.store, dict(document_id=self.doc["id"], page=1))
        self.assertIsNone(result["decorations_error"])
        self.assertEqual(result["decorations"], [decoration])
        self.assertTrue(Path(result["decorationsImage"]).is_relative_to(self.store.root / "preview-cache"))
        image = pymupdf.Pixmap(result["decorationsImage"])
        self.assertEqual(image.n, 4)
        scale = 2400 / 842
        # Only the stroke is restored; its metadata color/opacity cannot replace
        # the source's red pixels or repaint the rectangle interior.
        red = image.pixel(round(20 * scale), round(60 * scale))
        self.assertGreater(red[0], 240); self.assertLess(red[1], 50); self.assertGreater(red[3], 240)
        self.assertEqual(image.pixel(round(80 * scale), round(80 * scale))[3], 0)
        self.assertEqual(structured.page_result(self.store, dict(document_id=self.doc["id"], page=1))["decorationsImage"], result["decorationsImage"])

    def test_stroke_restore_cache_tracks_artifact_and_bad_paths_are_local(self):
        def commit(commands):
            attempt, event, artifact = self.prepare()
            artifact["pages"][0]["decorations"] = [dict(commands=commands, width=.4, dash=[], dashPhase=0, lineCap=0, lineJoin=0, color=[0, 0, 0], opacity=1)]
            self.save_modified(event, artifact); self.store.commit_result(self.doc["id"], attempt, event)
            return structured.page_result(self.store, dict(document_id=self.doc["id"], page=1))
        first = commit([dict(op="M", points=[10, 20]), dict(op="L", points=[100, 20])])
        second = commit([dict(op="M", points=[10, 21]), dict(op="L", points=[100, 21])])
        self.assertNotEqual(first["decorationsImage"], second["decorationsImage"])
        malformed = commit([dict(op="C", points=[1, 2])])
        self.assertIsNone(malformed["decorationsImage"])
        self.assertIn("边框", malformed["decorations_error"])
        self.assertEqual(malformed["blocks"][0]["translatedText"], "第 2 页：10 mV")

    def test_fill_boundaries_restore_only_the_original_border_band(self):
        source = self.root / "filled-border.pdf"
        with pymupdf.open(self.source) as pdf:
            pdf[1].draw_rect(pymupdf.Rect(20, 20, 200, 100), color=None, fill=(0, .2, 1))
            pdf[1].draw_rect(pymupdf.Rect(20.775, 20.775, 199.225, 99.225), color=None, fill=(1, 1, 1))
            pdf.save(source)
        self.doc = self.store.import_pdf(source)
        attempt, event, artifact = self.prepare()
        boundaries = []
        for left, top, right, bottom in [(20, 20, 200, 100), (20.775, 20.775, 199.225, 99.225)]:
            boundaries.append(dict(kind="fill_boundary", width=0, dash=[], dashPhase=0, lineCap=0, lineJoin=0, color=[0, 51, 255], opacity=1,
                                   commands=[dict(op="M", points=[left, top]), dict(op="L", points=[right, top]),
                                             dict(op="L", points=[right, bottom]), dict(op="L", points=[left, bottom]), dict(op="Z", points=[])]))
        artifact["pages"][0]["decorations"] = boundaries
        self.save_modified(event, artifact); self.store.commit_result(self.doc["id"], attempt, event)
        result = structured.page_result(self.store, dict(document_id=self.doc["id"], page=1))
        self.assertIsNone(result["decorations_error"])
        image = pymupdf.Pixmap(result["decorationsImage"]); scale = 2400 / 842
        border = image.pixel(round(20.4 * scale), round(65 * scale))
        self.assertGreater(border[2], 240); self.assertGreater(border[3], 240)
        self.assertEqual(image.pixel(round(80 * scale), round(80 * scale))[3], 0)
        self.assertEqual(image.pixel(round(10 * scale), round(65 * scale))[3], 0)

    def test_moved_inline_math_excludes_old_strokes_but_keeps_failed_and_display_math(self):
        source = self.root / "fraction-lines.pdf"
        with pymupdf.open(self.source) as pdf:
            pdf[1].draw_line(pymupdf.Point(40, 45), pymupdf.Point(80, 45), color=(0, 0, 0), width=.7)
            pdf[1].draw_line(pymupdf.Point(120, 45), pymupdf.Point(160, 45), color=(0, 0, 0), width=.7)
            pdf.save(source)
        self.doc = self.store.import_pdf(source)
        for status in ("translated", "source_fallback"):
            with self.subTest(status=status):
                attempt, event, artifact = self.prepare(partial=status == "source_fallback")
                page = artifact["pages"][0]
                page["blocks"][0].update(status=status, inlineMath=[dict(token="[[M1]]", latex="a/b", bbox=[38, 35, 82, 48])])
                page["blocks"][1].update(kind="formula", status="preserved", bbox=[115, 30, 165, 55])
                page["decorations"] = [dict(commands=[dict(op="M", points=[left, 45]), dict(op="L", points=[right, 45])],
                                            width=.7, dash=[], dashPhase=0, lineCap=0, lineJoin=0, color=[0, 0, 0], opacity=1)
                                       for left, right in [(40, 80), (120, 160)]]
                self.save_modified(event, artifact); self.store.commit_result(self.doc["id"], attempt, event)
                result = structured.page_result(self.store, dict(document_id=self.doc["id"], page=1))
                self.assertIsNone(result["decorations_error"])
                image = pymupdf.Pixmap(result["decorationsImage"]); scale = 2400 / 842
                inline_alpha = image.pixel(round(60 * scale), round(45 * scale))[3]
                self.assertEqual(inline_alpha, 0 if status == "translated" else 255)
                self.assertGreater(image.pixel(round(140 * scale), round(45 * scale))[3], 240)

    def test_dense_decoration_page_batches_pdf_stream_updates(self):
        attempt, event, artifact = self.prepare()
        artifact["pages"][0]["decorations"] = [
            dict(commands=[dict(op="M", points=[20, 20 + index]), dict(op="L", points=[200, 20 + index])],
                 width=.4 if index % 2 else 1, dash=[2, 1] if index % 3 else [], dashPhase=0,
                 lineCap=index % 3, lineJoin=index % 3, color=[0, 0, 0], opacity=1)
            for index in range(250)]
        self.save_modified(event, artifact); self.store.commit_result(self.doc["id"], attempt, event)
        # Some PyMuPDF builds expose a different public Shape alias from the
        # class returned by Page.new_shape(); instrument the actual class.
        with pymupdf.open() as probe:
            shape_type = type(probe.new_page().new_shape())
        original = shape_type.commit; commits = []
        def tracked(shape, *args, **kwargs):
            commits.append(1)
            return original(shape, *args, **kwargs)
        with mock.patch.object(shape_type, "commit", tracked):
            result = structured.page_result(self.store, dict(document_id=self.doc["id"], page=1))
        self.assertIsNone(result["decorations_error"])
        self.assertTrue(Path(result["decorationsImage"]).exists())
        # Cost must depend on logical rendering stages, not the path count.
        self.assertGreater(len(commits), 0)
        self.assertLessEqual(len(commits), 3)

    def test_decoration_pixels_align_with_nonzero_origin_and_rotation(self):
        # The first geometry reproduces a published report whose displayed page
        # starts at (18, 18). At the preview scale it produces a one-pixel width
        # difference if the original and mask are rounded in different frames.
        for name, rotation, crop in [("offset", 0, None), ("offset-rotated", 90, None),
                                     ("cropped-rotated", 270, pymupdf.Rect(30, 40, 580, 730))]:
            with self.subTest(name=name):
                source = self.root / (name + ".pdf")
                with pymupdf.open() as pdf:
                    for _ in range(3):
                        pdf.new_page(width=630, height=810)
                    original = pdf[1]
                    original.draw_line((80, 120), (260, 120), color=(1, 0, 0), width=2)
                    original.draw_line((120, 170), (170, 170), color=(0, 0, 0), width=2)
                    if crop is None:
                        pdf.xref_set_key(original.xref, "MediaBox", "[18 18 612 792]")
                        pdf.xref_set_key(original.xref, "CropBox", "[0 0 630 810]")
                    else:
                        original.set_cropbox(crop)
                    original = pdf.reload_page(original)
                    original.set_rotation(rotation)
                    pdf.save(source)
                self.doc = self.store.import_pdf(source)
                original_hash = sha256(self.doc["input_path"])
                attempt, event, artifact = self.prepare()
                page = artifact["pages"][0]
                with pymupdf.open(source) as pdf:
                    original = pdf[1]
                    rect, rotation_matrix = original.rect, original.rotation_matrix
                    origin = rect.tl
                    drawings = original.get_drawings()
                    native_lines = [(item[1] * rotation_matrix, item[2] * rotation_matrix)
                                    for drawing in drawings[:2] for item in drawing["items"] if item[0] == "l"]
                    formula_box = (drawings[1]["rect"] * rotation_matrix) + (-4, -4, 4, 4)
                    formula_box += (-origin.x, -origin.y, -origin.x, -origin.y)
                    page.update(width=rect.width, height=rect.height, decorationsCoordinateSpace="page",
                                decorations=[dict(commands=[dict(op="M", points=list(start - origin)), dict(op="L", points=list(end - origin))],
                                                  width=2, dash=[], dashPhase=0, lineCap=0, lineJoin=0, color=[0, 0, 0], opacity=1)
                                             for start, end in native_lines])
                    page["blocks"][0].update(bbox=list(formula_box), inlineMath=[dict(token="[[M1]]", latex="a/b", bbox=list(formula_box))])
                    scale = min(1800 / rect.width, 2400 / rect.height)
                    matrix = pymupdf.Matrix(scale, scale)
                    raster = original.get_pixmap(matrix=matrix, colorspace=pymupdf.csRGB, alpha=False)
                self.save_modified(event, artifact)
                self.store.commit_result(self.doc["id"], attempt, event)
                restored = DocumentStore(self.store.root)
                result = structured.page_result(restored, dict(document_id=self.doc["id"], page=1))
                self.assertIsNone(result["decorations_error"])
                image = pymupdf.Pixmap(result["decorationsImage"])
                self.assertEqual((image.width, image.height), (raster.width, raster.height))
                for index, (start, end) in enumerate(native_lines):
                    point = ((start + end) / 2) * matrix - pymupdf.Point(raster.x, raster.y)
                    pixel = image.pixel(round(point.x), round(point.y))
                    if index == 0:
                        self.assertGreater(pixel[0], 240)
                        self.assertLess(pixel[1], 30)
                        self.assertGreater(pixel[3], 240)
                    else:
                        self.assertEqual(pixel[3], 0, "Moved inline formula must not leave its native fraction bar")
                self.assertEqual(sha256(self.doc["input_path"]), original_hash)

    def test_page_geometry_matches_original_raster_for_rotated_crop(self):
        rotated = self.root / "rotated-crop.pdf"
        with pymupdf.open() as pdf:
            for _ in range(3):
                pdf.new_page(width=320, height=240).insert_text((40, 50), "Source")
            pdf[0].set_cropbox(pymupdf.Rect(20, 10, 300, 230))
            pdf[0].set_rotation(90)
            pdf.save(rotated)
        self.doc = self.store.import_pdf(rotated)
        attempt, event, artifact = self.prepare()
        artifact["pages"][0].update(width=320, height=240)
        self.save_modified(event, artifact)
        self.store.commit_result(self.doc["id"], attempt, event)
        page = structured.page_result(self.store, dict(document_id=self.doc["id"], page=0))
        self.assertEqual((page["width"], page["height"]), (220, 280))
        self.assertEqual(page["page_status"], "not_selected")
        bridge = Path(__file__).resolve().parents[1] / "bridge.py"
        request = dict(action="render", dataRoot=str(self.store.root), document_id=self.doc["id"], page=0, width=660)
        result = subprocess.run([sys.executable, "-B", str(bridge)], input=(json.dumps(request) + "\n").encode(), capture_output=True, timeout=15)
        response = json.loads(result.stdout)
        self.assertTrue(response["ok"], response)
        raster = pymupdf.Pixmap(response["result"]["path"])
        self.assertEqual((raster.width, raster.height), (page["width"] * 3, page["height"] * 3))
        # A selected page uses the same source geometry, regardless of the
        # original file's different page sizes or the selected page number.
        translated = structured.page_result(self.store, dict(document_id=self.doc["id"], page=1))
        self.assertEqual((translated["width"], translated["height"]), (320, 240))

    def test_task_identity_source_hash_and_output_path_checked(self):
        attempt, event, _ = self.prepare()
        for changes in ({"attemptId": "stale"}, {"readingPath": str(self.source)}, {"readingSHA256": "0" * 64}):
            with self.subTest(changes=changes), self.assertRaises(AppError):
                self.store.commit_result(self.doc["id"], attempt, dict(event, **changes))
        Path(self.doc["input_path"]).write_bytes(b"modified")
        with self.assertRaisesRegex(AppError, "原文"):
            self.store.commit_result(self.doc["id"], attempt, event)

    def test_structural_validation_rejects_wrong_pages_and_duplicate_ids(self):
        attempt, event, artifact = self.prepare()
        for change in (lambda d: d.update(selectedPages=[3]),
                       lambda d: d["pages"][0]["blocks"][1].update(id="p2-b1"),
                       lambda d: d["pages"][0]["blocks"][0].update(bbox=[0, 0, float("nan"), 10])):
            candidate = copy.deepcopy(artifact); change(candidate)
            # allow_nan only for this deliberately malformed protocol fixture.
            Path(event["readingPath"]).write_text(json.dumps(candidate))
            with self.assertRaises(AppError):
                structured.read_artifact(event["readingPath"], self.doc)

    def test_committed_artifact_cache_and_optional_decorations_omission(self):
        structured._ARTIFACT_CACHE.clear()
        self.addCleanup(structured._ARTIFACT_CACHE.clear)
        attempt, event, artifact = self.prepare()
        decoration = dict(commands=[dict(op="M", points=[20, 20]), dict(op="L", points=[100, 20])],
                          width=.6, dash=[], dashPhase=0, lineCap=0, lineJoin=0, color=[0, 0, 0], opacity=1)
        artifact["pages"][0]["decorations"] = [decoration]
        self.save_modified(event, artifact)
        self.store.commit_result(self.doc["id"], attempt, event)
        real_read = structured.read_artifact
        calls = 0

        def counting_read(path, doc):
            nonlocal calls
            calls += 1
            return real_read(path, doc)

        with mock.patch.object(structured, "read_artifact", side_effect=counting_read):
            first = structured.page_result(self.store, dict(document_id=self.doc["id"], page=1, include_decorations=False))
            second = structured.page_result(self.store, dict(document_id=self.doc["id"], page=1, include_decorations=False))
        self.assertEqual(calls, 1)
        self.assertEqual(first["decorations"], [])
        self.assertEqual(second["decorations"], [])
        self.assertIsNotNone(first["decorationsImage"])

    def test_update_reading_block_edits_plain_and_inline_math_and_preserves_backgrounds(self):
        attempt, event, artifact = self.prepare(partial=True)
        with pymupdf.open(self.doc["input_path"]) as pdf:
            png = pdf[1].get_pixmap(matrix=pymupdf.Matrix(.2, .2)).tobytes("png")
        staged_bg = Path(event["readingPath"]).with_name("background-2.png")
        staged_bg.write_bytes(png)
        token = "[[PBM_test_0001]]"
        artifact["pages"][0].update(backgroundSHA256=sha256(staged_bg), backgroundBlocks=["p2-b1"])
        artifact["pages"][0]["blocks"][0].update(
            inlineMath=[dict(token=token, latex="x^2", bbox=[40, 20, 55, 30])],
            sourceTemplate=f"Source {token}", translatedTemplate=f"译文 {token}",
        )
        self.save_modified(event, artifact)
        committed = self.store.commit_result(self.doc["id"], attempt, event)
        before_page = structured.page_result(self.store, dict(document_id=self.doc["id"], page=1))
        self.assertEqual(before_page["retryable_block_ids"], ["p2-b2"])

        # Missing formula marker is rejected.
        with self.assertRaisesRegex(AppError, "占位符"):
            structured.update_reading_block(self.store, self.doc["id"], "p2-b1", "缺少公式的手动译文")

        # Valid inline-math template update preserves markers and expands LaTeX.
        updated_doc = structured.update_reading_block(self.store, self.doc["id"], "p2-b1", f"手动润色 {token}")
        self.assertNotEqual(updated_doc["reading_path"], committed["reading_path"])
        edited_page = structured.page_result(self.store, dict(document_id=self.doc["id"], page=1))
        self.assertEqual(edited_page["blocks"][0]["translatedTemplate"], f"手动润色 {token}")
        self.assertEqual(edited_page["blocks"][0]["translatedText"], "手动润色 $x^2$")
        self.assertTrue(edited_page["blocks"][0]["editedByUser"])
        self.assertEqual(Path(edited_page["backgroundImage"]).read_bytes(), png)

        # Editing the fallback table block clears failed status and retryable_block_ids.
        completed_doc = structured.update_reading_block(self.store, self.doc["id"], "p2-b2", "手动翻译表格")
        self.assertEqual(completed_doc["status"], "completed")
        self.assertEqual(completed_doc["reading_failed_blocks"], 0)
        final_page = structured.page_result(self.store, dict(document_id=self.doc["id"], page=1))
        self.assertEqual(final_page["retryable_block_ids"], [])

    def test_snapshot_exposes_parse_failed_pages_and_persists_legacy_layouts(self):
        import bridge
        from pagebridge import glossaries, reading
        attempt, event, artifact = self.prepare(partial=True)
        artifact["selectedPages"] = [1, 2]
        artifact["pages"].insert(0, {
            "pageNumber": 1, "width": 400, "height": 500, "status": "source_fallback",
            "parseFailed": True, "error": "本页解析未完成", "blocks": [],
        })
        artifact["pages"][1]["blocks"][0]["bbox"] = [25, 20, 75, 55]
        artifact["pages"][1]["blocks"][1].update(kind="text", bbox=[76, 20, 200, 55])
        with pymupdf.open(self.doc["input_path"]) as pdf:
            png = pdf[1].get_pixmap(matrix=pymupdf.Matrix(.2, .2)).tobytes("png")
        staged_bg = Path(event["readingPath"]).with_name("background-2.png")
        staged_bg.write_bytes(png)
        artifact["pages"][1].update(backgroundSHA256=sha256(staged_bg), backgroundBlocks=["p2-b1"])
        artifact["pages"][1].pop("layoutRightEdges", None)
        event["selectedPages"] = [1, 2]
        self.save_modified(event, artifact)
        committed = self.store.commit_result(self.doc["id"], attempt, event)

        page_data = structured.page_result_for_doc(self.store.root, committed, dict(document_id=self.doc["id"], page=1), lock_fn=bridge.library_lock)
        self.assertEqual(page_data["retryable_pages"], [0])
        self.assertEqual(page_data["retryable_block_ids"], ["p2-b2"])
        # Legacy layout measurement should be persisted to immutable layout-cache.json sidecar, leaving reading.json untouched.
        fresh_store = DocumentStore(self.store.root)
        reloaded_doc = fresh_store.get(self.doc["id"])
        self.assertEqual(reloaded_doc["reading_sha256"], committed["reading_sha256"])
        sidecar_path = Path(reloaded_doc["reading_path"]).with_name("layout-cache.json")
        self.assertTrue(sidecar_path.is_file())
        sidecar_json = json.loads(sidecar_path.read_text(encoding="utf-8"))
        self.assertIn("2", sidecar_json["layoutRightEdges"])
        # Hydrated snapshot reports layoutRightEdges on page 2 without re-persisting.
        _, hydrated_art = structured.committed_artifact_for_doc(self.store.root, reloaded_doc)
        self.assertIn("layoutRightEdges", hydrated_art["pages"][1])

        # Manually editing a previously source_fallback prose block over native PDF text regenerates backgroundBlocks.
        edited_doc = structured.update_reading_block(fresh_store, self.doc["id"], "p2-b2", "手动补译正文段落")
        edited_page = structured.page_result(fresh_store, dict(document_id=self.doc["id"], page=1))
        self.assertIn("p2-b2", edited_page["backgroundBlocks"])

        # Real bridge.dispatch("search_document") works across original, translated, and dual modes without NameError.
        for search_mode in ("original", "translated", "dual"):
            dispatched = bridge.dispatch({
                "action": "search_document", "document_id": self.doc["id"],
                "query": "手动补译" if search_mode == "translated" else "page",
                "start_page": 0, "mode": search_mode,
            }, self.store.root)
            self.assertEqual(dispatched["reading_sha256"], edited_doc["reading_sha256"])
            if search_mode == "translated":
                self.assertEqual(len(dispatched["translation_hits"]), 1)
                self.assertEqual(dispatched["translation_hits"][0]["page"], 1)

        # Preview term impact RPC counts eligible vs editedByUser blocks accurately.
        impact_unmodified = bridge.dispatch({"action": "preview_term_impact", "document_id": self.doc["id"], "term": "Source"}, self.store.root)
        self.assertEqual(impact_unmodified["matched_blocks"], 1)
        self.assertEqual(impact_unmodified["protected_edited_blocks"], 0)
        impact_edited = bridge.dispatch({"action": "preview_term_impact", "document_id": self.doc["id"], "term": "MIN"}, self.store.root)
        self.assertEqual(impact_edited["matched_blocks"], 0)
        self.assertEqual(impact_edited["protected_edited_blocks"], 1)

        # Draft-aware Paper Assistant falls back to reading.json on a scanned/blank-text PDF.
        from pagebridge import assistant
        blank_pdf = self.store.root.parent / "scan-only.pdf"
        scan_doc = pymupdf.open()
        scan_doc.new_page(width=400, height=500)
        scan_doc.save(blank_pdf)
        scan_doc.close()
        imported_scan = fresh_store.import_pdf(str(blank_pdf))
        scan_att, scan_dir = fresh_store.new_attempt(imported_scan["id"])
        scan_reading = scan_dir / "result" / "reading.json"
        scan_reading.parent.mkdir(parents=True)
        scan_art = {
            "schemaVersion": 1, "artifactType": structured.ARTIFACT_TYPE,
            "sourceSHA256": imported_scan["input_sha256"], "pageCount": 1, "selectedPages": [1],
            "sourceLanguage": "en", "targetLanguage": "zh", "status": "completed", "model": "m",
            "pages": [{"pageNumber": 1, "width": 400, "height": 500, "status": "completed",
                       "blocks": [{"id": "s1-b1", "kind": "text", "sourceText": "OCR scanned motor specification.",
                                   "translatedText": "扫描件电机规格。", "status": "translated", "bbox": [20, 20, 200, 60]}]}],
        }
        scan_reading.write_text(json.dumps(scan_art), encoding="utf-8")
        scan_manifest = scan_reading.with_name("manifest.json")
        scan_manifest.write_text(json.dumps({
            "protocolVersion": 1, "jobId": imported_scan["id"], "attemptId": scan_att,
            "artifactType": structured.ARTIFACT_TYPE, "sourceSHA256": imported_scan["input_sha256"],
            "sourcePages": 1, "readingSHA256": sha256(scan_reading), "selectedPages": [1],
            "sourceLanguage": "en", "targetLanguage": "zh", "status": "completed",
        }), encoding="utf-8")
        fresh_store.commit_result(imported_scan["id"], scan_att, {
            "type": "result", "jobId": imported_scan["id"], "attemptId": scan_att,
            "artifactType": structured.ARTIFACT_TYPE, "readingPath": str(scan_reading),
            "manifestPath": str(scan_manifest), "readingSHA256": sha256(scan_reading),
            "selectedPages": [1], "status": "completed",
        })
        ctx = assistant.build_context(fresh_store, {"document_id": imported_scan["id"], "mode": "paper", "page": 0, "question": "motor"})
        self.assertEqual(len(ctx["evidence"]), 1)
        self.assertIn("OCR scanned motor specification.", ctx["evidence"][0]["text"])

        # 4-tier glossary compilation preserves user terms over built-in overflow.
        gstore = glossaries.GlossaryStore(self.store.root, Path(__file__).resolve().parents[2] / "engine" / "glossaries")
        user_g = gstore.create("我的专业词库", "servo motor = 自定义伺服电机\nrare user term = 罕见自定义词")
        builtin_ids = [g["id"] for g in gstore.builtin[:2]]
        compiled = gstore.compile_for_text(builtin_ids + [user_g["id"]], document_text="The servo motor runs smoothly.", max_chars=200, max_entries=10)
        self.assertIn("servo motor = 自定义伺服电机", compiled["text"])
        self.assertIn("rare user term = 罕见自定义词", compiled["text"])
        self.assertGreater(compiled["dropped_builtin_entries"], 0)
        self.assertIsNotNone(compiled["warning"])

    def test_reading_page_enriches_linear_math_segments_288dpi_crops_and_bottom_edges(self):
        attempt, event, artifact = self.prepare()
        page = artifact["pages"][0]
        page["blocks"][0].update(
            status="translated",
            translatedText="在 $37^{\\circ}\\mathrm{C}$ 下 $OD_{600}$ 与 $\\frac{a}{b}$ 测试。",
            translatedTemplate="在 [[PBM_1]] 下 [[PBM_2]] 与 [[PBM_3]] 测试。",
            inlineMath=[
                {"token": "[[PBM_1]]", "latex": r"37^{\circ}\mathrm{C}", "bbox": [20, 20, 45, 32]},
                {"token": "[[PBM_2]]", "latex": "OD_{600}", "bbox": [50, 20, 80, 32]},
                {"token": "[[PBM_3]]", "latex": r"\frac{a}{b}", "bbox": [85, 18, 105, 38]},
            ],
        )
        self.save_modified(event, artifact)
        committed = self.store.commit_result(self.doc["id"], attempt, event)
        result = structured.page_result(self.store, dict(document_id=self.doc["id"], page=1))
        self.assertIn("layoutBottomEdges", result)
        formulas = result["blocks"][0]["inlineMath"]
        self.assertEqual(formulas[0]["segments"], [{"text": "37°C", "script": "normal"}])
        self.assertEqual(formulas[1]["segments"], [{"text": "OD", "script": "normal"}, {"text": "600", "script": "sub"}])
        self.assertNotIn("cropPath", formulas[1])
        self.assertNotIn("segments", formulas[2])
        self.assertTrue(Path(formulas[2]["cropPath"]).is_file())
        # High-zoom render up to 2800 px is accepted by bridge.
        import bridge
        rendered = bridge.dispatch({"action": "render", "document_id": self.doc["id"], "page": 0, "width": 2400}, self.store.root)
        self.assertTrue(Path(rendered["path"]).is_file())

    def test_post_commit_tampering_is_not_silently_read(self):
        attempt, event, _ = self.prepare()
        result = self.store.commit_result(self.doc["id"], attempt, event)
        Path(result["reading_path"]).write_text("{}")
        with self.assertRaisesRegex(AppError, "发生变化"):
            structured.page_result(self.store, dict(document_id=self.doc["id"], page=1))


if __name__ == "__main__":
    unittest.main()

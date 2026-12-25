import base64
import copy
import hashlib
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import pymupdf

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from reading_background import add_page_background, coalesce_text_redactions, remove_text_shadows


class NativeBackgroundTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.addCleanup(self.temporary.cleanup)

    def make_source(self, origin=False, hidden=False):
        path = self.root / 'original.pdf'
        with pymupdf.open() as pdf:
            page = pdf.new_page(width=200, height=160)
            page.draw_rect(page.rect, color=None, fill=(.2, .55, .8))
            page.draw_rect(pymupdf.Rect(130, 15, 190, 65), color=(.7, .1, .2), fill=(.3, .8, .2))
            page.insert_text((20, 35), 'Hello world', fontsize=12, render_mode=3 if hidden else 0)
            page.insert_text((20, 100), 'www.example.org', fontsize=8)
            page.draw_line((10, 120), (190, 120), width=.3, color=(0, 0, 0))
            if origin:
                pdf.xref_set_key(page.xref, 'MediaBox', '[18 18 218 178]')
                pdf.xref_set_key(page.xref, 'CropBox', '[0 0 218 178]')
            pdf.save(path)
        return path

    def metadata(self, path):
        with pymupdf.open(path) as pdf:
            page = pdf[0]
            origin = page.rect.tl
            spans = page.get_texttrace()
            hello = pymupdf.Rect(spans[0]['bbox']) + (-origin.x, -origin.y, -origin.x, -origin.y)
            url = pymupdf.Rect(spans[1]['bbox']) + (-origin.x, -origin.y, -origin.x, -origin.y)
            return dict(pageNumber=1, width=page.rect.width, height=page.rect.height, blocks=[
                dict(id='p00001-b00001', kind='heading', sourceText='Hello world', translatedText='你好世界',
                     status='translated', bbox=list(hello + (-2, -2, 90, 20))),
                dict(id='p00001-b00002', kind='text', sourceText='www.example.org', translatedText='www.example.org',
                     status='translated', bbox=list(url)),
            ])

    def raster(self, path):
        with pymupdf.open(path) as pdf:
            page = pdf[0]
            scale = min(1800 / page.rect.width, 2400 / page.rect.height)
            return page.get_pixmap(matrix=pymupdf.Matrix(scale, scale).pretranslate(-page.rect.x0, -page.rect.y0), alpha=False)

    def test_preserves_artwork_pixels_and_tightens_oversized_heading(self):
        path = self.make_source()
        digest = hashlib.sha256(path.read_bytes()).digest()
        page = self.metadata(path)
        before = self.raster(path)
        add_page_background(path, page)
        after = pymupdf.Pixmap(base64.b64decode(page['backgroundImage']))
        self.assertEqual(page['backgroundBlocks'], ['p00001-b00001'])
        self.assertLess(page['blocks'][0]['bbox'][2], 100)
        self.assertEqual((before.width, before.height), (after.width, after.height))
        # The large green decoration falls inside the old heading's rectangle.
        # Its pixels and the fine horizontal line must survive unchanged.
        for x, y in [(150, 30), (135, 60), (10, 10), (80, 120), (50, 98)]:
            self.assertEqual(before.pixel(x * 9, y * 9), after.pixel(x * 9, y * 9))
        self.assertNotEqual(before.samples, after.samples)
        self.assertEqual(hashlib.sha256(path.read_bytes()).digest(), digest)
        self.assertEqual(page['blocks'][0]['foregroundColor'], [0, 0, 0])
        self.assertIsNone(page.get('backgroundFillBlocks'))

    def test_raster_text_above_or_below_native_text_is_cleared_without_covering_artwork(self):
        for above in (False, True):
            with self.subTest(image_above_text=above):
                original = self.make_source()
                path = self.root / f'hybrid-{above}.pdf'
                with pymupdf.open(original) as pdf:
                    image = pdf[0].get_pixmap(matrix=pymupdf.Matrix(2, 2)).tobytes('png')
                with pymupdf.open() as pdf:
                    source = pdf.new_page(width=200, height=160)
                    source.insert_text((20, 35), 'Hello world', fontsize=12)
                    source.insert_text((20, 100), 'www.example.org', fontsize=8)
                    source.insert_image(source.rect, stream=image, overlay=above)
                    pdf.save(path)
                digest = hashlib.sha256(path.read_bytes()).digest()
                page = self.metadata(path)
                page['blocks'][0]['backgroundColor'] = [51, 140, 204]
                before = self.raster(path)
                add_page_background(path, page)
                after = pymupdf.Pixmap(base64.b64decode(page['backgroundImage']))
                self.assertEqual(page.get('backgroundFillBlocks'), ['p00001-b00001'])
                self.assertEqual(after.color_count(clip=pymupdf.IRect(19 * 9, 25 * 9, 81 * 9, 36 * 9)), 1)
                for x, y in [(150, 30), (135, 60), (10, 10), (80, 120), (50, 98)]:
                    self.assertEqual(before.pixel(x * 9, y * 9), after.pixel(x * 9, y * 9))
                self.assertEqual(hashlib.sha256(path.read_bytes()).digest(), digest)

    def test_native_text_over_a_photo_keeps_the_real_background(self):
        path = self.root / 'photo-background.pdf'
        width, height = 200, 160
        pixels = bytes(channel for y in range(height) for x in range(width) for channel in (x, y, 110))
        with pymupdf.open() as pdf:
            source = pdf.new_page(width=width, height=height)
            source.insert_image(source.rect, stream=pymupdf.Pixmap(pymupdf.csRGB, width, height, pixels, False).tobytes('png'))
            source.insert_text((20, 35), 'Hello world', fontsize=12)
            source.insert_text((20, 100), 'www.example.org', fontsize=8)
            pdf.save(path)
        page = self.metadata(path)
        page['blocks'][0]['backgroundColor'] = [51, 140, 204]
        add_page_background(path, page)
        self.assertIsNone(page.get('backgroundFillBlocks'))
        with pymupdf.open(path) as pdf:
            source = pdf[0]
            source.add_redact_annot(pymupdf.Rect(15, 15, 100, 40), fill=False)
            source.apply_redactions(images=0, graphics=0, text=0)
            expected = source.get_pixmap(matrix=pymupdf.Matrix(9, 9), alpha=False)
        actual = pymupdf.Pixmap(base64.b64decode(page['backgroundImage']))
        self.assertEqual(actual.samples, expected.samples)

    def test_black_and_white_artwork_is_not_mistaken_for_duplicated_letters(self):
        path = self.root / 'monochrome-artwork.pdf'
        width, height = 200, 160
        pixels = bytes(channel for y in range(height) for x in range(width)
                       for channel in ((0 if 20 <= x < 80 and 25 <= y < 36 and (x + y) % 13 else 255),) * 3)
        with pymupdf.open() as pdf:
            source = pdf.new_page(width=width, height=height)
            source.insert_image(source.rect, stream=pymupdf.Pixmap(pymupdf.csRGB, width, height, pixels, False).tobytes('png'))
            source.insert_text((20, 35), 'Hello world', fontsize=12)
            source.insert_text((20, 100), 'www.example.org', fontsize=8)
            pdf.save(path)
        page = self.metadata(path)
        page['blocks'][0]['backgroundColor'] = [255, 255, 255]
        add_page_background(path, page)
        self.assertIsNone(page.get('backgroundFillBlocks'))
        self.assertEqual(page['backgroundBlocks'], [])
        self.assertNotIn('backgroundImage', page)

    def test_nonzero_origin_matches_page_local_raster(self):
        path = self.make_source(origin=True)
        page = self.metadata(path)
        add_page_background(path, page)
        raster = pymupdf.Pixmap(base64.b64decode(page['backgroundImage']))
        self.assertEqual((raster.width, raster.height), (1800, 1440))
        self.assertGreaterEqual(page['blocks'][0]['bbox'][0], 0)
        self.assertEqual(page['backgroundBlocks'], ['p00001-b00001'])

    def test_hidden_ocr_is_not_treated_as_removable_visible_text(self):
        path = self.make_source(hidden=True)
        page = self.metadata(path)
        add_page_background(path, page)
        # Only a visible URL remains, and it needs no translation; the hidden
        # OCR paragraph cannot be erased from a scanned source image.
        self.assertEqual(page.get('backgroundBlocks'), [])

    def test_blank_glyph_box_on_paper_does_not_block_a_translated_paragraph(self):
        path = self.root / 'blank-glyph.pdf'
        with pymupdf.open() as pdf:
            source = pdf.new_page(width=200, height=160)
            source.insert_text((20, 35), 'Hello world', fontsize=12)
            source.insert_text((90, 35), 'X', fontsize=12, color=(1, 1, 1))
            pdf.save(path)
        page = dict(pageNumber=1, width=200, height=160, blocks=[dict(
            id='body', kind='text', sourceText='Hello world', translatedText='你好，世界', status='translated',
            bbox=[10, 20, 105, 42], backgroundColor=[255, 255, 255])])
        add_page_background(path, page)
        self.assertEqual(page['backgroundBlocks'], ['body'])
        self.assertIsNone(page.get('backgroundFillBlocks'))

    def test_unchanged_text_never_gets_erased_or_resized(self):
        path = self.make_source()
        page = self.metadata(path)
        page['blocks'][0]['translatedText'] = 'Hello world'
        add_page_background(path, page)
        self.assertNotIn('backgroundImage', page)
        self.assertNotIn('backgroundBlocks', page)

    def test_coalescing_keeps_unselected_gaps_numbers_and_separate_lines(self):
        class Page:
            def get_texttrace(self):
                return [{'chars': [(ord('2'), 0, None, (20, 0, 25, 10))]}]

        boxes = list(map(pymupdf.Rect, [(0, 0, 5, 10), (5, 0, 10, 10),
                                    (15, 0, 20, 10), (20, 0, 25, 10),
                                    (25, 0, 30, 10), (30, 0, 35, 10), (0, 11, 5, 21)]))
        merged = coalesce_text_redactions(Page(), boxes)
        self.assertEqual([list(r) for r in merged], [[0, 0, 10, 10], [15, 0, 20, 10],
                                                   [20, 0, 25, 10], [25, 0, 35, 10], [0, 11, 5, 21]])
        self.assertEqual(sum(r.get_area() for r in merged), sum(r.get_area() for r in boxes))

    def test_coalescing_matches_per_glyph_pixels_and_block_metadata(self):
        path = self.make_source()
        merged = self.metadata(path)
        individual = copy.deepcopy(merged)
        with patch('reading_background.coalesce_text_redactions', side_effect=lambda _, rects: rects):
            add_page_background(path, individual)
        add_page_background(path, merged)
        self.assertEqual(merged, individual)

    def test_noisy_scanned_paper_places_translation_and_uniform_tolerates_jpeg_noise(self):
        from reading_layout import _uniform

        width, height = 200, 140
        samples = bytearray()
        for y in range(height):
            for x in range(width):
                delta = ((x * 7 + y * 13) % 9) - 4  # +-4 RGB scanner/JPEG paper noise
                samples.extend((248 + delta, 246 + delta, 242 + delta))
        scan = pymupdf.Pixmap(pymupdf.csRGB, width, height, samples, False)
        self.assertTrue(_uniform(scan, 10, 10, 120, 40))
        scan.set_rect(pymupdf.IRect(60, 15, 62, 35), (80, 20, 10))
        self.assertFalse(_uniform(scan, 10, 10, 120, 40))

        # Build a scanned PDF page with noisy flat paper and dark text inside a block.
        clean = pymupdf.Pixmap(pymupdf.csRGB, width, height, samples, False)
        clean.set_rect(pymupdf.IRect(32, 36, 48, 40), (20, 20, 20))
        path = self.root / 'noisy-scan.pdf'
        with pymupdf.open() as pdf:
            page = pdf.new_page(width=width, height=height)
            page.insert_image(page.rect, stream=clean.tobytes('png'))
            pdf.save(path)
        meta = dict(pageNumber=1, width=width, height=height, blocks=[dict(
            id='p00001-b00001', kind='text', sourceText='Scanned line', translatedText='扫描行译文',
            status='translated', bbox=[24, 28, 120, 48], backgroundColor=[248, 246, 242])])
        add_page_background(path, meta)
        self.assertEqual(meta['backgroundBlocks'], ['p00001-b00001'])
        self.assertEqual(meta['backgroundFillBlocks'], ['p00001-b00001'])

    def test_mixed_color_heading_retains_readable_source_runs(self):
        path = self.root / 'mixed-heading.pdf'
        with pymupdf.open() as pdf:
            page = pdf.new_page(width=200, height=100)
            page.draw_rect(pymupdf.Rect(10, 15, 55, 35), fill=(0, 0, 0), color=None)
            page.insert_text((15, 29), 'Part I', fontsize=10, color=(1, 1, 1))
            page.insert_text((65, 29), 'Certification', fontsize=10, color=(0, 0, 0))
            pdf.save(path)
        metadata = dict(pageNumber=1, width=200, height=100, blocks=[dict(
            id='p00001-b00001', kind='heading', status='translated',
            sourceText='Part I Certification', translatedText='第一部分 证明', bbox=[10, 15, 180, 35])])
        add_page_background(path, metadata)
        self.assertEqual(metadata['backgroundBlocks'], [])
        self.assertNotIn('backgroundImage', metadata)
        self.assertEqual(metadata['blocks'][0]['translatedText'], '第一部分 证明')


def masked_image(*, multicolor=False, uniform_alpha=False, mask_alpha=128, width=40, height=20):
    samples = bytearray()
    for y in range(height):
        for x in range(width):
            color = (x * 5, y * 9, 40) if multicolor else (0, 0, 0)
            alpha = mask_alpha if uniform_alpha else (mask_alpha if 2 <= x < width - 2 and 2 <= y < height - 2 else 0)
            samples.extend((*color, alpha))
    return pymupdf.Pixmap(pymupdf.csRGB, width, height, samples, True).tobytes("png")


class TextShadowTests(unittest.TestCase):
    def test_paired_shadow_removed_but_photo_and_unpaired_logo_shadow_remain(self):
        with pymupdf.open() as doc:
            page = doc.new_page(width=360, height=240)
            page.insert_text((40, 60), "Title", fontsize=20)
            page.insert_text((40, 140), "Photo", fontsize=20)
            spans = page.get_texttrace()
            first, second = [pymupdf.Rect(s["bbox"]) for s in spans]
            shadow = page.insert_image(first + (-2, -2, 2, 2), stream=masked_image(), keep_proportion=False)
            logo = page.insert_image(pymupdf.Rect(230, 40, 290, 64), stream=masked_image(mask_alpha=127, height=21), keep_proportion=False)
            photo = page.insert_image(second + (-2, -2, 2, 2), stream=masked_image(multicolor=True), keep_proportion=False)
            self.assertNotEqual(logo, shadow)
            before = page.get_pixmap(clip=pymupdf.Rect(225, 35, 295, 70)).samples
            photo_before = page.get_pixmap(clip=second + (-2, -2, 2, 2)).samples
            self.assertEqual(remove_text_shadows(page, [list(first), list(second)]), [shadow])
            self.assertIn(photo, [i[0] for i in page.get_images(full=True)])
            self.assertEqual(page.get_pixmap(clip=pymupdf.Rect(225, 35, 295, 70)).samples, before)
            self.assertEqual(page.get_pixmap(clip=second + (-2, -2, 2, 2)).samples, photo_before)

    def test_uniform_translucent_panel_is_not_a_shadow(self):
        with pymupdf.open() as doc:
            page = doc.new_page(width=200, height=120)
            page.insert_image(pymupdf.Rect(30, 40, 130, 70), stream=masked_image(uniform_alpha=True), keep_proportion=False)
            before = page.get_pixmap().samples
            self.assertEqual(remove_text_shadows(page, [[30, 40, 130, 70]]), [])
            self.assertEqual(page.get_pixmap().samples, before)

    def test_reused_image_is_kept_when_only_one_occurrence_is_selected(self):
        with pymupdf.open() as doc:
            page = doc.new_page(width=300, height=180)
            xref = page.insert_image(pymupdf.Rect(30, 40, 130, 70), stream=masked_image(), keep_proportion=False)
            page.insert_image(pymupdf.Rect(160, 100, 260, 130), xref=xref, keep_proportion=False)
            before = page.get_pixmap().samples
            self.assertEqual(remove_text_shadows(page, [[30, 40, 130, 70]]), [])
            self.assertEqual(page.get_pixmap().samples, before)

    def test_identical_base_pixels_with_unpaired_different_mask_are_kept(self):
        # PyMuPDF resolves image placements by their base-pixel digest. If two
        # resources differ only in softmask, ambiguous unpaired pixels must stay.
        with pymupdf.open() as doc:
            page = doc.new_page(width=300, height=180)
            first = page.insert_image(pymupdf.Rect(30, 40, 130, 70), stream=masked_image(), keep_proportion=False)
            second = page.insert_image(pymupdf.Rect(160, 100, 260, 130), stream=masked_image(mask_alpha=127), keep_proportion=False)
            self.assertNotEqual(first, second)
            before = page.get_pixmap().samples
            self.assertEqual(remove_text_shadows(page, [[30, 40, 130, 70]]), [])
            self.assertEqual(page.get_pixmap().samples, before)

    def test_rotated_page_uses_unrotated_native_boxes(self):
        with pymupdf.open() as doc:
            page = doc.new_page(width=200, height=120)
            xref = page.insert_image(pymupdf.Rect(30, 40, 130, 70), stream=masked_image(), keep_proportion=False)
            page.set_rotation(90)
            self.assertEqual(remove_text_shadows(page, [[30, 40, 130, 70]]), [xref])

    def test_no_selected_native_text_keeps_all_images(self):
        with pymupdf.open() as doc:
            page = doc.new_page(width=200, height=120)
            page.insert_image(pymupdf.Rect(30, 40, 130, 70), stream=masked_image(), keep_proportion=False)
            before = page.get_pixmap().samples
            self.assertEqual(remove_text_shadows(page, []), [])
            self.assertEqual(page.get_pixmap().samples, before)

    def test_actual_nasa_title_shadows_leave_photo_and_logo_pixels_unchanged(self):
        source = Path(__file__).resolve().parents[2] / "validation/representative20-20261027/sources/nasa-balloon-2024-slides.pdf"
        if not source.is_file():
            self.skipTest("Public NASA regression corpus not downloaded")
        source_hash = hashlib.sha256(source.read_bytes()).hexdigest()
        with pymupdf.open(source) as doc:
            page = doc[0]
            title_boxes = [list(s["bbox"]) for s in page.get_texttrace()
                           if "NASA Balloon Program" in "".join(chr(c[0]) for c in s["chars"])
                           or "".join(chr(c[0]) for c in s["chars"]) == "Overview"]
            logo = page.get_pixmap(clip=pymupdf.Rect(0, 0, 125, 320)).samples
            photo = page.get_pixmap(clip=pymupdf.Rect(130, 200, 950, 520)).samples
            removed = remove_text_shadows(page, title_boxes)
            self.assertEqual(set(removed), {2390, 2392})
            self.assertEqual(page.get_pixmap(clip=pymupdf.Rect(0, 0, 125, 320)).samples, logo)
            self.assertEqual(page.get_pixmap(clip=pymupdf.Rect(130, 200, 950, 520)).samples, photo)
        self.assertEqual(hashlib.sha256(source.read_bytes()).hexdigest(), source_hash)


if __name__ == '__main__':
    unittest.main()

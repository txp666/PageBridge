"""Translated and bilingual PDFs rebuilt from a committed reading draft.

Each translated page starts from the original page itself, so photos, line art
and untranslated text stay vector. Only the glyphs the reader draws over are
removed, exactly as for the reading background; translations become real,
searchable text fitted into the available space on the same line. No service or network is used.
"""
from __future__ import annotations

import asyncio
import hashlib
import html
import io
import os
from pathlib import Path
import re
import statistics
import tempfile

import pymupdf

from reading_background import (_rect, add_page_background, glyph_owners, remove_text, source_bold,
                                spans_in, translated_blocks, visible_glyphs)
from reading_formulas import linear_math_html
from reading_layout import estimated_font_size
from reading_outlines import clear_outlines, outline_colors
from structured_reading import ReadingError, load_reading

ARTIFACT_TYPE = "reading-export"
FORMULA_SCALE = 4  # Inline formula crops at 288 dpi.
SOURCE_REGIONS = ("table", "formula", "figure", "code")
_CJK_RE = re.compile(r"[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]")
_CAPTION_SOURCE_TYPES = frozenset({"figure_caption", "figure_footnote", "table_caption", "table_footnote"})
_SENTENCE_ENDINGS = (".", "?", "!", "。", "？", "！")


def _has_cjk(text):
    return bool(_CJK_RE.search(text or ""))


def _is_mostly_latin(text):
    if not text or _has_cjk(text):
        return False
    return sum(1 for ch in text if "A" <= ch <= "Z" or "a" <= ch <= "z") >= 8


def _optical_size(block, size, is_cjk):
    src = str(block.get("sourceText", "")).strip()
    if (is_cjk and block.get("kind") == "text"
            and block.get("sourceType") not in ("table_cell", *_CAPTION_SOURCE_TYPES)
            and size > 8.5 and len(src) >= 60 and _is_mostly_latin(src)):
        factor = max(0.96, 1.0 - 0.02 * (size - 8.5))
        return max(5.0, size * factor)
    return size


def _leading_tiers(block, is_cjk, source_line_ratio=None):
    source_type = block.get("sourceType")
    if source_type == "table_cell":
        return [(1.22, 0.0), (1.16, 0.0)]
    if block.get("kind") == "heading":
        return [(1.28, 0.0), (1.18, 0.0)]
    if is_cjk:
        tier1 = min(1.50, max(1.45, (source_line_ratio or 0.0) + 0.04))
        gap1 = 0.14 if block.get("kind") == "list" or source_type in _CAPTION_SOURCE_TYPES else 0.20
        return [(tier1, gap1), (1.34, 0.12), (1.18, 0.02)]
    return [(1.30, 0.16), (1.18, 0.04)]


def _use_bold(block, chars):
    if block.get("kind") == "heading":
        return True
    live_bold = source_bold(chars) if chars else None
    bold = live_bold if live_bold is not None else block.get("sourceBold")
    if not bold:
        return False
    if block.get("sourceType") == "table_cell":
        return True
    if block.get("sourceType") in _CAPTION_SOURCE_TYPES:
        return False
    src_trimmed = str(block.get("sourceText", "")).strip()
    return (block.get("kind") == "text" and 0 < len(src_trimmed) < 48
            and "\n" not in src_trimmed and not src_trimmed.endswith(_SENTENCE_ENDINGS))


def _source_line_ratios(page, drawn, regions):
    """Measure median native baseline spacing / font size per positioned block."""
    ratios = {}
    if page.rotation % 360:
        return ratios
    lines = []
    origin = page.rect.tl
    for native in page.get_text("dict", flags=pymupdf.TEXTFLAGS_DICT & ~pymupdf.TEXT_PRESERVE_IMAGES).get("blocks", []):
        if native.get("type") != 0:
            continue
        for line in native.get("lines", []):
            spans = [s for s in line.get("spans", []) if s.get("size", 0) > 0 and s.get("text", "").strip()]
            if not spans:
                continue
            box = pymupdf.Rect(line["bbox"]) + (-origin.x, -origin.y, -origin.x, -origin.y)
            dominant = max(spans, key=lambda s: s["size"])
            baseline_y = dominant["origin"][1] - origin.y
            sz = dominant["size"]
            lines.append((box, baseline_y, sz))
    for block, rect in zip(drawn, regions):
        hits = [(y, sz) for box, y, sz in lines if rect.contains((box.tl + box.br) / 2)]
        if len(hits) < 3:
            continue
        med_sz = statistics.median(sz for _, sz in hits)
        if med_sz <= 0:
            continue
        hits.sort(key=lambda item: item[0])
        baselines = []
        for y, _ in hits:
            if not baselines or y - baselines[-1] > 0.35 * med_sz:
                baselines.append(y)
        deltas = [b - a for a, b in zip(baselines, baselines[1:]) if 0.95 * med_sz <= (b - a) <= 2.0 * med_sz]
        if len(deltas) >= 2:
            ratios[block["id"]] = round(statistics.median(deltas) / med_sz, 3)
    return ratios


def _fit_story(body, archive, rect, css_tiers):
    """Try every leading tier at full 100% font size before shrinking glyphs."""
    bounds = pymupdf.Rect(0, 0, rect.width, rect.height)
    fitted = []
    for css in css_tiers:
        story = pymupdf.Story(body, user_css=css, archive=archive)
        fit = story.fit_scale(bounds, scale_min=1)
        scale = 1.0 / fit.parameter
        if fit.parameter <= 1.001:
            return story, 1.0
        fitted.append((story, scale))
    if len(fitted) >= 2:
        balanced_story, balanced_scale = fitted[-2]
        compact_story, compact_scale = fitted[-1]
        if balanced_scale >= compact_scale * 0.95:
            return balanced_story, balanced_scale
        return compact_story, compact_scale
    return fitted[-1]


def _color(value):
    if isinstance(value, list) and len(value) == 3 and all(type(v) in (int, float) and 0 <= v <= 255 for v in value):
        return [round(v) for v in value]
    return None


def _overlays(block):
    # Same blocks the reader canvas draws over (ReadingCanvasPlacement.overlaysTranslation).
    return (block.get("kind") in ("text", "heading", "list") and block.get("status") == "translated"
            and isinstance(block.get("translatedText"), str) and block["translatedText"].strip()
            and _rect(block.get("bbox")) is not None)


def _center(rect):
    return (rect.tl + rect.br) / 2


def _formula_images(page, block, archive, block_index):
    """Give Story raster crops only for complex 2D formulas; linear notation stays vector HTML."""
    images, area, origin = {}, pymupdf.Rect(0, 0, page.rect.width, page.rect.height), page.rect.tl
    for formula in block.get("inlineMath", []):
        if not isinstance(formula, dict) or not isinstance(formula.get("token"), str) or not formula["token"]:
            continue
        if linear_math_html(formula.get("latex", "")) is not None:
            continue
        box = _rect(formula.get("bbox"))
        if box is None:
            continue
        rect = (box + (-.75, -.75, .75, .75)) & area
        if rect.is_empty:
            continue
        pixmap = page.get_pixmap(matrix=pymupdf.Matrix(FORMULA_SCALE, FORMULA_SCALE), clip=rect + (*origin, *origin),
                                   colorspace=pymupdf.csRGB, alpha=False)
        filename = f"formula-{block_index}-{len(images)}.png"
        archive.add(pixmap.tobytes("png"), filename)
        images[formula["token"]] = (filename, rect.width, rect.height)
    return images


def _body(block, images):
    """The translated passage with inline formulas at the translated token positions."""
    def text(value):
        return html.escape(value.replace("\r\n", "\n").replace("\r", "\n")).replace("\n", "<br>")
    formulas = {f["token"]: f for f in block.get("inlineMath", []) if isinstance(f, dict) and isinstance(f.get("token"), str) and f["token"]}
    template = block.get("translatedTemplate")
    if not formulas or not isinstance(template, str):
        return text(block["translatedText"])
    parts = []
    for piece in re.split("(" + "|".join(map(re.escape, formulas)) + ")", template):
        if piece not in formulas:
            parts.append(text(piece))
        elif (vector_html := linear_math_html(formulas[piece].get("latex", ""))) is not None:
            parts.append(vector_html)
        elif piece in images:
            filename, width, height = images[piece]
            parts.append(f'<img src="{filename}" style="width:{width:.3f}pt;height:{height:.3f}pt">')
        else:
            parts.append(text("$" + str(formulas[piece].get("latex", "")) + "$"))
    return "".join(parts)


def _embolden(page):
    """Stroke and fill the existing glyphs, including CJK faces without a bold font.
    This stream is generated solely by Story on our own transparent overlay."""
    doc = page.parent
    for xref in page.get_contents():
        stream = doc.xref_stream(xref).replace(b"BT\n", b"BT\n2 Tr 1 j\n")
        stream = re.sub(rb"(?m)^([\d.]+ [\d.]+ [\d.]+) rg$", rb"\1 rg \1 RG", stream)
        # Keep synthetic stroke light (2.0% em) so CJK counters stay clean.
        stream = re.sub(rb"/\w+ ([\d.]+) Tf", lambda m: m[0] + f" {float(m[1]) * .020:.3f} w".encode(), stream)
        doc.update_stream(xref, stream)


def _css(block, size, background, indent, alignment, *, line_height=1.28, paragraph_gap=0.16):
    color = _color(block.get("foregroundColor"))
    if color is None:
        # Reader rule: light text on a dark filled region, otherwise black.
        rgb = background or [255, 255, 255]
        color = [255] * 3 if rgb[0] * .299 + rgb[1] * .587 + rgb[2] * .114 < 128 else [0] * 3
    alignment_style = f"text-align: {alignment}; " if alignment else ""
    margin_bottom = f"{paragraph_gap:.2f}em" if paragraph_gap > 0 else "0"
    return (f"body {{margin: 0; padding: 0; font-family: sans-serif; line-height: {line_height:.2f}; "
            f"{alignment_style}font-size: {size:.2f}pt; color: rgb({color[0]}, {color[1]}, {color[2]})}}"
            f" p {{margin: 0 0 {margin_bottom} 0; text-indent: {indent:.3f}pt}}"
            f" p:last-child {{margin-bottom: 0}}"
            f" sub, sup {{font-size: 72%; line-height: 0}}")


def _start_size(block, glyphs):
    """Character-weighted median native font size in the region, as both readers use;
    small print keeps its own size (5 pt floor) and fitting may still shrink it so nothing is cut."""
    sizes = sorted(glyph.size for glyph in glyphs if glyph.size > 0)
    size = sizes[len(sizes) // 2] if sizes else estimated_font_size(block) or (18 if block.get("kind") == "heading" else 12)
    return max(5, size)


def _subtract(rect, holes):
    parts = [rect]
    for hole in holes:
        remaining = []
        for part in parts:
            cut = part & hole
            if cut.is_empty:
                remaining.append(part)
                continue
            remaining.extend(piece for piece in (pymupdf.Rect(part.x0, part.y0, part.x1, cut.y0),
                                                 pymupdf.Rect(part.x0, cut.y1, part.x1, part.y1),
                                                 pymupdf.Rect(part.x0, cut.y0, cut.x0, cut.y1),
                                                 pymupdf.Rect(cut.x1, cut.y0, part.x1, cut.y1)) if not piece.is_empty)
        parts = remaining
    return parts


def translate_page(document, index, page_result, keep, outlines=()):
    """Replace one page's translated regions in place."""
    page = document[index]
    area = pymupdf.Rect(0, 0, page.rect.width, page.rect.height)
    native = "backgroundBlocks" in page_result
    fill_ids = set(page_result.get("backgroundFillBlocks", [])) if native else set()
    if native:
        # Text the reader draws over: its glyphs were removed from the background image.
        ids = set(page_result["backgroundBlocks"]) if isinstance(page_result["backgroundBlocks"], list) else set()
        translated = translated_blocks(page_result)
        drawn = [block for block in translated if block["id"] in ids and _overlays(block)]
    else:
        drawn = [block for block in page_result["blocks"] if _overlays(block)]
    drawn = [block for block in drawn if not (pymupdf.Rect(block["bbox"]) & area).is_empty]
    if not drawn:
        return
    links = page.get_links()
    glyphs, spans = visible_glyphs(page)
    regions = [pymupdf.Rect(block["bbox"]) & area for block in drawn]
    line_ratios = _source_line_ratios(page, drawn, regions)
    owners = glyph_owners(glyphs, translated if native else drawn)
    if native:
        owned = [glyph for block in drawn for glyph in owners[block["id"]]]
        formulas = [f["bbox"] for block in drawn for f in block.get("inlineMath", []) if isinstance(f, dict) and _rect(f.get("bbox"))]
        if formulas:
            expanded = [pymupdf.Rect(box) + (-.75, -.75, .75, .75) for box in formulas]
            # Only erase the centers of neighboring prose glyphs before taking
            # the crops. Full font boxes can also touch a fraction's denominator.
            probes = []
            for glyph in owned:
                if any(box.intersects(glyph.local) for box in expanded) and not any(box.contains(_center(glyph.local)) for box in expanded):
                    x, y = _center(glyph.native)
                    probes.append(pymupdf.Rect(x - .05, y - .05, x + .05, y + .05))
            if probes:
                remove_text(page, probes, [], [])
    if not native or not glyphs:
        # A scan: cover each region with its sampled colour, as the reader does.
        # An invisible OCR layer under it is removed so search finds only the translation.
        rotation, origin = page.rotation_matrix, page.rect.tl
        hidden = [pymupdf.Rect(bounds) for span in page.get_texttrace() for _, _, _, bounds in span["chars"]
                  if any(region.contains(_center(pymupdf.Rect(bounds) * rotation) - origin) for region in regions)]
        if hidden:
            remove_text(page, hidden, [], [])
    archive = pymupdf.Archive()
    crops = [_formula_images(page, block, archive, index) for index, block in enumerate(drawn)]
    if native:
        outlined = outline_colors(outlines)
        native_regions = [rect for block, rect in zip(drawn, regions) if block["id"] not in outlined]
        clear_outlines(page, outlines)
        remove_text(page, [glyph.native for glyph in owned], spans_in(page, spans, native_regions), formulas, keep)
    items, fills = {False: [], True: []}, []
    holes = [_rect(block.get("bbox")) for block in page_result["blocks"] if block.get("kind") in SOURCE_REGIONS]
    for block, rect, images in zip(drawn, regions, crops):
        background = None
        if not native or block["id"] in fill_ids:
            background = _color(block.get("backgroundColor")) or [255, 255, 255]
            # Source regions stay visible unless this text is part of that region (a caption inside a figure).
            for part in _subtract(rect, [hole for hole in holes if hole and not hole.contains(_center(rect))]):
                fills.append((part, background))
        chars = owners[block["id"]]
        is_cjk = _has_cjk(block.get("translatedText", ""))
        size = _optical_size(block, _start_size(block, chars), is_cjk)
        use_bold = _use_bold(block, chars)
        indent = block.get("firstLineIndent", 0)
        body = _body(block, images)
        if indent or "<br>" in body:
            body = "<p>" + body.replace("<br>", "</p><p>") + "</p>"
        # Clearing, source font measurement and fills use the original glyph box.
        right = page_result.get("layoutRightEdges", {}).get(block["id"], rect.x1)
        bottom = page_result.get("layoutBottomEdges", {}).get(block["id"], rect.y1)
        layout = pymupdf.Rect(rect.x0, rect.y0, max(rect.x1, right), max(rect.y1, bottom))
        alignment = None
        if cell := page_result.get("cellLayouts", {}).get(block["id"]):
            layout.x0, layout.x1, layout.y1, alignment = cell["left"], cell["right"], rect.y1, cell["alignment"]
        tiers = _leading_tiers(block, is_cjk, line_ratios.get(block["id"]))
        css_tiers = [_css(block, size, background, indent, alignment, line_height=lh, paragraph_gap=gap) for lh, gap in tiers]
        items[use_bold].append((layout, body, css_tiers))
    buffer = io.BytesIO()
    writer = pymupdf.DocumentWriter(buffer)
    weights = [bold for bold in items if items[bold]]
    for bold in weights:
        device = writer.begin_page(area)
        for rect, body, css_tiers in items[bold]:
            story, scale = _fit_story(body, archive, rect, css_tiers)
            story.draw(device, pymupdf.Matrix(scale, 0, 0, scale, rect.x0, rect.y0))
        writer.end_page()
    writer.close()
    with pymupdf.open(stream=buffer.getvalue(), filetype="pdf") as overlay:
        if items[True]:
            _embolden(overlay[-1])
        for rect, rgb in fills:
            overlay[0].draw_rect(rect, color=None, fill=[value / 255 for value in rgb], overlay=False)
        # The overlay is drawn in displayed page space. Map it onto the unrotated page.
        rotation = page.rotation
        page.set_rotation(0)
        for layer in range(len(overlay)):
            page.show_pdf_page(page.rect, overlay, layer, rotate=rotation)
        page.set_rotation(rotation)
    # Redaction drops links over removed text; their targets still apply to the translation.
    # Reloading also drops MuPDF's stale link list, which later page copies would read.
    page = document.reload_page(page)
    present = {(link["kind"], tuple(round(value, 2) for value in link["from"])) for link in page.get_links()}
    for link in links:
        if (link["kind"], tuple(round(value, 2) for value in link["from"])) not in present:
            page.insert_link(link)


def _target(request):
    output, source = Path(request["outputPath"]), Path(request["inputPath"])
    if output.suffix.lower() != ".pdf":
        raise ReadingError("导出文件名须以 .pdf 结尾。")
    if not output.parent.is_dir():
        raise ReadingError("导出文件夹不存在，请重新选择保存位置。")
    if output == source or (output.exists() and source.exists() and os.path.samefile(output, source)):
        raise ReadingError("不能覆盖原 PDF，请选择其他保存位置。")
    if output.is_dir():
        raise ReadingError("导出位置无效，请重新选择保存位置。")
    return output


async def _checkpoint():
    # sleep(0) resumes this task before a pending SIGTERM or control-line cancel is
    # dispatched, so a short export never saw it; a timer lets the loop run them first.
    await asyncio.sleep(0.01)


def _copy_links(target_page, source_page, x_offset: float, clip_rect: pymupdf.Rect, page_widths=None):
    for raw_link in source_page.get_links():
        link = {k: v for k, v in raw_link.items() if k not in ("xref", "id")}
        from_rect = link.get("from")
        if from_rect is None:
            continue
        shifted = pymupdf.Rect(from_rect) + (x_offset, 0, x_offset, 0)
        shifted = shifted & clip_rect
        if shifted.is_empty:
            continue
        link["from"] = shifted
        if link.get("kind") == pymupdf.LINK_GOTO and isinstance(link.get("to"), pymupdf.Point) and x_offset:
            target_idx = link.get("page")
            dest_offset = (page_widths[target_idx]
                           if page_widths and isinstance(target_idx, int) and 0 <= target_idx < len(page_widths)
                           else x_offset)
            link["to"] = pymupdf.Point(link["to"].x + dest_offset, link["to"].y)
        try:
            target_page.insert_link(link)
        except Exception:
            pass


def _build_side_by_side(data: bytes, work: pymupdf.Document, count: int) -> pymupdf.Document:
    """Create a 2-up landscape vector PDF placing original on the left and translated on the right."""
    result = pymupdf.open()
    with pymupdf.open(stream=data, filetype="pdf") as orig:
        widths = []
        heights = []
        for idx in range(count):
            w, h = orig[idx].rect.width, orig[idx].rect.height
            widths.append(w)
            heights.append(h)
            result.new_page(width=w * 2, height=h)
        for idx in range(count):
            w, h = widths[idx], heights[idx]
            spread = result[idx]
            left_rect = pymupdf.Rect(0, 0, w, h)
            right_rect = pymupdf.Rect(w, 0, w * 2, h)
            spread.show_pdf_page(left_rect, orig, idx)
            spread.show_pdf_page(right_rect, work, idx)
            spread.draw_line(pymupdf.Point(w, 0), pymupdf.Point(w, h), color=(0.84, 0.84, 0.84), width=0.5)
        for idx in range(count):
            w, h = widths[idx], heights[idx]
            spread = result[idx]
            _copy_links(spread, orig[idx], 0.0, pymupdf.Rect(0, 0, w, h), widths)
            _copy_links(spread, work[idx], w, pymupdf.Rect(w, 0, w * 2, h), widths)
        toc = orig.get_toc(simple=True)
        if toc:
            try:
                result.set_toc(toc)
            except Exception:
                pass
    return result


def _semantic_signature(doc: pymupdf.Document):
    """Capture structural/navigation invariants that multi-pass garbage collection must preserve."""
    page_count = doc.page_count
    distinct_pages = len({doc[i].xref for i in range(page_count)})
    geometries = [(round(doc[i].rect.width, 2), round(doc[i].rect.height, 2), doc[i].rotation)
                  for i in range(page_count)]
    links = [
        sorted((lnk.get("kind"), lnk.get("page", -1), lnk.get("uri", "")) for lnk in doc[i].get_links())
        for i in range(page_count)
    ]
    toc = doc.get_toc(simple=True)
    return (page_count, distinct_pages, geometries, links, toc)


def _has_duplicate_streams(doc: pymupdf.Document) -> bool:
    """Detect remaining byte-identical raw streams across xrefs (e.g. multi-level image/font DAGs)."""
    seen = set()
    for xref in range(1, doc.xref_length()):
        if not doc.xref_is_stream(xref):
            continue
        raw = doc.xref_stream_raw(xref)
        if not raw:
            continue
        key = (doc.xref_get_key(xref, "Subtype"), len(raw), hashlib.md5(raw).digest())
        if key in seen:
            return True
        seen.add(key)
    return False


async def _save_compacted_pdf(result: pymupdf.Document, temporary: str, expected: int, checkpoint):
    """Run bounded multi-pass garbage=4 compaction in memory with semantic validation."""
    result.subset_fonts()
    best_bytes = result.tobytes(garbage=4, deflate=True)
    with pymupdf.open(stream=best_bytes, filetype="pdf") as base_doc:
        if base_doc.page_count != expected or base_doc.needs_pass:
            raise ReadingError("导出的 PDF 未通过页数校验，请重试。")
        base_sig = _semantic_signature(base_doc)
        cur_xrefs = base_doc.xref_length()
        has_dups = _has_duplicate_streams(base_doc)
    # Up to 3 extra passes (4 total): handles /Metadata (pass 2), /ColorSpace -> /Indexed or /ICCBased (pass 3),
    # and 4-level Type0 CJK font trees across pages (pass 3-4) without using clean=True.
    for _ in range(3):
        if not has_dups:
            break
        await checkpoint()
        with pymupdf.open(stream=best_bytes, filetype="pdf") as cur_doc:
            cand_bytes = cur_doc.tobytes(garbage=4, deflate=True)
        with pymupdf.open(stream=cand_bytes, filetype="pdf") as cand_doc:
            if cand_doc.page_count != expected or cand_doc.needs_pass:
                break
            if _semantic_signature(cand_doc) != base_sig:
                break
            cand_xrefs = cand_doc.xref_length()
            if len(cand_bytes) > len(best_bytes):
                break
            if cand_xrefs >= cur_xrefs and len(cand_bytes) >= len(best_bytes):
                break
            best_bytes = cand_bytes
            cur_xrefs = cand_xrefs
            has_dups = _has_duplicate_streams(cand_doc)
    Path(temporary).write_bytes(best_bytes)


async def export(request, events):
    if request.get("kind") in ("markdown_translated", "markdown_bilingual"):
        import reading_markdown
        await reading_markdown.export_markdown(request, events)
        return
    output = _target(request)
    try:
        # One in-memory copy: the hash, every page and both outputs come from the same bytes.
        data = Path(request["inputPath"]).read_bytes()
        work = pymupdf.open(stream=data, filetype="pdf")
        if work.needs_pass or not work.page_count:
            raise ValueError()
    except Exception:  # Includes MuPDF errors, which are not all RuntimeError.
        raise ReadingError("无法读取原 PDF，请检查文件是否损坏或需要密码。") from None
    with work:
        count = work.page_count
        reading = load_reading(request["readingPath"], hashlib.sha256(data).hexdigest(), count)
        pages = {page["pageNumber"]: page for page in reading["pages"]}
        selected = reading["selectedPages"]
        usage = {}
        for index in range(count):
            for xref, *_ in work[index].get_images(full=True):
                usage.setdefault(xref, set()).add(index)
        coverage = dict(positionedBlocks=0, unplacedBlocks=0, unchangedBlocks=0, failedBlocks=0,
                        failedPages=0, unreviewedBlocks=0)
        unplaced_pages = []
        try:
            for position, number in enumerate(selected):
                events.emit("progress", stage="export", progress=0.9 * position / len(selected),
                            message=f"正在导出第 {position + 1} / {len(selected)} 页")
                page_result = pages[number]
                outlines = add_page_background(data, page_result, include_image=False)
                positioned = set(page_result.get("backgroundBlocks", []))
                blocks = page_result["blocks"]
                unplaced = sum(b.get("status") == "translated" and b["id"] not in positioned for b in blocks)
                if unplaced:
                    unplaced_pages.append(number)
                coverage["positionedBlocks"] += len(positioned)
                coverage["unplacedBlocks"] += unplaced
                coverage["unchangedBlocks"] += sum(b.get("status") == "preserved" and bool(b.get("model")) for b in blocks)
                coverage["failedBlocks"] += sum(b.get("status") == "source_fallback" for b in blocks)
                coverage["failedPages"] += page_result.get("status") == "source_fallback"
                coverage["unreviewedBlocks"] += sum(b.get("reviewed") is False for b in blocks)
                translate_page(work, number - 1, page_result,
                               {xref for xref, used in usage.items() if used != {number - 1}}, outlines)
                await _checkpoint()
            events.emit("stage", stage="save", progress=0.9, message="正在保存导出 PDF。")
            if request["kind"] == "bilingual":
                result = pymupdf.open(stream=data, filetype="pdf")
                # Insert from the end so earlier positions stay valid; reuse graft map until final insertion.
                order = sorted(selected, reverse=True)
                for idx, number in enumerate(order):
                    result.insert_pdf(work, from_page=number - 1, to_page=number - 1, start_at=number,
                                      final=int(idx == len(order) - 1))
            elif request["kind"] == "bilingual_side_by_side":
                result = _build_side_by_side(data, work, count)
            else:
                result = work
        except Exception:
            raise ReadingError("无法生成导出 PDF，请重试或重新生成阅读稿。") from None
        expected = count + (len(selected) if request["kind"] == "bilingual" else 0)
        temporary = None
        try:
            descriptor, temporary = tempfile.mkstemp(prefix=".pagebridge-export-", suffix=".pdf", dir=output.parent)
            os.close(descriptor)
            try:
                await _save_compacted_pdf(result, temporary, expected, _checkpoint)
            finally:
                if result is not work:
                    result.close()
            with pymupdf.open(temporary) as check:
                if check.page_count != expected or check.needs_pass:
                    raise ReadingError("导出的 PDF 未通过页数校验，请重试。")
            await _checkpoint()  # Honour a pending cancellation before replacing the target.
            os.replace(temporary, output)
        except ReadingError:
            raise
        except OSError:
            raise ReadingError("无法写入导出文件，请检查保存位置的权限与磁盘空间。") from None
        except Exception:
            raise ReadingError("无法生成导出 PDF，请重试或重新生成阅读稿。") from None
        finally:
            if temporary and os.path.exists(temporary):
                os.remove(temporary)
    title = {"bilingual": "交错双语", "bilingual_side_by_side": "并排双语"}.get(request["kind"], "译文")
    message = f"{title} PDF 已导出。"
    if unplaced_pages:
        locations = "、".join(map(str, unplaced_pages[:8])) + (" 等" if len(unplaced_pages) > 8 else "")
        message += f"第 {locations} 页共有 {coverage['unplacedBlocks']} 处已有译文但保留原文，可在阅读稿中查看。"
    if coverage["unchangedBlocks"]:
        message += f"模型对 {coverage['unchangedBlocks']} 处原样返回。"
    if coverage["failedBlocks"] or coverage["failedPages"]:
        message += f"有 {coverage['failedPages']} 页解析失败、{coverage['failedBlocks']} 处翻译失败。"
    if coverage["unreviewedBlocks"]:
        message += f"有 {coverage['unreviewedBlocks']} 处使用初译，校对未完成。"
    events.emit("result", artifactType=ARTIFACT_TYPE, progress=1.0, outputPath=str(output), pageCount=expected,
                coverage=coverage, message=message)

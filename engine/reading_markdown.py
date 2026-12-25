"""Structured bilingual and translated Markdown export from a committed reading draft.

Runs offline using reading.json and optional normalized reading notes supplied by the host.
Never emits raw internal inline-math tokens ([[PBM_...]]).
"""
from __future__ import annotations

import asyncio
import hashlib
import os
from pathlib import Path
import re
import tempfile

import pymupdf

from structured_reading import ReadingError, load_reading

ARTIFACT_TYPE = "reading-export"
_TOKEN_RE = re.compile(r"\[\[PBM_[^\]]+\]\]")
_NOTE_KINDS = {
    "highlight": "高亮",
    "underline": "下划线",
    "note": "笔记",
    "bookmark": "书签",
}


def _target(request):
    output = Path(request["outputPath"])
    source = Path(request["inputPath"])
    reading = Path(request["readingPath"])
    if output.suffix.lower() not in (".md", ".markdown"):
        raise ReadingError("导出文件名须以 .md 结尾。")
    if not output.parent.is_dir():
        raise ReadingError("导出文件夹不存在，请重新选择保存位置。")
    if output.is_dir():
        raise ReadingError("导出位置无效，请重新选择保存位置。")
    for protected in (source, reading):
        if output == protected or (output.exists() and protected.exists() and os.path.samefile(output, protected)):
            raise ReadingError("不能覆盖原文或阅读稿文件，请选择其他保存位置。")
    return output


def _clean_text(text: str | None, formulas=None) -> str:
    value = (text or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not value:
        return ""
    if formulas and _TOKEN_RE.search(value):
        for formula in formulas:
            if isinstance(formula, dict) and isinstance(formula.get("token"), str) and formula["token"]:
                value = value.replace(formula["token"], "$" + str(formula.get("latex", "")) + "$")
    return value


def _blockquote(text: str) -> str:
    return "\n".join("> " + line if line.strip() else ">" for line in text.splitlines())


def _normalize_notes(raw_notes, page_count: int) -> dict[int, list[dict]]:
    by_page: dict[int, list[dict]] = {}
    if not isinstance(raw_notes, list):
        return by_page
    for item in raw_notes[:5000]:
        if not isinstance(item, dict):
            continue
        page = item.get("page")
        if type(page) is not int or not 1 <= page <= page_count:
            continue
        kind = str(item.get("kind") or "note")
        selected = str(item.get("selectedText") or "").strip()
        note = str(item.get("note") or "").strip()
        if kind != "bookmark" and not selected and not note:
            continue
        by_page.setdefault(page, []).append({
            "kind": _NOTE_KINDS.get(kind, kind),
            "selectedText": selected,
            "note": note,
        })
    return by_page


def _render_notes_section(notes: list[dict]) -> list[str]:
    lines = ["### 阅读笔记", ""]
    for item in notes:
        prefix = f"- **{item['kind']}**"
        if item["selectedText"] and item["note"]:
            quote = " ".join(item["selectedText"].split())
            lines.append(f"{prefix}：{item['note']}")
            lines.append(f"  > {quote}")
        elif item["note"]:
            lines.append(f"{prefix}：{item['note']}")
        elif item["selectedText"]:
            quote = " ".join(item["selectedText"].split())
            lines.append(f"{prefix}：{quote}")
        else:
            lines.append(prefix)
    lines.append("")
    return lines


def render_markdown(reading: dict, *, bilingual: bool, title: str, notes: list[dict] | None = None) -> str:
    clean_title = (title or "PageBridge 译文").replace("\r", " ").replace("\n", " ").strip()
    if clean_title.lower().endswith(".pdf"):
        clean_title = clean_title[:-4]
    page_count = int(reading.get("pageCount") or len(reading.get("pages") or []))
    selected = reading.get("selectedPages") or []
    mode_label = "双语对照 Markdown" if bilingual else "译文 Markdown"
    lines = [
        f"# {clean_title}",
        "",
        f"> 导出格式：{mode_label} · 已译页数：{len(selected)} / {page_count} 页 · 语言：{reading.get('sourceLanguage', 'en')} → {reading.get('targetLanguage', 'zh')}",
        "",
    ]
    notes_by_page = _normalize_notes(notes, max(1, page_count))
    pages_by_num = {p["pageNumber"]: p for p in reading.get("pages") or []}
    all_page_numbers = sorted(set(pages_by_num) | set(notes_by_page))

    for page_num in all_page_numbers:
        page = pages_by_num.get(page_num)
        page_notes = notes_by_page.get(page_num, [])
        lines.append(f"## 第 {page_num} 页")
        lines.append("")
        if page is None:
            lines.extend(_render_notes_section(page_notes))
            continue

        blocks = page.get("blocks") or []
        if page.get("status") == "source_fallback" and not blocks:
            err = (page.get("error") or "本页解析未完成，保留原页。").strip()
            lines.append(f"> *[解析未完成：{err}]*")
            lines.append("")
            if page_notes:
                lines.extend(_render_notes_section(page_notes))
            continue

        # Collect translated table cells so we fold them cleanly instead of spamming disconnected lines.
        has_native_table = any(b.get("sourceType") == "native_table" or b.get("kind") == "table" for b in blocks)
        translated_cells = []
        for b in blocks:
            if b.get("sourceType") == "table_cell":
                src = _clean_text(b.get("sourceText"), b.get("inlineMath"))
                tgt = _clean_text(b.get("translatedText"), b.get("inlineMath")) if b.get("status") == "translated" else ""
                if src and tgt and tgt != src:
                    translated_cells.append((src, tgt))
        emitted_cell_glossary = False

        for block in blocks:
            source_type = block.get("sourceType")
            if source_type == "page_number":
                continue
            if source_type == "table_cell" and has_native_table:
                continue
            kind = block.get("kind") or "text"
            formulas = block.get("inlineMath")
            source = _clean_text(block.get("sourceText"), formulas)
            status = block.get("status")
            translated = _clean_text(block.get("translatedText"), formulas) if status == "translated" else ""
            has_translation = bool(translated) and translated != source

            if kind == "formula":
                if source:
                    lines.extend(["$$", source, "$$", ""])
                continue

            if kind == "code":
                if source:
                    lines.extend(["```", source, "```", ""])
                continue

            if kind == "figure":
                if has_translation and bilingual:
                    lines.extend([_blockquote(source), "", translated, ""])
                elif has_translation:
                    lines.extend([translated, ""])
                elif source:
                    lines.extend([f"> *[图表说明]* {source}", ""])
                else:
                    lines.extend([f"*［图表区域：请参见原 PDF 第 {page_num} 页］*", ""])
                continue

            if kind == "table" or source_type == "native_table":
                if source:
                    lines.extend(["```text", source, "```", ""])
                if has_translation:
                    lines.extend([translated, ""])
                if translated_cells and not emitted_cell_glossary:
                    emitted_cell_glossary = True
                    lines.append("| 原文表项 | 译文 |")
                    lines.append("| --- | --- |")
                    seen_pairs = set()
                    for src_c, tgt_c in translated_cells:
                        pair = (src_c, tgt_c)
                        if pair in seen_pairs:
                            continue
                        seen_pairs.add(pair)
                        lines.append(f"| {src_c.replace('|', '\\|')} | {tgt_c.replace('|', '\\|')} |")
                    lines.append("")
                continue

            if kind == "heading":
                if bilingual and source and has_translation:
                    lines.extend([f"### {translated}", "", _blockquote(source), ""])
                elif has_translation:
                    lines.extend([f"### {translated}", ""])
                elif source:
                    lines.extend([f"### {source}", ""])
                continue

            if kind == "list":
                def as_list(value: str) -> str:
                    out = []
                    for raw_line in value.splitlines():
                        stripped = raw_line.strip()
                        if not stripped:
                            continue
                        out.append(stripped if stripped.startswith(("- ", "* ", "• ")) else f"- {stripped}")
                    return "\n".join(out)
                if bilingual and source and has_translation:
                    lines.extend([_blockquote(source), "", as_list(translated), ""])
                elif has_translation:
                    lines.extend([as_list(translated), ""])
                elif source:
                    lines.extend([as_list(source), ""])
                continue

            # Ordinary prose / standalone table cell
            if not source and not translated:
                continue
            if bilingual:
                if source:
                    lines.extend([_blockquote(source), ""])
                if has_translation:
                    lines.extend([translated, ""])
                elif status == "source_fallback":
                    lines.extend(["*［本段未译，保留原文］*", ""])
            else:
                if has_translation:
                    lines.extend([translated, ""])
                elif source:
                    lines.extend([_blockquote(source), ""])

        if page_notes:
            lines.extend(_render_notes_section(page_notes))

    return "\n".join(lines).rstrip() + "\n"


async def export_markdown(request, events):
    output = _target(request)
    try:
        data = Path(request["inputPath"]).read_bytes()
        with pymupdf.open(stream=data, filetype="pdf") as pdf:
            if pdf.needs_pass or not pdf.page_count:
                raise ValueError()
            count = pdf.page_count
    except Exception:
        raise ReadingError("无法读取原 PDF，请检查文件是否损坏或需要密码。") from None

    reading = load_reading(request["readingPath"], hashlib.sha256(data).hexdigest(), count)
    bilingual = request["kind"] == "markdown_bilingual"
    events.emit("progress", stage="export", progress=0.35, message="正在整理结构化 Markdown 内容…")
    await asyncio.sleep(0.01)

    title = request.get("documentTitle") or Path(request["inputPath"]).stem
    markdown = render_markdown(reading, bilingual=bilingual, title=title, notes=request.get("notes"))

    events.emit("stage", stage="save", progress=0.85, message="正在保存导出 Markdown。")
    temporary = None
    try:
        descriptor, temporary = tempfile.mkstemp(prefix=".pagebridge-md-", suffix=".md", dir=output.parent)
        os.close(descriptor)
        Path(temporary).write_text(markdown, encoding="utf-8")
        await asyncio.sleep(0.01)
        os.replace(temporary, output)
    except OSError:
        raise ReadingError("无法写入导出文件，请检查保存位置的权限与磁盘空间。") from None
    finally:
        if temporary and os.path.exists(temporary):
            os.remove(temporary)

    label = "双语" if bilingual else "译文"
    events.emit(
        "result",
        artifactType=ARTIFACT_TYPE,
        progress=1.0,
        outputPath=str(output),
        pageCount=len(reading["pages"]),
        message=f"{label} Markdown 已导出。",
    )

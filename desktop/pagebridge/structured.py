"""Immutable structured reading artifacts; no semantic acceptance rules.

Only identity, source ownership, bounded structure and paths are checked here.
The original PDF supplies table/formula pictures; model text is never HTML.
"""
from __future__ import annotations

from collections import Counter, OrderedDict
import copy
import base64
import hashlib
import json
import math
import os
from pathlib import Path
import re
import statistics
import tempfile
import uuid
from datetime import datetime, timezone

import pymupdf
from reading_assets import background_path, read_background, read_background_file, valid_background_digest, valid_png_header
from reading_background import explicit_font_weight
from reading_formulas import parse_linear_math
from reading_layout import estimated_font_size, saved_bottom_edges, saved_layouts

from .core import AppError, _SHA256_CACHE, _inside, _unredirected, atomic_file, atomic_json, sha256, verified_sha256

ARTIFACT_TYPE = "structured-reading"
MAX_READING_BYTES = 64 * 1024 * 1024
_ARTIFACT_CACHE: OrderedDict[Path, tuple[tuple, dict]] = OrderedDict()
_VERIFIED_BACKGROUNDS: OrderedDict[Path, tuple[int, int, str]] = OrderedDict()


def read_artifact(path, document):
    path = Path(path)
    try:
        if not _unredirected(path) or path.stat().st_size > MAX_READING_BYTES:
            raise ValueError()
        artifact = json.loads(path.read_text(encoding="utf-8"))
        if (artifact.get("schemaVersion") != 1 or artifact.get("artifactType") != ARTIFACT_TYPE
                or artifact.get("sourceSHA256") != document["input_sha256"]
                or artifact.get("pageCount") != document["page_count"]
                or not isinstance(artifact.get("translateTables", True), bool)
                or artifact.get("status") not in {"completed", "partial"}
                or not isinstance(artifact.get("pages"), list)):
            raise ValueError()
        ids, numbers = set(), set()
        for page in artifact["pages"]:
            number = page.get("pageNumber")
            if (type(number) is not int or not 1 <= number <= document["page_count"] or number in numbers
                    or not isinstance(page.get("blocks"), list)):
                raise ValueError()
            numbers.add(number)
            if page.get("decorationsCoordinateSpace") not in (None, "page"):
                raise ValueError()
            if "parseFailed" in page and not isinstance(page["parseFailed"], bool):
                raise ValueError()
            for dimension in ("width", "height"):
                value = page.get(dimension)
                if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
                    raise ValueError()
            for block in page["blocks"]:
                identifier = block.get("id")
                if (not isinstance(identifier, str) or not identifier or len(identifier) > 256 or identifier in ids
                        or not isinstance(block.get("kind"), str)
                        or not isinstance(block.get("sourceText"), str)
                        or block.get("status") not in {"translated", "source_fallback", "preserved"}
                        or (block.get("translatedText") is not None and not isinstance(block["translatedText"], str))):
                    raise ValueError()
                ids.add(identifier)
                bbox = block.get("bbox")
                if bbox is not None and (not isinstance(bbox, list) or len(bbox) != 4
                        or any(isinstance(n, bool) or not isinstance(n, (int, float)) or not math.isfinite(n) for n in bbox)
                        or not 0 <= bbox[0] < bbox[2] <= page["width"] + 1
                        or not 0 <= bbox[1] < bbox[3] <= page["height"] + 1):
                    raise ValueError()
                if "firstLineIndent" in block:
                    inset = block["firstLineIndent"]
                    if (type(inset) not in (int, float) or not math.isfinite(inset) or not bbox
                            or not 0 <= inset < bbox[2] - bbox[0]):
                        raise ValueError()
            has_background = "backgroundImage" in page or "backgroundSHA256" in page
            if has_background:
                if "backgroundSHA256" in page:
                    if "backgroundImage" in page or not valid_background_digest(page["backgroundSHA256"]):
                        raise ValueError()
                else:
                    encoded = page["backgroundImage"]
                    if (not isinstance(encoded, str) or not 44 <= len(encoded) <= 16 * 1024 * 1024
                            or not valid_png_header(base64.b64decode(encoded[:44], validate=True))):
                        raise ValueError()
                positioned = page.get("backgroundBlocks")
                if (not isinstance(positioned, list) or any(not isinstance(x, str) for x in positioned)
                        or len(positioned) != len(set(positioned))
                        or not set(positioned).issubset({b["id"] for b in page["blocks"]})):
                    raise ValueError()
            elif page.get("backgroundBlocks") not in (None, []):
                raise ValueError()
            if "layoutRightEdges" in page:
                edges = page["layoutRightEdges"]
                if (not isinstance(edges, dict) or not set(edges).issubset(page.get("backgroundBlocks", []))
                        or any(type(v) not in (int, float) or not math.isfinite(v) or not 0 < v <= page["width"]
                               for v in edges.values())):
                    raise ValueError()
            if "layoutBottomEdges" in page:
                bottoms = page["layoutBottomEdges"]
                if (not isinstance(bottoms, dict) or not set(bottoms).issubset(page.get("backgroundBlocks", []))
                        or any(type(v) not in (int, float) or not math.isfinite(v) or not 0 < v <= page["height"]
                               for v in bottoms.values())):
                    raise ValueError()
            if "cellLayouts" in page:
                cells = page["cellLayouts"]
                allowed = {b["id"] for b in page["blocks"] if b.get("sourceType") == "table_cell"}
                if not isinstance(cells, dict) or not set(cells).issubset(allowed.intersection(page.get("backgroundBlocks", []))):
                    raise ValueError()
                for cell in cells.values():
                    if (not isinstance(cell, dict) or cell.get("alignment") not in ("left", "center", "right")
                            or any(type(cell.get(k)) not in (int, float) for k in ("left", "right"))
                            or not 0 <= cell["left"] < cell["right"] <= page["width"]):
                        raise ValueError()
            if "backgroundFillBlocks" in page:
                filled = page["backgroundFillBlocks"]
                if (not has_background or not isinstance(filled, list)
                        or any(not isinstance(x, str) for x in filled)
                        or len(filled) != len(set(filled)) or not set(filled).issubset(page["backgroundBlocks"])):
                    raise ValueError()
                for block in page["blocks"]:
                    if block["id"] not in filled:
                        continue
                    color = block.get("backgroundColor")
                    if (not isinstance(color, list) or len(color) != 3
                            or any(type(v) not in (int, float) or not math.isfinite(v) or not 0 <= v <= 255 for v in color)):
                        raise ValueError()
        selected = artifact.get("selectedPages")
        if not numbers or not isinstance(selected, list) or any(type(p) is not int for p in selected) or set(selected) != numbers or len(selected) != len(numbers):
            raise ValueError()
        return artifact
    except (OSError, ValueError, TypeError, KeyError, AttributeError, UnicodeError):
        raise AppError("对照阅读文件无效或与原文不匹配。") from None


def _is_parse_failed_page(page):
    if "parseFailed" in page:
        return page["parseFailed"] is True
    error = page.get("error") or ""
    return page.get("status") == "source_fallback" and ("解析未完成" in error or "解析失败" in error)


def _retryable_pages(artifact):
    return [p["pageNumber"] - 1 for p in artifact.get("pages", ()) if _is_parse_failed_page(p)][:50]


def _build_snapshot(artifact):
    pages_by_number = {p["pageNumber"]: p for p in artifact.get("pages", ())}
    return (artifact, pages_by_number, _retryable_block_ids(artifact), _retryable_pages(artifact))


def _apply_layout_sidecar(reading_file: Path, artifact: dict, expected_sha: str | None) -> dict:
    """Hydrate legacy pages from immutable layout-cache.json sidecar when present."""
    if not expected_sha or not any(_needs_legacy_layout(p) for p in artifact.get("pages", ())):
        return artifact
    sidecar = reading_file.with_name("layout-cache.json")
    if not sidecar.is_file() or not _unredirected(sidecar):
        return artifact
    try:
        if sidecar.stat().st_size > 16 * 1024 * 1024:
            return artifact
        payload = json.loads(sidecar.read_text(encoding="utf-8"))
        if payload.get("schemaVersion") != 1 or payload.get("readingSHA256") != expected_sha:
            return artifact
        edges_by_page = payload.get("layoutRightEdges") or {}
        cells_by_page = payload.get("cellLayouts") or {}
        if not isinstance(edges_by_page, dict):
            return artifact
        for page in artifact.get("pages", ()):
            key = str(page.get("pageNumber"))
            if key not in edges_by_page or not isinstance(edges_by_page[key], dict):
                continue
            allowed = set(page.get("backgroundBlocks") or ())
            width = page.get("width", 0)
            page["layoutRightEdges"] = {
                k: v for k, v in edges_by_page[key].items()
                if k in allowed and type(v) in (int, float) and math.isfinite(v) and 0 < v <= width
            }
            raw_cells = cells_by_page.get(key) if isinstance(cells_by_page, dict) else None
            if isinstance(raw_cells, dict):
                cell_ids = {b["id"] for b in page.get("blocks", ()) if b.get("sourceType") == "table_cell"} & allowed
                page["cellLayouts"] = {
                    k: v for k, v in raw_cells.items()
                    if k in cell_ids and isinstance(v, dict)
                    and v.get("alignment") in ("left", "center", "right")
                    and type(v.get("left")) in (int, float) and type(v.get("right")) in (int, float)
                    and 0 <= v["left"] < v["right"] <= width
                }
            else:
                page.setdefault("cellLayouts", {})
    except (OSError, ValueError, TypeError, KeyError):
        return artifact
    return artifact


def _committed_snapshot_for_doc(root, doc):
    path = doc.get("reading_path")
    expected = Path(root) / "documents" / doc["id"] / "results"
    if not path or not _inside(path, expected):
        raise AppError("尚未生成对照阅读稿。")
    try:
        if verified_sha256(doc["input_path"]) != doc["input_sha256"]:
            raise AppError("原文发生变化，无法对应阅读稿。")
        actual_reading_sha = verified_sha256(path)
        if doc.get("reading_sha256") and actual_reading_sha != doc["reading_sha256"]:
            raise AppError("对照阅读文件发生变化，请重新生成。")
    except OSError:
        raise AppError("原文或阅读稿文件不可用，请重新打开文档。") from None
    reading_file = Path(path).absolute()
    if _unredirected(reading_file):
        try:
            stat = reading_file.stat()
            sidecar = reading_file.with_name("layout-cache.json")
            sidecar_stamp = (sidecar.stat().st_mtime_ns, sidecar.stat().st_size) if sidecar.is_file() else None
            stamp = (stat.st_mtime_ns, stat.st_size, doc["input_sha256"], doc["page_count"], sidecar_stamp)
            cached = _ARTIFACT_CACHE.get(reading_file)
            if cached is not None and cached[0] == stamp:
                _ARTIFACT_CACHE.move_to_end(reading_file)
                return doc, cached[1]
            artifact = _apply_layout_sidecar(reading_file, read_artifact(reading_file, doc), actual_reading_sha)
            snapshot = _build_snapshot(artifact)
            _ARTIFACT_CACHE[reading_file] = (stamp, snapshot)
            while len(_ARTIFACT_CACHE) > 8:
                _ARTIFACT_CACHE.popitem(last=False)
            return doc, snapshot
        except OSError:
            pass
    artifact = _apply_layout_sidecar(reading_file, read_artifact(path, doc), actual_reading_sha)
    return doc, _build_snapshot(artifact)


def committed_artifact_for_doc(root, doc):
    doc, snapshot = _committed_snapshot_for_doc(root, doc)
    return doc, snapshot[0]


def committed_artifact(store, document_id):
    return committed_artifact_for_doc(store.root, store.get(document_id))


def commit_reading(store, document_id, attempt_id, event):
    doc = store.get(document_id)
    if (doc.get("attempt_id") != attempt_id or doc["status"] != "running"
            or event.get("attemptId") != attempt_id or event.get("type") != "result"
            or event.get("artifactType") != ARTIFACT_TYPE or not isinstance(event.get("jobId"), str) or not event["jobId"]):
        raise AppError("对照阅读结果与当前任务不匹配。")
    staging = store.root / "documents" / document_id / "attempts" / attempt_id
    reading = Path(event.get("readingPath", "")).absolute()
    manifest_path = Path(event.get("manifestPath", "")).absolute()
    if (not _unredirected(staging) or not all(_inside(p, staging) and _unredirected(p) and p.is_file() for p in (reading, manifest_path))
            or reading.parent != manifest_path.parent):
        raise AppError("对照阅读输出路径超出任务目录。")
    if sha256(doc["input_path"]) != doc["input_sha256"]:
        raise AppError("原文发生变化，未提交阅读稿。")
    artifact = read_artifact(reading, doc)
    digest = sha256(reading)
    try:
        if manifest_path.stat().st_size > 1024 * 1024:
            raise ValueError()
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        if (manifest.get("protocolVersion") != 1 or manifest.get("artifactType") != ARTIFACT_TYPE
                or manifest.get("attemptId") != attempt_id or manifest.get("jobId") != event["jobId"]
                or manifest.get("sourceSHA256") != doc["input_sha256"] or manifest.get("sourcePages") != doc["page_count"]
                or manifest.get("readingSHA256") != digest or event.get("readingSHA256") != digest):
            raise ValueError()
    except (OSError, ValueError, TypeError, AttributeError):
        raise AppError("对照阅读清单与当前任务不匹配。") from None
    files = {"reading.json": (reading, digest)}
    for page in artifact["pages"]:
        if background_digest := page.get("backgroundSHA256"):
            background = background_path(reading, page["pageNumber"])
            try:
                read_background_file(background, background_digest)
            except (OSError, ValueError):
                raise AppError(f"阅读稿第 {page['pageNumber']} 页背景文件不可用或校验失败。") from None
            files[background.name] = (background, background_digest)
    blocks = [block for page in artifact["pages"] for block in page["blocks"]]
    source_language, target_language = artifact.get("sourceLanguage", "en"), artifact.get("targetLanguage", "zh")
    return store.publish_result(document_id, attempt_id, manifest, files,
                                lambda destination: dict(status=artifact["status"], last_error=None, reading_path=str(destination / "reading.json"),
                                                         reading_sha256=digest, reading_source_language=source_language,
                                                         reading_target_language=target_language,
                                                         reading_translate_tables=artifact.get("translateTables", True),
                                                         reading_pages=artifact["selectedPages"],
                                                         reading_failed_blocks=sum(b["status"] == "source_fallback" for b in blocks),
                                                         source_language=source_language, target_language=target_language))


def _formula_markers(text):
    return sorted(re.findall(r"\[\[PBM_.*?(?:\]\]|$)", text, flags=re.MULTILINE))


def _retryable_block_ids(artifact):
    # Prioritize hard source_fallback failures before returned-source blocks so
    # documents with >1000 retryable blocks recover real failures first.
    hard_failed = []
    returned_source_ids = []
    for page in artifact.get("pages", ()):
        if _is_parse_failed_page(page):
            continue
        for block in page.get("blocks", ()):
            if block.get("editedByUser") is True:
                continue
            status = block.get("status")
            if status == "source_fallback":
                hard_failed.append(block["id"])
                continue
            source = (block.get("sourceText") or "").strip()
            translated = (block.get("translatedText") or "").strip()
            returned_source = (status == "preserved" and bool(block.get("model"))) or (
                status == "translated" and bool(source) and translated == source
            )
            if returned_source:
                returned_source_ids.append(block["id"])
    return (hard_failed + returned_source_ids)[:1000]


def update_reading_block(store, document_id, block_id, translated_text):
    doc = store.get(document_id)
    if doc["status"] in ("running", "cancelling"):
        raise AppError("当前文档正在翻译，请完成后再修改译文。")
    if not isinstance(block_id, str) or not block_id or len(block_id) > 256:
        raise AppError("段落标识无效。")
    if not isinstance(translated_text, str):
        raise AppError("译文内容无效。")
    trimmed = translated_text.strip()
    if not trimmed or len(trimmed) > 100_000:
        raise AppError("译文不能为空，且不能超过 100,000 字符。")
    doc, original_artifact = committed_artifact(store, document_id)
    artifact = copy.deepcopy(original_artifact)
    found = False
    edited_page = None
    needs_bg_rebuild = False
    for page in artifact["pages"]:
        for block in page["blocks"]:
            if block["id"] != block_id:
                continue
            if block.get("kind") in ("formula", "figure", "code"):
                raise AppError("此类原页区域不支持直接修改译文。")
            formulas = block.get("inlineMath") or []
            if formulas:
                source_template = block.get("sourceTemplate") or ""
                if _formula_markers(trimmed) != _formula_markers(source_template):
                    raise AppError("请保留原有的行内公式占位符（[[PBM_...]]）不变。")
                block["translatedTemplate"] = trimmed
                readable = trimmed
                for formula in formulas:
                    readable = readable.replace(formula["token"], "$" + formula.get("latex", "") + "$")
                block["translatedText"] = readable
            else:
                block["translatedText"] = trimmed
                block.pop("translatedTemplate", None)
            block["status"] = "translated"
            block["editedByUser"] = True
            block.pop("error", None)
            if page["blocks"]:
                page["status"] = "partial" if any(b["status"] == "source_fallback" for b in page["blocks"]) else "completed"
            edited_page = page
            bg_blocks = page.get("backgroundBlocks")
            needs_bg_rebuild = (
                (bg_blocks is None or block_id not in bg_blocks)
                and block.get("kind") in ("text", "heading", "list")
            )
            found = True
            break
        if found:
            break
    if not found:
        raise AppError("未找到需要编辑的译文段落。")
    blocks = [b for p in artifact["pages"] for b in p["blocks"]]
    failed_blocks = sum(b["status"] == "source_fallback" for b in blocks)
    failed_pages = sum(p.get("status") == "source_fallback" for p in artifact["pages"])
    artifact["status"] = "partial" if failed_blocks or failed_pages else "completed"
    artifact["translatedBlocks"] = sum(b["status"] == "translated" for b in blocks)
    artifact["failedBlocks"] = failed_blocks
    artifact["preservedBlocks"] = sum(b["status"] == "preserved" for b in blocks)
    artifact["failedPages"] = failed_pages
    artifact["updatedAt"] = datetime.now(timezone.utc).isoformat()
    attempt_id = str(uuid.uuid4())
    previous_reading = Path(doc["reading_path"])
    with tempfile.TemporaryDirectory(prefix=".pagebridge-edit-", dir=previous_reading.parent.parent) as stage_dir:
        staged_reading = Path(stage_dir) / "reading.json"
        if needs_bg_rebuild and edited_page is not None:
            from reading_background import add_page_background
            add_page_background(Path(doc["input_path"]), edited_page, reading_path=staged_reading)
        atomic_json(staged_reading, artifact)
        read_artifact(staged_reading, doc)
        digest = sha256(staged_reading)
        files = {"reading.json": (staged_reading, digest)}
        for page in artifact["pages"]:
            if background_digest := page.get("backgroundSHA256"):
                staged_bg = background_path(staged_reading, page["pageNumber"])
                background = staged_bg if staged_bg.is_file() else background_path(previous_reading, page["pageNumber"])
                try:
                    read_background_file(background, background_digest)
                except (OSError, ValueError):
                    raise AppError(f"阅读稿第 {page['pageNumber']} 页背景文件不可用或校验失败。") from None
                files[background.name] = (background, background_digest)
        source_language, target_language = artifact.get("sourceLanguage", "en"), artifact.get("targetLanguage", "zh")
        manifest = dict(protocolVersion=1, jobId=document_id, attemptId=attempt_id, artifactType=ARTIFACT_TYPE,
                        sourceSHA256=doc["input_sha256"], sourcePages=doc["page_count"], readingSHA256=digest,
                        selectedPages=artifact["selectedPages"], sourceLanguage=source_language,
                        targetLanguage=target_language, status=artifact["status"])
        return store.publish_result(document_id, attempt_id, manifest, files,
                                    lambda destination: dict(status=artifact["status"], last_error=None,
                                                             reading_path=str(destination / "reading.json"),
                                                             reading_sha256=digest,
                                                             reading_source_language=source_language,
                                                             reading_target_language=target_language,
                                                             reading_translate_tables=artifact.get("translateTables", True),
                                                             reading_pages=artifact["selectedPages"],
                                                             reading_failed_blocks=failed_blocks,
                                                             attempt_id=attempt_id,
                                                             source_language=source_language,
                                                             target_language=target_language))


def _needs_legacy_layout(page):
    if not page or not page.get("backgroundBlocks"):
        return False
    has_cells = any(b.get("sourceType") == "table_cell" for b in page.get("blocks", ()))
    return "layoutRightEdges" not in page or (has_cells and "cellLayouts" not in page)


def persist_legacy_layouts(root, doc, lock_fn):
    """Persist measured layoutRightEdges / cellLayouts once into immutable layout-cache.json sidecar."""
    reading_path_str = doc.get("reading_path")
    if not reading_path_str:
        return
    reading_file = Path(reading_path_str).absolute()
    if not _unredirected(reading_file):
        return
    try:
        expected_sha = doc.get("reading_sha256") or verified_sha256(reading_file)
        doc_now, artifact = committed_artifact_for_doc(root, doc)
    except (AppError, OSError):
        return
    legacy_pages = [p for p in artifact.get("pages", ()) if _needs_legacy_layout(p)]
    if not legacy_pages:
        return
    edges_by_page = {}
    cells_by_page = {}
    with pymupdf.open(doc_now["input_path"]) as pdf:
        for page in legacy_pages:
            edges, cells = saved_layouts(page, pdf[page["pageNumber"] - 1], reading_path_str)
            key = str(page["pageNumber"])
            edges_by_page[key] = edges
            cells_by_page[key] = cells
    sidecar = reading_file.with_name("layout-cache.json")
    payload = {
        "schemaVersion": 1,
        "readingSHA256": expected_sha,
        "layoutRightEdges": edges_by_page,
        "cellLayouts": cells_by_page,
    }
    with lock_fn(root):
        from .core import DocumentStore
        store = DocumentStore(root)
        current = store.get(doc["id"])
        if (current.get("status") in ("running", "cancelling")
                or current.get("reading_path") != reading_path_str
                or (current.get("reading_sha256") and current.get("reading_sha256") != expected_sha)):
            return
        atomic_json(sidecar, payload)
        _ARTIFACT_CACHE.pop(reading_file, None)


def page_result_for_doc(root, doc, request, lock_fn=None):
    doc, (artifact, pages_by_number, retryable_block_ids, retryable_pages) = _committed_snapshot_for_doc(root, doc)
    number = request.get("page", 0)
    if type(number) is not int or not 0 <= number < doc["page_count"]:
        raise AppError("阅读页码超出原文范围。")
    selected = pages_by_number.get(number + 1)
    # The canvas and the original raster use the same rotated CropBox geometry,
    # including pages outside this translation's selection.
    blocks = copy.deepcopy(selected["blocks"]) if selected else []
    root_stub = type("_StoreRoot", (), {"root": Path(root)})()
    background_image = _background_image(root_stub, doc, selected) if selected else None
    needs_persist = lock_fn is not None and _needs_legacy_layout(selected)
    with pymupdf.open(doc["input_path"]) as pdf:
        source = pdf[number]
        rect = source.rect
        _add_source_font_sizes(source, blocks)
        _enrich_inline_math(root_stub, doc, number, source, blocks)
        edges, cells = saved_layouts(selected, source, doc["reading_path"]) if selected else ({}, {})
        bottoms = saved_bottom_edges(selected, doc["reading_path"], edges) if selected else {}
    if needs_persist:
        try:
            persist_legacy_layouts(root, doc, lock_fn)
        except Exception:
            pass
    decoration_image, decoration_error = None, None
    if selected and selected.get("decorations") and not background_image:
        try:
            decoration_image = _decoration_image(root_stub, doc, selected)
        except (OSError, ValueError, TypeError, KeyError, RuntimeError):
            decoration_error = "边框预览暂时无法恢复，原 PDF 仍可阅读。"
    include_decorations = request.get("include_decorations") is not False
    return dict(page=number, page_count=doc["page_count"], selected_pages=artifact["selectedPages"],
                width=rect.width, height=rect.height,
                decorations=(selected.get("decorations", []) if selected else []) if include_decorations else [],
                decorationsImage=decoration_image, decorations_error=decoration_error,
                backgroundImage=background_image, backgroundBlocks=selected.get("backgroundBlocks") if selected else None,
                layoutRightEdges=edges, layoutBottomEdges=bottoms, cellLayouts=cells,
                status=artifact["status"], page_status=selected.get("status", "completed") if selected else "not_selected",
                error=selected.get("error") if selected else None, blocks=blocks,
                retryable_block_ids=retryable_block_ids,
                retryable_pages=retryable_pages,
                source_sha256=doc["input_sha256"], artifact_sha256=doc["reading_sha256"])


def page_result(store, request):
    return page_result_for_doc(store.root, store.get(request["document_id"]), request)


def _enrich_inline_math(store, document, page_number, source, blocks):
    """Attach derived linear-math segments or cached 288-DPI crops for complex 2D math."""
    area = pymupdf.Rect(0, 0, source.rect.width, source.rect.height)
    origin = source.rect.tl
    for block in blocks:
        formulas = block.get("inlineMath")
        if not isinstance(formulas, list) or not formulas:
            continue
        for formula in formulas:
            if not isinstance(formula, dict):
                continue
            formula.pop("segments", None)
            formula.pop("cropPath", None)
            formula.pop("cropWidth", None)
            formula.pop("cropHeight", None)
            latex = formula.get("latex", "")
            segments = parse_linear_math(latex) if isinstance(latex, str) else None
            if segments:
                formula["segments"] = segments
                continue
            bbox = formula.get("bbox")
            if (not isinstance(bbox, list) or len(bbox) != 4
                    or any(type(v) not in (int, float) or not math.isfinite(v) for v in bbox)):
                continue
            clip = (pymupdf.Rect(bbox) + (-0.6, -0.4, 0.6, 0.4)) & area
            if clip.is_empty:
                continue
            digest = hashlib.sha256(json.dumps([
                document["input_sha256"], page_number,
                [round(v, 3) for v in (clip.x0, clip.y0, clip.x1, clip.y1)],
                "math-crop-v1",
            ]).encode()).hexdigest()[:24]
            try:
                target = _cached_preview(store, f"math-crop-{digest}.png")
                if not target.exists():
                    pix = source.get_pixmap(
                        matrix=pymupdf.Matrix(4.0, 4.0),
                        clip=clip + (origin.x, origin.y, origin.x, origin.y),
                        colorspace=pymupdf.csRGB,
                        alpha=False,
                    )
                    atomic_file(target, pix.save)
                formula["cropPath"] = str(target)
                formula["cropWidth"] = clip.width
                formula["cropHeight"] = clip.height
            except (OSError, ValueError, RuntimeError, pymupdf.mupdf.FzErrorBase):
                continue


def _add_source_font_sizes(page, blocks):
    """Match the Mac reader's character-weighted median source font per region.

    This is display metadata derived from the owned original PDF, never a
    change to the immutable reading artifact. Regions without native fonts
    (scans, rotated pages) use an estimate from their area and character count.
    """
    for block in blocks:
        block.pop("sourceFontSize", None)
        block.pop("sourceLineHeightRatio", None)
    positioned = [b for b in blocks if b.get("kind") in {"text", "heading", "list"} and b.get("bbox")]
    if not positioned:
        return
    raw = {} if page.rotation % 360 else page.get_text("rawdict", flags=pymupdf.TEXTFLAGS_RAWDICT & ~pymupdf.TEXT_PRESERVE_IMAGES)
    origin = page.rect.tl
    glyphs = []
    lines = []
    for native in raw.get("blocks", []):
        for line in native.get("lines", []):
            line_spans = []
            for span in line.get("spans", []):
                size = span.get("size", 0)
                if not isinstance(size, (int, float)) or not math.isfinite(size) or size <= 0:
                    continue
                span_bold = bool(span.get("flags", 0) & pymupdf.TEXT_FONT_BOLD)
                if not span_bold:
                    explicit = explicit_font_weight(span.get("font", ""))
                    if explicit is not None:
                        span_bold = explicit
                    else:
                        span_bold = None
                has_visible_char = False
                for char in span.get("chars", []):
                    c = char.get("c")
                    if not c or "bbox" not in char:
                        continue
                    rect = pymupdf.Rect(char["bbox"]) + (-origin.x, -origin.y, -origin.x, -origin.y)
                    if not c.isspace():
                        has_visible_char = True
                    glyphs.append(((rect.tl + rect.br) / 2, size, span_bold))
                if has_visible_char and "origin" in span:
                    line_spans.append((span["origin"][1] - origin.y, size))
            if line_spans and "bbox" in line:
                lbox = pymupdf.Rect(line["bbox"]) + (-origin.x, -origin.y, -origin.x, -origin.y)
                dominant_y, dominant_sz = max(line_spans, key=lambda item: item[1])
                lines.append(((lbox.tl + lbox.br) / 2, dominant_y, dominant_sz))
    page_area = pymupdf.Rect(0, 0, page.rect.width, page.rect.height)
    for block in positioned:
        bounds = pymupdf.Rect(block["bbox"]) & page_area
        matched = [(size, bold) for point, size, bold in glyphs if bounds.contains(point)]
        sizes = sorted(size for size, _ in matched)
        if sizes:
            med_size = sizes[len(sizes) // 2]
            block["sourceFontSize"] = med_size
            bold_votes = Counter(bold for _, bold in matched if bold is not None)
            if bold_votes and sum(bold_votes.values()) * 2 >= len(matched):
                block["sourceBold"] = bold_votes[True] > bold_votes[False]
            line_hits = sorted((y, sz) for center, y, sz in lines if bounds.contains(center))
            if len(line_hits) >= 3 and med_size > 0:
                baselines = []
                for y, _ in line_hits:
                    if not baselines or y - baselines[-1] > 0.35 * med_size:
                        baselines.append(y)
                deltas = [b - a for a, b in zip(baselines, baselines[1:]) if 0.95 * med_size <= (b - a) <= 2.0 * med_size]
                if len(deltas) >= 2:
                    block["sourceLineHeightRatio"] = round(statistics.median(deltas) / med_size, 3)
        elif estimate := estimated_font_size(block):
            block["sourceFontSize"] = estimate


def _cached_preview(store, name):
    cache = store.root / "preview-cache"
    if not _unredirected(cache):
        raise AppError("预览缓存目录被重定向。")
    cache.mkdir(exist_ok=True)
    target = cache / name
    if target.exists() and not _unredirected(target):
        raise AppError("预览缓存文件被重定向。")
    return target


def _background_image(store, document, page):
    reading = document["reading_path"]
    if digest := page.get("backgroundSHA256"):
        path = background_path(reading, page["pageNumber"])
        target = Path(path).absolute()
        try:
            if _unredirected(target) and target.is_file():
                stat = target.stat()
                stamp = (stat.st_mtime_ns, stat.st_size, digest)
                if _VERIFIED_BACKGROUNDS.get(target) == stamp:
                    _VERIFIED_BACKGROUNDS.move_to_end(target)
                    return str(path)
                read_background_file(path, digest)
                _VERIFIED_BACKGROUNDS[target] = stamp
                while len(_VERIFIED_BACKGROUNDS) > 256:
                    _VERIFIED_BACKGROUNDS.popitem(last=False)
                return str(path)
            read_background_file(path, digest)
        except (OSError, ValueError):
            raise AppError(f"阅读稿第 {page['pageNumber']} 页背景文件不可用或校验失败。") from None
        return str(path)
    if not page.get("backgroundImage"):
        return None
    key = hashlib.sha256((document["reading_sha256"] + str(page["pageNumber"])).encode()).hexdigest()
    target = _cached_preview(store, "reading-background-" + key + ".png")
    if not target.exists():
        data = read_background(reading, page)
        atomic_file(target, lambda name: Path(name).write_bytes(data))
    return str(target)


def _decoration_image(store, document, page):
    """Restore source pixels along paths, never repaint alpha or fill regions.

    Paths use displayed page-local points. Strokes expand by half a point;
    fill boundaries use a one-point band.
    """
    key = hashlib.sha256(json.dumps([document["input_sha256"], document["reading_sha256"], page["pageNumber"], "decoration-mask-v4-local-paths"]).encode()).hexdigest()
    target = _cached_preview(store, "reading-decorations-" + key + ".png")
    if target.exists():
        return str(target)
    with pymupdf.open(document["input_path"]) as pdf, pymupdf.open() as mask_pdf:
        source = pdf[page["pageNumber"] - 1]
        origin = source.rect.tl
        mask = mask_pdf.new_page(width=source.rect.width, height=source.rect.height)
        mask.draw_rect(mask.rect, color=None, fill=(0, 0, 0))
        # finish() isolates each path's drawing state and accumulates commands.
        # Commit that stream once: thousands of page /Contents insertions make
        # dense vector pages disproportionately slow without changing pixels.
        shape = mask.new_shape()
        for decoration in page["decorations"]:
            current = start = None
            for command in decoration["commands"]:
                operation, points = command["op"], command["points"]
                if any(not isinstance(value, (int, float)) or not math.isfinite(value) for value in points):
                    raise ValueError("Invalid decoration coordinate")
                if operation == "M" and len(points) == 2:
                    current = start = pymupdf.Point(points)
                elif operation == "L" and len(points) == 2 and current is not None:
                    end = pymupdf.Point(points); shape.draw_line(current, end); current = end
                elif operation == "C" and len(points) == 6 and current is not None:
                    end = pymupdf.Point(points[4:6])
                    shape.draw_bezier(current, pymupdf.Point(points[:2]), pymupdf.Point(points[2:4]), end); current = end
                elif operation == "Z" and not points and current is not None and start is not None:
                    shape.draw_line(current, start); current = start
                else:
                    raise ValueError("Invalid decoration command")
            width = decoration.get("width", 0)
            dash = decoration.get("dash", [])
            phase = decoration.get("dashPhase", 0)
            if not math.isfinite(width) or width < 0 or not math.isfinite(phase) or any(not math.isfinite(value) or value < 0 for value in dash):
                raise ValueError("Invalid decoration stroke")
            dashes = "[" + " ".join(str(value) for value in dash) + "] " + str(phase) if dash else None
            band_width = 1 if decoration.get("kind") == "fill_boundary" else width + .5
            shape.finish(color=(1, 1, 1), width=band_width, dashes=dashes, lineCap=decoration.get("lineCap", 0),
                         lineJoin=decoration.get("lineJoin", 0), closePath=False)
        shape.commit()
        # Inline formula pictures move with their translated paragraph. Do not
        # restore a fraction bar (or another native path) at its old location.
        for block in page["blocks"]:
            if (block.get("kind") not in {"text", "heading", "list"} or block.get("status") != "translated"
                    or not (block.get("translatedText") or "").strip()):
                continue
            for formula in block.get("inlineMath", []):
                bbox = formula.get("bbox")
                if not bbox or len(bbox) != 4:
                    continue
                rect = (pymupdf.Rect(bbox) + (-.75, -.75, .75, .75)) & mask.rect
                if not rect.is_empty:
                    mask.draw_rect(rect, color=None, fill=(0, 0, 0))
        scale = min(1800 / source.rect.width, 2400 / source.rect.height)
        matrix = pymupdf.Matrix(scale, scale)
        original = source.get_pixmap(matrix=matrix, colorspace=pymupdf.csRGB, alpha=False)
        # Native paths use the displayed page's coordinates, which can start
        # away from (0, 0). Match the original raster's exact device rectangle,
        # including fractional-origin rounding; resizing a mask would move lines.
        mask_matrix = pymupdf.Matrix(scale, scale).pretranslate(origin.x, origin.y)
        stencil = mask.get_pixmap(matrix=mask_matrix, colorspace=pymupdf.csGRAY, alpha=False)
        restored = pymupdf.Pixmap(original, stencil)
        atomic_file(target, restored.save)
    return str(target)

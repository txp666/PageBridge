"""Detect and schedule cross-column / cross-page prose continuations without merging bboxes.

Physical block ownership (bbox, inlineMath tokens, manual edits, and single-block retries)
always stays strictly on the original block. This module only establishes logical reading
continuity between consecutive prose blocks so translation preserves fluent cross-boundary
grammar.
"""
from __future__ import annotations

from dataclasses import dataclass
import math
import re

import pymupdf

from reading_layout import estimated_font_size

TRANSPARENT_KINDS = frozenset({"figure", "table", "formula", "code"})
TRANSPARENT_SOURCE_TYPES = frozenset({
    "page_number",
    "native_table",
    "table_cell",
    "table_caption",
    "table_footnote",
    "figure_caption",
    "figure_footnote",
})
MAX_JOINT_PAIR_CHARS = 3200
_ABBREV_END_RE = re.compile(
    r"(?i)(?:^|[\s(\[])(?:e\.g|i\.e|vs|cf|al|fig|figs|eq|eqs|no|nos|dr|prof|mr|mrs|ms|sp|spp|var|ref|refs|vol|pp|st|approx|ca|etc)\.$"
)
_NEW_STRUCTURE_START_RE = re.compile(
    r"^(?:(?i:(?:Fig(?:ure)?\.?|Table|Scheme|Box|Algorithm|Supplementary\s+(?:Fig(?:ure)?|Table|Dataset))\s*\d+[:.])"
    r"|[•◦▪▸►]\s+"
    r"|\d+(?:\.\d+)+\s+[A-Z]"
    r"|\d+\.\s+[A-Z])"
)
_HANGING_WORD_RE = re.compile(
    r"(?i)\b(?:the|a|an|of|in|on|at|to|for|with|by|from|and|or|as|than|that|which|whose|"
    r"between|into|during|under|over|through|was|were|is|are|be|been|have|has|had|"
    r"when|while|if|although|though|because|since|whereas|where|after|before|including|such)\s*$"
)
_OPEN_SUBORDINATE_RE = re.compile(
    r"(?i)^(?:(?:moreover|furthermore|however|in addition|additionally|meanwhile|similarly|consequently|therefore|thus),?\s+)?"
    r"(?:when|while|if|although|though|because|since|whereas|unless|until|after|before)\b"
)


@dataclass(frozen=True)
class Continuation:
    left_id: str
    right_id: str
    left_page: int
    right_page: int
    same_page: bool
    confidence: str  # "joint" | "context_only"


@dataclass(frozen=True)
class TranslationUnit:
    blocks: tuple[dict, ...]
    prev_context: dict | None = None
    next_context: dict | None = None


def _valid_rect(bbox) -> pymupdf.Rect | None:
    if (isinstance(bbox, list) and len(bbox) == 4
            and all(type(v) in (int, float) and math.isfinite(v) for v in bbox)
            and bbox[0] < bbox[2] and bbox[1] < bbox[3]):
        return pymupdf.Rect(bbox)
    return None


def _is_numeric_fragment(text: str) -> bool:
    return text.strip().replace(".", "").isdecimal()


def is_transparent_float(block: dict) -> bool:
    return (block.get("kind") in TRANSPARENT_KINDS
            or block.get("sourceType") in TRANSPARENT_SOURCE_TYPES)


def is_peripheral_furniture(
    block: dict,
    page_width: float,
    page_height: float,
    figure_table_rects: list[pymupdf.Rect],
) -> bool:
    """Skip page marginalia, running headers/footers, and figure-internal native text."""
    rect = _valid_rect(block.get("bbox"))
    if rect is None:
        return False
    source_type = block.get("sourceType")
    if source_type == "native_text":
        center = (rect.tl + rect.br) / 2
        area = max(1e-6, rect.get_area())
        for ft in figure_table_rects:
            if ft.contains(center) or (rect & ft).get_area() / area >= 0.5:
                return True
        if page_height > 0 and (rect.y1 <= 0.08 * page_height or rect.y0 >= 0.92 * page_height):
            return True
        if page_width > 0 and (rect.x1 <= 0.10 * page_width or rect.x0 >= 0.90 * page_width):
            return True
        return False
    if block.get("kind") != "text" or source_type is not None:
        return False
    text = (block.get("sourceText") or "").strip()
    if page_width > 0:
        near_side_edge = rect.x0 >= 0.88 * page_width or rect.x1 <= 0.12 * page_width
        narrow = rect.width <= max(28.0, 0.06 * page_width)
        vertical_strip = rect.height >= 4.0 * max(1.0, rect.width)
        if near_side_edge and narrow and (vertical_strip or len(text) <= 80):
            return True
    if page_height > 0:
        near_top_or_bottom = rect.y1 <= 0.065 * page_height or rect.y0 >= 0.935 * page_height
        single_line = rect.height <= max(22.0, 0.03 * page_height)
        if near_top_or_bottom and single_line and len(text) <= 140:
            return True
    return False


def is_candidate_prose(block: dict) -> bool:
    if block.get("kind") != "text" or block.get("sourceType") is not None:
        return False
    text = (block.get("sourceText") or "").strip()
    if not text or _is_numeric_fragment(text):
        return False
    return _valid_rect(block.get("bbox")) is not None


def extract_page_links(pdf_source, page_numbers) -> dict[int, list[pymupdf.Rect] | None]:
    """Return page-local link rectangles (1-based page number -> list[Rect], or None if unreadable)."""
    result: dict[int, list[pymupdf.Rect] | None] = {}
    unique_pages = sorted(set(page_numbers or ()))
    if not unique_pages:
        return result
    try:
        with pymupdf.open(pdf_source) as pdf:
            for number in unique_pages:
                if not 1 <= number <= pdf.page_count:
                    continue
                try:
                    page = pdf[number - 1]
                    origin = page.rect.tl
                    rects = []
                    for link in page.get_links():
                        frm = link.get("from")
                        if frm is None:
                            continue
                        # PyMuPDF get_links() already returns rects in rotated display coordinates.
                        local = pymupdf.Rect(frm) + (-origin.x, -origin.y, -origin.x, -origin.y)
                        if not local.is_empty:
                            rects.append(local)
                    if rects:
                        result[number] = rects
                except Exception:
                    result[number] = None
    except Exception:
        return {number: None for number in unique_pages}
    return result


def has_source_link(block: dict, links) -> bool:
    if not links:
        return False
    rect = _valid_rect(block.get("bbox"))
    if rect is None:
        return False
    return any(rect.intersects(link_rect) for link_rect in links)


def ends_sentence(text: str) -> bool:
    cleaned = (text or "").rstrip()
    while cleaned and cleaned[-1] in "\"'”’)]":
        cleaned = cleaned[:-1].rstrip()
    if not cleaned:
        return True
    last = cleaned[-1]
    if last in ("!", "?", "。", "！", "？", ":", "：", ";", "；"):
        return True
    if last == ".":
        return not bool(_ABBREV_END_RE.search(cleaned))
    return False


def starts_like_new_structure(text: str) -> bool:
    cleaned = (text or "").lstrip()
    if not cleaned:
        return True
    return bool(_NEW_STRUCTURE_START_RE.match(cleaned))


def has_linguistic_continuation(left_text: str, right_text: str, *, continues_prev_flag: bool = False) -> bool:
    if continues_prev_flag:
        return True
    right = (right_text or "").lstrip()
    left = (left_text or "").rstrip()
    if not left or not right:
        return False
    if right[0].islower() or right.startswith(("[[PBM_", "$", ",", ";", ")", "%")):
        return True
    if re.match(r"^\d+(?:[.,]\d+)?(?:\s*%|\s+[a-z])", right):
        return True
    if left[-1] in (",", "-", "–", "—", "(", "["):
        return True
    if _HANGING_WORD_RE.search(left):
        return True
    # Subordinate clause started in left block without reaching a main clause yet
    # (e.g. "Moreover, when the transcriptional profile of the middle COP2").
    tail_clause = re.split(r"(?<=[.?!])\s+", left)[-1].strip()
    if _OPEN_SUBORDINATE_RE.match(tail_clause) and "," not in tail_clause[12:]:
        return True
    return False


def _compatible_geometry(left: dict, right: dict, *, same_page: bool, intervening_floats: list[dict]) -> bool:
    lbox = _valid_rect(left.get("bbox"))
    rbox = _valid_rect(right.get("bbox"))
    if lbox is None or rbox is None:
        return False
    width_ratio = rbox.width / max(1.0, lbox.width)
    if not 0.68 <= width_ratio <= 1.48:
        return False
    fs_l = estimated_font_size(left)
    fs_r = estimated_font_size(right)
    if fs_l and fs_r and not 0.55 <= (fs_r / fs_l) <= 1.80:
        return False
    if same_page:
        # Must transition from a left column to a non-overlapping right column.
        if rbox.x0 < lbox.x1 - 4.0:
            return False
        # Reject if an intervening float geometrically divides the page horizontally
        # between left's bottom and right's top (top/bottom floats sit outside both).
        for flt in intervening_floats:
            fbox = _valid_rect(flt.get("bbox"))
            if fbox is None:
                continue
            if fbox.y0 >= lbox.y1 - 2.0 and fbox.y1 <= rbox.y0 + 2.0:
                return False
    return True


def detect_continuations(
    pages: list[dict],
    page_links: dict[int, list[pymupdf.Rect] | None] | None = None,
) -> list[Continuation]:
    """Identify cross-column and cross-page prose continuations across full pages."""
    links_map = page_links or {}
    continuations: list[Continuation] = []
    ordered_pages = sorted(pages, key=lambda p: p.get("pageNumber", 0))
    page_edges: dict[int, tuple[dict | None, dict | None]] = {}

    for page in ordered_pages:
        pno = page.get("pageNumber", 0)
        if page.get("status") == "source_fallback":
            continue
        page_width = float(page.get("width") or 0)
        page_height = float(page.get("height") or 0)
        figure_table_rects = [
            rect for b in page.get("blocks", [])
            if b.get("kind") in ("figure", "table") and (rect := _valid_rect(b.get("bbox"))) is not None
        ]
        first_prose = None
        seen_barrier_before_first = False
        prev_prose = None
        intervening_floats: list[dict] = []
        last_prose = None
        seen_barrier_after_last = False

        for block in page.get("blocks", []):
            if is_transparent_float(block):
                if prev_prose is not None:
                    intervening_floats.append(block)
                continue
            if is_peripheral_furniture(block, page_width, page_height, figure_table_rects):
                continue
            if not is_candidate_prose(block):
                if first_prose is None:
                    seen_barrier_before_first = True
                if last_prose is not None:
                    seen_barrier_after_last = True
                prev_prose = None
                intervening_floats.clear()
                continue

            if first_prose is None and not seen_barrier_before_first:
                first_prose = block
            last_prose = block
            seen_barrier_after_last = False

            if prev_prose is not None:
                left_text = prev_prose["sourceText"]
                right_text = block["sourceText"]
                if (not ends_sentence(left_text)
                        and not block.get("firstLineIndent")
                        and not starts_like_new_structure(right_text)
                        and _compatible_geometry(prev_prose, block, same_page=True, intervening_floats=intervening_floats)
                        and has_linguistic_continuation(left_text, right_text,
                                                        continues_prev_flag=bool(block.get("continuesPrev")))):
                    page_link_entry = links_map.get(pno, [])
                    linked = (page_link_entry is None
                              or has_source_link(prev_prose, page_link_entry)
                              or has_source_link(block, page_link_entry))
                    confidence = ("joint" if (not linked and len(left_text) + len(right_text) <= MAX_JOINT_PAIR_CHARS)
                                  else "context_only")
                    continuations.append(Continuation(
                        left_id=prev_prose["id"],
                        right_id=block["id"],
                        left_page=pno,
                        right_page=pno,
                        same_page=True,
                        confidence=confidence,
                    ))
            prev_prose = block
            intervening_floats.clear()

        page_edges[pno] = (first_prose, None if seen_barrier_after_last else last_prose)

    # Cross-page continuations (strictly consecutive page numbers, context-only in v1
    # so cross-page formula coordinates can never leak across pages).
    for prev_page, next_page in zip(ordered_pages, ordered_pages[1:]):
        p1, p2 = prev_page.get("pageNumber", 0), next_page.get("pageNumber", 0)
        if p2 != p1 + 1:
            continue
        left = page_edges.get(p1, (None, None))[1]
        right = page_edges.get(p2, (None, None))[0]
        if left is None or right is None:
            continue
        left_text, right_text = left["sourceText"], right["sourceText"]
        if (not ends_sentence(left_text)
                and not right.get("firstLineIndent")
                and not starts_like_new_structure(right_text)
                and _compatible_geometry(left, right, same_page=False, intervening_floats=[])
                and has_linguistic_continuation(left_text, right_text,
                                                continues_prev_flag=bool(right.get("continuesPrev")))):
            continuations.append(Continuation(
                left_id=left["id"],
                right_id=right["id"],
                left_page=p1,
                right_page=p2,
                same_page=False,
                confidence="context_only",
            ))

    return continuations


def plan_translation_units(
    pending_blocks: list[dict],
    all_blocks_by_id: dict[str, dict],
    continuations: list[Continuation],
) -> list[TranslationUnit]:
    """Partition pending_blocks into disjoint writable units (joint 2-block pairs + single blocks)."""
    pending_ids = {block["id"] for block in pending_blocks}
    by_left = {c.left_id: c for c in continuations}
    by_right = {c.right_id: c for c in continuations}

    joint_partner: dict[str, str] = {}
    claimed: set[str] = set()

    # Priority 1: high-confidence same-page cross-column pairs where both halves are writable.
    for cont in continuations:
        if not cont.same_page or cont.confidence != "joint":
            continue
        if cont.left_id not in pending_ids or cont.right_id not in pending_ids:
            continue
        if cont.left_id in claimed or cont.right_id in claimed:
            continue
        left = all_blocks_by_id.get(cont.left_id)
        right = all_blocks_by_id.get(cont.right_id)
        if not left or not right:
            continue
        if left.get("editedByUser") is True or right.get("editedByUser") is True:
            continue
        joint_partner[cont.left_id] = cont.right_id
        claimed.add(cont.left_id)
        claimed.add(cont.right_id)

    def neighbor_context(neighbor_id: str | None, side: str) -> dict | None:
        if not neighbor_id:
            return None
        neighbor = all_blocks_by_id.get(neighbor_id)
        if not neighbor:
            return None
        src = (neighbor.get("sourceText") or "").strip()
        if not src:
            return None
        ctx: dict[str, str] = {"source": src[-140:] if side == "prev" else src[:140]}
        if neighbor_id not in pending_ids and neighbor.get("status") == "translated":
            trans = (neighbor.get("translatedText") or "").strip()
            if trans:
                ctx["translated"] = trans[-100:] if side == "prev" else trans[:100]
        return ctx

    units: list[TranslationUnit] = []
    emitted: set[str] = set()
    for block in pending_blocks:
        bid = block["id"]
        if bid in emitted:
            continue
        if bid in joint_partner:
            partner_id = joint_partner[bid]
            partner = all_blocks_by_id[partner_id]
            emitted.add(bid)
            emitted.add(partner_id)
            prev_c = by_right.get(bid)
            next_c = by_left.get(partner_id)
            units.append(TranslationUnit(
                blocks=(block, partner),
                prev_context=neighbor_context(prev_c.left_id if prev_c else None, "prev"),
                next_context=neighbor_context(next_c.right_id if next_c else None, "next"),
            ))
            continue
        emitted.add(bid)
        prev_c = by_right.get(bid)
        next_c = by_left.get(bid)
        units.append(TranslationUnit(
            blocks=(block,),
            prev_context=neighbor_context(prev_c.left_id if prev_c else None, "prev"),
            next_context=neighbor_context(next_c.right_id if next_c else None, "next"),
        ))
    return units

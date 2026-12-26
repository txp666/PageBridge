"""Reconcile inline formula spans with visible words and resolve linear scientific notation."""
import html
import re

import pymupdf

from reading_tables import native_words

_COMPLEX_COMMANDS = frozenset({
    "frac", "dfrac", "tfrac", "cfrac", "sqrt", "sum", "int", "iint", "iiint", "oint",
    "prod", "coprod", "lim", "limsup", "liminf", "binom", "dbinom", "tbinom", "choose",
    "overset", "underset", "stackrel", "over", "atop", "begin", "end", "matrix", "pmatrix",
    "bmatrix", "vmatrix", "Bmatrix", "Vmatrix", "cases", "array", "aligned", "gather",
    "hat", "widehat", "bar", "overline", "underline", "tilde", "widetilde", "vec",
    "overrightarrow", "overleftarrow", "dot", "ddot", "dddot", "mathring", "check",
    "breve", "acute", "grave", "cancel", "bcancel", "xcancel", "boxed", "phantom",
    "hphantom", "vphantom", "substack", "stackrel", "xrightarrow", "xleftarrow",
    "stackrel", "color", "textcolor", "colorbox", "fcolorbox", "rule", "raisebox",
    "smash", "operatorname", "not",
})

_TEXT_WRAPPER_COMMANDS = frozenset({
    "text", "textrm", "textsf", "textit", "textbf",
})

_MATH_WRAPPER_COMMANDS = frozenset({
    "mathrm", "mathsf", "mathit", "mathbf", "rm", "it", "bf",
})

_WRAPPER_COMMANDS = _TEXT_WRAPPER_COMMANDS | _MATH_WRAPPER_COMMANDS

_STYLE_SWITCH_COMMANDS = frozenset({
    "displaystyle", "textstyle", "scriptstyle", "scriptscriptstyle", "limits", "nolimits",
})

_FUNC_COMMANDS = frozenset({
    "max", "min", "log", "ln", "exp", "sin", "cos", "tan", "sec", "csc", "cot", "arg", "det", "dim", "mod",
})

_BINARY_REL_OPS = frozenset({
    "=", "≠", "<", ">", "≤", "≥", "≈", "∼", "≃", "≅", "≡", "∝", "≪", "≫",
    "→", "←", "↔", "⇒", "⇐", "⇔", "↦", "∈", "∉", "⊂", "⊆", "⊃", "⊇",
    "×", "÷", "·", "∪", "∩", "⊕", "⊗",
})

_SIGN_OPS = frozenset({"+", "-", "±", "∓"})
_OPEN_DELIMS = frozenset({"(", "[", "{", "⟨", "⌊", "⌈"})
_CLOSE_DELIMS = frozenset({")", "]", "}", "⟩", "⌋", "⌉"})

_SYMBOL_COMMANDS = {
    "alpha": "α", "beta": "β", "gamma": "γ", "delta": "δ", "epsilon": "ϵ",
    "varepsilon": "ε", "zeta": "ζ", "eta": "η", "theta": "θ", "vartheta": "ϑ",
    "iota": "ι", "kappa": "κ", "lambda": "λ", "mu": "μ", "nu": "ν", "xi": "ξ",
    "pi": "π", "varpi": "ϖ", "rho": "ρ", "varrho": "ϱ", "sigma": "σ",
    "varsigma": "ς", "tau": "τ", "upsilon": "υ", "phi": "φ", "varphi": "ϕ",
    "chi": "χ", "psi": "ψ", "omega": "ω",
    "Gamma": "Γ", "Delta": "Δ", "Theta": "Θ", "Lambda": "Λ", "Xi": "Ξ",
    "Pi": "Π", "Sigma": "Σ", "Upsilon": "Υ", "Phi": "Φ", "Psi": "Ψ", "Omega": "Ω",
    "circ": "°", "degree": "°", "celsius": "℃", "micro": "μ", "AA": "Å",
    "pm": "±", "mp": "∓", "times": "×", "div": "÷", "cdot": "·", "ast": "∗",
    "star": "⋆", "bullet": "•", "oplus": "⊕", "otimes": "⊗",
    "le": "≤", "leq": "≤", "ge": "≥", "geq": "≥", "neq": "≠", "ne": "≠",
    "approx": "≈", "sim": "∼", "simeq": "≃", "cong": "≅", "equiv": "≡",
    "propto": "∝", "ll": "≪", "gg": "≫",
    "infty": "∞", "partial": "∂", "nabla": "∇", "ell": "ℓ", "hbar": "ℏ",
    "to": "→", "rightarrow": "→", "leftarrow": "←", "leftrightarrow": "↔",
    "longrightarrow": "→", "longleftarrow": "←", "longleftrightarrow": "↔",
    "Rightarrow": "⇒", "Leftarrow": "⇐", "Leftrightarrow": "⇔",
    "Longrightarrow": "⇒", "Longleftarrow": "⇐", "Longleftrightarrow": "⇔",
    "mapsto": "↦", "longmapsto": "↦",
    "uparrow": "↑", "downarrow": "↓",
    "langle": "⟨", "rangle": "⟩", "lfloor": "⌊", "rfloor": "⌋", "lceil": "⌈", "rceil": "⌉",
    "vert": "|", "lvert": "|", "rvert": "|", "Vert": "‖", "lVert": "‖", "rVert": "‖",
    "mid": "∣", "parallel": "∥", "perp": "⊥", "angle": "∠", "triangle": "△",
    "flat": "♭", "sharp": "♯", "natural": "♮",
    "prime": "′", "dagger": "†", "ddagger": "‡", "S": "§",
    "in": "∈", "notin": "∉", "subset": "⊂", "subseteq": "⊆", "supset": "⊃",
    "supseteq": "⊇", "cup": "∪", "cap": "∩", "emptyset": "∅", "varnothing": "∅",
    "forall": "∀", "exists": "∃", "neg": "¬", "land": "∧", "lor": "∨",
    "max": "max", "min": "min", "log": "log", "ln": "ln", "exp": "exp",
    "sin": "sin", "cos": "cos", "tan": "tan", "sec": "sec", "csc": "csc",
    "cot": "cot", "arg": "arg", "det": "det", "dim": "dim", "mod": "mod",
    "quad": " ", "qquad": " ", "enspace": " ", "thinspace": " ",
}

_SPACE_ESCAPES = {" ", ",", ";", ":"}
_LITERAL_ESCAPES = {"%": "%", "_": "_", "#": "#", "&": "&", "{": "{", "}": "}", "$": "$"}

_SUP_UNICODE = str.maketrans("0123456789+-=()n", "⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁼⁽⁾ⁿ")
_SUB_UNICODE = str.maketrans("0123456789+-=()aeox", "₀₁₂₃₄₅₆₇₈₉₊₋₌₍₎ₐₑₒₓ")
_SUP_ALLOWED = frozenset("0123456789+-=()n")
_SUB_ALLOWED = frozenset("0123456789+-=()aeox")


def _skip_ws(text: str, pos: int) -> int:
    while pos < len(text) and text[pos].isspace():
        pos += 1
    return pos


def _peek_next_significant(text: str, pos: int) -> str | None:
    """Peek next non-whitespace, non-brace-boundary character (for operator spacing)."""
    n = len(text)
    while pos < n and (text[pos].isspace() or text[pos] in "{}"):
        pos += 1
    return text[pos] if pos < n else None


def _read_command(text: str, pos: int) -> tuple[str, int]:
    """Read backslash command starting at `pos` (where text[pos] == '\\')."""
    n = len(text)
    if pos + 1 >= n:
        return "", pos + 1
    nxt = text[pos + 1]
    if nxt.isalpha():
        end = pos + 2
        while end < n and text[end].isalpha():
            end += 1
        return text[pos + 1:end], end
    return nxt, pos + 2


def _parse_group(
    text: str,
    pos: int,
    end_char: str | None,
    *,
    in_script: bool,
    text_mode: bool = False,
    state: dict | None = None,
) -> tuple[list[dict] | None, int]:
    """Strictly parse linear scientific LaTeX into [{"text", "script"}] segments."""
    n = len(text)
    if state is None:
        state = {"segments": [], "prev_kind": "start"}
    segments: list[dict] = state["segments"]

    def emit(chunk: str, script: str = "normal"):
        if not chunk:
            return
        if segments and segments[-1]["script"] == script:
            segments[-1]["text"] += chunk
        else:
            segments.append({"text": chunk, "script": script})

    def ensure_space():
        if not segments:
            return
        last = segments[-1]
        if last["script"] == "normal" and last["text"] and last["text"][-1] in (" ", "(", "[", "{", "⟨", "⌊", "⌈"):
            return
        emit(" ", "normal")

    def trim_trailing_space():
        if segments and segments[-1]["script"] == "normal" and segments[-1]["text"].endswith(" "):
            segments[-1]["text"] = segments[-1]["text"].rstrip(" ")
            if not segments[-1]["text"]:
                segments.pop()

    def emit_math_symbol(sym: str, next_pos: int, *, force_delim: str | None = None, is_func: bool = False):
        if in_script:
            emit(sym, "normal")
            return
        if is_func:
            if state["prev_kind"] == "atom":
                ensure_space()
            emit(sym, "normal")
            state["prev_kind"] = "func"
            return
        if force_delim == "open" or (force_delim is None and sym in _OPEN_DELIMS):
            if state["prev_kind"] == "func" and sym not in ("(", "["):
                ensure_space()
            emit(sym, "normal")
            state["prev_kind"] = "open"
            return
        if force_delim == "close" or (force_delim is None and sym in _CLOSE_DELIMS):
            trim_trailing_space()
            emit(sym, "normal")
            state["prev_kind"] = "atom"
            return
        if sym == "|":
            if state["prev_kind"] in ("start", "open", "op", "punct", "space"):
                emit("|", "normal")
                state["prev_kind"] = "open"
            else:
                trim_trailing_space()
                emit("|", "normal")
                state["prev_kind"] = "atom"
            return
        if sym in _BINARY_REL_OPS or sym == ":=":
            nxt = _peek_next_significant(text, next_pos)
            if state["prev_kind"] in ("atom", "func"):
                ensure_space()
            emit(sym, "normal")
            if nxt is not None and nxt not in (")", "]", "}", "$"):
                emit(" ", "normal")
            state["prev_kind"] = "op"
            return
        if sym in _SIGN_OPS:
            nxt = _peek_next_significant(text, next_pos)
            is_binary = (
                state["prev_kind"] in ("atom", "func")
                and nxt is not None
                and nxt not in (")", "]", "}", ",", ";", ":", "_", "^", "$")
            )
            if is_binary:
                ensure_space()
                emit(sym, "normal")
                emit(" ", "normal")
                state["prev_kind"] = "op"
            else:
                emit(sym, "normal")
                state["prev_kind"] = "op" if nxt is not None and nxt not in (")", "]", "}", ",", ";", "$") else "atom"
            return
        if sym in (",", ";"):
            trim_trailing_space()
            emit(sym, "normal")
            nxt = _peek_next_significant(text, next_pos)
            if nxt is not None and nxt not in (")", "]", "}", "$"):
                emit(" ", "normal")
            state["prev_kind"] = "punct"
            return
        if state["prev_kind"] == "func" and (sym.isalnum() or ord(sym[0]) > 127):
            ensure_space()
        emit(sym, "normal")
        state["prev_kind"] = "atom"

    def parse_atom(p: int) -> tuple[str | None, int]:
        p = _skip_ws(text, p)
        if p >= n:
            return None, p
        ch = text[p]
        if ch == "{":
            sub_state = {"segments": [], "prev_kind": "start"}
            sub, p2 = _parse_group(text, p + 1, "}", in_script=True, text_mode=False, state=sub_state)
            if sub is None or any(item["script"] != "normal" for item in sub):
                return None, p2
            return "".join(item["text"] for item in sub), p2
        if ch == "\\":
            cmd, p2 = _read_command(text, p)
            if not cmd or cmd in _COMPLEX_COMMANDS or cmd == "\\":
                return None, p2
            if cmd in _STYLE_SWITCH_COMMANDS:
                return parse_atom(p2)
            if cmd in _WRAPPER_COMMANDS:
                p2 = _skip_ws(text, p2)
                if p2 >= n or text[p2] != "{":
                    return None, p2
                sub_state = {"segments": [], "prev_kind": "start"}
                sub, p3 = _parse_group(
                    text, p2 + 1, "}", in_script=True, text_mode=(cmd in _TEXT_WRAPPER_COMMANDS), state=sub_state
                )
                if sub is None or any(item["script"] != "normal" for item in sub):
                    return None, p3
                return "".join(item["text"] for item in sub), p3
            if cmd in _SYMBOL_COMMANDS:
                return _SYMBOL_COMMANDS[cmd], p2
            if cmd in _SPACE_ESCAPES:
                return " ", p2
            if cmd == "!":
                return "", p2
            if cmd in _LITERAL_ESCAPES:
                return _LITERAL_ESCAPES[cmd], p2
            return None, p2
        if ch in ("_", "^", "}", "&"):
            return None, p
        return ch, p + 1

    while pos < n:
        ch = text[pos]
        if end_char is not None and ch == end_char:
            return segments, pos + 1
        if ch == "}":
            return None, pos
        if ch == "&":
            return None, pos
        if ch == "$" and end_char is None and not in_script:
            text_mode = not text_mode
            pos += 1
            continue
        if ch.isspace():
            pos = _skip_ws(text, pos)
            if text_mode:
                if segments and not (segments[-1]["script"] == "normal" and segments[-1]["text"].endswith(" ")):
                    emit(" ", "normal")
                state["prev_kind"] = "space"
            continue
        if ch == "~":
            if not (segments and segments[-1]["script"] == "normal" and segments[-1]["text"].endswith(" ")):
                emit(" ", "normal")
            state["prev_kind"] = "space"
            pos += 1
            continue
        if text_mode:
            if ch == "\\":
                cmd, pos2 = _read_command(text, pos)
                if cmd in _LITERAL_ESCAPES:
                    emit(_LITERAL_ESCAPES[cmd], "normal")
                    state["prev_kind"] = "atom"
                    pos = pos2
                    continue
                if cmd in _SPACE_ESCAPES:
                    emit(" ", "normal")
                    state["prev_kind"] = "space"
                    pos = pos2
                    continue
                if cmd in _SYMBOL_COMMANDS:
                    emit(_SYMBOL_COMMANDS[cmd], "normal")
                    state["prev_kind"] = "atom"
                    pos = pos2
                    continue
                return None, pos2
            emit(ch, "normal")
            state["prev_kind"] = "atom"
            pos += 1
            continue
        if ch in ("_", "^"):
            if in_script:
                return None, pos
            script_kind = "sub" if ch == "_" else "sup"
            body, pos = parse_atom(pos + 1)
            if body is None or not body:
                return None, pos
            stripped = body.strip()
            if script_kind == "sup" and stripped and set(stripped) <= {"°", "′"}:
                emit(stripped, "normal")
            else:
                emit(body, script_kind)
            if state["prev_kind"] != "func":
                state["prev_kind"] = "atom"
            continue
        if ch == "{":
            sub, pos = _parse_group(text, pos + 1, "}", in_script=in_script, text_mode=False, state=state)
            if sub is None:
                return None, pos
            continue
        if ch == "\\":
            cmd, pos2 = _read_command(text, pos)
            if not cmd or cmd in _COMPLEX_COMMANDS or cmd == "\\":
                return None, pos2
            if cmd in _STYLE_SWITCH_COMMANDS:
                pos = pos2
                continue
            if cmd in ("left", "right", "big", "Big", "bigg", "Bigg", "bigl", "bigr", "Bigl", "Bigr"):
                p_delim = _skip_ws(text, pos2)
                if p_delim >= n:
                    return None, p_delim
                delim = text[p_delim]
                force = "open" if cmd in ("left", "bigl", "Bigl") else ("close" if cmd in ("right", "bigr", "Bigr") else None)
                if delim == ".":
                    pos = p_delim + 1
                elif delim in "()[]|":
                    pos = p_delim + 1
                    emit_math_symbol(delim, pos, force_delim=force)
                elif delim == "\\":
                    dcmd, pos = _read_command(text, p_delim)
                    if dcmd in ("{", "}"):
                        emit_math_symbol(dcmd, pos, force_delim=force)
                    elif dcmd in ("|", "vert", "lvert", "rvert"):
                        emit_math_symbol("|", pos, force_delim=force)
                    elif dcmd in ("Vert", "lVert", "rVert"):
                        emit_math_symbol("‖", pos, force_delim=force)
                    elif dcmd in ("langle", "rangle", "lfloor", "rfloor", "lceil", "rceil"):
                        emit_math_symbol(_SYMBOL_COMMANDS[dcmd], pos, force_delim=force)
                    else:
                        return None, pos
                else:
                    return None, p_delim
                continue
            if cmd in _WRAPPER_COMMANDS:
                p_arg = _skip_ws(text, pos2)
                if p_arg < n and text[p_arg] == "{":
                    sub, pos = _parse_group(
                        text,
                        p_arg + 1,
                        "}",
                        in_script=in_script,
                        text_mode=(cmd in _TEXT_WRAPPER_COMMANDS),
                        state=state,
                    )
                    if sub is None:
                        return None, pos
                    continue
                return None, p_arg
            if cmd in _SYMBOL_COMMANDS:
                sym = _SYMBOL_COMMANDS[cmd]
                pos = pos2
                if sym == " ":
                    if not (segments and segments[-1]["script"] == "normal" and segments[-1]["text"].endswith(" ")):
                        emit(" ", "normal")
                    state["prev_kind"] = "space"
                else:
                    emit_math_symbol(sym, pos, is_func=(cmd in _FUNC_COMMANDS))
                continue
            if cmd in _SPACE_ESCAPES:
                if not (segments and segments[-1]["script"] == "normal" and segments[-1]["text"].endswith(" ")):
                    emit(" ", "normal")
                state["prev_kind"] = "space"
                pos = pos2
                continue
            if cmd == "!":
                pos = pos2
                continue
            if cmd in _LITERAL_ESCAPES:
                pos = pos2
                emit_math_symbol(_LITERAL_ESCAPES[cmd], pos)
                continue
            return None, pos2
        if ch == ":" and not in_script:
            p_eq = _skip_ws(text, pos + 1)
            if p_eq < n and text[p_eq] == "=":
                pos = p_eq + 1
                emit_math_symbol(":=", pos)
                continue
        pos += 1
        emit_math_symbol(ch, pos)

    if end_char is not None:
        return None, pos
    return segments, pos


def _count_unescaped_dollars(text: str) -> int:
    count = 0
    escaped = False
    for ch in text:
        if escaped:
            escaped = False
            continue
        if ch == "\\":
            escaped = True
            continue
        if ch == "$":
            count += 1
    return count


def parse_linear_math(latex: str) -> list[dict] | None:
    """Return linear [{"text", "script"}] segments for simple scientific notation, or None for 2D math."""
    if not isinstance(latex, str):
        return None
    cleaned = latex.strip()
    if not cleaned:
        return None
    dollars = _count_unescaped_dollars(cleaned)
    if dollars % 2 != 0:
        return None
    start_text_mode = False
    if dollars == 2 and cleaned.startswith("$") and cleaned.endswith("$") and not cleaned.endswith("\\$"):
        cleaned = cleaned[1:-1].strip()
    elif dollars > 0:
        start_text_mode = True
    if not cleaned:
        return None
    segments, pos = _parse_group(cleaned, 0, None, in_script=False, text_mode=start_text_mode)
    if segments is None or pos != len(cleaned) or not segments:
        return None
    normalized: list[dict] = []
    for item in segments:
        text_val = re.sub(r" {2,}", " ", item["text"])
        if not normalized:
            text_val = text_val.lstrip(" ")
        if not text_val:
            continue
        if normalized and normalized[-1]["script"] == item["script"]:
            normalized[-1]["text"] += text_val
        else:
            normalized.append({"text": text_val, "script": item["script"]})
    if normalized:
        normalized[-1]["text"] = normalized[-1]["text"].rstrip(" ")
        if not normalized[-1]["text"]:
            normalized.pop()
    return normalized or None


def linear_math_html(latex: str) -> str | None:
    """Render linear scientific notation as safe vector HTML for MuPDF Story export."""
    segments = parse_linear_math(latex)
    if not segments:
        return None
    parts = []
    for seg in segments:
        escaped = html.escape(seg["text"])
        script = seg["script"]
        if script == "sub":
            parts.append(f"<sub>{escaped}</sub>")
        elif script == "sup":
            parts.append(f"<sup>{escaped}</sup>")
        else:
            parts.append(escaped)
    return "".join(parts)


def linear_math_plain_or_runs(segments: list[dict]) -> tuple[str | None, list[dict]]:
    """Return a pure Unicode string when all sub/sup glyphs are covered, else (None, segments)."""
    if not segments:
        return None, []
    out = []
    for seg in segments:
        script = seg.get("script", "normal")
        text_val = seg.get("text", "")
        if script == "normal":
            out.append(text_val)
        elif script == "sup" and text_val and set(text_val) <= _SUP_ALLOWED:
            out.append(text_val.translate(_SUP_UNICODE))
        elif script == "sub" and text_val and set(text_val) <= _SUB_ALLOWED:
            out.append(text_val.translate(_SUB_UNICODE))
        else:
            return None, segments
    return "".join(out), segments


def _trim_word_edge(latex, fragment, *, left):
    """Remove only the letters the PDF and the parser both assign to the split word."""
    letters = r"\s*".join(re.escape(c) for c in fragment)
    literal = rf"(?:\\(?:mathrm|mathbf|mathit|text)\s*\{{\s*{letters}\s*\}}|{letters})"
    pattern = rf"^\s*{literal}(?=\s|\\)" if left else rf"(?<![A-Za-z\\]){literal}\s*$"
    trimmed, changed = re.subn(pattern, "", latex, count=1)
    return trimmed.strip() if changed else latex


def _refine_block(block, words):
    template = block["sourceTemplate"]
    surviving = []
    changed = False
    for formula in block["inlineMath"]:
        token, latex = formula["token"], formula["latex"]
        before, match, after = template.partition(token)
        if not match:
            surviving.append(formula)
            continue
        box = pymupdf.Rect(formula["bbox"])
        near = [w for w in words if w["horizontal"] and pymupdf.Rect(w["bbox"]).intersects(box)]
        inside = [c for w in near for c in w["chars"]
                  if box.contains((pymupdf.Rect(c["bbox"]).tl + pymupdf.Rect(c["bbox"]).br) / 2)]

        # A whole source word in the same running text as its neighbours can
        # be mistaken for math, e.g. a parenthesized label or abbreviation.
        prose = next((w for w in near if w["in_prose"] and w["chars"] == inside), None)
        if prose and re.fullmatch(r"\(?(?:[^\W\d_]\.){2,}\)?|\([^\W\d_]\)[:;]", prose["text"]):
            template = before + prose["text"] + after
            changed = True
            continue

        for w in near:
            text, bounds = w["text"], pymupdf.Rect(w["bbox"])
            if (not w["in_prose"] or not text.isalpha() or len(text) < 2
                    or not box.y0 <= (bounds.y0 + bounds.y1) / 2 <= box.y1):
                continue
            others = [c["bbox"] for c in inside if c not in w["chars"]]
            if not others:
                continue
            if bounds.x0 < box.x0 < bounds.x1:
                start = re.search(r"([^\W\d_]+)\s*$", before)
                if not start or not text.startswith(start[1]) or text == start[1]:
                    continue
                suffix = text[len(start[1]):]
                trimmed = _trim_word_edge(latex, suffix, left=True)
                next_x = min(c[0] for c in others)
                if trimmed and trimmed != latex and next_x > bounds.x1:
                    before = before[:start.start(1)] + text + " "
                    # All renderers already add a .75 pt crop margin. Keep its
                    # outer edge in the gap and inside the original formula.
                    box.x0 = min(next_x, (bounds.x1 + next_x) / 2 + .75)
                    latex = trimmed
            elif bounds.x0 < box.x1 < bounds.x1:
                end = re.match(r"\s*([^\W\d_]+)", after)
                if not end or not text.endswith(end[1]) or text == end[1]:
                    continue
                prefix = text[:-len(end[1])]
                trimmed = _trim_word_edge(latex, prefix, left=False)
                prev_x = max(c[2] for c in others)
                if trimmed and trimmed != latex and prev_x < bounds.x0:
                    after = " " + text + after[end.end(1):]
                    box.x1 = max(prev_x, (prev_x + bounds.x0) / 2 - .75)
                    latex = trimmed
        if latex != formula["latex"]:
            formula.update(bbox=list(box), latex=latex)
            template = before + token + after
            changed = True
        surviving.append(formula)
    if not changed:
        return
    if surviving:
        block.update(inlineMath=surviving, sourceTemplate=template)
    else:
        block.pop("inlineMath")
        block.pop("sourceTemplate")
    source = template
    for formula in surviving:
        source = source.replace(formula["token"], "$" + formula["latex"] + "$")
    block["sourceText"] = source


def refine_inline_formulas(input_path, page_number, blocks):
    passages = [b for b in blocks if b.get("inlineMath") and b.get("sourceTemplate")]
    if not passages:
        return
    try:
        with pymupdf.open(input_path) as pdf:
            words = native_words(pdf[page_number - 1], include_chars=True)
    except (OSError, ValueError, RuntimeError, pymupdf.mupdf.FzErrorBase):
        return
    if not words:
        return
    for i, word in enumerate(words):
        # Confirm the surrounding font on the same visible line with a real word.
        style = word["chars"][0]["style"]
        neighbours = words[max(0, i - 1):i] + words[i + 1:i + 2]
        word["in_prose"] = all(c["style"] == style for c in word["chars"]) and any(
            w["line"] == word["line"] and sum(c.isalpha() for c in w["text"]) >= 2
            and w["chars"][0]["style"] == style for w in neighbours)
    for block in passages:
        _refine_block(block, words)

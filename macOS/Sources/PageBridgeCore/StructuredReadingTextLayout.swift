import AppKit
import Darwin
import PDFKit

/// Deterministic linear scientific LaTeX parser matching engine/reading_formulas.py.
public enum StructuredReadingLinearMath {
    public enum Script: String, Sendable, Equatable { case normal, sub, sup }
    public struct Segment: Sendable, Equatable {
        public let text: String
        public let script: Script
        public init(text: String, script: Script) { self.text = text; self.script = script }
    }

    private static let complexCommands: Set<String> = [
        "frac", "dfrac", "tfrac", "cfrac", "sqrt", "sum", "int", "iint", "iiint", "oint",
        "prod", "coprod", "lim", "limsup", "liminf", "binom", "dbinom", "tbinom", "choose",
        "overset", "underset", "stackrel", "over", "atop", "begin", "end", "matrix", "pmatrix",
        "bmatrix", "vmatrix", "Bmatrix", "Vmatrix", "cases", "array", "aligned", "gather",
        "hat", "widehat", "bar", "overline", "underline", "tilde", "widetilde", "vec",
        "overrightarrow", "overleftarrow", "dot", "ddot", "dddot", "mathring", "check",
        "breve", "acute", "grave", "cancel", "bcancel", "xcancel", "boxed", "phantom",
        "hphantom", "vphantom", "substack", "xrightarrow", "xleftarrow",
        "color", "textcolor", "colorbox", "fcolorbox", "rule", "raisebox",
        "smash", "operatorname", "not"
    ]

    private static let textWrapperCommands: Set<String> = [
        "text", "textrm", "textsf", "textit", "textbf"
    ]

    private static let mathWrapperCommands: Set<String> = [
        "mathrm", "mathsf", "mathit", "mathbf", "rm", "it", "bf"
    ]

    private static let wrapperCommands: Set<String> = textWrapperCommands.union(mathWrapperCommands)

    private static let styleSwitchCommands: Set<String> = [
        "displaystyle", "textstyle", "scriptstyle", "scriptscriptstyle", "limits", "nolimits"
    ]

    private static let funcCommands: Set<String> = [
        "max", "min", "log", "ln", "exp", "sin", "cos", "tan", "sec", "csc", "cot", "arg", "det", "dim", "mod"
    ]

    private static let binaryRelOps: Set<String> = [
        "=", "≠", "<", ">", "≤", "≥", "≈", "∼", "≃", "≅", "≡", "∝", "≪", "≫",
        "→", "←", "↔", "⇒", "⇐", "⇔", "↦", "∈", "∉", "⊂", "⊆", "⊃", "⊇",
        "×", "÷", "·", "∪", "∩", "⊕", "⊗"
    ]

    private static let signOps: Set<String> = ["+", "-", "±", "∓"]
    private static let openDelims: Set<String> = ["(", "[", "{", "⟨", "⌊", "⌈"]
    private static let closeDelims: Set<String> = [")", "]", "}", "⟩", "⌋", "⌉"]

    private static let delimiterCommands: Set<String> = [
        "left", "right", "big", "Big", "bigg", "Bigg", "bigl", "bigr", "Bigl", "Bigr"
    ]

    private static let symbolCommands: [String: String] = [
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
        "quad": " ", "qquad": " ", "enspace": " ", "thinspace": " "
    ]

    private static let spaceEscapes: Set<String> = [" ", ",", ";", ":"]
    private static let literalEscapes: [String: String] = ["%": "%", "_": "_", "#": "#", "&": "&", "{": "{", "}": "}", "$": "$"]

    private enum TokenKind { case start, open, atom, op, punct, space, fn }
    private final class ParseState {
        var segments: [Segment] = []
        var prevKind: TokenKind = .start
    }

    public static func isLinear(_ latex: String?) -> Bool { parse(latex) != nil }

    private static func countUnescapedDollars(_ text: String) -> Int {
        var count = 0
        var escaped = false
        for ch in text {
            if escaped { escaped = false; continue }
            if ch == "\\" { escaped = true; continue }
            if ch == "$" { count += 1 }
        }
        return count
    }

    public static func parse(_ latex: String?) -> [Segment]? {
        guard let raw = latex else { return nil }
        var cleaned = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !cleaned.isEmpty else { return nil }
        let dollars = countUnescapedDollars(cleaned)
        guard dollars % 2 == 0 else { return nil }
        var startTextMode = false
        if dollars == 2, cleaned.hasPrefix("$"), cleaned.hasSuffix("$"), !cleaned.hasSuffix("\\$") {
            cleaned = String(cleaned.dropFirst().dropLast()).trimmingCharacters(in: .whitespacesAndNewlines)
        } else if dollars > 0 {
            startTextMode = true
        }
        guard !cleaned.isEmpty else { return nil }
        let chars = Array(cleaned)
        var pos = 0
        let state = ParseState()
        guard let parsed = parseGroup(chars, pos: &pos, endChar: nil, inScript: false, textMode: startTextMode, state: state),
              pos == chars.count, !parsed.isEmpty else { return nil }
        var normalized: [Segment] = []
        for seg in parsed {
            var txt = seg.text.replacingOccurrences(of: " {2,}", with: " ", options: .regularExpression)
            if normalized.isEmpty {
                while txt.hasPrefix(" ") { txt.removeFirst() }
            }
            guard !txt.isEmpty else { continue }
            if let last = normalized.last, last.script == seg.script {
                normalized[normalized.count - 1] = Segment(text: last.text + txt, script: last.script)
            } else {
                normalized.append(Segment(text: txt, script: seg.script))
            }
        }
        if let last = normalized.last {
            var trimmed = last.text
            while trimmed.hasSuffix(" ") { trimmed.removeLast() }
            if trimmed.isEmpty { normalized.removeLast() }
            else { normalized[normalized.count - 1] = Segment(text: trimmed, script: last.script) }
        }
        return normalized.isEmpty ? nil : normalized
    }

    private static func skipWS(_ chars: [Character], pos: inout Int) {
        while pos < chars.count && chars[pos].isWhitespace { pos += 1 }
    }

    private static func peekNextSignificant(_ chars: [Character], from start: Int) -> Character? {
        var i = start
        while i < chars.count && (chars[i].isWhitespace || chars[i] == "{" || chars[i] == "}") { i += 1 }
        return i < chars.count ? chars[i] : nil
    }

    private static func readCommand(_ chars: [Character], pos: inout Int) -> String {
        guard pos + 1 < chars.count else { pos += 1; return "" }
        let nxt = chars[pos + 1]
        if nxt.isLetter && nxt.isASCII {
            var end = pos + 2
            while end < chars.count && chars[end].isLetter && chars[end].isASCII { end += 1 }
            let cmd = String(chars[(pos + 1)..<end])
            pos = end
            return cmd
        }
        pos += 2
        return String(nxt)
    }

    private static func parseAtom(_ chars: [Character], pos: inout Int) -> String? {
        skipWS(chars, pos: &pos)
        guard pos < chars.count else { return nil }
        let ch = chars[pos]
        if ch == "{" {
            pos += 1
            let subState = ParseState()
            guard let sub = parseGroup(chars, pos: &pos, endChar: "}", inScript: true, textMode: false, state: subState),
                  sub.allSatisfy({ $0.script == .normal }) else { return nil }
            return sub.map(\.text).joined()
        }
        if ch == "\\" {
            let cmd = readCommand(chars, pos: &pos)
            guard !cmd.isEmpty, !complexCommands.contains(cmd), cmd != "\\" else { return nil }
            if styleSwitchCommands.contains(cmd) { return parseAtom(chars, pos: &pos) }
            if wrapperCommands.contains(cmd) {
                skipWS(chars, pos: &pos)
                guard pos < chars.count, chars[pos] == "{" else { return nil }
                pos += 1
                let subState = ParseState()
                guard let sub = parseGroup(chars, pos: &pos, endChar: "}", inScript: true,
                                           textMode: textWrapperCommands.contains(cmd), state: subState),
                      sub.allSatisfy({ $0.script == .normal }) else { return nil }
                return sub.map(\.text).joined()
            }
            if let sym = symbolCommands[cmd] { return sym }
            if spaceEscapes.contains(cmd) { return " " }
            if cmd == "!" { return "" }
            if let lit = literalEscapes[cmd] { return lit }
            return nil
        }
        if ch == "_" || ch == "^" || ch == "}" || ch == "&" { return nil }
        pos += 1
        return String(ch)
    }

    private static func parseGroup(_ chars: [Character], pos: inout Int, endChar: Character?, inScript: Bool,
                                   textMode initialTextMode: Bool, state: ParseState) -> [Segment]? {
        var textMode = initialTextMode

        func emit(_ chunk: String, _ script: Script = .normal) {
            guard !chunk.isEmpty else { return }
            if let last = state.segments.last, last.script == script {
                state.segments[state.segments.count - 1] = Segment(text: last.text + chunk, script: script)
            } else {
                state.segments.append(Segment(text: chunk, script: script))
            }
        }

        func ensureSpace() {
            guard let last = state.segments.last else { return }
            if last.script == .normal, let tail = last.text.last,
               [" ", "(", "[", "{", "⟨", "⌊", "⌈"].contains(tail) { return }
            emit(" ", .normal)
        }

        func trimTrailingSpace() {
            guard let last = state.segments.last, last.script == .normal, last.text.hasSuffix(" ") else { return }
            var trimmed = last.text
            while trimmed.hasSuffix(" ") { trimmed.removeLast() }
            if trimmed.isEmpty { state.segments.removeLast() }
            else { state.segments[state.segments.count - 1] = Segment(text: trimmed, script: .normal) }
        }

        func emitMathSymbol(_ sym: String, nextPos: Int, forceDelim: String? = nil, isFunc: Bool = false) {
            if inScript { emit(sym, .normal); return }
            if isFunc {
                if state.prevKind == .atom { ensureSpace() }
                emit(sym, .normal)
                state.prevKind = .fn
                return
            }
            if forceDelim == "open" || (forceDelim == nil && openDelims.contains(sym)) {
                if state.prevKind == .fn && sym != "(" && sym != "[" { ensureSpace() }
                emit(sym, .normal)
                state.prevKind = .open
                return
            }
            if forceDelim == "close" || (forceDelim == nil && closeDelims.contains(sym)) {
                trimTrailingSpace()
                emit(sym, .normal)
                state.prevKind = .atom
                return
            }
            if sym == "|" {
                if [.start, .open, .op, .punct, .space].contains(state.prevKind) {
                    emit("|", .normal)
                    state.prevKind = .open
                } else {
                    trimTrailingSpace()
                    emit("|", .normal)
                    state.prevKind = .atom
                }
                return
            }
            if binaryRelOps.contains(sym) || sym == ":=" {
                let nxt = peekNextSignificant(chars, from: nextPos)
                if state.prevKind == .atom || state.prevKind == .fn { ensureSpace() }
                emit(sym, .normal)
                if let nxt, ![")", "]", "}", "$"].contains(nxt) { emit(" ", .normal) }
                state.prevKind = .op
                return
            }
            if signOps.contains(sym) {
                let nxt = peekNextSignificant(chars, from: nextPos)
                let stopChars: Set<Character> = [")", "]", "}", ",", ";", ":", "_", "^", "$"]
                let isBinary = (state.prevKind == .atom || state.prevKind == .fn) && nxt != nil && !stopChars.contains(nxt!)
                if isBinary {
                    ensureSpace()
                    emit(sym, .normal)
                    emit(" ", .normal)
                    state.prevKind = .op
                } else {
                    emit(sym, .normal)
                    let closeSet: Set<Character> = [")", "]", "}", ",", ";", "$"]
                    state.prevKind = (nxt != nil && !closeSet.contains(nxt!)) ? .op : .atom
                }
                return
            }
            if sym == "," || sym == ";" {
                trimTrailingSpace()
                emit(sym, .normal)
                let nxt = peekNextSignificant(chars, from: nextPos)
                if let nxt, ![")", "]", "}", "$"].contains(nxt) { emit(" ", .normal) }
                state.prevKind = .punct
                return
            }
            if state.prevKind == .fn, let first = sym.first,
               first.isLetter || first.isNumber || (first.unicodeScalars.first?.value ?? 0) > 127 {
                ensureSpace()
            }
            emit(sym, .normal)
            state.prevKind = .atom
        }

        while pos < chars.count {
            let ch = chars[pos]
            if let endChar, ch == endChar { pos += 1; return state.segments }
            if ch == "}" || ch == "&" { return nil }
            if ch == "$" && endChar == nil && !inScript {
                textMode.toggle()
                pos += 1
                continue
            }
            if ch.isWhitespace {
                skipWS(chars, pos: &pos)
                if textMode {
                    if let last = state.segments.last, !(last.script == .normal && last.text.hasSuffix(" ")) {
                        emit(" ", .normal)
                    }
                    state.prevKind = .space
                }
                continue
            }
            if ch == "~" {
                if !(state.segments.last?.script == .normal && state.segments.last?.text.hasSuffix(" ") == true) {
                    emit(" ", .normal)
                }
                state.prevKind = .space
                pos += 1
                continue
            }
            if textMode {
                if ch == "\\" {
                    let cmd = readCommand(chars, pos: &pos)
                    if let lit = literalEscapes[cmd] { emit(lit, .normal); state.prevKind = .atom; continue }
                    if spaceEscapes.contains(cmd) { emit(" ", .normal); state.prevKind = .space; continue }
                    if let sym = symbolCommands[cmd] { emit(sym, .normal); state.prevKind = .atom; continue }
                    return nil
                }
                emit(String(ch), .normal)
                state.prevKind = .atom
                pos += 1
                continue
            }
            if ch == "_" || ch == "^" {
                if inScript { return nil }
                let scriptKind: Script = ch == "_" ? .sub : .sup
                pos += 1
                guard let body = parseAtom(chars, pos: &pos), !body.isEmpty else { return nil }
                let stripped = body.trimmingCharacters(in: .whitespaces)
                if scriptKind == .sup, !stripped.isEmpty, stripped.allSatisfy({ $0 == "°" || $0 == "′" }) {
                    emit(stripped, .normal)
                } else {
                    emit(body, scriptKind)
                }
                if state.prevKind != .fn { state.prevKind = .atom }
                continue
            }
            if ch == "{" {
                pos += 1
                guard parseGroup(chars, pos: &pos, endChar: "}", inScript: inScript, textMode: false, state: state) != nil else { return nil }
                continue
            }
            if ch == "\\" {
                let cmd = readCommand(chars, pos: &pos)
                guard !cmd.isEmpty, !complexCommands.contains(cmd), cmd != "\\" else { return nil }
                if styleSwitchCommands.contains(cmd) { continue }
                if delimiterCommands.contains(cmd) {
                    skipWS(chars, pos: &pos)
                    guard pos < chars.count else { return nil }
                    let d = chars[pos]
                    let force: String? = ["left", "bigl", "Bigl"].contains(cmd) ? "open"
                        : (["right", "bigr", "Bigr"].contains(cmd) ? "close" : nil)
                    if d == "." { pos += 1 }
                    else if "()[]|".contains(d) {
                        pos += 1
                        emitMathSymbol(String(d), nextPos: pos, forceDelim: force)
                    } else if d == "\\" {
                        let dcmd = readCommand(chars, pos: &pos)
                        if dcmd == "{" || dcmd == "}" { emitMathSymbol(dcmd, nextPos: pos, forceDelim: force) }
                        else if ["|", "vert", "lvert", "rvert"].contains(dcmd) { emitMathSymbol("|", nextPos: pos, forceDelim: force) }
                        else if ["Vert", "lVert", "rVert"].contains(dcmd) { emitMathSymbol("‖", nextPos: pos, forceDelim: force) }
                        else if ["langle", "rangle", "lfloor", "rfloor", "lceil", "rceil"].contains(dcmd), let sym = symbolCommands[dcmd] {
                            emitMathSymbol(sym, nextPos: pos, forceDelim: force)
                        } else { return nil }
                    } else { return nil }
                    continue
                }
                if wrapperCommands.contains(cmd) {
                    skipWS(chars, pos: &pos)
                    guard pos < chars.count, chars[pos] == "{" else { return nil }
                    pos += 1
                    guard parseGroup(chars, pos: &pos, endChar: "}", inScript: inScript,
                                     textMode: textWrapperCommands.contains(cmd), state: state) != nil else { return nil }
                    continue
                }
                if let sym = symbolCommands[cmd] {
                    if sym == " " {
                        if !(state.segments.last?.script == .normal && state.segments.last?.text.hasSuffix(" ") == true) {
                            emit(" ", .normal)
                        }
                        state.prevKind = .space
                    } else {
                        emitMathSymbol(sym, nextPos: pos, isFunc: funcCommands.contains(cmd))
                    }
                    continue
                }
                if spaceEscapes.contains(cmd) {
                    if !(state.segments.last?.script == .normal && state.segments.last?.text.hasSuffix(" ") == true) {
                        emit(" ", .normal)
                    }
                    state.prevKind = .space
                    continue
                }
                if cmd == "!" { continue }
                if let lit = literalEscapes[cmd] { emitMathSymbol(lit, nextPos: pos); continue }
                return nil
            }
            if ch == ":" && !inScript {
                var pEq = pos + 1
                skipWS(chars, pos: &pEq)
                if pEq < chars.count && chars[pEq] == "=" {
                    pos = pEq + 1
                    emitMathSymbol(":=", nextPos: pos)
                    continue
                }
            }
            pos += 1
            emitMathSymbol(String(ch), nextPos: pos)
        }
        if endChar != nil { return nil }
        return state.segments
    }
}

/// The attachment is a crop of the original equation, not reconstructed LaTeX.
public struct StructuredReadingInlineImage {
    public let image: NSImage
    public let size: CGSize
    public init(image: NSImage, size: CGSize) { self.image = image; self.size = size }
}

public enum StructuredReadingMathImages {
    public static func crops(for block: StructuredReadingBlock, image: NSImage, pageSize: CGSize) -> [String: StructuredReadingInlineImage] {
        guard let formulas = block.inlineMath, !formulas.isEmpty, pageSize.width > 0, pageSize.height > 0,
              let bitmap = image.cgImage(forProposedRect: nil, context: nil, hints: nil) else { return [:] }
        let sx = CGFloat(bitmap.width) / pageSize.width, sy = CGFloat(bitmap.height) / pageSize.height
        var result: [String: StructuredReadingInlineImage] = [:]
        for formula in formulas {
            // Simple linear scientific notation renders as crisp native vector runs instead of raster crops.
            if StructuredReadingLinearMath.isLinear(formula.latex) { continue }
            guard let original = StructuredReadingPageGeometry.rect(formula.bbox, pageSize: pageSize) else { continue }
            // OCR boxes may touch accent tips. This is a fixed rendering margin,
            // not a guessed formula boundary, and never changes stored coordinates.
            let rect = original.insetBy(dx: -0.75, dy: -0.75).intersection(CGRect(origin: .zero, size: pageSize))
            guard
                  let crop = bitmap.cropping(to: CGRect(x: rect.minX * sx, y: rect.minY * sy,
                      width: rect.width * sx, height: rect.height * sy).integral) else { continue }
            result[formula.token] = StructuredReadingInlineImage(image: NSImage(cgImage: crop, size: rect.size), size: rect.size)
        }
        return result
    }
}

public enum StructuredReadingPageGeometry {
    private struct PageSizeEntry {
        let size: Int64
        let mtimeSec: Int
        let mtimeNsec: Int
        let inode: UInt64
        let pageSizes: [CGSize]
    }
    private static let sizeCacheLock = NSLock()
    private static var sizeCache: [String: PageSizeEntry] = [:]
    private static var sizeCacheOrder: [String] = []

    public static func cachedPageSizes(for url: URL, document: PDFDocument? = nil) -> [CGSize] {
        let key = url.resolvingSymlinksInPath().standardizedFileURL.path
        var st = stat()
        let hasStat = stat(key, &st) == 0
        if hasStat {
            sizeCacheLock.lock()
            if let entry = sizeCache[key], entry.size == Int64(st.st_size),
               entry.mtimeSec == st.st_mtimespec.tv_sec, entry.mtimeNsec == st.st_mtimespec.tv_nsec,
               entry.inode == UInt64(st.st_ino) {
                sizeCacheLock.unlock()
                return entry.pageSizes
            }
            sizeCacheLock.unlock()
        }
        guard let pdf = document ?? PDFDocument(url: url) else { return [] }
        var complete = true
        let sizes: [CGSize] = (0..<pdf.pageCount).map { index in
            if let page = pdf.page(at: index) { return Self.displayedCropSize(of: page) }
            complete = false
            return CGSize(width: 612, height: 792)
        }
        if hasStat, complete, !sizes.isEmpty, sizes.count == pdf.pageCount {
            sizeCacheLock.lock()
            sizeCache[key] = PageSizeEntry(size: Int64(st.st_size), mtimeSec: st.st_mtimespec.tv_sec,
                                           mtimeNsec: st.st_mtimespec.tv_nsec, inode: UInt64(st.st_ino), pageSizes: sizes)
            sizeCacheOrder.removeAll { $0 == key }
            sizeCacheOrder.append(key)
            while sizeCacheOrder.count > 64 {
                let evicted = sizeCacheOrder.removeFirst()
                sizeCache.removeValue(forKey: evicted)
            }
            sizeCacheLock.unlock()
        }
        return sizes
    }

    public static func displayedCropSize(of page: PDFPage) -> CGSize {
        let size = page.bounds(for: .cropBox).size
        return page.rotation % 180 == 0 ? size : CGSize(width: size.height, height: size.width)
    }

    public static func rect(_ bbox: [Double]?, pageSize: CGSize) -> CGRect? {
        guard let box = bbox, box.count == 4, box.allSatisfy(\.isFinite) else { return nil }
        let rect = CGRect(x: box[0], y: box[1], width: box[2] - box[0], height: box[3] - box[1])
            .intersection(CGRect(origin: .zero, size: pageSize))
        return rect.isNull || rect.isEmpty ? nil : rect
    }
}

/// Measures and draws with the same TextKit layout in original PDF points.
/// The caller clips drawing to the source rectangle; overflow never grows it.
public final class StructuredReadingTextLayout {
    public let fontSize: CGFloat
    public let measuredSize: CGSize
    public let overflows: Bool
    private let storage: NSTextStorage
    private let manager: NSLayoutManager
    private let container: NSTextContainer
    public var attributedText: NSAttributedString { NSAttributedString(attributedString: storage) }

    private init(text: String, width: CGFloat, fontSize: CGFloat, weight: NSFont.Weight, foregroundColor: NSColor,
                 template: String?, formulas: [StructuredReadingInlineMath], images: [String: StructuredReadingInlineImage],
                 referenceFontSize: CGFloat, firstLineIndent: CGFloat, alignment: StructuredReadingCellLayout.Alignment?,
                 leadingMultiplier: CGFloat, paragraphSpacingMultiplier: CGFloat) {
        self.fontSize = fontSize
        let paragraph = NSMutableParagraphStyle()
        switch alignment {
        case .left: paragraph.alignment = .left
        case .center: paragraph.alignment = .center
        case .right: paragraph.alignment = .right
        case nil: break
        }
        paragraph.lineBreakMode = .byWordWrapping
        paragraph.firstLineHeadIndent = firstLineIndent * fontSize / max(1, referenceFontSize)
        if leadingMultiplier > 0 {
            paragraph.minimumLineHeight = fontSize * leadingMultiplier
        }
        if paragraphSpacingMultiplier > 0 {
            paragraph.paragraphSpacing = fontSize * paragraphSpacingMultiplier
        }
        let attributes: [NSAttributedString.Key: Any] = [
            .font: NSFont.systemFont(ofSize: fontSize, weight: weight),
            .foregroundColor: foregroundColor,
            .paragraphStyle: paragraph
        ]
        storage = NSTextStorage(attributedString: Self.richText(text: text, template: template, formulas: formulas,
            images: images, fontSize: fontSize, weight: weight, referenceFontSize: referenceFontSize, attributes: attributes))
        manager = NSLayoutManager()
        container = NSTextContainer(size: CGSize(width: max(1, width), height: .greatestFiniteMagnitude))
        container.lineFragmentPadding = 0
        storage.addLayoutManager(manager)
        manager.addTextContainer(container)
        manager.ensureLayout(for: container)
        measuredSize = manager.usedRect(for: container).size
        overflows = false
    }

    private init(copying layout: StructuredReadingTextLayout, overflows: Bool) {
        fontSize = layout.fontSize; measuredSize = layout.measuredSize
        storage = layout.storage; manager = layout.manager; container = layout.container
        self.overflows = overflows
    }

    private static func hasCJK(_ text: String) -> Bool {
        text.unicodeScalars.contains { s in
            (0x3040...0x30FF).contains(s.value) || (0x3400...0x9FFF).contains(s.value) || (0xAC00...0xD7AF).contains(s.value)
        }
    }

    private static func isMostlyLatin(_ text: String?) -> Bool {
        guard let text, !text.isEmpty, !hasCJK(text) else { return false }
        var latin = 0
        for s in text.unicodeScalars where (65...90).contains(s.value) || (97...122).contains(s.value) {
            latin += 1
            if latin >= 8 { return true }
        }
        return false
    }

    public static func fit(text: String, in bounds: CGSize, preferredFontSize: CGFloat, heading: Bool,
                           backgroundColor: [Double]? = nil, foregroundColor: [Double]? = nil, template: String? = nil,
                           formulas: [StructuredReadingInlineMath] = [],
                           inlineImages: [String: StructuredReadingInlineImage] = [:],
                           referenceFontSize: CGFloat? = nil, minimumFontSize: CGFloat = 8,
                           firstLineIndent: CGFloat = 0, sourceBold: Bool? = nil,
                           alignment: StructuredReadingCellLayout.Alignment? = nil,
                           sourceTextLength: Int? = nil, sourceType: String? = nil,
                           sourceText: String? = nil, sourceLineHeightRatio: CGFloat? = nil,
                           isList: Bool = false) -> StructuredReadingTextLayout {
        let minimum = max(5, min(minimumFontSize, preferredFontSize * 0.85))
        let isCJK = hasCJK(text)
        let isCaption = ["figure_caption", "figure_footnote", "table_caption", "table_footnote"].contains(sourceType ?? "")
        let trimmedSource = (sourceText ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        let boundedHeight = bounds.height.isFinite && bounds.height <= 10_000
        let opticalPreferred: CGFloat
        if boundedHeight && isCJK && !heading && !isList && sourceType != "table_cell" && !isCaption && preferredFontSize > 8.5
            && trimmedSource.count >= 60 && isMostlyLatin(trimmedSource) {
            let factor = max(0.96, 1.0 - 0.02 * (preferredFontSize - 8.5))
            opticalPreferred = max(5.0, preferredFontSize * factor)
        } else {
            opticalPreferred = preferredFontSize
        }
        let maximum = max(minimum, opticalPreferred)
        let rgb = backgroundColor?.count == 3 ? backgroundColor! : [255, 255, 255]
        let brightness = rgb[0] * 0.299 + rgb[1] * 0.587 + rgb[2] * 0.114
        let foreground: NSColor
        if let color = foregroundColor, color.count == 3 {
            foreground = NSColor(srgbRed: color[0] / 255, green: color[1] / 255, blue: color[2] / 255, alpha: 1)
        } else {
            foreground = brightness < 128 ? .white : .black
        }
        let weight: NSFont.Weight
        if heading {
            weight = .semibold
        } else if sourceBold == true {
            if sourceType == "table_cell" {
                weight = .semibold
            } else if isCaption || isList {
                weight = .regular
            } else {
                let trimmed = (sourceText ?? text).trimmingCharacters(in: .whitespacesAndNewlines)
                let charLen = sourceText != nil ? trimmed.count : (sourceTextLength ?? trimmed.count)
                let endsSentence = trimmed.last.map { [".", "?", "!", "。", "？", "！"].contains($0) } ?? false
                weight = (charLen > 0 && charLen < 48 && !trimmed.contains("\n") && !endsSentence) ? .semibold : .regular
            }
        } else {
            weight = .regular
        }
        let refSize = referenceFontSize ?? preferredFontSize
        let multiParagraph = !heading && text.contains("\n")

        func makeLayout(_ size: CGFloat, leading: CGFloat, paraGap: CGFloat) -> StructuredReadingTextLayout {
            StructuredReadingTextLayout(text: text, width: bounds.width, fontSize: size, weight: weight,
                                        foregroundColor: foreground, template: template, formulas: formulas,
                                        images: inlineImages, referenceFontSize: refSize,
                                        firstLineIndent: firstLineIndent, alignment: alignment,
                                        leadingMultiplier: leading,
                                        paragraphSpacingMultiplier: multiParagraph ? paraGap : 0)
        }
        func fits(_ value: StructuredReadingTextLayout) -> Bool {
            value.measuredSize.height <= bounds.height && value.measuredSize.width <= bounds.width
        }
        func bestFor(leading: CGFloat, paraGap: CGFloat) -> StructuredReadingTextLayout {
            let full = makeLayout(maximum, leading: leading, paraGap: paraGap)
            if fits(full) { return full }
            let small = makeLayout(minimum, leading: leading, paraGap: paraGap)
            guard fits(small) else { return StructuredReadingTextLayout(copying: small, overflows: true) }
            var low = minimum, high = maximum, best = small
            for _ in 0..<8 {
                if high - low <= 0.25 { break }
                let mid = (low + high) / 2, candidate = makeLayout(mid, leading: leading, paraGap: paraGap)
                if fits(candidate) { low = mid; best = candidate } else { high = mid }
            }
            return best
        }

        // Unconstrained height (e.g. popover full-text reader): use comfortable reading leading directly.
        if !bounds.height.isFinite || bounds.height > 10_000 {
            return makeLayout(maximum, leading: isCJK ? 1.46 : 1.35, paraGap: 0.25)
        }

        let tiers: [(CGFloat, CGFloat)]
        if sourceType == "table_cell" {
            tiers = [(1.22, 0.0), (1.16, 0.0)]
        } else if heading {
            tiers = [(1.28, 0.0), (1.18, 0.0)]
        } else if isCJK {
            let tier1 = min(1.50, max(1.45, (sourceLineHeightRatio ?? 0) + 0.04))
            let gap1: CGFloat = (isCaption || isList) ? 0.14 : 0.20
            tiers = [(tier1, gap1), (1.34, 0.12), (1.18, 0.02)]
        } else {
            tiers = [(1.30, 0.16), (1.18, 0.04)]
        }

        for (leading, paraGap) in tiers {
            let full = makeLayout(maximum, leading: leading, paraGap: paraGap)
            if fits(full) { return full }
        }

        let balanced = tiers.count >= 2 ? tiers[tiers.count - 2] : tiers[0]
        let compact = tiers[tiers.count - 1]
        let prefBest = bestFor(leading: balanced.0, paraGap: balanced.1)
        let compBest = bestFor(leading: compact.0, paraGap: compact.1)
        if !prefBest.overflows && (compBest.overflows || prefBest.fontSize >= compBest.fontSize * 0.95) {
            return prefBest
        }
        if !compBest.overflows { return compBest }
        return bestFor(leading: compact.0, paraGap: 0)
    }

    @MainActor
    private static let layoutCache: NSCache<NSString, StructuredReadingTextLayout> = {
        let cache = NSCache<NSString, StructuredReadingTextLayout>()
        cache.countLimit = 2048
        cache.totalCostLimit = 48 * 1024 * 1024
        return cache
    }()

    @MainActor
    public static func cachedFit(cacheKey: String, text: String, in bounds: CGSize, preferredFontSize: CGFloat, heading: Bool,
                                 backgroundColor: [Double]? = nil, foregroundColor: [Double]? = nil, template: String? = nil,
                                 formulas: [StructuredReadingInlineMath] = [],
                                 inlineImages: [String: StructuredReadingInlineImage] = [:],
                                 referenceFontSize: CGFloat? = nil, minimumFontSize: CGFloat = 8,
                                 firstLineIndent: CGFloat = 0, sourceBold: Bool? = nil,
                                 alignment: StructuredReadingCellLayout.Alignment? = nil,
                                 sourceTextLength: Int? = nil, sourceType: String? = nil,
                                 sourceText: String? = nil, sourceLineHeightRatio: CGFloat? = nil,
                                 isList: Bool = false) -> StructuredReadingTextLayout {
        let key = cacheKey as NSString
        if let cached = layoutCache.object(forKey: key) { return cached }
        let fitted = fit(text: text, in: bounds, preferredFontSize: preferredFontSize, heading: heading,
                         backgroundColor: backgroundColor, foregroundColor: foregroundColor, template: template,
                         formulas: formulas, inlineImages: inlineImages, referenceFontSize: referenceFontSize,
                         minimumFontSize: minimumFontSize, firstLineIndent: firstLineIndent, sourceBold: sourceBold,
                         alignment: alignment, sourceTextLength: sourceTextLength, sourceType: sourceType,
                         sourceText: sourceText, sourceLineHeightRatio: sourceLineHeightRatio, isList: isList)
        let imageCost = inlineImages.values.reduce(0) { total, item in
            let cg = item.image.cgImage(forProposedRect: nil, context: nil, hints: nil)
            let bytes = cg.map { $0.width * $0.height * 4 } ?? Int(item.size.width * item.size.height * 4)
            return total + max(0, bytes)
        }
        let cost = max(256, text.utf16.count * 4 + imageCost)
        layoutCache.setObject(fitted, forKey: key, cost: cost)
        return fitted
    }

    private static func richText(text: String, template: String?, formulas: [StructuredReadingInlineMath],
                                 images: [String: StructuredReadingInlineImage],
                                 fontSize: CGFloat, weight: NSFont.Weight, referenceFontSize: CGFloat,
                                 attributes: [NSAttributedString.Key: Any]) -> NSAttributedString {
        guard let template, (!formulas.isEmpty || !images.isEmpty) else {
            return NSAttributedString(string: text, attributes: attributes)
        }
        let source = template as NSString
        var formulaByToken: [String: StructuredReadingInlineMath] = [:]
        for f in formulas where !f.token.isEmpty { formulaByToken[f.token] = f }
        let tokens = Set(formulaByToken.keys).union(images.keys).filter { !$0.isEmpty }
        var matches: [(NSRange, String)] = []
        for token in tokens {
            var search = NSRange(location: 0, length: source.length)
            while search.length > 0 {
                let found = source.range(of: token, options: [], range: search)
                guard found.location != NSNotFound else { break }
                matches.append((found, token))
                search = NSRange(location: NSMaxRange(found), length: source.length - NSMaxRange(found))
            }
        }
        guard !matches.isEmpty else { return NSAttributedString(string: text, attributes: attributes) }
        let output = NSMutableAttributedString()
        let scale = fontSize / max(1, referenceFontSize)
        let baseFont = NSFont.systemFont(ofSize: fontSize, weight: weight)
        let scriptFont = NSFont.systemFont(ofSize: max(4, fontSize * 0.72), weight: weight)
        var offset = 0
        for (range, token) in matches.sorted(by: { $0.0.location < $1.0.location }) where range.location >= offset {
            if range.location > offset {
                output.append(NSAttributedString(string: source.substring(with: NSRange(location: offset, length: range.location - offset)), attributes: attributes))
            }
            if let formula = formulaByToken[token], let segments = StructuredReadingLinearMath.parse(formula.latex) {
                for seg in segments {
                    var segAttrs = attributes
                    switch seg.script {
                    case .normal:
                        break
                    case .sup:
                        segAttrs[.font] = scriptFont
                        segAttrs[.baselineOffset] = fontSize * 0.34
                    case .sub:
                        segAttrs[.font] = scriptFont
                        segAttrs[.baselineOffset] = -fontSize * 0.16
                    }
                    output.append(NSAttributedString(string: seg.text, attributes: segAttrs))
                }
            } else if let value = images[token] {
                let attachment = NSTextAttachment()
                attachment.image = value.image
                let size = CGSize(width: value.size.width * scale, height: value.size.height * scale)
                attachment.bounds = CGRect(x: 0, y: (baseFont.capHeight - size.height) / 2, width: size.width, height: size.height)
                let piece = NSMutableAttributedString(attachment: attachment)
                piece.addAttributes(attributes, range: NSRange(location: 0, length: piece.length))
                output.append(piece)
            } else if let latex = formulaByToken[token]?.latex, !latex.isEmpty {
                output.append(NSAttributedString(string: "$" + latex + "$", attributes: attributes))
            }
            offset = NSMaxRange(range)
        }
        if offset < source.length {
            output.append(NSAttributedString(string: source.substring(from: offset), attributes: attributes))
        }
        return output
    }

    /// Call from a flipped AppKit view so PDF top-left coordinates stay unchanged.
    public func draw(in rect: CGRect) {
        NSGraphicsContext.saveGraphicsState()
        NSBezierPath(rect: rect).addClip()
        manager.drawGlyphs(forGlyphRange: manager.glyphRange(for: container), at: rect.origin)
        NSGraphicsContext.restoreGraphicsState()
    }

    /// Returns character-accurate highlight rects for case/diacritic-insensitive matches of `query` in `rect`.
    public func highlightRects(for query: String, in rect: CGRect) -> [CGRect] {
        let trimmed = query.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return [] }
        let source = storage.string as NSString
        guard source.length > 0 else { return [] }
        var rects: [CGRect] = []
        var searchRange = NSRange(location: 0, length: source.length)
        while searchRange.length > 0, rects.count < 64 {
            let found = source.range(of: trimmed, options: [.caseInsensitive, .diacriticInsensitive], range: searchRange)
            guard found.location != NSNotFound, found.length > 0 else { break }
            let glyphRange = manager.glyphRange(forCharacterRange: found, actualCharacterRange: nil)
            if glyphRange.length > 0 {
                let local = manager.boundingRect(forGlyphRange: glyphRange, in: container)
                let moved = local.offsetBy(dx: rect.minX, dy: rect.minY).intersection(rect)
                if !moved.isNull && !moved.isEmpty { rects.append(moved) }
            }
            let next = NSMaxRange(found)
            searchRange = NSRange(location: next, length: source.length - next)
        }
        return rects
    }
}

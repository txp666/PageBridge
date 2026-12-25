import AppKit
import Darwin
import PDFKit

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
                 template: String?, images: [String: StructuredReadingInlineImage], referenceFontSize: CGFloat,
                 firstLineIndent: CGFloat, alignment: StructuredReadingCellLayout.Alignment?) {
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
        let attributes: [NSAttributedString.Key: Any] = [
            .font: NSFont.systemFont(ofSize: fontSize, weight: weight),
            .foregroundColor: foregroundColor,
            .paragraphStyle: paragraph
        ]
        storage = NSTextStorage(attributedString: Self.richText(text: text, template: template,
            images: images, fontSize: fontSize, referenceFontSize: referenceFontSize, attributes: attributes))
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

    public static func fit(text: String, in bounds: CGSize, preferredFontSize: CGFloat, heading: Bool,
                           backgroundColor: [Double]? = nil, foregroundColor: [Double]? = nil, template: String? = nil,
                           inlineImages: [String: StructuredReadingInlineImage] = [:],
                           referenceFontSize: CGFloat? = nil, minimumFontSize: CGFloat = 8,
                           firstLineIndent: CGFloat = 0, sourceBold: Bool? = nil,
                           alignment: StructuredReadingCellLayout.Alignment? = nil) -> StructuredReadingTextLayout {
        // Small print (references, citations, footers) is often below the reader minimum, and
        // Chinese runs wider per character: let it shrink to 85% of its original size. Body
        // text of 9.4 pt or more keeps the reader minimum.
        let minimum = max(5, min(minimumFontSize, preferredFontSize * 0.85))
        let maximum = max(minimum, preferredFontSize)
        let rgb = backgroundColor?.count == 3 ? backgroundColor! : [255, 255, 255]
        let brightness = rgb[0] * 0.299 + rgb[1] * 0.587 + rgb[2] * 0.114
        let foreground: NSColor
        if let color = foregroundColor, color.count == 3 {
            foreground = NSColor(srgbRed: color[0] / 255, green: color[1] / 255, blue: color[2] / 255, alpha: 1)
        } else {
            foreground = brightness < 128 ? .white : .black
        }
        func layout(_ size: CGFloat) -> StructuredReadingTextLayout {
            StructuredReadingTextLayout(text: text, width: bounds.width, fontSize: size,
                                        weight: sourceBold.map { $0 ? .bold : .regular } ?? (heading ? .semibold : .regular),
                                        foregroundColor: foreground, template: template, images: inlineImages,
                                        referenceFontSize: referenceFontSize ?? preferredFontSize, firstLineIndent: firstLineIndent,
                                        alignment: alignment)
        }
        func fits(_ value: StructuredReadingTextLayout) -> Bool {
            value.measuredSize.height <= bounds.height && value.measuredSize.width <= bounds.width
        }
        let full = layout(maximum)
        if fits(full) { return full }
        let small = layout(minimum)
        guard fits(small) else { return StructuredReadingTextLayout(copying: small, overflows: true) }
        var low = minimum, high = maximum, best = small
        for _ in 0..<8 {
            if high - low <= 0.25 { break }
            let mid = (low + high) / 2, candidate = layout(mid)
            if fits(candidate) { low = mid; best = candidate } else { high = mid }
        }
        return best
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
                                 inlineImages: [String: StructuredReadingInlineImage] = [:],
                                 referenceFontSize: CGFloat? = nil, minimumFontSize: CGFloat = 8,
                                 firstLineIndent: CGFloat = 0, sourceBold: Bool? = nil,
                                 alignment: StructuredReadingCellLayout.Alignment? = nil) -> StructuredReadingTextLayout {
        let key = cacheKey as NSString
        if let cached = layoutCache.object(forKey: key) { return cached }
        let fitted = fit(text: text, in: bounds, preferredFontSize: preferredFontSize, heading: heading,
                         backgroundColor: backgroundColor, foregroundColor: foregroundColor, template: template,
                         inlineImages: inlineImages, referenceFontSize: referenceFontSize, minimumFontSize: minimumFontSize,
                         firstLineIndent: firstLineIndent, sourceBold: sourceBold, alignment: alignment)
        let imageCost = inlineImages.values.reduce(0) { total, item in
            let cg = item.image.cgImage(forProposedRect: nil, context: nil, hints: nil)
            let bytes = cg.map { $0.width * $0.height * 4 } ?? Int(item.size.width * item.size.height * 4)
            return total + max(0, bytes)
        }
        let cost = max(256, text.utf16.count * 4 + imageCost)
        layoutCache.setObject(fitted, forKey: key, cost: cost)
        return fitted
    }

    private static func richText(text: String, template: String?, images: [String: StructuredReadingInlineImage],
                                 fontSize: CGFloat, referenceFontSize: CGFloat,
                                 attributes: [NSAttributedString.Key: Any]) -> NSAttributedString {
        guard let template, !images.isEmpty else { return NSAttributedString(string: text, attributes: attributes) }
        let source = template as NSString
        var matches: [(NSRange, StructuredReadingInlineImage)] = []
        for (token, image) in images where !token.isEmpty {
            var search = NSRange(location: 0, length: source.length)
            while search.length > 0 {
                let found = source.range(of: token, options: [], range: search)
                guard found.location != NSNotFound else { break }
                matches.append((found, image))
                search = NSRange(location: NSMaxRange(found), length: source.length - NSMaxRange(found))
            }
        }
        // Old artifacts or unavailable source images remain readable as plain text.
        guard !matches.isEmpty else { return NSAttributedString(string: text, attributes: attributes) }
        let output = NSMutableAttributedString()
        let scale = fontSize / max(1, referenceFontSize)
        var offset = 0
        for (range, value) in matches.sorted(by: { $0.0.location < $1.0.location }) where range.location >= offset {
            output.append(NSAttributedString(string: source.substring(with: NSRange(location: offset, length: range.location - offset)), attributes: attributes))
            let attachment = NSTextAttachment()
            attachment.image = value.image
            let size = CGSize(width: value.size.width * scale, height: value.size.height * scale)
            let font = NSFont.systemFont(ofSize: fontSize)
            attachment.bounds = CGRect(x: 0, y: (font.capHeight - size.height) / 2, width: size.width, height: size.height)
            let piece = NSMutableAttributedString(attachment: attachment)
            piece.addAttributes(attributes, range: NSRange(location: 0, length: piece.length))
            output.append(piece)
            offset = NSMaxRange(range)
        }
        output.append(NSAttributedString(string: source.substring(from: offset), attributes: attributes))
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

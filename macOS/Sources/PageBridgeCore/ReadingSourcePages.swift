import AppKit
import PDFKit

public struct ReadingPageRequest: Hashable, Sendable {
    let url: URL
    let page: Int
    let readingPath: String?
    let contentToken: String?

    public init(url: URL, page: Int, readingPath: String?, contentToken: String? = nil) {
        self.url = url
        self.page = page
        self.readingPath = readingPath
        self.contentToken = contentToken ?? readingPath
    }

    public static func == (lhs: Self, rhs: Self) -> Bool {
        lhs.url == rhs.url && lhs.page == rhs.page && lhs.contentToken == rhs.contentToken
    }

    public func hash(into hasher: inout Hasher) {
        hasher.combine(url)
        hasher.combine(page)
        hasher.combine(contentToken)
    }
}

/// Immutable after preparation. The worker owns the PDFKit document and creates
/// the images; the canvas only uses the finished images and font measurements.
public final class ReadingSourcePage: @unchecked Sendable {
    public let request: ReadingPageRequest
    public let image: NSImage
    public let size: CGSize
    public let backgroundImage: NSImage?
    public let fontSizes: [String: CGFloat]
    public let fontBolds: [String: Bool]
    public let lineHeightRatios: [String: CGFloat]
    public let mathCrops: [String: [String: StructuredReadingInlineImage]]
    public let bottomEdges: [String: CGFloat]

    init(request: ReadingPageRequest, image: NSImage, size: CGSize, background: NSImage?,
         fontSizes: [String: CGFloat], fontBolds: [String: Bool] = [:],
         lineHeightRatios: [String: CGFloat] = [:],
         mathCrops: [String: [String: StructuredReadingInlineImage]] = [:],
         bottomEdges: [String: CGFloat] = [:]) {
        self.request = request
        self.image = image
        self.size = size
        self.backgroundImage = background
        self.fontSizes = fontSizes
        self.fontBolds = fontBolds
        self.lineHeightRatios = lineHeightRatios
        self.mathCrops = mathCrops
        self.bottomEdges = bottomEdges
    }
}

public actor ReadingSourcePages {
    private var pdf: PDFDocument?
    private var url: URL?
    private let pages = NSCache<NSNumber, ReadingSourcePage>()

    public init() { pages.totalCostLimit = 192 * 1024 * 1024 }

    public func page(_ request: ReadingPageRequest, metadata: StructuredReadingPage?) -> ReadingSourcePage? {
        guard !Task.isCancelled else { return nil }
        if url != request.url {
            url = request.url
            pdf = PDFDocument(url: request.url)
            pages.removeAllObjects()
        }
        let key = NSNumber(value: request.page)
        if let cached = pages.object(forKey: key), cached.request == request { return cached }
        guard let page = pdf?.page(at: request.page - 1) else { return nil }
        let size = metadata.map { CGSize(width: $0.width, height: $0.height) }
            ?? StructuredReadingPageGeometry.displayedCropSize(of: page)
        let background = metadata.flatMap { StructuredReadingBackground.image(for: $0, readingPath: request.readingPath) }
        guard !Task.isCancelled else { return nil }
        let blocks = metadata?.blocks ?? []
        let needsComplexMathRaster = blocks.contains { block in
            (block.inlineMath ?? []).contains { !StructuredReadingLinearMath.isLinear($0.latex) }
        }
        let image: NSImage
        if let background, !needsComplexMathRaster {
            image = background
        } else {
            let scale = min(3, 3000 / max(1, size.width, size.height))
            image = page.thumbnail(of: CGSize(width: size.width * scale, height: size.height * scale), for: .cropBox)
        }
        var sizes: [String: CGFloat] = [:]
        var bolds: [String: Bool] = [:]
        var lineRatios: [String: CGFloat] = [:]
        var crops: [String: [String: StructuredReadingInlineImage]] = [:]
        for block in blocks {
            guard !Task.isCancelled else { return nil }
            let metrics = fontMetrics(for: block, on: page)
            if let sz = metrics.size { sizes[block.id] = sz }
            if let b = metrics.bold { bolds[block.id] = b }
            if let ratio = metrics.lineHeightRatio { lineRatios[block.id] = ratio }
            if (block.inlineMath ?? []).contains(where: { !StructuredReadingLinearMath.isLinear($0.latex) }) {
                crops[block.id] = StructuredReadingMathImages.crops(for: block, image: image, pageSize: size)
            }
        }
        let bottomEdges: [String: CGFloat]
        if let persisted = metadata?.layoutBottomEdges {
            bottomEdges = persisted.mapValues { CGFloat($0) }
        } else if let metadata, let background {
            bottomEdges = Self.measureBottomEdges(metadata: metadata, background: background, pageSize: size)
        } else {
            bottomEdges = [:]
        }
        let result = ReadingSourcePage(request: request, image: image, size: size, background: background,
                                       fontSizes: sizes, fontBolds: bolds, lineHeightRatios: lineRatios,
                                       mathCrops: crops, bottomEdges: bottomEdges)
        func bytes(_ image: NSImage) -> Int {
            image.representations.reduce(0) { $0 + max(0, $1.pixelsWide) * max(0, $1.pixelsHigh) * 4 }
        }
        let cost = bytes(image) + (background !== image ? background.map(bytes) ?? 0 : 0)
        pages.setObject(result, forKey: key, cost: cost)
        return result
    }

    private static let fontTokenRegex = try! NSRegularExpression(pattern: "[A-Z]+(?=[A-Z][a-z]|\\d|$)|[A-Z]?[a-z]+|\\d+")

    private static func fontTokens(in value: String) -> Set<String> {
        let ns = value as NSString
        return Set(fontTokenRegex.matches(in: value, range: NSRange(location: 0, length: ns.length))
            .map { ns.substring(with: $0.range).lowercased() })
    }

    private static func explicitFontBold(_ font: NSFont) -> Bool? {
        if font.fontDescriptor.symbolicTraits.contains(.bold) { return true }
        let base = font.fontName.split(separator: "+").last.map(String.init) ?? font.fontName
        let lowered = base.lowercased()
        if ["bold", "heavy", "black", "demi"].contains(where: { lowered.contains($0) }) { return true }
        let allTokens = fontTokens(in: base)
        if !allTokens.isDisjoint(with: ["bd", "boldmt", "semibold", "demibold", "extrabold", "ultrabold"]) { return true }
        if !allTokens.isDisjoint(with: ["regular", "light", "thin", "normal", "medium"]) { return false }
        if let sep = base.firstIndex(where: { $0 == "-" || $0 == "," || $0 == "_" }) {
            let suffix = String(base[base.index(after: sep)...])
            if !fontTokens(in: suffix).isDisjoint(with: ["roman", "book"]) { return false }
        }
        return nil
    }

    private func fontMetrics(for block: StructuredReadingBlock, on page: PDFPage) -> (size: CGFloat?, bold: Bool?, lineHeightRatio: CGFloat?) {
        guard ["text", "heading", "list"].contains(block.kind),
              let box = block.bbox, box.count == 4, page.rotation % 360 == 0 else { return (nil, nil, nil) }
        let crop = page.bounds(for: .cropBox)
        let rect = CGRect(x: crop.minX + box[0], y: crop.maxY - box[3], width: box[2] - box[0], height: box[3] - box[1])
            .intersection(crop)
        guard let selection = page.selection(for: rect),
              let text = selection.attributedString else { return (nil, nil, nil) }
        var sizes: [(CGFloat, Int)] = []
        var boldWeight = 0, regularWeight = 0
        text.enumerateAttribute(.font, in: NSRange(location: 0, length: text.length)) { value, range, _ in
            if let font = value as? NSFont, font.pointSize.isFinite, font.pointSize > 0 {
                sizes.append((font.pointSize, range.length))
                if let isBold = Self.explicitFontBold(font) {
                    if isBold { boldWeight += range.length } else { regularWeight += range.length }
                }
            }
        }
        guard !sizes.isEmpty else { return (nil, nil, nil) }
        sizes.sort { $0.0 < $1.0 }
        let totalLength = sizes.reduce(0) { $0 + $1.1 }
        let middle = totalLength / 2
        var count = 0
        var medianSize: CGFloat?
        for (size, length) in sizes {
            count += length
            if count > middle { medianSize = size; break }
        }
        let votedLength = boldWeight + regularWeight
        let bold: Bool? = (votedLength > 0 && votedLength * 2 >= totalLength) ? (boldWeight > regularWeight) : nil
        var lineRatio: CGFloat?
        if let med = medianSize, med > 0 {
            let lineYs = selection.selectionsByLine()
                .map { $0.bounds(for: page).midY }
                .sorted(by: >)
            if lineYs.count >= 3 {
                var clustered: [CGFloat] = []
                for y in lineYs {
                    if let last = clustered.last, last - y <= 0.35 * med { continue }
                    clustered.append(y)
                }
                let deltas = zip(clustered, clustered.dropFirst())
                    .map { $0 - $1 }
                    .filter { $0 >= 0.95 * med && $0 <= 2.0 * med }
                    .sorted()
                if deltas.count >= 2 {
                    lineRatio = deltas[deltas.count / 2] / med
                }
            }
        }
        return (medianSize, bold, lineRatio)
    }

    /// Retroactively measure verified clear vertical slack below blocks from the prepared background CGImage.
    private static func measureBottomEdges(metadata: StructuredReadingPage, background: NSImage, pageSize: CGSize) -> [String: CGFloat] {
        guard let positioned = metadata.backgroundBlocks, !positioned.isEmpty,
              pageSize.width > 0, pageSize.height > 0,
              let cg = background.cgImage(forProposedRect: nil, context: nil, hints: nil),
              let data = cg.dataProvider?.data,
              let ptr = CFDataGetBytePtr(data) else { return [:] }
        let widthPx = cg.width, heightPx = cg.height
        let bpp = cg.bitsPerPixel / 8, bpr = cg.bytesPerRow
        guard widthPx > 0, heightPx > 0, bpp >= 3 else { return [:] }
        let sx = Double(widthPx) / Double(pageSize.width)
        let sy = Double(heightPx) / Double(pageSize.height)
        let positionedSet = Set(positioned)
        let rightMap = metadata.layoutRightEdges ?? [:]
        let allBoxes: [(StructuredReadingBlock, CGRect)] = metadata.blocks.compactMap { b in
            guard let r = StructuredReadingPageGeometry.rect(b.bbox, pageSize: pageSize) else { return nil }
            return (b, r)
        }
        func isUniform(left: Int, top: Int, right: Int, bottom: Int) -> Bool {
            guard left < right, top < bottom, left >= 0, top >= 0, right <= widthPx, bottom <= heightPx else { return false }
            let start = top * bpr + left * bpp
            let r0 = Int(ptr[start]), g0 = Int(ptr[start + 1]), b0 = Int(ptr[start + 2])
            let stepX = max(1, (right - left) / 48)
            for y in top..<bottom {
                let rowOff = y * bpr
                var x = left
                while x < right {
                    let o = rowOff + x * bpp
                    if abs(Int(ptr[o]) - r0) > 10 || abs(Int(ptr[o + 1]) - g0) > 10 || abs(Int(ptr[o + 2]) - b0) > 10 {
                        return false
                    }
                    x += stepX
                }
            }
            return true
        }
        var result: [String: CGFloat] = [:]
        for (block, box) in allBoxes {
            guard positionedSet.contains(block.id),
                  ["heading", "text", "list"].contains(block.kind),
                  block.sourceType != "table_cell" else { continue }
            let x0 = Double(box.minX)
            let x1 = max(Double(box.maxX), min(Double(pageSize.width), rightMap[block.id] ?? Double(box.maxX)))
            let fontSz = Double(block.estimatedFontSize ?? 10)
            var limit = min(Double(pageSize.height) - 6.0, Double(box.maxY) + min(Double(box.height) * 0.45, 2.4 * fontSz))
            if limit <= Double(box.maxY) + 0.5 { continue }
            let gap = max(2.5, 0.35 * fontSz)
            for (other, r) in allBoxes where other.id != block.id {
                if Double(r.maxX) > x0 - 2.0 && Double(r.minX) < x1 + 2.0 && Double(r.minY) >= Double(box.maxY) - 0.5 {
                    limit = min(limit, Double(r.minY) - gap)
                }
            }
            if limit <= Double(box.maxY) + 0.5 { continue }
            let leftPx = max(0, Int(floor(x0 * sx)))
            let rightPx = min(widthPx, Int(ceil(x1 * sx)))
            let startPx = max(0, Int(floor(Double(box.maxY) * sy)) - 1)
            var stopPx = min(heightPx, Int(floor(limit * sy)))
            if leftPx >= rightPx || startPx >= stopPx { continue }
            if !isUniform(left: leftPx, top: startPx, right: rightPx, bottom: stopPx) {
                var lo = startPx, hi = stopPx
                while hi - lo > 1 {
                    let mid = (lo + hi) / 2
                    if isUniform(left: leftPx, top: startPx, right: rightPx, bottom: mid) { lo = mid } else { hi = mid }
                }
                stopPx = lo
            }
            let measured = min(limit, Double(stopPx) / sy)
            if measured > Double(box.maxY) + 0.5 {
                result[block.id] = CGFloat(measured)
            }
        }
        return result
    }
}

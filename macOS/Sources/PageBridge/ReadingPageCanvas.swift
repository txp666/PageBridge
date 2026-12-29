import AppKit
import SwiftUI
import PageBridgeCore

struct ReadingCanvasPlacement: Equatable, Identifiable {
    let block: StructuredReadingBlock
    let rect: CGRect
    let sourceRect: CGRect
    let preferredFontSize: CGFloat
    var alignment: StructuredReadingCellLayout.Alignment?
    var liveSourceBold: Bool?
    var sourceLineHeightRatio: CGFloat?
    var id: String { block.id }
    init(block: StructuredReadingBlock, rect: CGRect, sourceRect: CGRect? = nil, preferredFontSize: CGFloat,
         alignment: StructuredReadingCellLayout.Alignment? = nil,
         liveSourceBold: Bool? = nil, sourceLineHeightRatio: CGFloat? = nil) {
        self.block = block
        self.rect = rect
        self.sourceRect = sourceRect ?? rect
        self.preferredFontSize = preferredFontSize
        self.alignment = alignment
        self.liveSourceBold = liveSourceBold
        self.sourceLineHeightRatio = sourceLineHeightRatio
    }
    var overlaysTranslation: Bool {
        ["text", "heading", "list"].contains(block.kind) && block.status == "translated"
            && block.translatedText?.isEmpty == false
    }
}

struct ReadingPageCanvas: NSViewRepresentable {
    let image: NSImage
    let pageSize: CGSize
    let placements: [ReadingCanvasPlacement]
    var decorations: [StructuredReadingDecoration] = []
    var backgroundImage: NSImage?
    var backgroundBlocks: Set<String>?
    var mathCrops: [String: [String: StructuredReadingInlineImage]] = [:]
    var cacheScope: String = ""
    var searchQuery: String = ""
    var highlightedBlockIDs: Set<String> = []

    func makeNSView(context: Context) -> ReadingPageCanvasView { ReadingPageCanvasView() }
    func updateNSView(_ view: ReadingPageCanvasView, context: Context) {
        view.configure(image: image, pageSize: pageSize, placements: placements, decorations: decorations,
                       backgroundImage: backgroundImage, backgroundBlocks: backgroundBlocks,
                       mathCrops: mathCrops, cacheScope: cacheScope,
                       searchQuery: searchQuery, highlightedBlockIDs: highlightedBlockIDs)
    }
}

/// Page geometry stays in PDF points. Only the entire page is scaled to the viewport.
final class ReadingPageCanvasView: NSView {
    override var isFlipped: Bool { true }
    private var image: NSImage?
    private var backgroundImage: NSImage?
    private var backgroundBlocks: Set<String>?
    private var pageSize: CGSize = .zero
    private var placements: [ReadingCanvasPlacement] = []
    private var layouts: [String: StructuredReadingTextLayout] = [:]
    private var decorations: [StructuredReadingDecoration] = []
    private var decorationMask: CGPath?
    private var movedEquationRects: [CGRect] = []
    private var searchQuery: String = ""
    private var highlightedBlockIDs: Set<String> = []

    func configure(image: NSImage, pageSize: CGSize, placements: [ReadingCanvasPlacement],
                   decorations: [StructuredReadingDecoration] = [], backgroundImage: NSImage? = nil,
                   backgroundBlocks: Set<String>? = nil,
                   mathCrops: [String: [String: StructuredReadingInlineImage]] = [:],
                   cacheScope: String = "", searchQuery: String = "",
                   highlightedBlockIDs: Set<String> = []) {
        guard self.image !== image || self.pageSize != pageSize || self.placements != placements
                || self.decorations != decorations || self.backgroundImage !== backgroundImage
                || self.backgroundBlocks != backgroundBlocks
                || self.searchQuery != searchQuery
                || self.highlightedBlockIDs != highlightedBlockIDs else { return }
        let layoutInputsUnchanged = self.image === image && self.pageSize == pageSize
            && self.placements == placements && self.decorations == decorations
            && self.backgroundImage === backgroundImage && self.backgroundBlocks == backgroundBlocks
        self.searchQuery = searchQuery; self.highlightedBlockIDs = highlightedBlockIDs
        if layoutInputsUnchanged { needsDisplay = true; return }
        self.image = image; self.pageSize = pageSize; self.placements = placements
        self.backgroundImage = backgroundImage; self.backgroundBlocks = backgroundBlocks
        self.decorations = decorations
        decorationMask = backgroundBlocks != nil || decorations.isEmpty ? nil : StructuredReadingDecorations.strokeMask(decorations)
        movedEquationRects = placements.filter(\.overlaysTranslation).flatMap { placement in
            (placement.block.inlineMath ?? []).compactMap {
                StructuredReadingPageGeometry.rect($0.bbox, pageSize: pageSize)?.insetBy(dx: -0.75, dy: -0.75)
            }
        }
        layouts = Dictionary(uniqueKeysWithValues: placements.filter { placement in
            placement.overlaysTranslation && (
                backgroundBlocks == nil
                || placement.block.editedByUser == true
                || (backgroundImage != nil && backgroundBlocks!.contains(placement.id))
            )
        }.map { placement in
            let block = placement.block
            let crops = mathCrops[block.id] ?? StructuredReadingMathImages.crops(for: block, image: image, pageSize: pageSize)
            let formulas = block.inlineMath ?? []
            let template = !formulas.isEmpty ? block.translatedTemplate : nil
            let minimumFont: CGFloat = block.sourceType == "table_cell" ? 6.5 : 8
            let text = block.translatedText ?? ""
            let effectiveBold = placement.liveSourceBold ?? block.sourceBold
            let lineRatioTag = placement.sourceLineHeightRatio.map { Int(($0 * 100).rounded()) } ?? 0
            let latexSig = formulas.compactMap(\.latex).joined(separator: "|").hashValue
            let cacheKey = "v4|\(cacheScope)|\(block.id)|\(block.kind)|\(text.hashValue)|\(template?.hashValue ?? 0)|\(latexSig)|\(Int((placement.rect.width * 10).rounded()))|\(Int((placement.rect.height * 10).rounded()))|\(Int((placement.preferredFontSize * 10).rounded()))|\(placement.alignment?.rawValue ?? "")|\(effectiveBold.map { $0 ? 1 : 0 } ?? -1)|\(lineRatioTag)|\(crops.count)"
            return (placement.id, StructuredReadingTextLayout.cachedFit(cacheKey: cacheKey, text: text, in: placement.rect.size,
                preferredFontSize: placement.preferredFontSize, heading: placement.block.kind == "heading",
                backgroundColor: block.backgroundColor, foregroundColor: block.foregroundColor,
                template: template, formulas: formulas,
                inlineImages: crops, minimumFontSize: minimumFont,
                firstLineIndent: block.firstLineIndent ?? 0, sourceBold: effectiveBold, alignment: placement.alignment,
                sourceTextLength: block.sourceText.count, sourceType: block.sourceType,
                sourceText: block.sourceText, sourceLineHeightRatio: placement.sourceLineHeightRatio,
                isList: block.kind == "list"))
        })
        needsDisplay = true
    }

    override func draw(_ dirtyRect: NSRect) {
        guard let image, pageSize.width > 0, pageSize.height > 0,
              let context = NSGraphicsContext.current?.cgContext else { return }
        context.saveGState()
        defer { context.restoreGState() }
        context.scaleBy(x: bounds.width / pageSize.width, y: bounds.height / pageSize.height)
        let pageRect = CGRect(origin: .zero, size: pageSize)
        NSBezierPath(rect: pageRect).addClip()
        func drawSource(_ source: NSImage) {
            source.draw(in: pageRect, from: .zero, operation: .sourceOver, fraction: 1, respectFlipped: true,
                        hints: [.interpolation: NSImageInterpolation.high])
        }
        if backgroundBlocks != nil {
            // The prepared page already retains photos, vector shapes and tables.
            // Only original text belonging to listed blocks was removed upstream.
            drawSource(backgroundImage ?? image)
            for placement in placements where layouts[placement.id] != nil && (backgroundImage == nil || !(backgroundBlocks?.contains(placement.id) ?? true)) {
                let rgb = placement.block.backgroundColor ?? [255, 255, 255]
                NSColor(calibratedRed: rgb[0] / 255, green: rgb[1] / 255, blue: rgb[2] / 255, alpha: 1).setFill()
                placement.rect.fill()
            }
        } else {
            drawSource(image)
            for placement in placements where layouts[placement.id] != nil {
                let rgb = placement.block.backgroundColor ?? [255, 255, 255]
                NSColor(calibratedRed: rgb[0] / 255, green: rgb[1] / 255, blue: rgb[2] / 255, alpha: 1).setFill()
                placement.rect.fill()
            }
            // Legacy and scanned pages retain source regions and fine lines.
            // Restore them before drawing text so a nearby table cannot erase it.
            for placement in placements where placement.block.isSourceRegion {
                NSGraphicsContext.saveGraphicsState()
                NSBezierPath(rect: placement.rect).addClip()
                drawSource(image)
                NSGraphicsContext.restoreGraphicsState()
            }
            if let decorationMask {
                context.saveGState()
                StructuredReadingDecorations.clip(decorationMask, excluding: movedEquationRects, page: pageRect, context: context)
                drawSource(image)
                context.restoreGState()
            }
        }
        for placement in placements {
            if !highlightedBlockIDs.isEmpty && highlightedBlockIDs.contains(placement.id) {
                let highlightColor = NSColor.systemYellow.withAlphaComponent(0.38)
                highlightColor.setFill()
                if let layout = layouts[placement.id] {
                    let rects = layout.highlightRects(for: searchQuery, in: placement.rect)
                    if rects.isEmpty {
                        NSBezierPath(roundedRect: placement.rect, xRadius: 2, yRadius: 2).fill()
                    } else {
                        for r in rects { NSBezierPath(roundedRect: r, xRadius: 1.5, yRadius: 1.5).fill() }
                    }
                } else {
                    NSBezierPath(roundedRect: placement.rect, xRadius: 2, yRadius: 2).fill()
                }
            }
            layouts[placement.id]?.draw(in: placement.rect)
        }
        for placement in placements {
            if layouts[placement.id]?.overflows == true {
                drawOverflowAccent(in: placement.sourceRect)
            } else if placement.block.status == "source_fallback" {
                drawIndicator(in: placement.sourceRect, color: .systemOrange, symbol: "!")
            }
        }
    }

    private func drawOverflowAccent(in rect: CGRect) {
        NSGraphicsContext.saveGraphicsState()
        defer { NSGraphicsContext.restoreGraphicsState() }
        NSColor.systemBlue.withAlphaComponent(0.28).setStroke()
        let line = NSBezierPath()
        line.lineWidth = 0.75
        line.move(to: NSPoint(x: rect.minX, y: rect.maxY - 0.4))
        line.line(to: NSPoint(x: rect.maxX, y: rect.maxY - 0.4))
        line.stroke()
    }

    private func drawIndicator(in rect: CGRect, color: NSColor, symbol: String) {
        NSGraphicsContext.saveGraphicsState()
        defer { NSGraphicsContext.restoreGraphicsState() }
        NSBezierPath(rect: rect).addClip()
        color.withAlphaComponent(0.65).setStroke()
        let outline = NSBezierPath(rect: rect.insetBy(dx: 0.4, dy: 0.4))
        outline.lineWidth = 0.8; outline.stroke()
        let size = min(10, rect.height, rect.width)
        let badge = CGRect(x: rect.maxX - size, y: rect.maxY - size, width: size, height: size)
        color.setFill(); NSBezierPath(roundedRect: badge, xRadius: 1, yRadius: 1).fill()
        let style = NSMutableParagraphStyle(); style.alignment = .center
        NSAttributedString(string: symbol, attributes: [.font: NSFont.boldSystemFont(ofSize: max(5, size - 2)),
            .foregroundColor: NSColor.white, .paragraphStyle: style]).draw(in: badge)
    }
}

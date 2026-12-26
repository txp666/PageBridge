import AppKit
import XCTest
@testable import PageBridgeCore

final class StructuredReadingMathTests: XCTestCase {
    func testPlainTextNeverRasterizesThePageToLookForMath() {
        let block = StructuredReadingBlock(id: "body", kind: "text", sourceText: "Plain paragraph", status: "preserved")
        let image = NSImage(size: NSSize(width: 100, height: 100), flipped: false) { _ in
            XCTFail("Text without inline formulas must not request any source pixels")
            return false
        }
        XCTAssertTrue(StructuredReadingMathImages.crops(for: block, image: image, pageSize: image.size).isEmpty)
    }

    private func image(width: Int = 100, height: Int = 100) throws -> NSImage {
        let bitmap = try XCTUnwrap(NSBitmapImageRep(bitmapDataPlanes: nil, pixelsWide: width, pixelsHigh: height,
            bitsPerSample: 8, samplesPerPixel: 4, hasAlpha: true, isPlanar: false,
            colorSpaceName: .deviceRGB, bytesPerRow: 0, bitsPerPixel: 0))
        let pixels = try XCTUnwrap(bitmap.bitmapData)
        for y in 0..<height { for x in 0..<width {
            let red = (10..<30).contains(x) && (20..<40).contains(y), offset = y * bitmap.bytesPerRow + x * 4
            pixels[offset] = red ? 255 : 0; pixels[offset + 1] = 0
            pixels[offset + 2] = red ? 0 : 255; pixels[offset + 3] = 255
        } }
        return NSImage(cgImage: try XCTUnwrap(bitmap.cgImage), size: CGSize(width: CGFloat(width), height: CGFloat(height)))
    }

    func testCropUsesOriginalTopLeftPageCoordinates() throws {
        let block = StructuredReadingBlock(id: "b1", kind: "text", sourceText: "x", status: "translated",
            inlineMath: [StructuredReadingInlineMath(token: "[[PBM0]]", bbox: [10, 20, 30, 40])])
        let crops = StructuredReadingMathImages.crops(for: block, image: try image(), pageSize: CGSize(width: 100, height: 100))
        let crop = try XCTUnwrap(crops["[[PBM0]]"])
        XCTAssertEqual(crop.size, CGSize(width: 21.5, height: 21.5))
        let bitmap = NSBitmapImageRep(cgImage: try XCTUnwrap(crop.image.cgImage(forProposedRect: nil, context: nil, hints: nil)))
        let center = try XCTUnwrap(bitmap.colorAt(x: 10, y: 10)?.usingColorSpace(.deviceRGB))
        XCTAssertGreaterThan(center.redComponent, 0.95)
        XCTAssertLessThan(center.blueComponent, 0.05)
    }

    func testInlineFormulaIsOneMeasuredAttachmentAndKeepsSurroundingText() throws {
        let image = StructuredReadingInlineImage(image: try image(width: 40, height: 20), size: CGSize(width: 20, height: 10))
        let layout = StructuredReadingTextLayout.fit(text: "方差 $x^2$ 的估计", in: CGSize(width: 300, height: 60),
            preferredFontSize: 12, heading: false, template: "方差 [[PBM0]] 的估计", inlineImages: ["[[PBM0]]": image])
        XCTAssertFalse(layout.overflows)
        XCTAssertEqual(layout.attributedText.string, "方差 \u{fffc} 的估计")
        var attachments: [NSTextAttachment] = []
        layout.attributedText.enumerateAttribute(.attachment, in: NSRange(location: 0, length: layout.attributedText.length)) { value, _, _ in
            if let value = value as? NSTextAttachment { attachments.append(value) }
        }
        XCTAssertEqual(attachments.count, 1)
        XCTAssertEqual(attachments[0].bounds.width, 20, accuracy: 0.01)
        XCTAssertEqual(attachments[0].bounds.height, 10, accuracy: 0.01)
        XCTAssertNotNil(attachments[0].image)
    }

    func testFormulaAndTextShareFontScalingInFullParagraph() throws {
        let formula = StructuredReadingInlineImage(image: try image(), size: CGSize(width: 20, height: 12))
        let layout = StructuredReadingTextLayout.fit(text: "测试 $x$", in: CGSize(width: 300, height: 100),
            preferredFontSize: 18, heading: false, template: "测试 [[PBM0]]", inlineImages: ["[[PBM0]]": formula], referenceFontSize: 12)
        let attachment = try XCTUnwrap(layout.attributedText.attribute(.attachment, at: 3, effectiveRange: nil) as? NSTextAttachment)
        XCTAssertEqual(attachment.bounds.width, 30, accuracy: 0.01)
        XCTAssertEqual(attachment.bounds.height, 18, accuracy: 0.01)
    }

    func testMissingImageFallsBackToReadableTextWithoutExposingTemplate() {
        let layout = StructuredReadingTextLayout.fit(text: "原式 $x^2$", in: CGSize(width: 100, height: 50),
            preferredFontSize: 12, heading: false, template: "原式 [[PBM0]]")
        XCTAssertEqual(layout.attributedText.string, "原式 $x^2$")
    }

    func testStrokeMaskRestoresBorderWithoutCoveringBoxInterior() {
        let path = StructuredReadingDecoration(commands: [
            .init(op: "M", points: [10, 10]), .init(op: "L", points: [90, 10]),
            .init(op: "L", points: [90, 80]), .init(op: "L", points: [10, 80]), .init(op: "Z", points: [])
        ], width: 0.5, dash: [], dashPhase: 0, lineCap: 0, lineJoin: 0, color: [40, 150, 180], opacity: 0.5)
        let mask = StructuredReadingDecorations.strokeMask([path])
        XCTAssertTrue(mask.contains(CGPoint(x: 50, y: 80)))
        XCTAssertFalse(mask.contains(CGPoint(x: 50, y: 40)))
        XCTAssertFalse(mask.contains(CGPoint(x: 5, y: 80)))
    }

    func testDashedStrokeDoesNotRestorePixelsInGaps() {
        let path = StructuredReadingDecoration(commands: [.init(op: "M", points: [0, 20]), .init(op: "L", points: [100, 20])],
            width: 1, dash: [4, 4], dashPhase: 0, lineCap: 0, lineJoin: 0, color: [0, 0, 0], opacity: 1)
        let mask = StructuredReadingDecorations.strokeMask([path])
        XCTAssertTrue(mask.contains(CGPoint(x: 2, y: 20)))
        XCTAssertFalse(mask.contains(CGPoint(x: 6, y: 20)))
    }

    func testSourceDecorationClipExcludesOldInlineFractionPosition() throws {
        let bitmap = try XCTUnwrap(NSBitmapImageRep(bitmapDataPlanes: nil, pixelsWide: 100, pixelsHigh: 100,
            bitsPerSample: 8, samplesPerPixel: 4, hasAlpha: true, isPlanar: false,
            colorSpaceName: .deviceRGB, bytesPerRow: 0, bitsPerPixel: 0))
        let graphics = try XCTUnwrap(NSGraphicsContext(bitmapImageRep: bitmap))
        let context = graphics.cgContext
        context.setFillColor(CGColor(red: 1, green: 1, blue: 1, alpha: 1)); context.fill(CGRect(x: 0, y: 0, width: 100, height: 100))
        let line = CGMutablePath(); line.addRect(CGRect(x: 0, y: 49, width: 100, height: 2))
        StructuredReadingDecorations.clip(line, excluding: [CGRect(x: 40, y: 40, width: 20, height: 20)],
            page: CGRect(x: 0, y: 0, width: 100, height: 100), context: context)
        context.setFillColor(CGColor(red: 0, green: 0, blue: 0, alpha: 1)); context.fill(CGRect(x: 0, y: 0, width: 100, height: 100))
        XCTAssertLessThan(try XCTUnwrap(bitmap.colorAt(x: 20, y: 50)?.usingColorSpace(.deviceRGB)).redComponent, 0.05)
        XCTAssertGreaterThan(try XCTUnwrap(bitmap.colorAt(x: 50, y: 50)?.usingColorSpace(.deviceRGB)).redComponent, 0.95)
    }

    func testLinearScientificMathParserAndMixedPerTokenLayout() throws {
        XCTAssertEqual(StructuredReadingLinearMath.parse("OD_{600}"), [
            .init(text: "OD", script: .normal), .init(text: "600", script: .sub)
        ])
        XCTAssertEqual(StructuredReadingLinearMath.parse(#"37^{\circ}\mathrm{C}"#), [
            .init(text: "37°C", script: .normal)
        ])
        XCTAssertEqual(StructuredReadingLinearMath.parse(#"10\ \mu\mathrm{l}"#), [
            .init(text: "10 μl", script: .normal)
        ])
        XCTAssertEqual(StructuredReadingLinearMath.parse("10^{-3}"), [
            .init(text: "10", script: .normal), .init(text: "-3", script: .sup)
        ])
        // Real-world MinerU space-tokenized scientific math, wrappers, delimiters & mixed $...$ text
        XCTAssertEqual(StructuredReadingLinearMath.parse(#"\tau   =   1 0 0"#), [
            .init(text: "τ = 100", script: .normal)
        ])
        XCTAssertEqual(StructuredReadingLinearMath.parse("- 0 . 5"), [
            .init(text: "-0.5", script: .normal)
        ])
        XCTAssertEqual(StructuredReadingLinearMath.parse(#"K _ { i n i }"#), [
            .init(text: "K", script: .normal), .init(text: "ini", script: .sub)
        ])
        XCTAssertEqual(StructuredReadingLinearMath.parse(#"\tau _ { c m l }   =   0 . 5   \pm   0 . 0 5"#), [
            .init(text: "τ", script: .normal), .init(text: "cml", script: .sub), .init(text: " = 0.5 ± 0.05", script: .normal)
        ])
        XCTAssertEqual(StructuredReadingLinearMath.parse(#"c _ { i j }   = \pm 1"#), [
            .init(text: "c", script: .normal), .init(text: "ij", script: .sub), .init(text: " = ±1", script: .normal)
        ])
        XCTAssertEqual(StructuredReadingLinearMath.parse(#"\left| \lambda   -   1 \right|   \leq   0 . 0 1"#), [
            .init(text: "|λ - 1| ≤ 0.01", script: .normal)
        ])
        XCTAssertEqual(StructuredReadingLinearMath.parse(#"C _ { i } ^ { a v g } :   =   0"#), [
            .init(text: "C", script: .normal), .init(text: "i", script: .sub), .init(text: "avg", script: .sup), .init(text: " := 0", script: .normal)
        ])
        XCTAssertEqual(StructuredReadingLinearMath.parse(#"\mathsf { ( T _ { A } = 2 5 ^ { \circ } C ) }"#), [
            .init(text: "(T", script: .normal), .init(text: "A", script: .sub), .init(text: " = 25°C)", script: .normal)
        ])
        XCTAssertEqual(StructuredReadingLinearMath.parse(#"\mathsf { P a d 2 } { \to } \mathsf { V _ { 0 } } ."#), [
            .init(text: "Pad2 → V", script: .normal), .init(text: "0", script: .sub), .init(text: ".", script: .normal)
        ])
        XCTAssertEqual(StructuredReadingLinearMath.parse(#"\langle S \rangle ( T )"#), [
            .init(text: "⟨S⟩(T)", script: .normal)
        ])
        XCTAssertEqual(StructuredReadingLinearMath.parse(#"e.g. $\Theta _ { i } { = } 1$"#), [
            .init(text: "e.g. Θ", script: .normal), .init(text: "i", script: .sub), .init(text: " = 1", script: .normal)
        ])
        XCTAssertEqual(StructuredReadingLinearMath.parse("$a = 1$ and $b = 2$"), [
            .init(text: "a = 1 and b = 2", script: .normal)
        ])
        XCTAssertNil(StructuredReadingLinearMath.parse(#"\frac{a}{b}"#))
        XCTAssertNil(StructuredReadingLinearMath.parse(#"\sqrt{x}"#))

        // Mixed linear + complex formulas: linear token renders as attributed text runs without raster crop,
        // while complex token still uses its image attachment (never all-or-nothing fallback).
        let linear = StructuredReadingInlineMath(token: "[[PBM_1]]", bbox: [10, 10, 30, 20], latex: "OD_{600}")
        let complex = StructuredReadingInlineMath(token: "[[PBM_2]]", bbox: [40, 10, 60, 30], latex: #"\frac{a}{b}"#)
        let block = StructuredReadingBlock(id: "b1", kind: "text", sourceText: "src", status: "translated",
            inlineMath: [linear, complex])
        let crops = StructuredReadingMathImages.crops(for: block, image: try image(), pageSize: CGSize(width: 100, height: 100))
        XCTAssertNil(crops["[[PBM_1]]"])
        XCTAssertNotNil(crops["[[PBM_2]]"])

        let layout = StructuredReadingTextLayout.fit(
            text: "测得 $OD_{600}$ 与 $\\frac{a}{b}$",
            in: CGSize(width: 300, height: 80),
            preferredFontSize: 12,
            heading: false,
            template: "测得 [[PBM_1]] 与 [[PBM_2]]",
            formulas: [linear, complex],
            inlineImages: crops
        )
        XCTAssertFalse(layout.overflows)
        XCTAssertEqual(layout.attributedText.string, "测得 OD600 与 \u{fffc}")
        // Verify subscript '600' has negative baselineOffset.
        let subIndex = (layout.attributedText.string as NSString).range(of: "600").location
        let baseline = try XCTUnwrap(layout.attributedText.attribute(.baselineOffset, at: subIndex, effectiveRange: nil) as? CGFloat)
        XCTAssertLessThan(baseline, 0)
    }
}

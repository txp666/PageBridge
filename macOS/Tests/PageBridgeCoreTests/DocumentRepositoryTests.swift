import XCTest
import PDFKit
import CoreGraphics
import Darwin
@testable import PageBridgeCore

final class DocumentRepositoryTests: XCTestCase {
    private var root: URL!
    override func setUpWithError() throws {
        root = FileManager.default.temporaryDirectory.appendingPathComponent("pagebridge-test-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
    }
    override func tearDownWithError() throws { try? FileManager.default.removeItem(at: root) }
    private func pdf(_ name: String, pages: Int) throws -> URL {
        let url = root.appendingPathComponent(name)
        var bounds = CGRect(x: 0, y: 0, width: 595, height: 842)
        let context = try XCTUnwrap(CGContext(url as CFURL, mediaBox: &bounds, nil))
        for _ in 0..<pages {
            context.beginPDFPage(nil); context.setFillColor(CGColor(gray: 0.5, alpha: 1))
            context.fill(CGRect(x: 30, y: 30, width: 50, height: 50)); context.endPDFPage()
        }
        context.closePDF(); return url
    }
    func testExportDoesNotOverwriteWorkingInputAndCopiesExactBytes() throws {
        let source = try pdf("source.pdf", pages: 1)
        let output = try pdf("translated.pdf", pages: 2), library = root.appendingPathComponent("library")
        XCTAssertThrowsError(try DocumentRepository.export(source: output, destination: source, protectedInput: source, managedRoot: library))
        let export = root.appendingPathComponent("export.pdf")
        try DocumentRepository.export(source: output, destination: export, protectedInput: source, managedRoot: library)
        XCTAssertEqual(try DocumentRepository.sha256(export), try DocumentRepository.sha256(output))
        try DocumentRepository.export(source: source, destination: export, protectedInput: source, managedRoot: library)
        XCTAssertEqual(PDFDocument(url: export)?.pageCount, 1)
    }
    func testExportCannotReplaceAnotherManagedResult() throws {
        let source = try pdf("translated.pdf", pages: 1)
        let bilingual = try pdf("bilingual.pdf", pages: 2)
        let input = try pdf("input.pdf", pages: 1)
        let before = try DocumentRepository.sha256(bilingual)
        XCTAssertThrowsError(try DocumentRepository.export(source: source, destination: bilingual, protectedInput: input, managedRoot: root))
        XCTAssertEqual(try DocumentRepository.sha256(bilingual), before)
    }

    func testCacheCleanupProtectsCurrentAndPendingReadingDrafts() throws {
        let library = root.appendingPathComponent("library")
        let repository = try DocumentRepository(root: library)
        var document = try repository.importPDF(pdf("source.pdf", pages: 1))
        let folder = document.originalURL.deletingLastPathComponent()
        func fixture(in parent: URL, _ name: String) throws -> URL {
            try FileManager.default.createDirectory(at: parent, withIntermediateDirectories: true)
            let file = parent.appendingPathComponent(name)
            try Data("test".utf8).write(to: file)
            return file
        }
        let results = folder.appendingPathComponent("results")
        let savedAttempt = UUID()
        let current = try fixture(in: results.appendingPathComponent(savedAttempt.uuidString), "reading.json")
        let savedImage = try fixture(in: current.deletingLastPathComponent(), "background-1.png")
        let redundant = try fixture(in: repository.attemptDirectory(document: document, attempt: savedAttempt)
            .appendingPathComponent("result-saved"), "reading.json")
        _ = try fixture(in: redundant.deletingLastPathComponent(), "background-1.png")
        let history = try fixture(in: results.appendingPathComponent(UUID().uuidString), "reading.json")
        let abandoned = try fixture(in: repository.attemptDirectory(document: document, attempt: UUID()), "temporary.json")
        let recoverable = try fixture(in: repository.attemptDirectory(document: document, attempt: UUID())
            .appendingPathComponent("result-saved"), "reading.json")
        let runtime = root.appendingPathComponent("shared/mineru/4.0.12")
        let model = try fixture(in: runtime.appendingPathComponent("home/models"), "layout.onnx")
        let download = try fixture(in: runtime.appendingPathComponent("uv-cache"), "package.whl")
        document.readingPath = current.path
        try repository.saveDocuments([document])

        let storage = CacheStorage(root: library, minerURuntime: runtime)
        let usage = try storage.usage()
        XCTAssertEqual(usage[.currentReadings]?.locations.count, 1)
        XCTAssertEqual(usage[.readingHistory]?.locations.count, 1)
        XCTAssertEqual(usage[.pendingReadings]?.locations.count, 1)
        XCTAssertGreaterThan(usage[.minerU]?.bytes ?? 0, 0)
        XCTAssertGreaterThan(usage[.minerUDownloads]?.bytes ?? 0, 0)
        XCTAssertThrowsError(try storage.clear(.currentReadings))

        document.status = .running
        try repository.saveDocuments([document])
        XCTAssertThrowsError(try storage.clear(.taskFiles))
        document.status = .interrupted
        try repository.saveDocuments([document])
        XCTAssertEqual(try storage.clear(.taskFiles).removed, 2)
        do {
            let lock = open(runtime.appendingPathComponent("install.lock").path, O_WRONLY | O_CREAT, S_IRUSR | S_IWUSR)
            XCTAssertGreaterThanOrEqual(lock, 0)
            defer { _ = close(lock) }
            XCTAssertEqual(flock(lock, LOCK_EX | LOCK_NB), 0)
            XCTAssertEqual(try storage.clear(.minerUDownloads).failed, 1)
            XCTAssertTrue(FileManager.default.fileExists(atPath: download.path))
        }
        XCTAssertEqual(try storage.clear(.minerUDownloads).removed, 1)
        for file in [current, history, recoverable, model, savedImage] {
            XCTAssertTrue(FileManager.default.fileExists(atPath: file.path))
        }
        for file in [abandoned, download, redundant] {
            XCTAssertFalse(FileManager.default.fileExists(atPath: file.path))
        }
    }

    func testVerifiedSHA256InvalidatesOnChangeAndGlossaryTrimRespectsLineBoundary() throws {
        let sample = root.appendingPathComponent("sample.bin")
        try Data("alpha".utf8).write(to: sample)
        let first = try DocumentRepository.verifiedSHA256(sample)
        XCTAssertEqual(first, try DocumentRepository.sha256(sample))
        XCTAssertEqual(try DocumentRepository.verifiedSHA256(sample), first)
        try Data("alpha-updated-longer".utf8).write(to: sample)
        let second = try DocumentRepository.verifiedSHA256(sample)
        XCTAssertNotEqual(second, first)
        XCTAssertEqual(second, try DocumentRepository.sha256(sample))

        var library = GlossaryLibrary()
        let g = try library.create(name: "Test", sourceLanguage: "en", targetLanguage: "zh")
        try library.update(g.id, name: "Test", text: "alpha\t阿尔法\nbeta\t贝塔\ngamma\t伽马", sourceLanguage: "en", targetLanguage: "zh")
        let trimmed = library.combinedText([g.id], limit: "alpha = 阿尔法\nbeta = 贝塔".unicodeScalars.count + 2)
        XCTAssertEqual(trimmed, "alpha = 阿尔法\nbeta = 贝塔")
    }

    func testUpdateReadingBlockPreservesEngineSchemaFieldsAndInlineMathTokens() throws {
        let library = root.appendingPathComponent("library-edit")
        let repository = try DocumentRepository(root: library)
        var document = try repository.importPDF(pdf("source.pdf", pages: 1))
        let resultsDir = document.originalURL.deletingLastPathComponent().appendingPathComponent("results/\(UUID().uuidString)", isDirectory: true)
        try FileManager.default.createDirectory(at: resultsDir, withIntermediateDirectories: true)
        let token = "[[PBM_deadbeef_0001]]"
        let rawArtifact: [String: Any] = [
            "schemaVersion": 1,
            "artifactType": "structured-reading",
            "sourceSHA256": document.inputSHA256,
            "pageCount": 1,
            "selectedPages": [1],
            "sourceLanguage": "en",
            "targetLanguage": "zh",
            "model": "gpt-6.3-astra",
            "parser": ["name": "MinerU", "version": "4.0.12", "tier": "basic"],
            "status": "partial",
            "pages": [[
                "pageNumber": 1,
                "width": 595.0,
                "height": 842.0,
                "status": "partial",
                "blocks": [
                    [
                        "id": "p00001-b00001",
                        "kind": "text",
                        "sourceText": "Value $x^2$",
                        "sourceTemplate": "Value \(token)",
                        "translatedText": "旧值 $x^2$",
                        "translatedTemplate": "旧值 \(token)",
                        "inlineMath": [["token": token, "latex": "x^2", "bbox": [10.0, 10.0, 30.0, 25.0]]],
                        "status": "translated",
                        "bbox": [10.0, 10.0, 200.0, 40.0]
                    ],
                    [
                        "id": "p00001-b00002",
                        "kind": "text",
                        "sourceText": "Failed paragraph",
                        "status": "source_fallback",
                        "error": "timeout",
                        "bbox": [10.0, 50.0, 200.0, 80.0]
                    ]
                ]
            ]]
        ]
        let readingURL = resultsDir.appendingPathComponent("reading.json")
        try JSONSerialization.data(withJSONObject: rawArtifact).write(to: readingURL)
        document.readingPath = readingURL.path
        try repository.saveDocuments([document])

        // Reject missing inlineMath marker.
        XCTAssertThrowsError(try repository.updateReadingBlock(document: document, blockID: "p00001-b00001", translatedText: "少了占位符"))

        // Valid inlineMath edit preserves engine fields (model, parser, inlineMath.latex).
        let (afterMath, readingMath) = try repository.updateReadingBlock(document: document, blockID: "p00001-b00001", translatedText: "新值 \(token)")
        XCTAssertEqual(readingMath.page(1)?.blocks[0].translatedText, "新值 $x^2$")
        XCTAssertEqual(readingMath.page(1)?.blocks[0].translatedTemplate, "新值 \(token)")
        XCTAssertEqual(readingMath.page(1)?.blocks[0].editedByUser, true)
        XCTAssertEqual(readingMath.retryableBlockIDs, ["p00001-b00002"])
        let persisted = try XCTUnwrap(JSONSerialization.jsonObject(with: Data(contentsOf: XCTUnwrap(afterMath.readingURL))) as? [String: Any])
        XCTAssertEqual(persisted["model"] as? String, "gpt-6.3-astra")
        XCTAssertNotNil(persisted["parser"])

        // Editing the fallback block transitions document status to completed.
        let (afterFallback, readingDone) = try repository.updateReadingBlock(document: afterMath, blockID: "p00001-b00002", translatedText: "已补齐译文")
        XCTAssertEqual(afterFallback.status, .completed)
        XCTAssertEqual(readingDone.retryableBlockIDs, [])
    }

    func testCacheStorageCachesMinerUVenvBytesWhenReadyAndInvalidatesOnChange() throws {
        CacheStorage.resetRuntimeBytesCache()
        defer { CacheStorage.resetRuntimeBytesCache() }
        let library = root.appendingPathComponent("library-cache")
        let repository = try DocumentRepository(root: library)
        try repository.saveDocuments([])
        let runtime = root.appendingPathComponent("shared/mineru/4.0.12")
        let venvFile = runtime.appendingPathComponent(".venv/lib/pkg.py")
        try FileManager.default.createDirectory(at: venvFile.deletingLastPathComponent(), withIntermediateDirectories: true)
        try Data(repeating: 65, count: 4096).write(to: venvFile)
        let ready = runtime.appendingPathComponent("ready.json")
        let setupLog = runtime.appendingPathComponent("setup.log")
        try Data("{\"ready\":true}".utf8).write(to: ready)
        try Data("ok".utf8).write(to: setupLog)

        let storage = CacheStorage(root: library, minerURuntime: runtime)
        let first = try storage.usage()[.minerU]?.bytes ?? 0
        XCTAssertGreaterThan(first, 0)
        let second = try storage.usage()[.minerU]?.bytes ?? 0
        XCTAssertEqual(second, first)

        let extra = runtime.appendingPathComponent(".venv/lib/extra.bin")
        try Data(repeating: 66, count: 16384).write(to: extra)
        try Data("updated-setup-log".utf8).write(to: setupLog)
        let refreshed = try storage.usage()[.minerU]?.bytes ?? 0
        XCTAssertGreaterThan(refreshed, first)
    }

    func testGlossaryCompilePrioritizesUserAndMatchedTermsAndCountsUnicodeScalars() throws {
        let builtInDir = root.appendingPathComponent("glossaries-builtin")
        try FileManager.default.createDirectory(at: builtInDir, withIntermediateDirectories: true)
        let indexJSON = #"{"version":1,"glossaries":[{"id":"tech","name":"内置","file":"tech.txt"}]}"#
        try Data(indexJSON.utf8).write(to: builtInDir.appendingPathComponent("index.json"))
        let builtInLines = (0..<40).map { "builtin_term_\($0) = 内置词\($0)" }.joined(separator: "\n")
        try Data(builtInLines.utf8).write(to: builtInDir.appendingPathComponent("tech.txt"))

        var library = try GlossaryLibrary.load(root: root, builtInDirectory: builtInDir)
        let userG = try library.create(name: "自定义", text: "builtin_term_0 = 用户覆盖0\nalpha_term = 阿尔法术语")
        let compiled = library.compile([GlossaryLibrary.builtInPrefix + "tech", userG.id],
                                       documentText: "We test alpha_term and builtin_term_0 here.",
                                       maxUnicodeScalars: 140, maxEntries: 5)
        XCTAssertTrue(compiled.text.contains("builtin_term_0 = 用户覆盖0"))
        XCTAssertTrue(compiled.text.contains("alpha_term = 阿尔法术语"))
        XCTAssertGreaterThan(compiled.droppedBuiltInEntries, 0)
        XCTAssertLessThanOrEqual(compiled.text.unicodeScalars.count, 140)
        XCTAssertNotNil(compiled.warningMessage)
    }

    func testPersistReadingLayoutUpgradeAndHardlinkDeduplicationAndDocumentSearch() async throws {
        let library = root.appendingPathComponent("library-wave3")
        let repository = try DocumentRepository(root: library)
        let added = try repository.importPDF(pdf("wave3.pdf", pages: 1))

        let attempt = UUID()
        let staging = try repository.attemptDirectory(document: added, attempt: attempt)
        let readingURL = staging.appendingPathComponent("reading.json")
        let rep = try XCTUnwrap(NSBitmapImageRep(bitmapDataPlanes: nil, pixelsWide: 256, pixelsHigh: 256,
                                                 bitsPerSample: 8, samplesPerPixel: 4, hasAlpha: true, isPlanar: false,
                                                 colorSpaceName: .deviceRGB, bytesPerRow: 0, bitsPerPixel: 0))
        if let pixels = rep.bitmapData {
            var state: UInt32 = 0x1234_5678
            let count = rep.bytesPerRow * rep.pixelsHigh
            for offset in 0..<count {
                state = state &* 1664525 &+ 1013904223
                pixels[offset] = UInt8((state >> 24) & 0xFF)
            }
        }
        let bgData = try XCTUnwrap(rep.representation(using: .png, properties: [:]))
        let bgURL = staging.appendingPathComponent("background-1.png")
        try bgData.write(to: bgURL)
        let bgSHA = try DocumentRepository.sha256(bgURL)
        let rawArtifact: [String: Any] = [
            "schemaVersion": 1,
            "artifactType": "structured-reading",
            "sourceSHA256": added.inputSHA256,
            "pageCount": 1,
            "selectedPages": [1],
            "sourceLanguage": "en",
            "targetLanguage": "zh",
            "status": "completed",
            "model": "gpt-6.3-astra",
            "parser": ["name": "MinerU", "version": "4.0.12"],
            "pages": [[
                "pageNumber": 1,
                "width": 612,
                "height": 792,
                "status": "completed",
                "backgroundSHA256": bgSHA,
                "backgroundBlocks": ["p00001-b00001"],
                "blocks": [[
                    "id": "p00001-b00001",
                    "kind": "text",
                    "sourceText": "Quantum mechanics introduction",
                    "translatedText": "量子力学导论与基础",
                    "status": "translated",
                    "bbox": [40, 40, 320, 80]
                ]]
            ]]
        ]
        try JSONSerialization.data(withJSONObject: rawArtifact).write(to: readingURL)
        let event = WorkerEvent(protocolVersion: 1, jobId: added.id.uuidString, attemptId: attempt.uuidString, sequence: 1,
                                type: "result", stage: nil, progress: 1, parseSeconds: nil, message: nil, engineVersion: nil,
                                artifactType: "structured-reading", readingPath: readingURL.path,
                                readingSHA256: try DocumentRepository.sha256(readingURL), outputPath: nil,
                                pageCount: 1, selectedPages: [1], batchPartial: false, rateLimitPaused: nil, retryAfterSeconds: nil, terms: nil,
                                retranslatedBlocks: nil, layoutRightEdges: nil, cellLayouts: nil)
        let committed = try repository.commitReading(result: event, document: added, attempt: attempt, staging: staging)
        try repository.saveDocuments([committed])

        let before = try StructuredReadingDocument.load(XCTUnwrap(committed.readingURL), for: committed)
        XCTAssertTrue(before.page(1)?.needsLayoutMeasurement == true)
        let initialSHA = try DocumentRepository.sha256(XCTUnwrap(committed.readingURL))
        try repository.persistReadingLayoutUpgrade(
            document: committed,
            expectedReadingPath: XCTUnwrap(committed.readingPath),
            expectedReadingSHA256: initialSHA,
            layoutRightEdges: ["1": ["p00001-b00001": 480.0]],
            cellLayouts: ["1": [:]]
        )
        // reading.json remains immutable (SHA unchanged); layout-cache.json sidecar hydrates layoutRightEdges.
        XCTAssertEqual(try DocumentRepository.sha256(XCTUnwrap(committed.readingURL)), initialSHA)
        let after = try StructuredReadingDocument.load(XCTUnwrap(committed.readingURL), for: committed)
        XCTAssertEqual(after.page(1)?.needsLayoutMeasurement, false)
        XCTAssertEqual(after.page(1)?.layoutRightEdges?["p00001-b00001"], 480.0)
        let rawAfter = try XCTUnwrap(JSONSerialization.jsonObject(with: Data(contentsOf: XCTUnwrap(committed.readingURL))) as? [String: Any])
        XCTAssertEqual(rawAfter["model"] as? String, "gpt-6.3-astra")

        // Background structured search finds Chinese translation off main thread and excludes source_fallback blocks.
        let (transHits, transBlocks) = try DocumentSearchIndex.searchStructured(reading: after, query: "量子力学")
        XCTAssertEqual(transHits.count, 1)
        XCTAssertEqual(transHits[0].source, SearchHit.Source.translation)
        XCTAssertEqual(transBlocks[1], ["p00001-b00001"])

        // PaperAssistantContextBuilder falls back to StructuredReadingDocument on blank/scanned PDF pages.
        let ctx = try PaperAssistantContextBuilder.prepare(document: committed, mode: .paper, currentPage: 1, selection: "", question: "Quantum")
        XCTAssertEqual(ctx.evidence.count, 1)
        XCTAssertTrue(ctx.evidence[0].text.contains("Quantum mechanics introduction"))

        // Hardlinked background across two historical result folders is deduplicated by (dev, ino).
        let (edited1, _) = try repository.updateReadingBlock(document: committed, blockID: "p00001-b00001", translatedText: "修改一")
        let (edited2, _) = try repository.updateReadingBlock(document: edited1, blockID: "p00001-b00001", translatedText: "修改二")
        try repository.saveDocuments([edited2])
        let historyUsage = try CacheStorage(root: library).usage()[.readingHistory]
        XCTAssertEqual(historyUsage?.locations.count, 2)
        // With hardlink dedup, 2 history dirs sharing the same >100 KiB PNG must not double-count the PNG.
        let singleFileAlloc = (try? URL(fileURLWithPath: bgURL.path).resourceValues(forKeys: [.totalFileAllocatedSizeKey]).totalFileAllocatedSize) ?? bgData.count
        XCTAssertGreaterThan(singleFileAlloc, 40_960)
        XCTAssertLessThan(historyUsage?.bytes ?? Int64.max, Int64(singleFileAlloc * 2))
    }

    func testTranslationBatchPlannerRespectsStrictCustomPageRanges() {
        let singleCustom = TranslationBatchPlanner.parsePageSelection("20", pageCount: 30)
        let singleBatches = TranslationBatchPlanner.planProgressiveBatches(targetPages: singleCustom, currentPage: 1, isLocal: false, concurrency: 2)
        XCTAssertEqual(singleBatches, [[20]])

        let largeCustom = TranslationBatchPlanner.parsePageSelection("101-150", pageCount: 200)
        let largeBatches = TranslationBatchPlanner.planProgressiveBatches(targetPages: largeCustom, currentPage: 1, isLocal: false, concurrency: 2)
        XCTAssertEqual(largeBatches.first, [101, 102, 103, 104, 105, 106])
        let flattened = largeBatches.flatMap { $0 }
        XCTAssertEqual(Set(flattened), Set(101...150))
        XCTAssertEqual(flattened.count, 50)
        XCTAssertTrue(largeBatches.allSatisfy { $0.count <= TranslationBatchPlanner.translationBatchLimit })
    }
}

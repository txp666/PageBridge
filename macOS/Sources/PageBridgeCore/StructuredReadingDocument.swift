import Foundation

/// The reading artifact stores translated text alongside its immutable source
/// identity.
public struct StructuredReadingDocument: Codable, Sendable, Equatable {
    public var schemaVersion: Int
    public var artifactType: String
    public var sourceSHA256: String
    public var pageCount: Int
    public var sourceLanguage: String
    public var targetLanguage: String
    public var translateTables: Bool?
    public var status: String
    public var selectedPages: [Int]
    public var pages: [StructuredReadingPage] {
        didSet { pageIndex = Self.buildPageIndex(pages) }
    }
    private var pageIndex: [Int: Int] = [:]

    private enum CodingKeys: String, CodingKey {
        case schemaVersion, artifactType, sourceSHA256, pageCount, sourceLanguage, targetLanguage, translateTables, status, selectedPages, pages
    }

    public init(schemaVersion: Int, artifactType: String, sourceSHA256: String, pageCount: Int,
                sourceLanguage: String, targetLanguage: String, translateTables: Bool? = nil,
                status: String, selectedPages: [Int], pages: [StructuredReadingPage]) {
        self.schemaVersion = schemaVersion; self.artifactType = artifactType
        self.sourceSHA256 = sourceSHA256; self.pageCount = pageCount
        self.sourceLanguage = sourceLanguage; self.targetLanguage = targetLanguage
        self.translateTables = translateTables; self.status = status
        self.selectedPages = selectedPages; self.pages = pages
        self.pageIndex = Self.buildPageIndex(pages)
    }

    public init(from decoder: Decoder) throws {
        let values = try decoder.container(keyedBy: CodingKeys.self)
        schemaVersion = try values.decode(Int.self, forKey: .schemaVersion)
        artifactType = try values.decode(String.self, forKey: .artifactType)
        sourceSHA256 = try values.decode(String.self, forKey: .sourceSHA256)
        pageCount = try values.decode(Int.self, forKey: .pageCount)
        sourceLanguage = try values.decode(String.self, forKey: .sourceLanguage)
        targetLanguage = try values.decode(String.self, forKey: .targetLanguage)
        translateTables = try values.decodeIfPresent(Bool.self, forKey: .translateTables)
        status = try values.decode(String.self, forKey: .status)
        selectedPages = try values.decode([Int].self, forKey: .selectedPages)
        pages = try values.decode([StructuredReadingPage].self, forKey: .pages)
        pageIndex = Self.buildPageIndex(pages)
    }

    public static func == (lhs: Self, rhs: Self) -> Bool {
        lhs.schemaVersion == rhs.schemaVersion && lhs.artifactType == rhs.artifactType &&
        lhs.sourceSHA256 == rhs.sourceSHA256 && lhs.pageCount == rhs.pageCount &&
        lhs.sourceLanguage == rhs.sourceLanguage && lhs.targetLanguage == rhs.targetLanguage &&
        lhs.translateTables == rhs.translateTables && lhs.status == rhs.status &&
        lhs.selectedPages == rhs.selectedPages && lhs.pages == rhs.pages
    }

    private static func buildPageIndex(_ pages: [StructuredReadingPage]) -> [Int: Int] {
        var index: [Int: Int] = [:]
        index.reserveCapacity(pages.count)
        for (offset, page) in pages.enumerated() where index[page.pageNumber] == nil {
            index[page.pageNumber] = offset
        }
        return index
    }

    public var failedBlockCount: Int { pages.flatMap(\.blocks).filter { $0.status == "source_fallback" }.count }
    public var failedPageCount: Int { pages.filter { $0.status == "source_fallback" }.count }
    public var isPartial: Bool { status == "partial" || failedBlockCount > 0 || failedPageCount > 0 }
    /// Zero-based page indices whose parsing failed and can be re-extracted.
    public var retryablePageIndices: [Int] {
        pages.filter(\.isParseFailed).map { $0.pageNumber - 1 }
    }
    public var retryableBlockIDs: [String] {
        var hardFailed: [String] = []
        var returnedSource: [String] = []
        for page in pages where !page.isParseFailed {
            for block in page.blocks where block.editedByUser != true {
                if block.status == "source_fallback" {
                    hardFailed.append(block.id)
                } else if block.returnedSourceText {
                    returnedSource.append(block.id)
                }
            }
        }
        return hardFailed + returnedSource
    }
    public func page(_ number: Int) -> StructuredReadingPage? {
        guard let index = pageIndex[number], index < pages.count else { return nil }
        return pages[index]
    }

    private struct LayoutSidecarCache: Codable {
        let schemaVersion: Int
        let readingSHA256: String
        let layoutRightEdges: [String: [String: Double]]
        let cellLayouts: [String: [String: StructuredReadingCellLayout]]?
    }

    public static func load(_ url: URL, for document: DocumentRecord) throws -> Self {
        let info = try url.resourceValues(forKeys: [.isRegularFileKey, .isSymbolicLinkKey, .fileSizeKey])
        guard info.isRegularFile == true, info.isSymbolicLink != true,
              let size = info.fileSize, size > 0 else {
            throw BridgeError.message("对照阅读文件不可用。")
        }
        guard size <= 64 * 1024 * 1024 else {
            throw BridgeError.message("阅读稿 JSON 超过 64 MiB 上限。")
        }
        let rawData = try Data(contentsOf: url)
        var reading = try JSONDecoder().decode(Self.self, from: rawData)
        try reading.validate(for: document)
        if try DocumentRepository.verifiedSHA256(document.originalURL) != document.inputSHA256 {
            throw BridgeError.message("原 PDF 已发生变化，无法关联这份阅读稿。")
        }
        if reading.pages.contains(where: \.needsLayoutMeasurement) {
            let sidecarURL = url.deletingLastPathComponent().appendingPathComponent("layout-cache.json")
            if let sidecarData = try? Data(contentsOf: sidecarURL),
               let sidecar = try? JSONDecoder().decode(LayoutSidecarCache.self, from: sidecarData),
               sidecar.schemaVersion == 1,
               let actualSHA = try? DocumentRepository.sha256(url),
               sidecar.readingSHA256 == actualSHA {
                var hydrated = reading.pages
                var changed = false
                for index in hydrated.indices {
                    let key = String(hydrated[index].pageNumber)
                    if let edges = sidecar.layoutRightEdges[key] {
                        let allowedBlocks = Set(hydrated[index].backgroundBlocks ?? [])
                        let validEdges = edges.filter { allowedBlocks.contains($0.key) && $0.value.isFinite && $0.value > 0 && $0.value <= hydrated[index].width }
                        hydrated[index].layoutRightEdges = validEdges
                        let allowedCells = Set(hydrated[index].blocks.filter { $0.sourceType == "table_cell" }.map(\.id)).intersection(allowedBlocks)
                        let measuredCells = (sidecar.cellLayouts?[key] ?? [:]).filter {
                            allowedCells.contains($0.key) && $0.value.left >= 0 && $0.value.left < $0.value.right && $0.value.right <= hydrated[index].width
                        }
                        hydrated[index].cellLayouts = measuredCells
                        changed = true
                    }
                }
                if changed {
                    reading.pages = hydrated
                }
            }
        }
        return reading
    }

    /// Runtime integrity only: no language, formula or content-quality gates.
    public func validate(for document: DocumentRecord) throws {
        guard schemaVersion == 1, artifactType == "structured-reading",
              sourceSHA256 == document.inputSHA256, pageCount == document.pageCount,
              ["completed", "partial"].contains(status), !selectedPages.isEmpty,
              Set(selectedPages).count == selectedPages.count,
              selectedPages.allSatisfy({ (1...pageCount).contains($0) }),
              Set(pages.map(\.pageNumber)) == Set(selectedPages), pages.count == selectedPages.count else {
            throw BridgeError.message("阅读稿与原 PDF 或所选页码不匹配。")
        }
        var identifiers = Set<String>()
        for page in pages {
            guard page.width.isFinite, page.height.isFinite, page.width > 0, page.height > 0 else {
                throw BridgeError.message("阅读稿页面尺寸无效。")
            }
            guard page.decorationsCoordinateSpace == nil || page.decorationsCoordinateSpace == "page" else {
                throw BridgeError.message("阅读稿的原页坐标无效。")
            }
            let hasBackground = page.backgroundImage != nil || page.backgroundSHA256 != nil
            if hasBackground {
                let validBackground: Bool
                if let digest = page.backgroundSHA256 {
                    validBackground = page.backgroundImage == nil
                        && digest.range(of: "^[a-f0-9]{64}$", options: .regularExpression) != nil
                } else {
                    validBackground = page.backgroundImage.flatMap(StructuredReadingBackground.pngData) != nil
                }
                let allowed = Set(page.blocks.filter {
                    ["text", "heading", "list"].contains($0.kind) && $0.status == "translated"
                }.map(\.id))
                guard validBackground,
                      let blocks = page.backgroundBlocks,
                      Set(blocks).count == blocks.count, Set(blocks).isSubset(of: allowed) else {
                    throw BridgeError.message("阅读稿的原页背景无效。")
                }
            } else if page.backgroundBlocks?.isEmpty == false {
                throw BridgeError.message("阅读稿缺少原页背景。")
            }
            if let edges = page.layoutRightEdges {
                guard Set(edges.keys).isSubset(of: Set(page.backgroundBlocks ?? [])),
                      edges.values.allSatisfy({ $0.isFinite && $0 > 0 && $0 <= page.width }) else {
                    throw BridgeError.message("阅读稿的译文行宽无效。")
                }
            }
            if let bottoms = page.layoutBottomEdges {
                guard Set(bottoms.keys).isSubset(of: Set(page.backgroundBlocks ?? [])),
                      bottoms.values.allSatisfy({ $0.isFinite && $0 > 0 && $0 <= page.height }) else {
                    throw BridgeError.message("阅读稿的译文行高范围无效。")
                }
            }
            if let cells = page.cellLayouts {
                let allowed = Set(page.blocks.filter { $0.sourceType == "table_cell" }.map(\.id))
                    .intersection(page.backgroundBlocks ?? [])
                guard Set(cells.keys).isSubset(of: allowed), cells.values.allSatisfy({
                    $0.left >= 0 && $0.left < $0.right && $0.right <= page.width
                }) else { throw BridgeError.message("阅读稿的表格排版范围无效。") }
            }
            if let filled = page.backgroundFillBlocks {
                let colors = Set(page.blocks.filter { $0.backgroundColor != nil }.map(\.id))
                guard hasBackground, Set(filled).count == filled.count,
                      Set(filled).isSubset(of: Set(page.backgroundBlocks ?? [])), Set(filled).isSubset(of: colors) else {
                    throw BridgeError.message("阅读稿的图像文字背景无效。")
                }
            }
            for path in page.decorations ?? [] {
                guard path.kind == nil || path.kind == "stroke" || path.kind == "fill_boundary" else {
                    throw BridgeError.message("阅读稿的原页边缘类型无效。")
                }
                guard path.width.isFinite, path.width >= 0,
                      path.dash.allSatisfy({ $0.isFinite && $0 >= 0 }), path.dashPhase.isFinite,
                      (0...2).contains(path.lineCap), (0...2).contains(path.lineJoin),
                      path.color.count == 3, path.color.allSatisfy({ $0.isFinite && (0...255).contains($0) }),
                      path.opacity.isFinite, (0...1).contains(path.opacity),
                      path.commands.allSatisfy({ command in
                          ["M": 2, "L": 2, "C": 6, "Z": 0][command.op] == command.points.count
                              && command.points.allSatisfy(\.isFinite)
                      }) else { throw BridgeError.message("阅读稿的原页描边数据无效。") }
            }
            for block in page.blocks {
                guard !block.id.isEmpty, identifiers.insert(block.id).inserted,
                      ["translated", "source_fallback", "preserved"].contains(block.status) else {
                    throw BridgeError.message("阅读稿的段落标识或状态无效。")
                }
                if block.status == "translated", block.translatedText?.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty != false {
                    throw BridgeError.message("阅读稿中的已译段落没有译文。")
                }
                if let box = block.bbox {
                    guard box.count == 4, box.allSatisfy(\.isFinite), box[2] > box[0], box[3] > box[1] else {
                        throw BridgeError.message("阅读稿的原文区域坐标无效。")
                    }
                }
                for color in [block.backgroundColor, block.foregroundColor].compactMap({ $0 }) {
                    guard color.count == 3, color.allSatisfy({ $0.isFinite && (0...255).contains($0) }) else {
                        throw BridgeError.message("阅读稿的文字背景颜色无效。")
                    }
                }
                var tokens = Set<String>()
                for formula in block.inlineMath ?? [] {
                    guard !formula.token.isEmpty, tokens.insert(formula.token).inserted,
                          formula.bbox.count == 4, formula.bbox.allSatisfy(\.isFinite),
                          0 <= formula.bbox[0], formula.bbox[0] < formula.bbox[2], formula.bbox[2] <= page.width + 1,
                          0 <= formula.bbox[1], formula.bbox[1] < formula.bbox[3], formula.bbox[3] <= page.height + 1
                    else { throw BridgeError.message("阅读稿的行内公式区域无效。") }
                }
            }
        }
    }
}

public struct StructuredReadingPage: Codable, Sendable, Equatable, Identifiable {
    public var pageNumber: Int
    public var width: Double
    public var height: Double
    public var blocks: [StructuredReadingBlock]
    public var status: String?
    public var error: String?
    public var parseFailed: Bool?
    public var isParseFailed: Bool {
        if let parseFailed { return parseFailed }
        let msg = error ?? ""
        return status == "source_fallback" && (msg.contains("解析未完成") || msg.contains("解析失败"))
    }
    public var decorations: [StructuredReadingDecoration]?
    public var decorationsCoordinateSpace: String?
    public var backgroundImage: String?
    public var backgroundSHA256: String?
    public var backgroundBlocks: [String]?
    public var layoutRightEdges: [String: Double]?
    public var layoutBottomEdges: [String: Double]?
    public var cellLayouts: [String: StructuredReadingCellLayout]?
    public var backgroundFillBlocks: [String]?
    public var id: Int { pageNumber }
    public var needsLayoutMeasurement: Bool {
        backgroundBlocks?.isEmpty == false && (layoutRightEdges == nil
            || (cellLayouts == nil && blocks.contains { $0.sourceType == "table_cell" }))
    }
}

public struct StructuredReadingCellLayout: Codable, Sendable, Equatable {
    public enum Alignment: String, Codable, Sendable { case left, center, right }
    public var left: Double
    public var right: Double
    public var alignment: Alignment
}

public struct StructuredReadingBlock: Codable, Sendable, Equatable, Identifiable {
    public var id: String
    public var kind: String
    public var sourceType: String?
    public var sourceText: String
    public var translatedText: String?
    public var status: String
    public var bbox: [Double]?
    public var error: String?
    public var backgroundColor: [Double]?
    public var foregroundColor: [Double]?
    public var sourceTemplate: String?
    public var translatedTemplate: String?
    public var inlineMath: [StructuredReadingInlineMath]?
    public var firstLineIndent: Double?
    public var sourceBold: Bool?
    public var model: String?
    public var editedByUser: Bool?
    public var returnedSourceText: Bool {
        if status == "preserved" { return model != nil }
        return status == "translated" && translatedText?.trimmingCharacters(in: .whitespacesAndNewlines)
            == sourceText.trimmingCharacters(in: .whitespacesAndNewlines)
    }
    public var canRetry: Bool { status == "source_fallback" || returnedSourceText }
    public var canRetranslate: Bool {
        !isSourceRegion && !sourceText.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
    }
    public var isSourceRegion: Bool { ["table", "formula", "figure", "code"].contains(kind) }
    public var displayText: String { status == "translated" ? (translatedText ?? sourceText) : sourceText }
    /// Font size from the region's area and character count, for text without a text layer
    /// (scans); within ±25% of the real size on the demo pages.
    public var estimatedFontSize: CGFloat? {
        let count = sourceText.trimmingCharacters(in: .whitespacesAndNewlines).count
        guard ["text", "heading", "list"].contains(kind), count >= 3, let bbox, bbox.count == 4 else { return nil }
        let width = bbox[2] - bbox[0], height = bbox[3] - bbox[1]
        guard width > 0, height > 0 else { return nil }
        return CGFloat(min(height / 1.2, (width * height / (Double(count) * 0.6)).squareRoot()))
    }
}

public struct StructuredReadingInlineMath: Codable, Sendable, Equatable {
    public var token: String
    public var bbox: [Double]
    public var latex: String?
    public init(token: String, bbox: [Double], latex: String? = nil) {
        self.token = token
        self.bbox = bbox
        self.latex = latex
    }
}

public struct StructuredReadingDecoration: Codable, Sendable, Equatable {
    public var commands: [StructuredReadingPathCommand]
    public var width: Double
    public var dash: [Double]
    public var dashPhase: Double
    public var lineCap: Int
    public var lineJoin: Int
    public var color: [Double]
    public var opacity: Double
    public var kind: String?
}

public struct StructuredReadingPathCommand: Codable, Sendable, Equatable {
    public var op: String
    public var points: [Double]
}

extension DocumentRepository {
    public func commitReading(result: WorkerEvent, document: DocumentRecord, attempt: UUID, staging: URL) throws -> DocumentRecord {
        let fm = FileManager.default
        let documentFolder = document.originalURL.deletingLastPathComponent().standardizedFileURL
        let folder = documentFolder.resolvingSymlinksInPath()
        let managed = root.resolvingSymlinksInPath().standardizedFileURL.appendingPathComponent("documents", isDirectory: true)
        let expected = documentFolder.appendingPathComponent("attempts/\(attempt.uuidString)").standardizedFileURL
        let canonicalStaging = folder.appendingPathComponent("attempts/\(attempt.uuidString)").standardizedFileURL
        let staged = staging.standardizedFileURL
        guard result.artifactType == "structured-reading", result.jobId == document.id.uuidString,
              result.attemptId == attempt.uuidString, let path = result.readingPath,
              folder.path.hasPrefix(managed.path + "/"), staged.path == expected.path,
              staged.resolvingSymlinksInPath().path == canonicalStaging.path else {
            throw BridgeError.message("阅读稿的任务身份或提交目录不匹配。")
        }
        let source = URL(fileURLWithPath: path).standardizedFileURL
        guard source.resolvingSymlinksInPath().path.hasPrefix(canonicalStaging.path + "/") else {
            throw BridgeError.message("阅读稿输出路径超出任务目录。")
        }
        let reading = try StructuredReadingDocument.load(source, for: document)
        if let selectedPages = result.selectedPages, selectedPages != reading.selectedPages {
            throw BridgeError.message("本批翻译返回的页码与阅读稿不匹配。")
        }
        let digest = try Self.sha256(source)
        guard result.readingSHA256 == digest else { throw BridgeError.message("阅读稿输出校验失败。") }
        let results = folder.appendingPathComponent("results", isDirectory: true)
        guard results.resolvingSymlinksInPath().standardizedFileURL.path == folder.appendingPathComponent("results").path else {
            throw BridgeError.message("阅读稿保存目录不可用。")
        }
        try fm.createDirectory(at: results, withIntermediateDirectories: true)
        let commit = staging.appendingPathComponent("commit-reading", isDirectory: true)
        try fm.createDirectory(at: commit, withIntermediateDirectories: false)
        defer { try? fm.removeItem(at: commit) }
        let copied = commit.appendingPathComponent("reading.json")
        try fm.copyItem(at: source, to: copied)
        for page in reading.pages {
            guard let digest = page.backgroundSHA256 else { continue }
            let sourceBG = StructuredReadingBackground.fileURL(for: page.pageNumber, nextTo: source)
            let data = try StructuredReadingBackground.fileData(for: page.pageNumber, nextTo: source, digest: digest)
            let targetBG = StructuredReadingBackground.fileURL(for: page.pageNumber, nextTo: copied)
            do { try fm.linkItem(at: sourceBG, to: targetBG) }
            catch { try data.write(to: targetBG) }
        }
        guard try Self.sha256(copied) == digest,
              try Self.sha256(document.originalURL) == document.inputSHA256 else {
            throw BridgeError.message("保存过程中原文或阅读稿发生变化，未提交结果。")
        }
        struct Manifest: Encodable {
            let documentID: UUID
            let attemptID: UUID
            let sourceSHA256: String
            let readingSHA256: String
            let selectedPages: [Int]
            let createdAt: Date
        }
        let manifest = Manifest(documentID: document.id, attemptID: attempt, sourceSHA256: document.inputSHA256,
                                readingSHA256: digest, selectedPages: reading.selectedPages, createdAt: Date())
        try JSONEncoder().encode(manifest).write(to: commit.appendingPathComponent("manifest.json"), options: .atomic)
        let destination = results.appendingPathComponent(attempt.uuidString, isDirectory: true)
        try fm.moveItem(at: commit, to: destination)
        var updated = document
        updated.readingPath = destination.appendingPathComponent("reading.json").path
        updated.sourceLanguage = reading.sourceLanguage; updated.targetLanguage = reading.targetLanguage
        updated.translateTables = reading.translateTables ?? true
        updated.status = reading.isPartial ? .partial : .completed
        updated.lastError = nil; updated.attemptID = attempt
        return updated
    }

    /// Manually edits a single translated block in place without invoking the worker,
    /// preserving all engine-owned JSON fields and hardlinking unchanged page backgrounds.
    public func updateReadingBlock(document: DocumentRecord, blockID: String, translatedText: String) throws -> (DocumentRecord, StructuredReadingDocument) {
        let fm = FileManager.default
        let trimmed = translatedText.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty, trimmed.count <= 100_000 else {
            throw BridgeError.message("译文不能为空，且不能超过 100,000 字符。")
        }
        guard let currentReadingURL = document.readingURL?.standardizedFileURL else {
            throw BridgeError.message("尚未生成对照阅读稿。")
        }
        let documentFolder = document.originalURL.deletingLastPathComponent().standardizedFileURL
        let folder = documentFolder.resolvingSymlinksInPath()
        let managed = root.resolvingSymlinksInPath().standardizedFileURL.appendingPathComponent("documents", isDirectory: true)
        let results = folder.appendingPathComponent("results", isDirectory: true)
        guard folder.path.hasPrefix(managed.path + "/"),
              currentReadingURL.resolvingSymlinksInPath().path.hasPrefix(results.path + "/") else {
            throw BridgeError.message("阅读稿保存目录不可用。")
        }
        guard try Self.verifiedSHA256(document.originalURL) == document.inputSHA256 else {
            throw BridgeError.message("原 PDF 已发生变化，无法保存译文修改。")
        }
        let rawData = try Data(contentsOf: currentReadingURL)
        guard var artifact = try JSONSerialization.jsonObject(with: rawData) as? [String: Any],
              var pages = artifact["pages"] as? [[String: Any]] else {
            throw BridgeError.message("对照阅读文件无效。")
        }
        var found = false
        for pageIndex in pages.indices {
            guard var blocks = pages[pageIndex]["blocks"] as? [[String: Any]] else { continue }
            for blockIndex in blocks.indices {
                guard blocks[blockIndex]["id"] as? String == blockID else { continue }
                let kind = blocks[blockIndex]["kind"] as? String ?? ""
                guard !["formula", "figure", "code"].contains(kind) else {
                    throw BridgeError.message("此类原页区域不支持直接修改译文。")
                }
                if let formulas = blocks[blockIndex]["inlineMath"] as? [[String: Any]], !formulas.isEmpty {
                    let sourceTemplate = (blocks[blockIndex]["sourceTemplate"] as? String) ?? ""
                    let markerPattern = try NSRegularExpression(pattern: #"\[\[PBM_.*?(?:\]\]|$)"#, options: [.anchorsMatchLines])
                    func markers(_ text: String) -> [String] {
                        let ns = text as NSString
                        return markerPattern.matches(in: text, range: NSRange(location: 0, length: ns.length))
                            .map { ns.substring(with: $0.range) }.sorted()
                    }
                    guard markers(trimmed) == markers(sourceTemplate) else {
                        throw BridgeError.message("请保留原有的行内公式占位符（[[PBM_...]]）不变。")
                    }
                    blocks[blockIndex]["translatedTemplate"] = trimmed
                    var readable = trimmed
                    for formula in formulas {
                        if let token = formula["token"] as? String, let latex = formula["latex"] as? String {
                            readable = readable.replacingOccurrences(of: token, with: "$" + latex + "$")
                        }
                    }
                    blocks[blockIndex]["translatedText"] = readable
                } else {
                    blocks[blockIndex]["translatedText"] = trimmed
                    blocks[blockIndex].removeValue(forKey: "translatedTemplate")
                }
                blocks[blockIndex]["status"] = "translated"
                blocks[blockIndex]["editedByUser"] = true
                blocks[blockIndex].removeValue(forKey: "error")
                pages[pageIndex]["blocks"] = blocks
                if !blocks.isEmpty {
                    let pageHasFallback = blocks.contains { ($0["status"] as? String) == "source_fallback" }
                    pages[pageIndex]["status"] = pageHasFallback ? "partial" : "completed"
                }
                found = true
                break
            }
            if found { break }
        }
        guard found else { throw BridgeError.message("未找到需要编辑的译文段落。") }
        let allBlocks = pages.flatMap { ($0["blocks"] as? [[String: Any]]) ?? [] }
        let translatedCount = allBlocks.filter { ($0["status"] as? String) == "translated" }.count
        let failedCount = allBlocks.filter { ($0["status"] as? String) == "source_fallback" }.count
        let preservedCount = allBlocks.filter { ($0["status"] as? String) == "preserved" }.count
        let failedPageCount = pages.filter { ($0["status"] as? String) == "source_fallback" }.count
        artifact["pages"] = pages
        artifact["status"] = (failedCount > 0 || failedPageCount > 0) ? "partial" : "completed"
        artifact["translatedBlocks"] = translatedCount
        artifact["failedBlocks"] = failedCount
        artifact["preservedBlocks"] = preservedCount
        artifact["failedPages"] = failedPageCount
        artifact["updatedAt"] = ISO8601DateFormatter().string(from: Date())

        try fm.createDirectory(at: results, withIntermediateDirectories: true)
        let attempt = UUID()
        let stage = results.appendingPathComponent(".edit-\(attempt.uuidString)", isDirectory: true)
        try fm.createDirectory(at: stage, withIntermediateDirectories: false)
        defer { try? fm.removeItem(at: stage) }
        let stagedReading = stage.appendingPathComponent("reading.json")
        let encoded = try JSONSerialization.data(withJSONObject: artifact, options: [.sortedKeys])
        try encoded.write(to: stagedReading, options: .atomic)
        let previousDir = currentReadingURL.deletingLastPathComponent()
        for page in pages {
            guard let pageNumber = page["pageNumber"] as? Int, page["backgroundSHA256"] is String else { continue }
            let srcBG = previousDir.appendingPathComponent("background-\(pageNumber).png")
            let dstBG = stage.appendingPathComponent("background-\(pageNumber).png")
            do { try fm.linkItem(at: srcBG, to: dstBG) }
            catch { try fm.copyItem(at: srcBG, to: dstBG) }
        }
        let validated = try StructuredReadingDocument.load(stagedReading, for: document)
        let digest = try Self.sha256(stagedReading)
        struct EditManifest: Encodable {
            let documentID: UUID
            let attemptID: UUID
            let sourceSHA256: String
            let readingSHA256: String
            let selectedPages: [Int]
            let createdAt: Date
        }
        let manifest = EditManifest(documentID: document.id, attemptID: attempt, sourceSHA256: document.inputSHA256,
                                    readingSHA256: digest, selectedPages: validated.selectedPages, createdAt: Date())
        try JSONEncoder().encode(manifest).write(to: stage.appendingPathComponent("manifest.json"), options: .atomic)
        let destination = results.appendingPathComponent(attempt.uuidString, isDirectory: true)
        try fm.moveItem(at: stage, to: destination)
        var updated = document
        updated.readingPath = destination.appendingPathComponent("reading.json").path
        updated.status = validated.isPartial ? .partial : .completed
        updated.lastError = nil
        updated.attemptID = attempt
        return (updated, validated)
    }

    /// Atomically writes measured `layoutRightEdges` and `cellLayouts` into an immutable
    /// sidecar `layout-cache.json` inside `results/<attempt>/`, leaving `reading.json` and
    /// `manifest.json` untouched so concurrent reads and SHA checks never race.
    public func persistReadingLayoutUpgrade(
        document: DocumentRecord,
        expectedReadingPath: String,
        expectedReadingSHA256: String,
        layoutRightEdges: [String: [String: Double]],
        cellLayouts: [String: [String: StructuredReadingCellLayout]]?
    ) throws {
        guard !layoutRightEdges.isEmpty || !(cellLayouts?.isEmpty ?? true) else { return }
        guard document.readingPath == expectedReadingPath,
              let readingURL = document.readingURL?.standardizedFileURL else { return }
        let folder = document.originalURL.deletingLastPathComponent().resolvingSymlinksInPath().standardizedFileURL
        let managed = root.resolvingSymlinksInPath().standardizedFileURL.appendingPathComponent("documents", isDirectory: true)
        let results = folder.appendingPathComponent("results", isDirectory: true)
        let resolvedReading = readingURL.resolvingSymlinksInPath().standardizedFileURL
        guard folder.path.hasPrefix(managed.path + "/"),
              resolvedReading.path.hasPrefix(results.path + "/") else { return }
        guard try Self.verifiedSHA256(document.originalURL) == document.inputSHA256,
              try Self.sha256(resolvedReading) == expectedReadingSHA256 else { return }
        struct LayoutSidecarPayload: Encodable {
            let schemaVersion: Int
            let readingSHA256: String
            let layoutRightEdges: [String: [String: Double]]
            let cellLayouts: [String: [String: StructuredReadingCellLayout]]?
        }
        let dir = resolvedReading.deletingLastPathComponent()
        let sidecarURL = dir.appendingPathComponent("layout-cache.json")
        let tempURL = dir.appendingPathComponent(".layout-cache-\(UUID().uuidString).json")
        defer { try? FileManager.default.removeItem(at: tempURL) }
        let encoder = JSONEncoder()
        encoder.outputFormatting = [.sortedKeys]
        let encoded = try encoder.encode(LayoutSidecarPayload(
            schemaVersion: 1,
            readingSHA256: expectedReadingSHA256,
            layoutRightEdges: layoutRightEdges,
            cellLayouts: cellLayouts
        ))
        try encoded.write(to: tempURL, options: .atomic)
        guard Darwin.rename(tempURL.path, sidecarURL.path) == 0 else {
            throw BridgeError.message("无法保存阅读稿排版缓存。")
        }
    }
}

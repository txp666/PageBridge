import Foundation

public enum DocumentStatus: String, Codable, Sendable {
    case ready, running, cancelling, completed, partial, failed, cancelled, interrupted
    public var title: String {
        switch self {
        case .ready: "待翻译"
        case .running: "翻译中"
        case .cancelling: "正在取消"
        case .completed: "已完成"
        case .partial: "部分完成"
        case .failed: "失败"
        case .cancelled: "已取消"
        case .interrupted: "已中断"
        }
    }
}

public struct DocumentRecord: Identifiable, Codable, Sendable, Equatable {
    public var id: UUID
    public var name: String
    public var importedAt: Date
    public var pageCount: Int
    public var status: DocumentStatus
    public var inputPath: String
    public var readingPath: String?
    public var sourceLanguage: String
    public var targetLanguage: String
    public var translateTables: Bool?
    public var lastError: String?
    public var attemptID: UUID?
    public var inputSHA256: String
    /// The glossaries chosen for the current reading draft; its retries and appended pages use them again.
    public var glossaryIDs: [String]?

    public init(id: UUID = UUID(), name: String, pageCount: Int, inputPath: String, inputSHA256: String) {
        self.id = id; self.name = name; self.pageCount = pageCount
        self.inputPath = inputPath; self.inputSHA256 = inputSHA256
        self.importedAt = Date(); self.status = .ready
        self.sourceLanguage = "en"; self.targetLanguage = "zh"
    }
    public var readingURL: URL? { readingPath.map(URL.init(fileURLWithPath:)) }
    public var hasTranslation: Bool { readingPath != nil }
    /// A 0.5.x 重排 PDF result is no longer shown, so such a document reads as untranslated.
    public var statusTitle: String {
        (status == .completed || status == .partial) && readingPath == nil ? DocumentStatus.ready.title : status.title
    }
    public var originalURL: URL { URL(fileURLWithPath: inputPath) }
}

public enum ReadingMode: String, CaseIterable, Identifiable, Sendable {
    case original, dual, translated
    public var id: String { rawValue }
    public var title: String { switch self { case .original: "原文"; case .dual: "对照"; case .translated: "译文" } }
}

public enum ExportKind: String, CaseIterable, Identifiable, Sendable {
    case original
    case translated
    case bilingualSideBySide = "bilingual_side_by_side"
    case bilingual
    case markdownBilingual = "markdown_bilingual"
    case markdownTranslated = "markdown_translated"

    public var id: String { rawValue }
    public var isMarkdown: Bool { self == .markdownBilingual || self == .markdownTranslated }
    public var fileExtension: String { isMarkdown ? "md" : "pdf" }
    public var filenameSuffix: String {
        switch self {
        case .original: "原文"
        case .translated: "译文"
        case .bilingualSideBySide: "并排双语"
        case .bilingual: "交错双语"
        case .markdownBilingual: "双语"
        case .markdownTranslated: "译文"
        }
    }
    public var title: String {
        switch self {
        case .original: "原文 PDF"
        case .translated: "译文 PDF"
        case .bilingualSideBySide: "并排双语 PDF"
        case .bilingual: "交错双语 PDF"
        case .markdownBilingual: "双语 Markdown（含笔记）"
        case .markdownTranslated: "译文 Markdown"
        }
    }
}

public enum DocumentSearchScope: String, CaseIterable, Identifiable, Sendable {
    case all, original, translation
    public var id: String { rawValue }
    public var title: String {
        switch self {
        case .all: "全部"
        case .original: "原文"
        case .translation: "译文"
        }
    }
}

public struct SearchHit: Identifiable, Sendable, Equatable {
    public enum Source: String, Sendable, Equatable { case original, translation }
    public var id: String { "\(source.rawValue)-\(page)-\(firstBlockID ?? String(firstRangeLocation ?? 0))" }
    public var page: Int
    public var text: String
    public var source: Source
    public var matchCount: Int
    public var firstRangeLocation: Int?
    public var firstRangeLength: Int?
    public var firstBlockID: String?
    public var firstBBox: [Double]?
    public init(page: Int, text: String, source: Source = .original, matchCount: Int = 1,
                firstRange: NSRange? = nil, firstBlockID: String? = nil, firstBBox: [Double]? = nil) {
        self.page = page; self.text = text; self.source = source; self.matchCount = matchCount
        self.firstRangeLocation = firstRange?.location
        self.firstRangeLength = firstRange?.length
        self.firstBlockID = firstBlockID
        self.firstBBox = firstBBox
    }
    public var firstRange: NSRange? {
        guard let loc = firstRangeLocation, let len = firstRangeLength else { return nil }
        return NSRange(location: loc, length: len)
    }
}

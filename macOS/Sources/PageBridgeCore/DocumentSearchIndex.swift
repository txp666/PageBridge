import Darwin
import Foundation
import PDFKit

/// Background, cancellation-aware document text index shared across searches.
/// Never touches a main-thread PDFView's PDFDocument; keeps its own isolated PDF text cache.
public actor DocumentSearchIndex {
    private struct FileStatKey: Equatable {
        let path: String
        let inputSHA256: String
        let size: Int64
        let mtimeSec: Int
        let mtimeNsec: Int
        let inode: UInt64
    }
    private struct DiskCache: Codable {
        var inputSHA256: String
        var pages: [String]
    }
    private var cachedKey: FileStatKey?
    private var cachedPages: [String] = []

    public init() {}

    public func searchOriginal(
        url: URL,
        inputSHA256: String,
        query: String,
        maxPageHits: Int = 200,
        maxHighlightRanges: Int = 2_000
    ) throws -> (hits: [SearchHit], highlights: [Int: [NSRange]]) {
        let needle = query.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !needle.isEmpty else { return ([], [:]) }
        let pages = try loadPageTexts(url: url, inputSHA256: inputSHA256)
        var hits: [SearchHit] = []
        var highlights: [Int: [NSRange]] = [:]
        var totalRanges = 0
        for (index, content) in pages.enumerated() {
            try Task.checkCancellation()
            guard !content.isEmpty else { continue }
            let ns = content as NSString
            var ranges: [NSRange] = []
            var search = NSRange(location: 0, length: ns.length)
            var firstFound: NSRange?
            var firstSnippetRange: Range<String.Index>?
            var pageMatches = 0
            while search.length > 0 {
                let found = ns.range(of: needle, options: [.caseInsensitive, .diacriticInsensitive], range: search)
                guard found.location != NSNotFound, found.length > 0 else { break }
                pageMatches += 1
                if firstFound == nil {
                    firstFound = found
                    firstSnippetRange = Range(found, in: content)
                }
                if totalRanges < maxHighlightRanges {
                    ranges.append(found)
                    totalRanges += 1
                }
                let next = NSMaxRange(found)
                search = NSRange(location: next, length: ns.length - next)
            }
            if !ranges.isEmpty {
                highlights[index + 1] = ranges
            }
            if pageMatches > 0 && hits.count < maxPageHits {
                let snippet = Self.makeSnippet(in: content, range: firstSnippetRange)
                hits.append(SearchHit(
                    page: index + 1,
                    text: snippet,
                    source: .original,
                    matchCount: pageMatches,
                    firstRange: firstFound
                ))
            }
        }
        return (hits, highlights)
    }

    public nonisolated static func searchStructured(
        reading: StructuredReadingDocument,
        query: String,
        maxPageHits: Int = 200
    ) throws -> (hits: [SearchHit], matchingBlockIDsByPage: [Int: Set<String>]) {
        let needle = query.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !needle.isEmpty else { return ([], [:]) }
        var hits: [SearchHit] = []
        var blocksByPage: [Int: Set<String>] = [:]
        for page in reading.pages {
            try Task.checkCancellation()
            var matchedIDs = Set<String>()
            var firstSnippet: String?
            var firstBlockID: String?
            var firstBBox: [Double]?
            var pageMatches = 0
            for block in page.blocks {
                guard block.status == "translated", !block.returnedSourceText,
                      let text = block.translatedText?.trimmingCharacters(in: .whitespacesAndNewlines),
                      !text.isEmpty else { continue }
                var searchRange = text.startIndex..<text.endIndex
                var blockMatched = false
                while let range = text.range(of: needle, options: [.caseInsensitive, .diacriticInsensitive], range: searchRange) {
                    pageMatches += 1
                    if !blockMatched {
                        blockMatched = true
                        matchedIDs.insert(block.id)
                    }
                    if firstSnippet == nil {
                        firstSnippet = Self.makeSnippet(in: text, range: range)
                        firstBlockID = block.id
                        firstBBox = block.bbox
                    }
                    searchRange = range.upperBound..<text.endIndex
                }
            }
            if !matchedIDs.isEmpty {
                blocksByPage[page.pageNumber] = matchedIDs
                if hits.count < maxPageHits, let snippet = firstSnippet {
                    hits.append(SearchHit(
                        page: page.pageNumber,
                        text: snippet,
                        source: .translation,
                        matchCount: pageMatches,
                        firstBlockID: firstBlockID,
                        firstBBox: firstBBox
                    ))
                }
            }
        }
        return (hits, blocksByPage)
    }

    private func loadPageTexts(url: URL, inputSHA256: String) throws -> [String] {
        let resolved = url.resolvingSymlinksInPath().standardizedFileURL
        var st = stat()
        let key: FileStatKey? = stat(resolved.path, &st) == 0
            ? FileStatKey(path: resolved.path, inputSHA256: inputSHA256, size: Int64(st.st_size),
                          mtimeSec: st.st_mtimespec.tv_sec, mtimeNsec: st.st_mtimespec.tv_nsec, inode: UInt64(st.st_ino))
            : nil
        if let key, key == cachedKey, !cachedPages.isEmpty {
            return cachedPages
        }
        let cacheURL = resolved.deletingLastPathComponent().appendingPathComponent("search-text.json")
        if let data = try? Data(contentsOf: cacheURL),
           let disk = try? JSONDecoder().decode(DiskCache.self, from: data),
           disk.inputSHA256 == inputSHA256, !disk.pages.isEmpty {
            cachedKey = key
            cachedPages = disk.pages
            return disk.pages
        }
        guard let pdf = PDFDocument(url: resolved), !pdf.isLocked else { return [] }
        var pages: [String] = []
        pages.reserveCapacity(pdf.pageCount)
        for index in 0..<pdf.pageCount {
            if index % 8 == 0 { try Task.checkCancellation() }
            pages.append(pdf.page(at: index)?.string ?? "")
        }
        if let encoded = try? JSONEncoder().encode(DiskCache(inputSHA256: inputSHA256, pages: pages)) {
            try? encoded.write(to: cacheURL, options: .atomic)
        }
        cachedKey = key
        cachedPages = pages
        return pages
    }

    private nonisolated static func makeSnippet(in content: String, range: Range<String.Index>?) -> String {
        guard let range else { return String(content.prefix(90)).replacingOccurrences(of: "\n", with: " ") }
        let start = content.index(range.lowerBound, offsetBy: -25, limitedBy: content.startIndex) ?? content.startIndex
        let end = content.index(range.upperBound, offsetBy: 65, limitedBy: content.endIndex) ?? content.endIndex
        return String(content[start..<end]).replacingOccurrences(of: "\n", with: " ")
    }
}

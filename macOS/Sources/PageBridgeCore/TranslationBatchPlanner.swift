import Foundation
import PDFKit

/// Pure progressive translation batch planner shared between AppModel and unit tests.
public enum TranslationBatchPlanner {
    public static let translationBatchLimit = 50
    public static let singleBatchPageLimit = 12

    public static func parsePageSelection(_ range: String?, pageCount: Int) -> [Int] {
        guard pageCount > 0 else { return [] }
        guard let range, !range.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else {
            return Array(1...pageCount)
        }
        var selected = Set<Int>()
        for component in range.split(separator: ",") {
            let pair = component.trimmingCharacters(in: .whitespaces).split(separator: "-")
            guard (1...2).contains(pair.count),
                  let first = Int(pair[0]), let last = Int(pair.last!),
                  first >= 1, last >= first, last <= pageCount else { continue }
            for number in first...last { selected.insert(number) }
        }
        return selected.sorted()
    }

    public static func formatPageSelection(_ pages: [Int]) -> String {
        let sorted = Array(Set(pages)).sorted()
        guard !sorted.isEmpty else { return "" }
        var ranges: [String] = []
        var start = sorted[0], end = sorted[0]
        for number in sorted.dropFirst() {
            if number == end + 1 {
                end = number
            } else {
                ranges.append(start == end ? "\(start)" : "\(start)-\(end)")
                start = number; end = number
            }
        }
        ranges.append(start == end ? "\(start)" : "\(start)-\(end)")
        return ranges.joined(separator: ",")
    }

    /// Plans progressive batches strictly within `targetPages` (never expanding outside it).
    public static func planProgressiveBatches(
        targetPages: [Int],
        currentPage: Int,
        isLocal: Bool,
        concurrency: Int
    ) -> [[Int]] {
        let normalized = Array(Set(targetPages)).sorted()
        guard !normalized.isEmpty else { return [] }
        let singleMax = (isLocal || concurrency <= 1) ? 8 : singleBatchPageLimit
        if normalized.count <= singleMax { return [normalized] }
        let ordered: [Int]
        if normalized.contains(currentPage) {
            ordered = normalized.filter { $0 >= currentPage } + normalized.filter { $0 < currentPage }
        } else {
            ordered = normalized
        }
        let firstSize = (isLocal || concurrency <= 1) ? 4 : (concurrency >= 4 ? 8 : 6)
        let steadySize = (isLocal || concurrency <= 1) ? 15 : 30
        let coalesceMax = min(translationBatchLimit, steadySize + 8)
        var batches: [[Int]] = []
        var cursor = 0
        let firstEnd = min(ordered.count, firstSize)
        batches.append(Array(ordered[0..<firstEnd]))
        cursor = firstEnd
        while cursor < ordered.count {
            let remaining = ordered.count - cursor
            let take = remaining <= coalesceMax ? remaining : min(steadySize, remaining)
            batches.append(Array(ordered[cursor..<(cursor + take)]))
            cursor += take
        }
        return batches
    }

    /// Extracts bounded source text from target pages for 4-tier glossary prioritization.
    public static func extractGlossaryHintText(
        pdfURL: URL,
        pages: [Int],
        reading: StructuredReadingDocument? = nil,
        maxCharacters: Int = 240_000
    ) -> String {
        guard !pages.isEmpty, maxCharacters > 0 else { return "" }
        var pieces: [String] = []
        var remaining = maxCharacters
        let pdf = PDFDocument(url: pdfURL)
        for number in pages where number >= 1 && remaining > 0 {
            var text = ""
            if let readingPage = reading?.page(number) {
                text = readingPage.blocks.map(\.sourceText).joined(separator: "\n")
            }
            if text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty,
               let pdf, number <= pdf.pageCount {
                text = pdf.page(at: number - 1)?.string ?? ""
            }
            if !text.isEmpty {
                let slice = String(text.prefix(remaining))
                pieces.append(slice)
                remaining -= slice.count
            }
        }
        return pieces.joined(separator: "\n")
    }
}

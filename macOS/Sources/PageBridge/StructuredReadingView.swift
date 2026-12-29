import AppKit
import SwiftUI
import PageBridgeCore

struct StructuredReadingView: View {
    @ObservedObject var model: AppModel
    let document: DocumentRecord
    @Binding var pageNumber: Int
    let navigation: PDFPageNavigation
    let acceptsNavigation: Bool
    let synchronizesScrolling: Bool
    let synchronizer: ReadingScrollSynchronizer
    let onLocate: (Int, [Double]?) -> Void
    var onAskAssistant: (Int, String) -> Void = { _, _ in }
    @State private var showsUnlocated = false
    @State private var showsPageWarning = false

    private struct PageContentRevision: Hashable {
        let documentID: UUID
        let readingPath: String?
        let structuredReadingRevision: Int
        let readingLoading: Bool
        let isWorkerBusy: Bool
        let searchQuery: String
        let searchResultRevision: Int
    }

    private var readingPage: StructuredReadingPage? { model.structuredReading?.page(pageNumber) }
    private var unlocated: [StructuredReadingBlock] {
        guard let metadata = readingPage else { return [] }
        let size = CGSize(width: metadata.width, height: metadata.height)
        return metadata.blocks.filter { StructuredReadingPageGeometry.rect($0.bbox, pageSize: size) == nil }
    }

    var body: some View {
        VStack(spacing: 0) {
            HStack {
                Text("译文 · 原页版式").font(.system(size: 10.5, weight: .medium))
                Spacer()
                if model.readingLoading { ProgressView().controlSize(.mini) }
                if let error = model.readingLoadError {
                    Image(systemName: "exclamationmark.circle").foregroundStyle(.secondary)
                        .help(error).accessibilityLabel(error)
                }
                if let error = readingPage?.error {
                    Button { showsPageWarning.toggle() } label: {
                        Image(systemName: "exclamationmark.triangle.fill")
                            .font(.system(size: 11)).foregroundStyle(.orange)
                    }
                    .buttonStyle(.plain)
                    .help(error).accessibilityLabel("第 \(pageNumber) 页：\(error)")
                    .accessibilityIdentifier("structured-reading-page-warning")
                    .popover(isPresented: $showsPageWarning) {
                        VStack(alignment: .leading, spacing: 10) {
                            Text("第 \(pageNumber) 页解析提示").font(.headline)
                            Text(error).font(.callout).fixedSize(horizontal: false, vertical: true)
                            HStack {
                                Spacer()
                                Button("重新解析本页") {
                                    showsPageWarning = false
                                    model.retryReadingPage(pageNumber)
                                }
                                .buttonStyle(.borderedProminent)
                                .disabled(model.isWorkerBusy)
                            }
                        }
                        .padding(14).frame(width: 300)
                    }
                }
                if let label = retryAllLabel {
                    Button(label) { model.retryAllFailedBlocks() }
                        .buttonStyle(.link).font(.system(size: 10.5))
                        .disabled(model.isWorkerBusy)
                }
                unlocatedControl
                Text("原文第 \(pageNumber) 页").font(.system(size: 10.5)).foregroundStyle(.secondary)
            }.lineLimit(1).padding(.horizontal, 16).frame(height: 22)
            ReadingContinuousScrollView(url: document.originalURL, page: $pageNumber, navigation: navigation,
                acceptsNavigation: acceptsNavigation, zoom: model.zoom,
                synchronizesScrolling: synchronizesScrolling, synchronizer: synchronizer,
                onZoomFactor: { factor in
                    let next = min(3.0, max(0.5, (model.zoom * factor * 100).rounded() / 100))
                    if abs(next - model.zoom) >= 0.01 { model.zoom = next }
                },
                contentRevision: PageContentRevision(
                    documentID: document.id,
                    readingPath: document.readingPath,
                    structuredReadingRevision: model.structuredReadingRevision,
                    readingLoading: model.readingLoading,
                    isWorkerBusy: model.isWorkerBusy,
                    searchQuery: model.searchPresented ? model.searchQuery : "",
                    searchResultRevision: model.searchPresented ? model.searchResultRevision : 0
                )) { number, scale in
                    let pageMetadata = model.structuredReading?.page(number)
                    let readingPath = document.readingPath
                    let awaitingReading = readingPath != nil && model.readingLoading && model.structuredReading == nil
                    let activeQuery = model.searchPresented ? model.searchQuery : ""
                    let pageHighlightIDs = model.searchPresented ? (model.readingHighlightBlocks[number] ?? []) : []
                    return AnyView(StructuredReadingPageContent(
                        sourcePages: model.sourcePages, url: document.originalURL,
                        pageNumber: number, scale: scale,
                        metadata: pageMetadata, readingPath: readingPath,
                        awaitingReading: awaitingReading, isWorkerBusy: model.isWorkerBusy,
                        searchQuery: activeQuery, highlightedBlockIDs: pageHighlightIDs,
                        onLocate: onLocate,
                        onAddTerm: { sourceCtx, translatedCtx in
                            model.addTermRequest = .init(source: "", context: sourceCtx, translatedContext: translatedCtx)
                        },
                        onAskAssistant: { text in onAskAssistant(number, text) },
                        onRetryBlock: { block in model.retryReadingBlock(block) },
                        onEditBlock: { id, text in try model.updateReadingBlock(id: id, text: text) }
                    ).id("\(document.id)-\(number)"))
                }
        }
        .frame(minWidth: 280, maxWidth: .infinity, maxHeight: .infinity)
        .background(Color(nsColor: .windowBackgroundColor))
        .onChange(of: pageNumber) { _, _ in showsUnlocated = false; showsPageWarning = false }
    }

    private var retryAllLabel: String? {
        guard let reading = model.structuredReading else { return nil }
        let pages = reading.retryablePageIndices.count
        let blocks = reading.retryableBlockIDs.count
        if pages > 0 && blocks > 0 { return "重试未完成（\(pages) 页 · \(blocks) 段）" }
        if pages > 0 { return "重试失败页（\(pages) 页）" }
        if blocks > 0 { return "重试未译（\(blocks)）" }
        return nil
    }

    @ViewBuilder private var unlocatedControl: some View {
        if !unlocated.isEmpty {
            Button("未定位内容（\(unlocated.count)）") { showsUnlocated.toggle() }
                .buttonStyle(.link).font(.system(size: 10.5))
                .popover(isPresented: $showsUnlocated) {
                    let request = ReadingPageRequest(
                        url: document.originalURL, page: pageNumber, readingPath: document.readingPath,
                        contentToken: readingPage?.backgroundSHA256 ?? (readingPage == nil ? nil : document.readingPath))
                    ReadingPageAssets(sourcePages: model.sourcePages, request: request, metadata: readingPage) { source in
                        ScrollView {
                            VStack(alignment: .leading, spacing: 18) {
                                Text("以下内容没有页内坐标，保留原页位置。")
                                    .font(.caption).foregroundStyle(.secondary)
                                ForEach(unlocated) { block in
                                    StructuredReadingBlockDetails(
                                        block: block, pageNumber: pageNumber,
                                        source: source, preferredFontSize: source?.fontSizes[block.id] ?? block.estimatedFontSize ?? 12,
                                        isWorkerBusy: model.isWorkerBusy,
                                        onLocate: { showsUnlocated = false; onLocate(pageNumber, block.bbox) },
                                        onAddTerm: { translatedCtx in
                                            showsUnlocated = false
                                            model.addTermRequest = .init(source: "", context: block.sourceText, translatedContext: translatedCtx)
                                        },
                                        onAskAssistant: { text in
                                            showsUnlocated = false
                                            onAskAssistant(pageNumber, text)
                                        },
                                        onRetryBlock: { model.retryReadingBlock(block) },
                                        onEditBlock: { text in try model.updateReadingBlock(id: block.id, text: text) })
                                    Divider()
                                }
                            }.padding(18)
                        }.lineLimit(nil).frame(width: 490, height: 500)
                    }
                }
        }
    }
}

/// A mounted page holds its images even if the shared cache evicts a neighbour.
/// Fast navigation cancels work for pages that have left the viewport.
private struct ReadingPageAssets<Content: View>: View {
    let sourcePages: ReadingSourcePages
    let request: ReadingPageRequest
    let metadata: StructuredReadingPage?
    @ViewBuilder let content: (ReadingSourcePage?) -> Content
    @State private var source: ReadingSourcePage?

    var body: some View {
        content(source?.request == request ? source : nil)
            .task(id: request) {
                let result = await sourcePages.page(request, metadata: metadata)
                if !Task.isCancelled { source = result }
            }
    }
}

/// The continuous native scroll view mounts only visible pages and their neighbors.
private struct StructuredReadingPageContent: View {
    let sourcePages: ReadingSourcePages
    let url: URL
    let pageNumber: Int
    let scale: CGFloat
    let metadata: StructuredReadingPage?
    let readingPath: String?
    let awaitingReading: Bool
    let isWorkerBusy: Bool
    let searchQuery: String
    let highlightedBlockIDs: Set<String>
    let onLocate: (Int, [Double]?) -> Void
    let onAddTerm: (String, String) -> Void
    let onAskAssistant: (String) -> Void
    let onRetryBlock: (StructuredReadingBlock) -> Void
    let onEditBlock: (String, String) throws -> Void
    @State private var selectedBlockID: String?

    var body: some View {
        if awaitingReading {
            Color.white.overlay { Text("正在读取译文…").font(.caption).foregroundStyle(.secondary) }
        } else {
            let page = metadata
            let activePath = page == nil ? nil : readingPath
            let request = ReadingPageRequest(
                url: url, page: pageNumber, readingPath: activePath,
                contentToken: page?.backgroundSHA256 ?? activePath)
            ReadingPageAssets(sourcePages: sourcePages, request: request, metadata: page) { source in
                if let source {
                    pageCanvas(source, metadata: page)
                } else {
                    Color.white.overlay { Text("正在读取原页…").font(.caption).foregroundStyle(.secondary) }
                }
            }
        }
    }

    private func pageCanvas(_ source: ReadingSourcePage, metadata: StructuredReadingPage?) -> some View {
        let placements = (metadata?.blocks ?? []).compactMap { block -> ReadingCanvasPlacement? in
            guard let sourceRect = StructuredReadingPageGeometry.rect(block.bbox, pageSize: source.size) else { return nil }
            var rect = sourceRect
            let cell = source.backgroundImage != nil ? metadata?.cellLayouts?[block.id] : nil
            if let cell {
                rect.origin.x = cell.left
                rect.size.width = cell.right - cell.left
            } else if source.backgroundImage != nil {
                if let right = metadata?.layoutRightEdges?[block.id] {
                    rect.size.width = max(rect.width, min(right, source.size.width) - rect.minX)
                }
                if let bottom = source.bottomEdges[block.id] {
                    rect.size.height = max(rect.height, min(bottom, source.size.height) - rect.minY)
                }
            }
            return ReadingCanvasPlacement(block: block, rect: rect, sourceRect: sourceRect,
                preferredFontSize: source.fontSizes[block.id] ?? block.estimatedFontSize ?? (block.kind == "heading" ? 18 : 12),
                alignment: cell?.alignment,
                liveSourceBold: source.fontBolds[block.id],
                sourceLineHeightRatio: source.lineHeightRatios[block.id])
        }
        return ZStack(alignment: .topLeading) {
            ReadingPageCanvas(image: source.image, pageSize: source.size, placements: placements,
                              decorations: metadata?.decorations ?? [], backgroundImage: source.backgroundImage,
                              backgroundBlocks: metadata?.backgroundBlocks.map(Set.init),
                              mathCrops: source.mathCrops,
                              cacheScope: "\(metadata?.backgroundSHA256 ?? readingPath ?? "")#\(pageNumber)",
                              searchQuery: searchQuery, highlightedBlockIDs: highlightedBlockIDs)
                .allowsHitTesting(false)
            ForEach(placements) { placement in
                let rect = placement.rect
                Button { selectedBlockID = placement.id } label: {
                    Rectangle().fill(Color.clear).contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .frame(width: rect.width * scale, height: rect.height * scale)
                .position(x: rect.midX * scale, y: rect.midY * scale)
                .zIndex(placement.overlaysTranslation ? 2 : (placement.block.isSourceRegion ? 1 : 0))
                .help(placement.block.status == "source_fallback" ? "查看原文或重试此段" : "点击查看完整内容")
                .accessibilityLabel("\(readingKindTitle(placement.block.kind))，点击查看完整内容")
                .popover(isPresented: Binding(get: { selectedBlockID == placement.id },
                                             set: { if !$0 { selectedBlockID = nil } })) {
                    ScrollView {
                        StructuredReadingBlockDetails(
                            block: placement.block, pageNumber: pageNumber,
                            source: source, preferredFontSize: placement.preferredFontSize,
                            isWorkerBusy: isWorkerBusy,
                            onLocate: {
                                selectedBlockID = nil; onLocate(pageNumber, placement.block.bbox)
                            },
                            onAddTerm: { translatedCtx in
                                selectedBlockID = nil; onAddTerm(placement.block.sourceText, translatedCtx)
                            },
                            onAskAssistant: { text in
                                selectedBlockID = nil; onAskAssistant(text)
                            },
                            onRetryBlock: {
                                selectedBlockID = nil; onRetryBlock(placement.block)
                            },
                            onEditBlock: { text in
                                try onEditBlock(placement.block.id, text)
                                selectedBlockID = nil
                            }
                        ).padding(18)
                    }.frame(width: 490, height: 440)
                }
            }
        }
        .frame(width: source.size.width * scale, height: source.size.height * scale)
        .background(Color.white)
        .shadow(color: .black.opacity(0.14), radius: 3, y: 1)
    }
}

private struct StructuredReadingBlockDetails: View {
    let block: StructuredReadingBlock
    let pageNumber: Int
    let source: ReadingSourcePage?
    let preferredFontSize: CGFloat
    let isWorkerBusy: Bool
    let onLocate: () -> Void
    let onAddTerm: (String) -> Void
    let onAskAssistant: (String) -> Void
    let onRetryBlock: () -> Void
    let onEditBlock: (String) throws -> Void
    @State private var editing = false
    @State private var draftText = ""
    @State private var editError: String?

    private var assistantExcerpt: String {
        let src = block.sourceText.trimmingCharacters(in: .whitespacesAndNewlines)
        let tgt = (block.translatedText ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        if !tgt.isEmpty && tgt != src {
            return "原文：\n\(src)\n\n译文：\n\(tgt)"
        }
        return src.isEmpty ? tgt : src
    }

    @ViewBuilder private var actionLinkButtons: some View {
        if let translated = block.translatedText, !translated.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty, !editing {
            Button("复制译文") {
                NSPasteboard.general.clearContents()
                NSPasteboard.general.setString(translated, forType: .string)
            }.buttonStyle(.link).fixedSize(horizontal: true, vertical: false)
        }
        if !assistantExcerpt.isEmpty, !editing {
            Button("询问助手") { onAskAssistant(assistantExcerpt) }
                .buttonStyle(.link).fixedSize(horizontal: true, vertical: false)
        }
        if block.canRetranslate && !editing {
            Button("编辑译文") {
                draftText = block.inlineMath?.isEmpty == false
                    ? (block.translatedTemplate ?? block.sourceTemplate ?? block.sourceText)
                    : (block.translatedText ?? block.sourceText)
                editError = nil
                editing = true
            }.buttonStyle(.link).disabled(isWorkerBusy).fixedSize(horizontal: true, vertical: false)
        }
        Button("加入术语…") { onAddTerm(block.translatedText ?? "") }.buttonStyle(.link)
            .help("把这段里的某个词加入术语表，并重译含该词的段落")
            .fixedSize(horizontal: true, vertical: false)
        Button("定位原文", action: onLocate).buttonStyle(.link)
            .fixedSize(horizontal: true, vertical: false)
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            ViewThatFits(in: .horizontal) {
                HStack(spacing: 8) {
                    Text(readingKindTitle(block.kind)).font(.headline).fixedSize(horizontal: true, vertical: false)
                    if block.editedByUser == true {
                        Text("已手动编辑").font(.caption).foregroundStyle(.secondary).fixedSize(horizontal: true, vertical: false)
                    }
                    Spacer(minLength: 8)
                    actionLinkButtons
                    if block.canRetranslate {
                        Button(block.canRetry ? "重试此段" : "重新翻译", action: onRetryBlock)
                            .disabled(isWorkerBusy)
                            .fixedSize(horizontal: true, vertical: false)
                    }
                }
                VStack(alignment: .leading, spacing: 8) {
                    HStack(spacing: 8) {
                        Text(readingKindTitle(block.kind)).font(.headline).fixedSize(horizontal: true, vertical: false)
                        if block.editedByUser == true {
                            Text("已手动编辑").font(.caption).foregroundStyle(.secondary).fixedSize(horizontal: true, vertical: false)
                        }
                        Spacer(minLength: 8)
                        if block.canRetranslate {
                            Button(block.canRetry ? "重试此段" : "重新翻译", action: onRetryBlock)
                                .disabled(isWorkerBusy)
                                .fixedSize(horizontal: true, vertical: false)
                        }
                    }
                    HStack(spacing: 12) {
                        actionLinkButtons
                    }
                }
            }
            if editing {
                VStack(alignment: .leading, spacing: 8) {
                    if block.inlineMath?.isEmpty == false {
                        Text("保留原有的行内公式占位符（[[PBM_...]]）不变，保存后自动恢复公式排版。")
                            .font(.caption).foregroundStyle(.secondary)
                    }
                    TextEditor(text: $draftText)
                        .font(.system(size: 14))
                        .frame(minHeight: 110, maxHeight: 200)
                        .overlay(RoundedRectangle(cornerRadius: 6).stroke(Color.primary.opacity(0.18)))
                    if let editError {
                        Text(editError).font(.caption).foregroundStyle(.red)
                    }
                    HStack {
                        Spacer()
                        Button("取消") { editing = false; editError = nil }
                        Button("保存并加术语…") {
                            do {
                                let savedText = draftText
                                try onEditBlock(savedText)
                                editing = false; editError = nil
                                onAddTerm(savedText)
                            } catch {
                                editError = error.localizedDescription
                            }
                        }
                        .disabled(isWorkerBusy || draftText.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                        Button("保存译文") {
                            do {
                                try onEditBlock(draftText)
                                editing = false; editError = nil
                            } catch {
                                editError = error.localizedDescription
                            }
                        }
                        .buttonStyle(.borderedProminent)
                        .keyboardShortcut(.return, modifiers: .command)
                        .disabled(isWorkerBusy || draftText.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                    }
                }
                Divider()
            }
            if let error = block.error {
                Text(error).font(.caption).foregroundStyle(.orange).textSelection(.enabled)
            }
            if block.returnedSourceText {
                Text("模型返回了原文。").font(.caption).foregroundStyle(.secondary)
            }
            if !editing, block.status == "translated", !block.returnedSourceText, let translated = block.translatedText,
               !translated.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty,
               block.kind != "code" && block.kind != "formula" {
                Text(block.isSourceRegion ? "文字翻译（辅助阅读）" : "完整译文")
                    .font(.caption).foregroundStyle(.secondary)
                ReadingMathText(block: block, image: source?.image, pageSize: source?.size ?? .zero,
                                preferredFontSize: preferredFontSize)
                Divider()
            }
            Text(block.kind == "formula" ? "识别文本" : "原文").font(.caption).foregroundStyle(.secondary)
            Group {
                if block.sourceText.isEmpty {
                    Text("本区域无提取文本，请查看原页。").font(.system(size: 14)).textSelection(.enabled)
                } else if block.kind == "code" {
                    Text(block.sourceText).font(.system(size: 14, design: .monospaced))
                        .lineSpacing(4).textSelection(.enabled)
                } else {
                    ReadingMathText(block: block, image: source?.image, pageSize: source?.size ?? .zero,
                                    preferredFontSize: preferredFontSize, displayFontSize: 14, useSourceText: true)
                }
            }.frame(maxWidth: .infinity, alignment: .leading)
        }
    }
}

private func readingKindTitle(_ kind: String) -> String {
    switch kind {
    case "table": "表格"
    case "formula": "公式"
    case "figure": "图片"
    case "code": "代码"
    case "heading": "标题"
    default: "段落"
    }
}

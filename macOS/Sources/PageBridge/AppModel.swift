import AppKit
import Combine
import Foundation
import PDFKit
import UniformTypeIdentifiers
import PageBridgeCore

@MainActor
final class AppModel: ObservableObject {
    let library = LibraryModel()
    let sourcePages = ReadingSourcePages()
    @Published var documents: [DocumentRecord] = []
    @Published var selectedID: UUID?
    @Published var settingsPresented = false
    @Published var cacheSettingsPresented = false
    @Published private(set) var isClearingCache = false
    @Published private(set) var minerUUpdateRunner: EngineRunner?
    @Published private(set) var minerUUpdateMessage = ""
    @Published private var parseTiming: (documentID: UUID, seconds: Double)?
    @Published var readingMode: ReadingMode = .original
    @Published var structuredReading: StructuredReadingDocument? {
        didSet { structuredReadingRevision &+= 1 }
    }
    @Published private(set) var structuredReadingRevision = 0
    @Published var readingLoadError: String?
    @Published var readingLoading = false
    @Published private(set) var readingNavigationRequest: PDFPageNavigation?
    @Published var page = 1 {
        didSet {
            if let document = selectedDocument, page > 0 && page <= document.pageCount {
                UserDefaults.standard.set(page, forKey: Self.pageKey(document.id))
            }
        }
    }
    @Published var zoom = 1.0
    @Published var syncScrolling = true
    @Published var searchQuery = ""
    @Published var searchScope: DocumentSearchScope = .all
    @Published var searchHits: [SearchHit] = []
    @Published var currentSearchHitIndex: Int = -1
    @Published private(set) var searchResultRevision: Int = 0
    @Published private(set) var lastCompletedSearchQuery: String = ""
    @Published private(set) var searchStepCommand: (revision: Int, delta: Int) = (0, 0)
    @Published private(set) var pdfHighlightRanges: [Int: [NSRange]] = [:]
    @Published private(set) var readingHighlightBlocks: [Int: Set<String>] = [:]
    @Published var searchPresented = false
    @Published var translationPresented = false
    @Published var glossaryManagerPresented = false
    @Published var addTermRequest: AddTermRequest?
    @Published var activeSelectionText = ""
    @Published var librarySearchPresented = false
    @Published private(set) var glossaries = GlossaryLibrary()
    @Published var errorMessage: String?
    @Published var statusMessage = "正在检查翻译引擎…"
    @Published var progress: Double?
    @Published var isTranslating = false
    @Published private(set) var preparingTranslation = false
    @Published var isExporting = false
    @Published private(set) var cancelRequested = false
    @Published var activeJobDocumentID: UUID?
    @Published var engineReady = false
    @Published var engineDescription = "正在检查…"
    @Published var services: [ServiceConfiguration] = []
    @Published var activeServiceID: UUID?
    private var repository: DocumentRepository?
    private var runner: EngineRunner?
    private var credentials: ServiceCredentials?
    private var activeAttempt: UUID?
    private var activeBatchNumber: Int?
    private var activePlanTotalPages: Int?
    private var activePlanCompletedPages = 0
    private var activeBatchPageCount = 0
    private var healthCheckRunning = false
    private let searchIndex = DocumentSearchIndex()
    private var searchTask: Task<Void, Never>?
    private var searchRevision = 0
    private var readingLoadGeneration = 0

    var selectedDocument: DocumentRecord? { documents.first { $0.id == selectedID } }
    var activeService: ServiceConfiguration? { services.first { $0.id == activeServiceID } }
    var libraryDataRoot: URL? { repository?.root }
    var isWorkerBusy: Bool { preparingTranslation || isTranslating || isExporting || minerUUpdateRunner != nil }
    var canCancelJob: Bool { (isTranslating || runner != nil) && !cancelRequested }

    func parseTimeLabel(for documentID: UUID?) -> String? {
        guard let parseTiming, parseTiming.documentID == documentID else { return nil }
        let time = parseTiming.seconds.formatted(.number.precision(.fractionLength(1)))
        return "MinerU 解析耗时 \(time) 秒"
    }

    init() {
        do {
            let repository = try DocumentRepository(); self.repository = repository
            credentials = ServiceCredentials(root: repository.root)
            var recoveredInterrupted = false
            documents = try repository.loadDocuments().map { record in
                var record = record
                if record.status == .running || record.status == .cancelling {
                    record.status = .interrupted; record.lastError = "应用在上次任务结束前退出，可重新翻译。"
                    recoveredInterrupted = true
                }
                return record
            }
            if recoveredInterrupted { try repository.saveDocuments(documents) }
            if let preferences = try repository.loadPreferences(), !preferences.services.isEmpty {
                services = preferences.services; activeServiceID = preferences.activeServiceID
            } else {
                let local = ServiceConfiguration.preset(.ollama)
                services = [local]; activeServiceID = local.id
            }
            if activeService == nil { activeServiceID = services.first?.id }
            selectedID = documents.first(where: { !library.isTrashed(id: $0.id) })?.id
            if let document = selectedDocument { restoreReadingState(document) }
            reloadGlossaries()
        } catch {
            repository = nil
            errorMessage = "无法打开 PageBridge 数据目录：\(error.localizedDescription)"
        }
        refreshEngine()
        reloadStructuredReading()
    }

    func selectDocument(_ id: UUID) {
        guard let document = documents.first(where: { $0.id == id }), !library.isTrashed(id: id) else { return }
        selectedID = id; zoom = 1
        restoreReadingState(document)
        library.markOpened(id: id)
        reloadStructuredReading()
        searchTask?.cancel(); searchTask = nil
        searchQuery = ""; searchHits = []; pdfHighlightRanges = [:]; readingHighlightBlocks = [:]; searchRevision += 1
    }

    private static func pageKey(_ id: UUID) -> String { "PageBridge.readingPage.\(id.uuidString)" }
    private func restoreReadingState(_ document: DocumentRecord) {
        page = max(1, min(document.pageCount, UserDefaults.standard.integer(forKey: Self.pageKey(document.id))))
        readingMode = document.hasTranslation ? .dual : .original
    }

    func importPDFs() {
        let panel = NSOpenPanel()
        panel.allowedContentTypes = [.pdf]; panel.allowsMultipleSelection = true
        panel.canChooseDirectories = false; panel.prompt = "添加 PDF"
        if panel.runModal() == .OK { importURLs(panel.urls) }
    }
    func importURLs(_ urls: [URL]) {
        guard repository != nil else { return }
        var failures: [String] = []
        for url in urls {
            let scope = url.startAccessingSecurityScopedResource()
            defer { if scope { url.stopAccessingSecurityScopedResource() } }
            do {
                let record = try add(url)
                statusMessage = "已添加 \(record.name)，原文件保持不变。"
            } catch { failures.append(error.localizedDescription) }
        }
        if !failures.isEmpty { errorMessage = failures.joined(separator: "\n") }
    }

    /// Downloaded files are already validated; reuse identical local originals
    /// so opening a search result does not duplicate its notes or translations.
    func importLiteraturePDF(_ url: URL) throws {
        guard repository != nil else { throw BridgeError.message("文档库不可用，请重新打开应用后重试。") }
        let hash = try DocumentRepository.verifiedSHA256(url)
        if let existing = documents.first(where: {
            $0.inputSHA256 == hash && !library.isTrashed(id: $0.id)
                && (try? DocumentRepository.verifiedSHA256($0.originalURL)) == hash
        }) {
            library.filter = .all; library.searchQuery = ""
            selectDocument(existing.id)
            statusMessage = "已打开文档库中的 \(existing.name)。"
            return
        }
        let record = try add(url)
        statusMessage = "已下载并添加 \(record.name)。"
    }

    private func add(_ url: URL) throws -> DocumentRecord {
        guard let repository else { throw BridgeError.message("文档库不可用，请重新打开应用后重试。") }
        let record = try repository.importPDF(url)
        let updated = [record] + documents
        do { try repository.saveDocuments(updated) }
        catch {
            // This directory was created only for the failed import above.
            try? FileManager.default.removeItem(at: record.originalURL.deletingLastPathComponent())
            throw error
        }
        library.organizeImported(ids: [record.id])
        documents = updated; selectDocument(record.id)
        return record
    }

    func refreshEngine() {
        guard !healthCheckRunning else { return }
        healthCheckRunning = true
        let engineStampKey = "PageBridge.verifiedEngineStamp"
        let versionKey = "PageBridge.verifiedEngineDescription"
        let bundleShort = Bundle.main.infoDictionary?["CFBundleShortVersionString"] as? String ?? ""
        let bundleBuild = Bundle.main.infoDictionary?["CFBundleVersion"] as? String ?? ""
        if let location = try? EngineLocation.find() {
            let stamp = Self.engineHealthStamp(bundleShort: bundleShort, bundleBuild: bundleBuild, location: location)
            if UserDefaults.standard.string(forKey: engineStampKey) == stamp {
                engineReady = true
                engineDescription = UserDefaults.standard.string(forKey: versionKey) ?? "翻译引擎就绪"
                if !isWorkerBusy { statusMessage = "引擎就绪。选择 PDF 开始翻译。" }
            }
        }
        Task {
            defer { healthCheckRunning = false }
            do {
                let location = try EngineLocation.find()
                let stamp = Self.engineHealthStamp(bundleShort: bundleShort, bundleBuild: bundleBuild, location: location)
                let health = EngineRunner(location: location)
                let event = try await health.run(WorkerRequest(action: "health"))
                engineReady = true
                engineDescription = event.engineVersion ?? "翻译引擎就绪"
                UserDefaults.standard.set(stamp, forKey: engineStampKey)
                UserDefaults.standard.set(engineDescription, forKey: versionKey)
                if !isWorkerBusy { statusMessage = "引擎就绪。选择 PDF 开始翻译。" }
            } catch {
                UserDefaults.standard.removeObject(forKey: engineStampKey)
                engineReady = false; engineDescription = error.localizedDescription
                if !isWorkerBusy { statusMessage = "引擎未就绪，请检查安装。" }
            }
        }
    }

    private static func engineHealthStamp(bundleShort: String, bundleBuild: String, location: EngineLocation) -> String {
        let dir = location.worker.deletingLastPathComponent()
        let tracked = ["worker.py", "structured_reading.py", "rate_limit.py", "model-capabilities.json", "reading_export.py", "reading_markdown.py"]
        let parts = tracked.map { name -> String in
            var st = stat()
            let path = dir.appendingPathComponent(name).path
            guard stat(path, &st) == 0 else { return "\(name):0" }
            return "\(name):\(st.st_size):\(st.st_mtimespec.tv_sec).\(st.st_mtimespec.tv_nsec)"
        }.joined(separator: "|")
        return "\(bundleShort)-\(bundleBuild)-\(location.worker.path)-\(parts)"
    }

    static let translationBatchLimit = TranslationBatchPlanner.translationBatchLimit
    static let singleBatchPageLimit = TranslationBatchPlanner.singleBatchPageLimit
    enum TranslationScope { case full, append, retry(pages: [Int], blocks: [String]), retryTerms([String]), rebuildLayout }

    static func parsePageSelection(_ range: String?, pageCount: Int) -> [Int] {
        TranslationBatchPlanner.parsePageSelection(range, pageCount: pageCount)
    }

    static func formatPageSelection(_ pages: [Int]) -> String {
        TranslationBatchPlanner.formatPageSelection(pages)
    }

    static func planProgressiveBatches(targetPages: [Int], currentPage: Int, isLocal: Bool, concurrency: Int) -> [[Int]] {
        TranslationBatchPlanner.planProgressiveBatches(targetPages: targetPages, currentPage: currentPage, isLocal: isLocal, concurrency: concurrency)
    }

    func rebuildReadingLayout() {
        guard let reading = structuredReading, selectedDocument?.readingPath != nil else { return }
        startTranslation(sourceLanguage: reading.sourceLanguage, targetLanguage: reading.targetLanguage,
                         pages: nil, scope: .rebuildLayout)
    }

    func startTranslation(sourceLanguage: String, targetLanguage: String, pages: String?, translateTables: Bool? = nil,
                          parseWorkers: Int? = nil, glossaryIDs: [String] = [], scope: TranslationScope = .full,
                          automaticallyContinue: Bool = false) {
        guard !isWorkerBusy, !isClearingCache, let document = selectedDocument, !library.isTrashed(id: document.id) else { return }
        let service = activeService
        preparingTranslation = true
        Task {
            defer { preparingTranslation = false }
            await prepareTranslation(documentID: document.id, service: service, sourceLanguage: sourceLanguage,
                                     targetLanguage: targetLanguage, pages: pages, translateTables: translateTables,
                                     parseWorkers: parseWorkers, glossaryIDs: glossaryIDs, scope: scope,
                                     automaticallyContinue: automaticallyContinue)
        }
    }

    private func prepareTranslation(documentID: UUID, service: ServiceConfiguration?, sourceLanguage: String, targetLanguage: String,
                                    pages: String?, translateTables: Bool?, parseWorkers: Int?, glossaryIDs: [String], scope: TranslationScope,
                                    automaticallyContinue: Bool) async {
        guard let repository else { return }
        do {
            guard engineReady else { throw BridgeError.message("翻译引擎未就绪。\(engineDescription)") }
            let engineService: EngineService?
            if case .rebuildLayout = scope {
                engineService = nil
            } else {
                guard let service else { throw BridgeError.message("请先配置翻译服务。") }
                try service.validate()
                if service.kind == .openAI { statusMessage = "正在读取翻译服务的 API Key…" }
                let apiKey = try await key(for: service)
                if service.kind == .openAI && apiKey.isEmpty { throw BridgeError.message("请在翻译服务设置中填写 API Key。") }
                engineService = EngineService(configuration: service, apiKey: apiKey)
            }
            guard var document = documents.first(where: { $0.id == documentID }), !library.isTrashed(id: document.id) else {
                throw BridgeError.message("文档已移出文档库，请重新选择。")
            }
            guard let pdf = PDFDocument(url: document.originalURL), pdf.pageCount == document.pageCount else {
                throw BridgeError.message("输入副本不可用，请重新导入。")
            }
            let location = try EngineLocation.find()
            isTranslating = true; activeJobDocumentID = documentID; cancelRequested = false
            preparingTranslation = false; translationPresented = false
            defer {
                isTranslating = false; activeJobDocumentID = nil; activeBatchNumber = nil
                activePlanTotalPages = nil; activePlanCompletedPages = 0; activeBatchPageCount = 0
                runner = nil; activeAttempt = nil; progress = nil
            }
            let existingPages: Set<Int>
            if case .append = scope, let readingURL = document.readingURL,
               let draft = try? StructuredReadingDocument.load(readingURL, for: document) {
                existingPages = Set(draft.selectedPages)
            } else {
                existingPages = []
            }
            let isProgressiveCapable: Bool
            switch scope {
            case .full, .append: isProgressiveCapable = true
            case .retry, .retryTerms, .rebuildLayout: isProgressiveCapable = false
            }
            if isProgressiveCapable {
                let plannedPages = Self.parsePageSelection(pages, pageCount: document.pageCount)
                    .filter { !existingPages.contains($0) }
                let isLocal = service?.kind == .ollama
                let concurrency = service?.concurrency ?? 2
                let batches = Self.planProgressiveBatches(
                    targetPages: plannedPages,
                    currentPage: selectedID == documentID ? page : 1,
                    isLocal: isLocal,
                    concurrency: concurrency
                )
                let totalPlanned = plannedPages.count
                activePlanTotalPages = batches.count > 1 ? totalPlanned : nil
                activePlanCompletedPages = 0
                var batchScope = scope
                var savedPageCount = existingPages.count
                for (index, batchPages) in batches.enumerated() {
                    if cancelRequested { return }
                    let batch = index + 1
                    activeBatchNumber = batches.count > 1 ? batch : nil
                    activeBatchPageCount = batchPages.count
                    let currentGlossaries: [String]
                    if batch > 1, let latest = documents.first(where: { $0.id == documentID }) {
                        var merged = glossaryIDs
                        for gid in latest.glossaryIDs ?? [] where !merged.contains(gid) { merged.append(gid) }
                        currentGlossaries = merged
                    } else {
                        currentGlossaries = glossaryIDs
                    }
                    let rangeArg = Self.formatPageSelection(batchPages)
                    guard let (saved, result) = try await translateBatch(document: document, repository: repository,
                        location: location, service: engineService, sourceLanguage: sourceLanguage, targetLanguage: targetLanguage,
                        pages: rangeArg, translateTables: batch == 1 ? translateTables : nil, parseWorkers: parseWorkers,
                        glossaryIDs: currentGlossaries, scope: batchScope)
                    else { return }
                    document = saved
                    activePlanCompletedPages = min(totalPlanned, activePlanCompletedPages + batchPages.count)
                    if cancelRequested { return }
                    if result.rateLimitPaused == true {
                        statusMessage = "触发接口限流保护，已保存前 \(activePlanCompletedPages) 页译稿并暂停自动续译；稍后可继续翻译剩余页面。"
                        return
                    }
                    if let selectedPages = result.selectedPages {
                        if index + 1 < batches.count && selectedPages.count <= savedPageCount {
                            statusMessage = "第 \(batch) 批已保存。页码进度未推进，自动翻译已暂停。"
                            return
                        }
                        savedPageCount = selectedPages.count
                    }
                    batchScope = .append
                }
                if batches.count > 1 {
                    let doneMessage = "已完成 \(totalPlanned) / \(totalPlanned) 页，阅读稿已全部保存。"
                    statusMessage = document.status == .partial
                        ? doneMessage + "部分内容保留原文，未译段落可单独重试。" : doneMessage
                }
                return
            }
            _ = try await translateBatch(document: document, repository: repository,
                location: location, service: engineService, sourceLanguage: sourceLanguage, targetLanguage: targetLanguage,
                pages: pages, translateTables: translateTables, parseWorkers: parseWorkers,
                glossaryIDs: glossaryIDs, scope: scope)
        } catch {
            statusMessage = error.localizedDescription
            errorMessage = error.localizedDescription
        }
    }

    private func translateBatch(document: DocumentRecord, repository: DocumentRepository, location: EngineLocation,
                                service: EngineService?, sourceLanguage: String, targetLanguage: String,
                                pages: String?, translateTables: Bool?, parseWorkers: Int?, glossaryIDs: [String], scope: TranslationScope)
                                async throws -> (DocumentRecord, WorkerEvent)? {
        parseTiming = nil
        let attempt = UUID()
        let staging = try repository.attemptDirectory(document: document, attempt: attempt)
        var hasUnsavedReading = false
        defer {
            if !hasUnsavedReading { try? FileManager.default.removeItem(at: staging) }
            runner = nil; activeAttempt = nil; progress = nil
        }
        var retryBlockIds: [String]?, retryPages: [Int]?, retryTerms: [String]?, building = false, rebuildLayout = false
        switch scope {
        case .full: break
        case .append: building = true
        case .retry(let pagesToRetry, let ids):
            retryPages = pagesToRetry.isEmpty ? nil : pagesToRetry
            retryBlockIds = ids.isEmpty ? nil : ids
        case .retryTerms(let terms): retryTerms = terms
        case .rebuildLayout: rebuildLayout = true
        }
        let reusesDraft = retryBlockIds != nil || retryPages != nil || retryTerms != nil || rebuildLayout
        let activeGlossaryIDs = reusesDraft ? (document.glossaryIDs ?? []) : glossaryIDs
        let targetHintPages: [Int] = {
            if let pages, !pages.isEmpty { return Self.parsePageSelection(pages, pageCount: document.pageCount) }
            if let retryPages, !retryPages.isEmpty { return retryPages.map { $0 + 1 } }
            return structuredReading?.selectedPages ?? Array(1...min(document.pageCount, 50))
        }()
        let hintText: String
        if rebuildLayout || activeGlossaryIDs.isEmpty {
            hintText = ""
        } else {
            let pdfURL = document.originalURL
            let draftSnapshot = selectedID == document.id ? structuredReading : nil
            hintText = await Task.detached(priority: .userInitiated) {
                TranslationBatchPlanner.extractGlossaryHintText(pdfURL: pdfURL, pages: targetHintPages, reading: draftSnapshot)
            }.value
        }
        // Retries reuse the draft's glossaries; deleted ones are simply skipped.
        let glossaryCompilation = rebuildLayout ? nil : glossaries.compile(activeGlossaryIDs, documentText: hintText)
        let terms = glossaryCompilation?.text ?? ""
        let request = WorkerRequest(action: rebuildLayout ? "rebuild_reading" : "translate", jobID: document.id, attemptID: attempt,
            inputPath: document.inputPath, outputDirectory: staging.path, sourceLanguage: sourceLanguage,
            targetLanguage: targetLanguage, pages: pages, service: service, readingPath: reusesDraft || building ? document.readingPath : nil,
            retryBlockIds: retryBlockIds, retryPages: retryPages, glossary: terms.isEmpty ? nil : terms, retryTerms: retryTerms,
            appendPages: building ? true : nil, translateTables: translateTables, parseWorkers: parseWorkers)
        if !rebuildLayout {
            var record = document; record.status = .running; record.attemptID = attempt; record.lastError = nil
            if !reusesDraft && (activeBatchNumber ?? 1) == 1 { try? changeGlossaries { $0.lastUsedIDs = glossaryIDs } }
            try replaceRecord(record)
        }
        let process = EngineRunner(location: location)
        runner = process; activeAttempt = attempt; progress = nil
        statusMessage = rebuildLayout ? "正在准备重新排版…" : batchMessage("正在准备对照阅读…")
        do {
            let result = try await process.run(request) { [weak self] event in
                Task { @MainActor in self?.receive(event, documentID: document.id, attempt: attempt) }
            }
            guard !cancelRequested else { throw BridgeError.cancelled }
            setParseTiming(result.parseSeconds, for: document.id)
            if rebuildLayout && result.readingPath == nil {
                statusMessage = result.message ?? "已有译文排版检查完成。"
                return nil
            }
            hasUnsavedReading = true
            runner = nil
            statusMessage = batchMessage("正在验证输出并保存…")
            var finished = documents.first(where: { $0.id == document.id }) ?? document
            if !reusesDraft {
                var merged = glossaryIDs
                for gid in finished.glossaryIDs ?? [] where !merged.contains(gid) { merged.append(gid) }
                finished.glossaryIDs = merged
            }
            let root = repository.root, recordToSave = finished
            let completed = try await Task.detached(priority: .userInitiated) {
                try DocumentRepository(root: root).commitReading(result: result, document: recordToSave, attempt: attempt, staging: staging)
            }.value
            do { try replaceRecord(completed) }
            catch {
                if let url = completed.readingURL { try? FileManager.default.removeItem(at: url.deletingLastPathComponent()) }
                throw error
            }
            hasUnsavedReading = false
            if selectedID == document.id {
                if !rebuildLayout && (activeBatchNumber == nil || activeBatchNumber == 1) { readingMode = .dual }
                if !reusesDraft && !building { syncScrolling = true }
                let preserve = building || reusesDraft
                reloadStructuredReading(navigateToFirst: !reusesDraft && !building, preserveCurrent: preserve)
            }
            let glossaryNote = (glossaryCompilation?.droppedUserEntries ?? 0) > 0
                ? (" " + (glossaryCompilation?.warningMessage ?? "")) : ""
            if rebuildLayout { statusMessage = result.message ?? "已重新排版并保存。" }
            else if cancelRequested { statusMessage = "已停止，已保存本批译稿。" }
            else if retryTerms != nil { statusMessage = (result.message ?? "已按术语重译。") + glossaryNote }
            else if completed.status == .partial { statusMessage = "原页译文已保存，未完成的段落保留原文，可单独重试。" + glossaryNote }
            else { statusMessage = batchMessage("原页译文已保存。点击文字或图表可查看完整内容。") + glossaryNote }
            return (completed, result)
        } catch {
            var failed = documents.first { $0.id == document.id } ?? document
            let failureMessage = error.localizedDescription
            let cancelled = cancelRequested && !hasUnsavedReading
            failed.status = cancelled ? .cancelled : .failed
            let message = hasUnsavedReading
                ? "译稿已生成，保存到文档库失败。\n\(failureMessage)\n译稿已保留在以下任务目录。\n\(staging.path)"
                : failureMessage
            failed.lastError = cancelled ? nil : message
            if !rebuildLayout {
                do { try replaceRecord(failed) } catch { errorMessage = "任务记录保存失败：\(error.localizedDescription)" }
            }
            let failure = rebuildLayout ? "重新排版失败：\(failureMessage)" : batchMessage("翻译失败：\(failureMessage)")
            statusMessage = cancelled
                ? (failed.hasTranslation ? "已取消，已保存的译稿可继续使用。" : "已取消，未生成译文。")
                : hasUnsavedReading ? "保存到文档库失败，已保留本次译稿。" : failure
            if !cancelled { errorMessage = message }
            return nil
        }
    }

    private func batchMessage(_ message: String) -> String {
        if let total = activePlanTotalPages, total > 0, let batch = activeBatchNumber {
            return "已完成 \(activePlanCompletedPages) / \(total) 页 · 第 \(batch) 批 · \(message)"
        }
        guard let activeBatchNumber else { return message }
        return "第 \(activeBatchNumber) 批 · \(message)"
    }

    private func receive(_ event: WorkerEvent, documentID: UUID, attempt: UUID) {
        guard runner != nil, activeJobDocumentID == documentID, activeAttempt == attempt, !cancelRequested else { return }
        setParseTiming(event.parseSeconds, for: documentID)
        if event.type == "stage" || event.type == "progress" || event.type == "ready" {
            if let value = event.progress {
                if let total = activePlanTotalPages, total > 0, activeBatchPageCount > 0 {
                    let clamped = min(1, max(0, value))
                    progress = (Double(activePlanCompletedPages) + clamped * Double(activeBatchPageCount)) / Double(total)
                } else {
                    progress = value
                }
            } else if event.type == "stage" && activePlanTotalPages == nil {
                progress = nil
            }
            if let message = event.message, !message.isEmpty { statusMessage = batchMessage(message) }
            else if let stage = event.stage { statusMessage = batchMessage(stage) }
        }
    }

    private func setParseTiming(_ seconds: Double?, for documentID: UUID) {
        guard let seconds, seconds.isFinite, seconds >= 0 else { return }
        parseTiming = (documentID, seconds)
    }

    func cancelTranslation() {
        guard isTranslating, !cancelRequested else { return }
        cancelRequested = true; statusMessage = runner == nil ? "本批保存后停止。" : "正在取消，等待翻译进程退出…"; progress = nil
        if let index = documents.firstIndex(where: { $0.id == activeJobDocumentID && $0.status == .running }) {
            var record = documents[index]; record.status = .cancelling
            do { try replaceRecord(record) } catch { errorMessage = error.localizedDescription }
        }
        runner?.cancel()
    }

    func canExport(_ kind: ExportKind) -> Bool {
        guard let record = selectedDocument else { return false }
        guard kind != .original else { return FileManager.default.fileExists(atPath: record.inputPath) }
        return !isWorkerBusy && !isClearingCache && record.readingURL.map { FileManager.default.fileExists(atPath: $0.path) } == true
    }

    /// The original is copied; translated/bilingual PDFs and Markdown are built by the worker from the reading draft.
    func exportSelected(_ kind: ExportKind) {
        guard canExport(kind), let record = selectedDocument, let repository else { return }
        let panel = NSSavePanel()
        if kind.isMarkdown {
            panel.allowedContentTypes = [UTType(filenameExtension: "md") ?? .plainText]
        } else {
            panel.allowedContentTypes = [.pdf]
        }
        panel.nameFieldStringValue = (record.name as NSString).deletingPathExtension + "-" + kind.filenameSuffix + "." + kind.fileExtension
        panel.title = "导出\(kind.title)"; panel.prompt = "导出"
        guard panel.runModal() == .OK, let destination = panel.url else { return }
        do {
            if kind == .original {
                try DocumentRepository.export(source: record.originalURL, destination: destination, protectedInput: record.originalURL, managedRoot: repository.root)
                statusMessage = "已导出至 \(destination.path)"
            } else {
                try exportReading(kind, record: record, destination: destination, repository: repository)
            }
        } catch { errorMessage = "导出失败：\(error.localizedDescription)" }
    }

    private func exportReading(_ kind: ExportKind, record: DocumentRecord, destination: URL, repository: DocumentRepository) throws {
        guard !isWorkerBusy, !isClearingCache, let reading = record.readingURL else { return }
        guard engineReady else { throw BridgeError.message("翻译引擎未就绪。\(engineDescription)") }
        try DocumentRepository.validateExportDestination(destination, protectedInput: record.originalURL, managedRoot: repository.root)
        let attempt = UUID()
        let process = EngineRunner(location: try EngineLocation.find())
        var notesPayload: [ExportNotePayload]? = nil
        if kind.isMarkdown {
            let binding = AnnotationBinding(documentID: record.id, sourceSHA256: record.inputSHA256)
            if let annotations = try? AnnotationStore(root: repository.root).load(for: binding), !annotations.isEmpty {
                notesPayload = annotations.map {
                    ExportNotePayload(page: $0.page, kind: $0.kind.rawValue, selectedText: $0.selectedText, note: $0.note)
                }
            }
        }
        let request = WorkerRequest(action: "export_reading", jobID: record.id, attemptID: attempt, inputPath: record.inputPath,
            readingPath: reading.path, outputPath: destination.path, kind: kind.rawValue,
            documentTitle: kind.isMarkdown ? record.name : nil, notes: notesPayload)
        runner = process; activeAttempt = attempt; activeJobDocumentID = record.id
        cancelRequested = false; isExporting = true; progress = nil
        statusMessage = "正在导出\(kind.title)…"
        Task { [self] in
            defer {
                runner = nil; isExporting = false; activeJobDocumentID = nil
                activeAttempt = nil; progress = nil
            }
            do {
                let result = try await process.run(request) { [weak self] event in
                    Task { @MainActor in self?.receive(event, documentID: record.id, attempt: attempt) }
                }
                guard !cancelRequested else { throw BridgeError.cancelled }
                if kind.isMarkdown {
                    guard result.artifactType == "reading-export",
                          FileManager.default.fileExists(atPath: destination.path) else {
                        throw BridgeError.message("导出的 Markdown 未通过完整性检查。")
                    }
                } else {
                    guard result.artifactType == "reading-export", let count = result.pageCount,
                          PDFDocument(url: destination)?.pageCount == count else {
                        throw BridgeError.message("导出的 PDF 未通过完整性检查。")
                    }
                }
                statusMessage = result.message ?? "\(kind.title) 已导出至 \(destination.path)"
            } catch {
                // The worker replaces the target only after a complete export, so nothing partial is left.
                statusMessage = cancelRequested ? "已取消导出。" : "导出失败：\(error.localizedDescription)"
                if !cancelRequested { errorMessage = "导出失败：\(error.localizedDescription)" }
            }
        }
    }

    func cancelExport() {
        guard isExporting, !cancelRequested else { return }
        cancelRequested = true; statusMessage = "正在取消导出…"; progress = nil
        runner?.cancel()
    }

    func openOutputFolder() {
        guard let record = selectedDocument else { return }
        NSWorkspace.shared.activateFileViewerSelecting([record.readingURL ?? record.originalURL])
    }

    func updateMinerUModels() async throws -> String {
        guard !isWorkerBusy, !isClearingCache else { throw BridgeError.message("请在当前任务结束后更新 MinerU 模型。") }
        let process = EngineRunner(location: try EngineLocation.find())
        minerUUpdateMessage = "正在检查已安装的模型…"
        minerUUpdateRunner = process
        defer { minerUUpdateRunner = nil }
        do {
            let result = try await process.run(WorkerRequest(action: "update_mineru_models")) { [weak self] event in
                guard event.type == "stage", let message = event.message else { return }
                Task { @MainActor in
                    if self?.minerUUpdateRunner === process { self?.minerUUpdateMessage = message }
                }
            }
            return result.message ?? "MinerU 模型已就绪。"
        } catch BridgeError.cancelled {
            throw BridgeError.message("已取消更新 MinerU 模型。")
        }
    }

    func clearCache(_ category: CacheCategory) async throws -> CacheCleanup {
        guard !isWorkerBusy, !isClearingCache, let root = libraryDataRoot else {
            throw BridgeError.message("请在当前任务结束后清理缓存。")
        }
        isClearingCache = true
        defer { isClearingCache = false }
        return try await Task.detached(priority: .utility) {
            try CacheStorage(root: root).clear(category)
        }.value
    }

    func renameDocument(id: UUID, name: String) -> Bool {
        guard id != activeJobDocumentID, var record = documents.first(where: { $0.id == id }) else { return false }
        let clean = name.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !clean.isEmpty, clean.count <= 240, !clean.contains("/"), !clean.contains(":"),
              !clean.unicodeScalars.contains(where: CharacterSet.controlCharacters.contains) else {
            errorMessage = "文档名称应为 1–240 个字符，不能包含斜杠、冒号或换行。"
            return false
        }
        record.name = clean.lowercased().hasSuffix(".pdf") ? clean : clean + ".pdf"
        do { try replaceRecord(record); return true }
        catch { errorMessage = error.localizedDescription; return false }
    }

    func clearSearch() {
        searchTask?.cancel(); searchTask = nil
        searchRevision += 1
        searchHits = []; pdfHighlightRanges = [:]; readingHighlightBlocks = [:]
        currentSearchHitIndex = -1; lastCompletedSearchQuery = ""
        searchResultRevision &+= 1
    }

    func requestSearchStep(_ delta: Int) {
        guard searchPresented, !searchHits.isEmpty else { return }
        searchStepCommand = (searchStepCommand.revision &+ 1, delta)
    }

    func stepSearchHit(_ delta: Int) -> SearchHit? {
        guard !searchHits.isEmpty else { currentSearchHitIndex = -1; return nil }
        if currentSearchHitIndex < 0 || currentSearchHitIndex >= searchHits.count {
            currentSearchHitIndex = delta >= 0 ? 0 : searchHits.count - 1
        } else {
            let count = searchHits.count
            currentSearchHitIndex = (currentSearchHitIndex + delta % count + count) % count
        }
        return searchHits[currentSearchHitIndex]
    }

    func search(debounced: Bool = false) {
        searchTask?.cancel()
        searchRevision += 1; let revision = searchRevision
        let query = searchQuery.trimmingCharacters(in: .whitespacesAndNewlines)
        guard let selectedDocument, !query.isEmpty else {
            searchHits = []; pdfHighlightRanges = [:]; readingHighlightBlocks = [:]
            currentSearchHitIndex = -1; lastCompletedSearchQuery = ""
            searchResultRevision &+= 1
            return
        }
        let url = selectedDocument.originalURL
        let inputSHA256 = selectedDocument.inputSHA256
        let mode = readingMode
        let scope = searchScope
        let reading = structuredReading
        let index = searchIndex
        searchTask = Task(priority: .userInitiated) {
            if debounced {
                try? await Task.sleep(nanoseconds: 180_000_000)
                if Task.isCancelled { return }
            }
            let searchOrig = (scope == .all || scope == .original) && (mode != .translated || reading == nil || scope == .original)
            let searchTrans = (scope == .all || scope == .translation) && reading != nil && (mode != .original || scope == .translation)
            var combinedHits: [SearchHit] = []
            var pdfRanges: [Int: [NSRange]] = [:]
            var readingBlocks: [Int: Set<String>] = [:]
            if searchOrig {
                if let (origHits, ranges) = try? await index.searchOriginal(url: url, inputSHA256: inputSHA256, query: query) {
                    combinedHits.append(contentsOf: origHits)
                    pdfRanges = ranges
                }
            }
            guard !Task.isCancelled else { return }
            if searchTrans, let reading {
                let transOutcome = await withTaskCancellationHandler {
                    await Task.detached(priority: .userInitiated) {
                        try? DocumentSearchIndex.searchStructured(reading: reading, query: query)
                    }.value
                } onCancel: {}
                if let (transHits, blocks) = transOutcome {
                    combinedHits.append(contentsOf: transHits)
                    readingBlocks = blocks
                }
            }
            combinedHits.sort { lhs, rhs in
                if lhs.page != rhs.page { return lhs.page < rhs.page }
                return lhs.source == .original && rhs.source == .translation
            }
            guard !Task.isCancelled, revision == searchRevision else { return }
            searchHits = combinedHits
            pdfHighlightRanges = pdfRanges
            readingHighlightBlocks = readingBlocks
            lastCompletedSearchQuery = query
            currentSearchHitIndex = combinedHits.isEmpty ? -1 : 0
            searchResultRevision &+= 1
        }
    }

    func reloadStructuredReading(navigateToFirst: Bool = false, preserveCurrent: Bool = false) {
        readingLoadGeneration &+= 1
        let generation = readingLoadGeneration
        if !preserveCurrent { structuredReading = nil }
        readingLoadError = nil
        guard let record = selectedDocument, let url = record.readingURL else {
            structuredReading = nil; readingLoading = false; return
        }
        readingLoading = !preserveCurrent
        Task {
            let result = await Task.detached(priority: .userInitiated) {
                Result { try StructuredReadingDocument.load(url, for: record) }
            }.value
            guard generation == readingLoadGeneration, selectedID == record.id,
                  selectedDocument?.readingPath == record.readingPath else { return }
            readingLoading = false
            switch result {
            case .success(var reading):
                structuredReading = reading
                if searchPresented && !searchQuery.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                    search()
                }
                if navigateToFirst, !reading.selectedPages.contains(page), let first = reading.selectedPages.first {
                    page = first
                    // Page reports from scrolling do not move PDFKit. Completion
                    // must also issue an explicit navigation request for the source.
                    readingNavigationRequest = PDFPageNavigation(page: first)
                }
                // Older immutable drafts already contain the cleared background needed to measure their lines.
                if reading.pages.contains(where: \.needsLayoutMeasurement) {
                    let initialSHA = await Task.detached(priority: .utility) {
                        try? DocumentRepository.sha256(url)
                    }.value
                    let request = WorkerRequest(action: "reading_layout", inputPath: record.inputPath, readingPath: url.path)
                    guard let result = try? await EngineRunner(location: try EngineLocation.find()).run(request),
                          let edges = result.layoutRightEdges, generation == readingLoadGeneration,
                          selectedID == record.id,
                          selectedDocument?.readingPath == record.readingPath else { return }
                    var updatedPages = reading.pages
                    for index in updatedPages.indices {
                        let key = String(updatedPages[index].pageNumber)
                        if let measured = edges[key] {
                            updatedPages[index].layoutRightEdges = measured
                            updatedPages[index].cellLayouts = result.cellLayouts?[key] ?? [:]
                        }
                    }
                    reading.pages = updatedPages
                    structuredReading = reading
                    if let repository, let initialSHA,
                       activeJobDocumentID != record.id,
                       let current = documents.first(where: { $0.id == record.id }),
                       current.readingPath == record.readingPath,
                       current.attemptID == record.attemptID,
                       current.status != .running, current.status != .cancelling {
                        let expectedPath = url.path
                        let cellLayouts = result.cellLayouts
                        Task.detached(priority: .utility) {
                            try? repository.persistReadingLayoutUpgrade(
                                document: current,
                                expectedReadingPath: expectedPath,
                                expectedReadingSHA256: initialSHA,
                                layoutRightEdges: edges,
                                cellLayouts: cellLayouts
                            )
                        }
                    }
                }
            case .failure(let error): readingLoadError = error.localizedDescription
            }
        }
    }

    func retryReadingBlock(_ block: StructuredReadingBlock) {
        guard let document = selectedDocument, let reading = structuredReading, document.readingPath != nil, block.canRetranslate else { return }
        startTranslation(sourceLanguage: reading.sourceLanguage, targetLanguage: reading.targetLanguage,
                         pages: nil, scope: .retry(pages: [], blocks: [block.id]))
    }

    func retryReadingPage(_ pageNumber: Int) {
        guard let document = selectedDocument, let reading = structuredReading, document.readingPath != nil,
              pageNumber >= 1, pageNumber <= document.pageCount,
              reading.selectedPages.contains(pageNumber) else { return }
        startTranslation(sourceLanguage: reading.sourceLanguage, targetLanguage: reading.targetLanguage,
                         pages: nil, scope: .retry(pages: [pageNumber - 1], blocks: []))
    }

    func retryAllFailedBlocks() {
        guard let document = selectedDocument, let reading = structuredReading, document.readingPath != nil else { return }
        let pages = Array(reading.retryablePageIndices.prefix(Self.translationBatchLimit))
        let ids = Array(reading.retryableBlockIDs.prefix(1000))
        guard !pages.isEmpty || !ids.isEmpty else { return }
        startTranslation(sourceLanguage: reading.sourceLanguage, targetLanguage: reading.targetLanguage,
                         pages: nil, scope: .retry(pages: pages, blocks: ids))
    }

    func updateReadingBlock(id: String, text: String) throws {
        guard let repository, let document = selectedDocument else { throw BridgeError.message("文档库不可用。") }
        guard !isWorkerBusy else { throw BridgeError.message("请等待当前任务结束后再修改译文。") }
        let (updatedRecord, updatedReading) = try repository.updateReadingBlock(document: document, blockID: id, translatedText: text)
        try replaceRecord(updatedRecord)
        structuredReading = updatedReading
        if searchPresented && !searchQuery.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            search()
        }
        statusMessage = "已保存译文修改。"
    }

    struct AddTermRequest: Identifiable {
        let id = UUID()
        var source: String
        var target: String = ""
        var context: String = ""
        var translatedContext: String = ""
    }

    /// Zero-cost local preview of how many blocks in the open reading draft match `source`.
    func previewTermImpact(source: String) -> (matchedBlocks: Int, protectedEditedBlocks: Int) {
        let term = source.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !term.isEmpty, let reading = structuredReading else { return (0, 0) }
        let escaped = NSRegularExpression.escapedPattern(for: term)
        let isLatin = term.unicodeScalars.allSatisfy { $0.isASCII }
        let isAcronym = isLatin && term.rangeOfCharacter(from: .uppercaseLetters) != nil
            && term.rangeOfCharacter(from: .lowercaseLetters) == nil && term.count >= 2
        let pattern: String
        if isLatin && term.first?.isLetter == true && term.last?.isLetter == true {
            pattern = "\\b\(escaped)(?:s|es|ed|ing)?\\b"
        } else {
            pattern = escaped
        }
        guard let regex = try? NSRegularExpression(pattern: pattern, options: isAcronym ? [] : [.caseInsensitive]) else {
            return (0, 0)
        }
        var matched = 0, protectedEdited = 0
        for page in reading.pages {
            for block in page.blocks {
                guard !["formula", "figure", "code"].contains(block.kind),
                      block.sourceType != "page_number", block.sourceType != "native_table" else { continue }
                let text = block.sourceText
                let range = NSRange(text.startIndex..., in: text)
                guard regex.firstMatch(in: text, range: range) != nil else { continue }
                if block.editedByUser == true {
                    protectedEdited += 1
                } else {
                    matched += 1
                }
            }
        }
        return (matched, protectedEdited)
    }

    /// Own glossaries that suit the current draft's languages, for adding a term while reading.
    var writableGlossaries: [Glossary] {
        let source = structuredReading?.sourceLanguage ?? selectedDocument?.sourceLanguage ?? "en"
        let target = structuredReading?.targetLanguage ?? selectedDocument?.targetLanguage ?? "zh"
        return glossaries.user.filter { $0.applies(source: source, target: target) }
    }

    /// Adds a term to an own glossary (or a new one for this document), links it to the
    /// document's draft, and optionally re-translates the paragraphs that contain it.
    func addTerm(source: String, target: String, glossaryID: String?, retranslate: Bool) throws {
        guard let document = selectedDocument else { throw BridgeError.message("请先选择文档。") }
        let term = source.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !term.isEmpty, term.count <= 200, target.count <= 200 else { throw BridgeError.message("原文不能为空，原文和译文各最多 200 字符。") }
        let languages = (structuredReading?.sourceLanguage ?? document.sourceLanguage, structuredReading?.targetLanguage ?? document.targetLanguage)
        var chosen = glossaryID
        try changeGlossaries { library in
            if chosen == nil {
                let name = ((document.name as NSString).deletingPathExtension + " 术语")
                chosen = try library.create(name: name, sourceLanguage: languages.0, targetLanguage: languages.1).id
            }
            try library.addEntry(chosen!, source: term, target: target)
        }
        var record = document
        var ids = record.glossaryIDs ?? []
        if let chosen, !ids.contains(chosen) { ids.append(chosen) }
        record.glossaryIDs = ids
        try replaceRecord(record)
        if retranslate, record.readingPath != nil {
            startTranslation(sourceLanguage: languages.0, targetLanguage: languages.1, pages: nil, scope: .retryTerms([term]))
        }
    }

    /// Links an own glossary to the selected document's draft, for its retries and later runs.
    func linkGlossaryToSelectedDocument(_ id: String) {
        guard var record = selectedDocument else { return }
        var ids = record.glossaryIDs ?? []
        guard !ids.contains(id) else { return }
        ids.append(id); record.glossaryIDs = ids
        do { try replaceRecord(record) } catch { errorMessage = error.localizedDescription }
    }

    /// Asks the engine for candidate terms of the selected document; nothing is saved here.
    func suggestTerms(excluding text: String, limit: Int = 60) async throws -> [TermSuggestion] {
        guard let document = selectedDocument else { throw BridgeError.message("请先选择文档。") }
        guard let service = activeService else { throw BridgeError.message("请先配置翻译服务。") }
        try service.validate()
        let apiKey = try await key(for: service)
        if service.kind == .openAI && apiKey.isEmpty { throw BridgeError.message("请在翻译服务设置中填写 API Key。") }
        let reading = structuredReading
        let request = WorkerRequest(action: "suggest_terms", inputPath: document.inputPath,
                                    sourceLanguage: reading?.sourceLanguage ?? document.sourceLanguage,
                                    targetLanguage: reading?.targetLanguage ?? document.targetLanguage,
                                    service: EngineService(configuration: service, apiKey: apiKey),
                                    readingPath: document.readingPath, glossary: text.isEmpty ? nil : text,
                                    limit: limit)
        let result = try await EngineRunner(location: try EngineLocation.find()).run(request) { _ in }
        return result.terms ?? []
    }

    /// Opens a document at a page, from a library search hit.
    func openDocument(_ id: UUID, page target: Int, translation: Bool) {
        selectDocument(id)
        guard let document = selectedDocument, document.id == id else { return }
        page = max(1, min(document.pageCount, target))
        readingMode = translation && document.hasTranslation ? .dual : readingMode
        readingNavigationRequest = PDFPageNavigation(page: page)
    }

    func reloadGlossaries() {
        guard let repository else { return }
        let builtIn = (try? EngineLocation.find())?.worker.deletingLastPathComponent().appendingPathComponent("glossaries")
        do { glossaries = try GlossaryLibrary.load(root: repository.root, builtInDirectory: builtIn) }
        catch { errorMessage = error.localizedDescription }
    }
    /// Saves a changed copy first, so a failed write leaves the shown glossaries unchanged.
    func changeGlossaries(_ change: (inout GlossaryLibrary) throws -> Void) throws {
        guard let repository else { throw BridgeError.message("文档库不可用。") }
        var copy = glossaries
        try change(&copy)
        try copy.save(root: repository.root)
        glossaries = copy
    }
    func hasProtectedCredential(for id: UUID) -> Bool {
        credentials?.hasProtectedEnvelope(for: id) == true
    }

    func key(for service: ServiceConfiguration) async throws -> String {
        guard let credentials else { throw BridgeError.message("文档库不可用，无法读取 API Key。") }
        return try await credentials.key(for: service, saved: services.first { $0.id == service.id })
    }

    func saveService(_ service: ServiceConfiguration, apiKey: String?) throws {
        guard let repository, let credentials else { throw BridgeError.message("本地存储不可用，无法保存服务。请先修复启动时报告的数据目录错误。") }
        let value = service.normalized(); try value.validate()
        let id = value.id
        var updated = services
        if let index = updated.firstIndex(where: { $0.id == id }) { updated[index] = value }
        else { updated.append(value) }
        try credentials.save(value, replacing: services.first { $0.id == id }, apiKey: apiKey) {
            try repository.savePreferences(AppPreferences(services: updated, activeServiceID: id))
        }
        services = updated; activeServiceID = id
    }
    func deleteService(_ id: UUID) throws {
        guard let repository, let credentials else { throw BridgeError.message("本地存储不可用，无法删除服务。") }
        guard services.count > 1 else { throw BridgeError.message("至少保留一个翻译服务配置。") }
        guard let service = services.first(where: { $0.id == id }) else { return }
        let updated = services.filter { $0.id != id }
        let active = activeServiceID == id ? updated.first?.id : activeServiceID
        try credentials.remove(for: service) {
            try repository.savePreferences(AppPreferences(services: updated, activeServiceID: active))
        }
        services = updated; activeServiceID = active
    }
    private func replaceRecord(_ record: DocumentRecord) throws {
        guard let repository else { throw BridgeError.message("本地存储不可用，无法保存任务记录。") }
        var updated = documents
        guard let index = updated.firstIndex(where: { $0.id == record.id }) else { throw BridgeError.message("文档记录不存在。") }
        updated[index] = record
        try repository.saveDocuments(updated); documents = updated
    }
}

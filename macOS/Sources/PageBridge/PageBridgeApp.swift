import AppKit
import SwiftUI
import Combine
import PageBridgeCore

@main
struct PageBridgeApp: App {
    @StateObject private var model = AppModel()
    @StateObject private var updater = UpdateController()
    @NSApplicationDelegateAdaptor(AppDelegate.self) private var delegate
    var body: some Scene {
        WindowGroup("PageBridge") {
            ContentView(model: model)
                .pageBridgeWindowChrome()
                .frame(minWidth: 1100, minHeight: 740)
                .onAppear {
                    delegate.model = model
                    delegate.updater = updater
                    updater.start(model: model)
                    NSApp.activate(ignoringOtherApps: true)
                }
                .onOpenURL { model.importURLs([$0]) }
        }
        .defaultSize(width: 1480, height: 960)
        .windowToolbarStyle(.unifiedCompact)
        .commands {
            CommandGroup(after: .appInfo) {
                UpdateMenu(updater: updater)
            }
            CommandGroup(replacing: .newItem) {
                Button("添加 PDF…") { model.importPDFs() }.keyboardShortcut("o")
                Button("导出译文 PDF") { model.exportSelected(.translated) }.keyboardShortcut("e", modifiers: [.command, .shift]).disabled(!model.canExport(.translated))
                Button("导出并排双语 PDF") { model.exportSelected(.bilingualSideBySide) }.disabled(!model.canExport(.bilingualSideBySide))
                Button("导出交错双语 PDF") { model.exportSelected(.bilingual) }.disabled(!model.canExport(.bilingual))
                Button("导出双语 Markdown…") { model.exportSelected(.markdownBilingual) }.disabled(!model.canExport(.markdownBilingual))
            }
            CommandGroup(replacing: .appSettings) {
                Button("翻译服务…") { model.settingsPresented = true }.keyboardShortcut(",")
                Button("组件与缓存…") { model.cacheSettingsPresented = true }.disabled(model.libraryDataRoot == nil)
                Button("术语表…") { model.glossaryManagerPresented = true }
            }
            CommandGroup(after: .textEditing) {
                Button("搜索文档") { model.searchPresented = true }.keyboardShortcut("f").disabled(model.selectedDocument == nil)
                Button("查找下一项") { model.requestSearchStep(1) }.keyboardShortcut("g").disabled(!model.searchPresented || model.searchHits.isEmpty)
                Button("查找上一项") { model.requestSearchStep(-1) }.keyboardShortcut("g", modifiers: [.command, .shift]).disabled(!model.searchPresented || model.searchHits.isEmpty)
                Button("搜索全部文档…") { model.librarySearchPresented = true }.keyboardShortcut("f", modifiers: [.command, .shift])
                Button("加入术语…") { model.addTermRequest = .init(source: model.activeSelectionText) }.keyboardShortcut("d", modifiers: [.command, .shift]).disabled(model.selectedDocument == nil)
            }
            CommandGroup(after: .toolbar) {
                Divider()
                Button("放大") { model.zoom = min(3.0, model.zoom + 0.25) }.keyboardShortcut("=", modifiers: .command).disabled(model.selectedDocument == nil)
                Button("缩小") { model.zoom = max(0.5, model.zoom - 0.25) }.keyboardShortcut("-", modifiers: .command).disabled(model.selectedDocument == nil)
                Button("适合宽度") { model.zoom = 1.0 }.keyboardShortcut("0", modifiers: .command).disabled(model.selectedDocument == nil)
            }
        }
    }
}

@MainActor
final class AppDelegate: NSObject, NSApplicationDelegate {
    weak var model: AppModel?
    weak var updater: UpdateController?
    private var termination: AnyCancellable?
    func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {
        // A local export loses nothing; stop it so its worker does not outlive the app.
        model?.cancelExport()
        model?.minerUUpdateRunner?.cancel()
        guard let model, model.isTranslating else { return .terminateNow }
        // A translation may start after Sparkle's earlier idle check. In that
        // race, cancel the update termination rather than offer to cancel work.
        if updater?.isRelaunchingForUpdate == true { return .terminateCancel }
        let alert = NSAlert(); alert.messageText = "翻译仍在进行"
        alert.informativeText = "退出会取消当前翻译。已发送的在线 API 请求可能仍计费。"
        alert.addButton(withTitle: "取消翻译并退出"); alert.addButton(withTitle: "继续翻译")
        guard alert.runModal() == .alertFirstButtonReturn else { return .terminateCancel }
        // The job may have finished while the confirmation was on screen.
        guard model.isTranslating else { return .terminateNow }
        termination = replyWhenTranslationStops(model.$isTranslating) {
            sender.reply(toApplicationShouldTerminate: true)
        }
        model.cancelTranslation()
        return .terminateLater
    }
    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { false }
}

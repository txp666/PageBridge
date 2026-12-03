import AppKit
import Combine
import XCTest
@testable import PageBridgeCore

final class TranslationTerminationTests: XCTestCase {
    private final class Translation {
        @Published var running = true
    }

    @MainActor
    func testCancellationRepliesOnceInAppKitTerminationModeAfterStateSettles() {
        let translation = Translation()
        var replies = 0
        let observation = replyWhenTranslationStops(translation.$running) {
            XCTAssertFalse(translation.running)
            XCTAssertEqual(RunLoop.current.currentMode, .modalPanel)
            replies += 1
        }
        defer { observation.cancel() }
        translation.running = false
        translation.running = false
        XCTAssertEqual(replies, 0, "The delegate must return terminateLater before replying")

        let deadline = Date(timeIntervalSinceNow: 1)
        let timer = Timer(timeInterval: 0.01, repeats: true) { _ in }
        RunLoop.main.add(timer, forMode: .modalPanel)
        defer { timer.invalidate() }
        while replies == 0 && Date() < deadline {
            _ = RunLoop.main.run(mode: .modalPanel, before: Date(timeIntervalSinceNow: 0.01))
        }
        XCTAssertEqual(replies, 1)
    }
}

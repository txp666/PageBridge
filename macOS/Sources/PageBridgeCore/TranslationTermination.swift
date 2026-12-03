import AppKit
import Combine

@MainActor
public func replyWhenTranslationStops(_ isTranslating: Published<Bool>.Publisher,
                                      reply: @escaping @MainActor @Sendable () -> Void) -> AnyCancellable {
    isTranslating.first(where: { !$0 }).sink { _ in
        // AppKit waits for a terminateLater reply in modal-panel mode. Defer
        // the reply until the model has finished saving and updating its state.
        RunLoop.main.perform(inModes: [.modalPanel]) {
            MainActor.assumeIsolated { reply() }
        }
    }
}

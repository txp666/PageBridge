import Foundation

/// Resolves keys only for explicit API operations and shares an authorization across callers.
@MainActor
public final class ServiceCredentials {
    private let directory: URL
    private let access: CredentialAccess
    private var cache: [UUID: (service: ServiceConfiguration, key: String)] = [:]
    private var reads: [UUID: (service: ServiceConfiguration, task: Task<String, Error>)] = [:]

    public convenience init(root: URL) {
        self.init(root: root, access: MacCredentialAccess())
    }

    init(root: URL, access: CredentialAccess) {
        directory = root.appendingPathComponent("credentials", isDirectory: true)
        self.access = access
    }

    public func key(for service: ServiceConfiguration, saved: ServiceConfiguration?) async throws -> String {
        guard let saved, saved.id == service.id, saved.hasSameCredentialDestination(as: service) else {
            throw BridgeError.message("服务地址已改变，请保存新的 API Key 后重试。")
        }
        guard saved.kind == .openAI else { return "" }
        if let key = cachedKey(for: saved) { return key }
        if let read = reads[saved.id] {
            guard read.service.hasSameCredentialDestination(as: saved) else { throw Self.busy }
            return try await read.task.value
        }
        let task = Task { @MainActor in
            let key = try await loadKey(for: saved)
            if !key.isEmpty { cache[saved.id] = (saved, key) }
            return key
        }
        reads[saved.id] = (saved, task)
        defer { reads[saved.id] = nil }
        return try await task.value
    }

    public func hasProtectedEnvelope(for id: UUID) -> Bool {
        FileManager.default.fileExists(atPath: credentialFile(for: id).path)
    }

    private func prefersTouchID(for service: ServiceConfiguration) -> Bool {
        service.credentialProtection != .keychain && access.hasTouchID
    }

    private func loadKey(for service: ServiceConfiguration) async throws -> String {
        let file = credentialFile(for: service.id)
        if service.credentialProtection == .keychain {
            if let key = try access.readKeychain(service.id), !key.isEmpty {
                if FileManager.default.fileExists(atPath: file.path) {
                    try? writeProtected(nil, to: file)
                }
                return key
            }
        }
        if let data = try protectedData(at: file) {
            let key = try await access.unlock(data, for: service)
            if service.credentialProtection == .keychain && !key.isEmpty {
                do {
                    try access.writeKeychain(key, for: service.id)
                    try? writeProtected(nil, to: file)
                } catch {}
            }
            return key
        }
        guard let key = try access.readKeychain(service.id), !key.isEmpty else { return "" }
        if prefersTouchID(for: service) {
            // A failed migration must leave the working Keychain item available.
            do { try writeProtected(access.seal(key, for: service), to: file) }
            catch { return key }
            try? access.deleteKeychain(service.id, allowAuthentication: false)
        }
        return key
    }

    /// A nil key preserves the existing credential while changing service settings.
    public func save(_ service: ServiceConfiguration, replacing previous: ServiceConfiguration?, apiKey: String?,
                     commit: () throws -> Void) throws {
        if service.kind == .ollama {
            if let previous, previous.kind == .openAI {
                try remove(for: previous, commit: commit)
            } else { try commit() }
        } else if let apiKey {
            let key = try ServiceConnectionTester.cleanAPIKey(apiKey, kind: service.kind)
            try changeKey(to: key, for: service, previous: previous, commit: commit)
        } else {
            guard let previous, previous.id == service.id, previous.hasSameCredentialDestination(as: service) else {
                throw BridgeError.message("请填写此服务的 API Key。")
            }
            try commit()
        }
    }

    public func remove(for service: ServiceConfiguration, commit: () throws -> Void) throws {
        guard service.kind == .openAI else { try commit(); return }
        try changeKey(to: nil, for: service, previous: service, commit: commit)
    }

    private func changeKey(to key: String?, for service: ServiceConfiguration, previous: ServiceConfiguration?,
                           commit: () throws -> Void) throws {
        let id = service.id
        guard reads[id] == nil else { throw Self.busy }
        let file = credentialFile(for: id)
        let oldData = try protectedData(at: file)
        if key != nil, service.credentialProtection == .touchID, !access.hasTouchID {
            throw BridgeError.message("当前无法使用 Touch ID（例如处于合盖模式），请打开指纹识别后保存，或将“密钥保护”切换为“登录钥匙串”。")
        }
        if let key, prefersTouchID(for: service) {
            let data = try access.seal(key, for: service)
            try writeProtected(data, to: file)
            do { try commit() }
            catch {
                cache[id] = nil
                try writeProtected(oldData, to: file)
                throw error
            }
            if previous?.kind == .openAI && oldData == nil {
                try? access.deleteKeychain(id, allowAuthentication: false)
            }
        } else if key == nil && oldData != nil {
            try writeProtected(nil, to: file)
            do { try commit() }
            catch {
                cache[id] = nil
                try writeProtected(oldData, to: file)
                throw error
            }
            if previous?.kind == .openAI {
                try? access.deleteKeychain(id, allowAuthentication: false)
            }
        } else if let key, oldData != nil {
            // Switching an existing Touch ID profile to Login Keychain or overwriting in clamshell mode.
            try access.writeKeychain(key, for: id)
            do { try commit() }
            catch {
                cache[id] = nil
                try? access.deleteKeychain(id, allowAuthentication: false)
                throw error
            }
            try? writeProtected(nil, to: file)
        } else {
            let oldKey: String?
            if let previous, previous.kind == .openAI {
                oldKey = try cachedKey(for: previous) ?? access.readKeychain(id)
            } else { oldKey = nil }
            if key == oldKey {
                try commit()
            } else {
                try writeKeychain(key, for: id)
                do { try commit() }
                catch {
                    cache[id] = nil
                    try writeKeychain(oldKey, for: id)
                    throw error
                }
            }
        }
        cache[id] = key.map { (service, $0) }
    }

    private func cachedKey(for service: ServiceConfiguration) -> String? {
        guard let item = cache[service.id], item.service.hasSameCredentialDestination(as: service) else { return nil }
        return item.key
    }

    private func writeKeychain(_ key: String?, for id: UUID) throws {
        if let key { try access.writeKeychain(key, for: id) }
        else { try access.deleteKeychain(id, allowAuthentication: true) }
    }

    private func credentialFile(for id: UUID) -> URL {
        let legacy = directory.appendingPathComponent("deepseek-\(id.uuidString).json")
        if FileManager.default.fileExists(atPath: legacy.path) { return legacy }
        return directory.appendingPathComponent("api-key-\(id.uuidString).json")
    }

    private func protectedData(at file: URL) throws -> Data? {
        do { return try Data(contentsOf: file) }
        catch let error as CocoaError where error.code == .fileReadNoSuchFile { return nil }
    }

    private func writeProtected(_ data: Data?, to file: URL) throws {
        if let data {
            try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true,
                                                    attributes: [.posixPermissions: 0o700])
            try data.write(to: file, options: .atomic)
        } else {
            try FileManager.default.removeItem(at: file)
        }
    }

    private static var busy: BridgeError { .message("请完成正在进行的密钥授权后再更改配置。") }
}

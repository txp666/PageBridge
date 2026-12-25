import CryptoKit
import Foundation
import LocalAuthentication
import Security

/// Operations that cross the macOS Keychain or Secure Enclave boundary.
@MainActor
protocol CredentialAccess {
    var hasTouchID: Bool { get }
    func seal(_ key: String, for service: ServiceConfiguration) throws -> Data
    func unlock(_ data: Data, for service: ServiceConfiguration) async throws -> String
    func readKeychain(_ id: UUID) throws -> String?
    func writeKeychain(_ key: String, for id: UUID) throws
    func deleteKeychain(_ id: UUID, allowAuthentication: Bool) throws
}

@MainActor
final class MacCredentialAccess: CredentialAccess {
    private static let ciphersuite = HPKE.Ciphersuite.P256_SHA256_AES_GCM_256
    private static let reuseDuration: TimeInterval = 300
    private var cachedAuth: (context: LAContext, date: Date)?

    private struct Envelope: Codable {
        let privateKey: Data
        let encapsulatedKey: Data
        let ciphertext: Data
    }

    var hasTouchID: Bool {
        let context = LAContext()
        var reason: NSError?
        let available = context.canEvaluatePolicy(.deviceOwnerAuthenticationWithBiometrics, error: &reason)
        return SecureEnclave.isAvailable && context.biometryType == .touchID
            && (available || reason?.code == LAError.biometryLockout.rawValue)
    }

    func readKeychain(_ id: UUID) throws -> String? {
        try KeychainStore.read(serviceID: id)
    }

    func writeKeychain(_ key: String, for id: UUID) throws {
        try KeychainStore.save(key: key, serviceID: id)
    }

    func deleteKeychain(_ id: UUID, allowAuthentication: Bool) throws {
        try KeychainStore.delete(serviceID: id, allowAuthentication: allowAuthentication)
    }

    func seal(_ key: String, for service: ServiceConfiguration) throws -> Data {
        let context = try Self.touchIDContext()
        context.interactionNotAllowed = true
        guard let access = SecAccessControlCreateWithFlags(nil, kSecAttrAccessibleWhenUnlockedThisDeviceOnly,
            [.privateKeyUsage, .biometryCurrentSet], nil) else { throw ServiceCredentialError.unavailable }
        let enclaveKey = try SecureEnclave.P256.KeyAgreement.PrivateKey(accessControl: access, authenticationContext: context)
        var sender = try HPKE.Sender(recipientKey: enclaveKey.publicKey, ciphersuite: Self.ciphersuite, info: Self.contextInfo(service))
        let ciphertext = try sender.seal(Data(key.utf8))
        let envelope = Envelope(privateKey: enclaveKey.dataRepresentation, encapsulatedKey: sender.encapsulatedKey, ciphertext: ciphertext)
        return try JSONEncoder().encode(envelope)
    }

    private func decrypt(_ envelope: Envelope, for service: ServiceConfiguration, using context: LAContext) throws -> String {
        context.interactionNotAllowed = true
        let enclaveKey = try SecureEnclave.P256.KeyAgreement.PrivateKey(dataRepresentation: envelope.privateKey,
                                                                        authenticationContext: context)
        var recipient = try HPKE.Recipient(privateKey: enclaveKey, ciphersuite: Self.ciphersuite,
                                           info: Self.contextInfo(service), encapsulatedKey: envelope.encapsulatedKey)
        let plaintext = try recipient.open(envelope.ciphertext)
        guard let key = String(data: plaintext, encoding: .utf8), !key.isEmpty else { throw ServiceCredentialError.unreadable }
        return key
    }

    func unlock(_ data: Data, for service: ServiceConfiguration) async throws -> String {
        guard let envelope = try? JSONDecoder().decode(Envelope.self, from: data) else { throw ServiceCredentialError.unreadable }
        if let cached = cachedAuth, Date().timeIntervalSince(cached.date) < Self.reuseDuration {
            if let key = try? decrypt(envelope, for: service, using: cached.context) {
                return key
            }
            cached.context.invalidate()
            cachedAuth = nil
        }
        let context = try Self.touchIDContext()
        do {
            guard try await context.evaluatePolicy(.deviceOwnerAuthenticationWithBiometrics,
                                                    localizedReason: "读取已保存的 API Key（\(service.provider.title)）") else {
                context.invalidate()
                throw ServiceCredentialError.notAuthorized
            }
        } catch {
            context.invalidate()
            throw ServiceCredentialError.notAuthorized
        }
        try Task.checkCancellation()
        do {
            let key = try decrypt(envelope, for: service, using: context)
            cachedAuth?.context.invalidate()
            cachedAuth = (context, Date())
            return key
        } catch {
            context.invalidate()
            throw ServiceCredentialError.unreadable
        }
    }

    static func contextInfo(_ service: ServiceConfiguration) -> Data {
        // The original DeepSeek envelopes used this exact HPKE info string.
        let scope = service.provider == .deepSeek ? "DeepSeek/v1" : "API/v1/\(service.provider.rawValue)"
        return Data("PageBridge/\(scope)/\(service.id.uuidString)/\(service.normalized().baseURL)".utf8)
    }

    private static func touchIDContext() throws -> LAContext {
        let context = LAContext()
        context.localizedFallbackTitle = ""
        guard SecureEnclave.isAvailable,
              context.canEvaluatePolicy(.deviceOwnerAuthenticationWithBiometrics, error: nil),
              context.biometryType == .touchID else { throw ServiceCredentialError.unavailable }
        return context
    }
}

enum ServiceCredentialError: LocalizedError {
    case unavailable, notAuthorized, unreadable

    var errorDescription: String? {
        switch self {
        case .unavailable: "Touch ID 当前不可用。请确认指纹已设置，并连接支持 Touch ID 的键盘。"
        case .notAuthorized: "Touch ID 验证未完成，请重试。"
        case .unreadable: "已保护的 API Key 无法解锁。请在翻译服务设置中重新填写并保存密钥。"
        }
    }
}

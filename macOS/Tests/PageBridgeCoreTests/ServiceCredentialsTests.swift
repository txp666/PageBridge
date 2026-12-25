import CryptoKit
import XCTest
@testable import PageBridgeCore

final class ServiceCredentialsTests: XCTestCase {
    private var root: URL!

    override func setUpWithError() throws {
        root = FileManager.default.temporaryDirectory.appendingPathComponent("PageBridge-credentials-\(UUID())")
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: false)
    }

    override func tearDownWithError() throws { try FileManager.default.removeItem(at: root) }

    @MainActor
    func testEachOnlineProviderMigratesOnceAndSharesConcurrentUnlocksAfterRelaunch() async throws {
        for provider in ServiceProvider.allCases where provider.kind == .openAI {
            let service = ServiceConfiguration.preset(provider)
            let access = TestCredentialAccess()
            let expected = "test-only-\(provider.rawValue)"
            access.items[service.id] = expected
            let first = ServiceCredentials(root: root, access: access)
            let value = try await first.key(for: service, saved: service)
            XCTAssertEqual(value, expected)
            XCTAssertEqual(access.reads, 1)
            XCTAssertEqual(access.deletions, [false])
            XCTAssertNil(access.items[service.id])
            let stored = root.appendingPathComponent("credentials/api-key-\(service.id.uuidString).json")
            XCTAssertNil(try Data(contentsOf: stored).range(of: Data(expected.utf8)))

            let next = ServiceCredentials(root: root, access: access)
            async let translation = next.key(for: service, saved: service)
            async let assistant = next.key(for: service, saved: service)
            let responses = try await [translation, assistant]
            XCTAssertEqual(responses, [expected, expected])
            let anotherBatch = try await next.key(for: service, saved: service)
            XCTAssertEqual(anotherBatch, expected)
            XCTAssertEqual(access.unlocks, 1)
            XCTAssertEqual(access.reads, 1)
            XCTAssertEqual(access.seals, 1)
        }
    }

    @MainActor
    func testEditingSettingsRequiresNoCredentialsAndChangedDestinationCannotReuseKey() async throws {
        let service = ServiceConfiguration.preset(.openAI)
        let access = TestCredentialAccess()
        access.items[service.id] = "original"
        let credentials = ServiceCredentials(root: root, access: access)
        var edited = service
        edited.model = "another-model"
        var commits = 0
        try credentials.save(edited, replacing: service, apiKey: nil) { commits += 1 }
        let local = ServiceConfiguration.preset(.ollama)
        try credentials.save(local, replacing: nil, apiKey: nil) { commits += 1 }
        let localValue = try await credentials.key(for: local, saved: local)
        XCTAssertEqual(localValue, "")
        try credentials.remove(for: local) { commits += 1 }

        let other = edited.selectingProvider(.custom)
        XCTAssertThrowsError(try credentials.save(other, replacing: edited, apiKey: nil) { commits += 1 })
        do {
            _ = try await credentials.key(for: other, saved: edited)
            XCTFail("A draft with a different API destination must not read the saved key")
        } catch {}
        XCTAssertEqual(commits, 3)
        XCTAssertEqual(access.reads + access.seals + access.unlocks + access.writes, 0)
        XCTAssertTrue(access.deletions.isEmpty)
    }

    @MainActor
    func testUnavailableTouchIDAndFailedMigrationKeepTheAuthorizedKeychainItem() async throws {
        let service = ServiceConfiguration.preset(.openAI)
        for available in [false, true] {
            let access = TestCredentialAccess()
            access.hasTouchID = available
            access.failSeal = true
            access.items[service.id] = "legacy"
            let credentials = ServiceCredentials(root: root, access: access)
            for _ in 0..<2 {
                let key = try await credentials.key(for: service, saved: service)
                XCTAssertEqual(key, "legacy")
            }
            XCTAssertEqual(access.reads, 1)
            XCTAssertEqual(access.items[service.id], "legacy")
            XCTAssertTrue(access.deletions.isEmpty)
            XCTAssertEqual(access.seals, available ? 1 : 0)
        }
    }

    @MainActor
    func testExistingDeepSeekEnvelopeUsesOriginalBindingAndNeverFallsBackWhenUnlockIsDenied() async throws {
        let service = ServiceConfiguration.preset(.deepSeek)
        let access = TestCredentialAccess()
        access.items[service.id] = "obsolete"
        let info = Data("PageBridge/DeepSeek/v1/\(service.id.uuidString)/\(service.normalized().baseURL)".utf8)
        XCTAssertEqual(MacCredentialAccess.contextInfo(service), info)
        let folder = root.appendingPathComponent("credentials")
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        let file = folder.appendingPathComponent("deepseek-\(service.id.uuidString).json")
        try access.seal("protected", for: service).write(to: file)

        let credentials = ServiceCredentials(root: root, access: access)
        access.failUnlock = true
        do {
            _ = try await credentials.key(for: service, saved: service)
            XCTFail("Denied biometric access must fail the request")
        } catch {}
        XCTAssertEqual(access.reads, 0)
        access.failUnlock = false
        let retried = try await credentials.key(for: service, saved: service)
        XCTAssertEqual(retried, "protected")
        XCTAssertEqual(access.unlocks, 2)
    }

    @MainActor
    func testReplacingAndRemovingCredentialsRollBackIfPreferencesCannotBeWritten() async throws {
        for protected in [false, true] {
            let access = TestCredentialAccess()
            access.hasTouchID = protected
            let service = ServiceConfiguration.preset(.openAI)
            let credentials = ServiceCredentials(root: root, access: access)
            try credentials.save(service, replacing: nil, apiKey: "first") {}
            var tenant = service.selectingProvider(.custom)
            tenant.baseURL = "https://example.com/tenant-b"
            XCTAssertThrowsError(try credentials.save(tenant, replacing: service, apiKey: "wrong") { throw TestError.failed })
            var verified = try await credentials.key(for: service, saved: service)
            XCTAssertEqual(verified, "first")

            try credentials.save(tenant, replacing: service, apiKey: "second") {}
            XCTAssertThrowsError(try credentials.remove(for: tenant) { throw TestError.failed })
            let restarted = ServiceCredentials(root: root, access: access)
            verified = try await restarted.key(for: tenant, saved: tenant)
            XCTAssertEqual(verified, "second")
            try restarted.save(tenant.selectingProvider(.ollama), replacing: tenant, apiKey: nil) {}
            let removed = try await restarted.key(for: tenant, saved: tenant)
            XCTAssertEqual(removed, "")
            XCTAssertNil(access.items[service.id])
        }
    }

    @MainActor
    func testKeychainModeSkipsTouchIDAndClamshellOverwriteRecoversEnvelope() async throws {
        let access = TestCredentialAccess()
        access.hasTouchID = true
        var service = ServiceConfiguration.preset(.openAI)
        service.credentialProtection = .keychain
        let credentials = ServiceCredentials(root: root, access: access)
        try credentials.save(service, replacing: nil, apiKey: "silent-key") {}
        XCTAssertEqual(access.seals, 0)
        XCTAssertEqual(access.writes, 1)
        XCTAssertFalse(credentials.hasProtectedEnvelope(for: service.id))

        let restarted = ServiceCredentials(root: root, access: access)
        let loaded = try await restarted.key(for: service, saved: service)
        XCTAssertEqual(loaded, "silent-key")
        XCTAssertEqual(access.unlocks, 0)
        XCTAssertEqual(access.seals, 0)

        // Seal a profile under explicit Touch ID: clamshell mode must fail closed instead of silently downgrading.
        var touchProfile = ServiceConfiguration.preset(.deepSeek)
        touchProfile.credentialProtection = .touchID
        try restarted.save(touchProfile, replacing: nil, apiKey: "sealed-key") {}
        XCTAssertTrue(restarted.hasProtectedEnvelope(for: touchProfile.id))
        access.hasTouchID = false
        XCTAssertThrowsError(try restarted.save(touchProfile, replacing: touchProfile, apiKey: "clamshell-new-key") {})
        XCTAssertTrue(restarted.hasProtectedEnvelope(for: touchProfile.id))
        XCTAssertNil(access.items[touchProfile.id])

        // Legacy .automatic profile or explicit switch to .keychain recovers cleanly in clamshell mode.
        var autoProfile = touchProfile
        autoProfile.credentialProtection = .automatic
        try restarted.save(autoProfile, replacing: touchProfile, apiKey: "clamshell-new-key") {}
        XCTAssertFalse(restarted.hasProtectedEnvelope(for: autoProfile.id))
        XCTAssertEqual(access.items[autoProfile.id], "clamshell-new-key")
        let afterClamshell = ServiceCredentials(root: root, access: access)
        let clamshellKey = try await afterClamshell.key(for: autoProfile, saved: autoProfile)
        XCTAssertEqual(clamshellKey, "clamshell-new-key")
    }

    @MainActor
    func testExplicitMigrationFromTouchIDEnvelopeToKeychainFailsClosedOnDenial() async throws {
        let access = TestCredentialAccess()
        access.hasTouchID = true
        var service = ServiceConfiguration.preset(.openAI)
        service.credentialProtection = .touchID
        let credentials = ServiceCredentials(root: root, access: access)
        try credentials.save(service, replacing: nil, apiKey: "migrate-me") {}
        XCTAssertTrue(credentials.hasProtectedEnvelope(for: service.id))

        service.credentialProtection = .keychain
        let restarted = ServiceCredentials(root: root, access: access)
        access.failUnlock = true
        do {
            _ = try await restarted.key(for: service, saved: service)
            XCTFail("Denied unlock must fail closed even when credentialProtection is .keychain")
        } catch {}
        XCTAssertTrue(restarted.hasProtectedEnvelope(for: service.id))
        XCTAssertNil(access.items[service.id])

        access.failUnlock = false
        let migrated = try await restarted.key(for: service, saved: service)
        XCTAssertEqual(migrated, "migrate-me")
        XCTAssertFalse(restarted.hasProtectedEnvelope(for: service.id))
        XCTAssertEqual(access.items[service.id], "migrate-me")

        // If a Keychain item already exists for a .keychain profile alongside a leftover envelope,
        // Keychain is authoritative and never resurrects the stale envelope key.
        var leftover = ServiceConfiguration.preset(.openAI)
        leftover.credentialProtection = .touchID
        try restarted.save(leftover, replacing: nil, apiKey: "stale-envelope-key") {}
        XCTAssertTrue(restarted.hasProtectedEnvelope(for: leftover.id))
        access.items[leftover.id] = "fresh-keychain-key"
        leftover.credentialProtection = .keychain
        let afterRestart = ServiceCredentials(root: root, access: access)
        let unlocksBefore = access.unlocks
        let authoritative = try await afterRestart.key(for: leftover, saved: leftover)
        XCTAssertEqual(authoritative, "fresh-keychain-key")
        XCTAssertEqual(access.unlocks, unlocksBefore)
    }
}

private enum TestError: Error { case failed }

@MainActor
private final class TestCredentialAccess: CredentialAccess {
    var hasTouchID = true
    var items: [UUID: String] = [:]
    var failSeal = false, failUnlock = false
    var reads = 0, writes = 0, seals = 0, unlocks = 0
    var deletions: [Bool] = []
    private let wrappingKey = SymmetricKey(size: .bits256)

    func seal(_ key: String, for service: ServiceConfiguration) throws -> Data {
        seals += 1
        if failSeal { throw TestError.failed }
        return try XCTUnwrap(AES.GCM.seal(Data(key.utf8), using: wrappingKey,
                                         authenticating: MacCredentialAccess.contextInfo(service)).combined)
    }

    func unlock(_ data: Data, for service: ServiceConfiguration) async throws -> String {
        unlocks += 1
        await Task.yield()
        if failUnlock { throw TestError.failed }
        let key = try AES.GCM.open(AES.GCM.SealedBox(combined: data), using: wrappingKey,
                                  authenticating: MacCredentialAccess.contextInfo(service))
        return try XCTUnwrap(String(data: key, encoding: .utf8))
    }

    func readKeychain(_ id: UUID) throws -> String? { reads += 1; return items[id] }
    func writeKeychain(_ key: String, for id: UUID) throws { writes += 1; items[id] = key }
    func deleteKeychain(_ id: UUID, allowAuthentication: Bool) throws {
        deletions.append(allowAuthentication)
        items[id] = nil
    }
}

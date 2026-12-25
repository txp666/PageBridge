import Foundation
import Security

/// Privacy-safe runtime identity summary (no personal paths, emails, or credentials).
public struct RuntimeIdentity: Sendable, Equatable {
    public let appVersion: String
    public let buildNumber: String
    public let architecture: String
    public let signingSummary: String
    public let isAdHocSigned: Bool
    public let engineSource: String

    public var compactLine: String {
        let ver = buildNumber.isEmpty ? appVersion : "\(appVersion) (\(buildNumber))"
        return "PageBridge \(ver) · \(architecture) · \(signingSummary) · \(engineSource)"
    }

    private static let cachedSigningInfo: (String, Bool) = readSigningInfo()

    public static func current(bundle: Bundle = .main) -> RuntimeIdentity {
        let shortVersion = bundle.infoDictionary?["CFBundleShortVersionString"] as? String ?? "dev"
        let buildNumber = bundle.infoDictionary?["CFBundleVersion"] as? String ?? ""
        #if arch(arm64)
        let arch = "arm64"
        #elseif arch(x86_64)
        let arch = "x86_64"
        #else
        let arch = "unknown"
        #endif

        let (signingSummary, isAdHoc) = cachedSigningInfo
        let engineSource: String
        if let location = try? EngineLocation.find(bundle: bundle) {
            engineSource = location.pythonHome != nil ? "内置引擎" : "工作区引擎"
        } else {
            engineSource = "引擎未就绪"
        }
        return RuntimeIdentity(
            appVersion: shortVersion,
            buildNumber: buildNumber,
            architecture: arch,
            signingSummary: signingSummary,
            isAdHocSigned: isAdHoc,
            engineSource: engineSource
        )
    }

    private static func readSigningInfo() -> (String, Bool) {
        var code: SecCode?
        guard SecCodeCopySelf([], &code) == errSecSuccess, let selfCode = code else {
            return ("签名状态未知", true)
        }
        var staticCode: SecStaticCode?
        guard SecCodeCopyStaticCode(selfCode, [], &staticCode) == errSecSuccess, let staticRef = staticCode else {
            return ("签名状态未知", true)
        }
        var infoRef: CFDictionary?
        let flags = SecCSFlags(rawValue: kSecCSSigningInformation)
        guard SecCodeCopySigningInformation(staticRef, flags, &infoRef) == errSecSuccess,
              let info = infoRef as? [String: Any] else {
            return ("签名状态未知", true)
        }
        let codeFlags = (info[kSecCodeInfoFlags as String] as? UInt32) ?? 0
        let adHocBit: UInt32 = 0x0002 // kSecCodeSignatureAdhoc
        let teamID = info[kSecCodeInfoTeamIdentifier as String] as? String
        if (codeFlags & adHocBit) != 0 {
            return ("Ad-hoc 本地签名", true)
        }
        let certs = info[kSecCodeInfoCertificates as String] as? [SecCertificate]
        let commonName: String = certs?.first.flatMap { cert in
            var name: CFString?
            return SecCertificateCopyCommonName(cert, &name) == errSecSuccess ? (name as String?) : nil
        } ?? ""
        if commonName.isEmpty && (teamID?.isEmpty ?? true) {
            return ("Ad-hoc 本地签名", true)
        }
        let kind: String
        if commonName.hasPrefix("Developer ID") {
            kind = "Developer ID"
        } else if commonName.hasPrefix("Apple Development") {
            kind = "Apple Development"
        } else {
            kind = "已签名"
        }
        if let teamID, !teamID.isEmpty {
            return ("\(kind) (\(teamID))", false)
        }
        return (kind, false)
    }
}

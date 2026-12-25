import AppKit
import CryptoKit
import Darwin
import ImageIO

public enum StructuredReadingBackground {
    private static let maxPNGBytes = 16 * 1024 * 1024

    public static func pngData(_ encoded: String) -> Data? {
        guard encoded.utf8.count <= maxPNGBytes, let data = Data(base64Encoded: encoded),
              isValidPNG(data) else { return nil }
        return data
    }

    static func fileURL(for pageNumber: Int, nextTo readingURL: URL) -> URL {
        readingURL.deletingLastPathComponent().appendingPathComponent("background-\(pageNumber).png")
    }

    private struct VerifiedBackgroundStamp: Equatable {
        let size: Int64
        let mtimeSec: Int
        let mtimeNsec: Int
        let inode: UInt64
        let digest: String
    }
    private static let verifiedLock = NSLock()
    private static var verifiedStamps: [String: VerifiedBackgroundStamp] = [:]
    private static var verifiedOrder: [String] = []

    static func fileData(for pageNumber: Int, nextTo readingURL: URL, digest: String) throws -> Data {
        let file = fileURL(for: pageNumber, nextTo: readingURL)
        var lst = stat()
        guard lstat(file.path, &lst) == 0, (lst.st_mode & S_IFMT) == S_IFREG,
              lst.st_size > 0, lst.st_size <= maxPNGBytes,
              let data = try? Data(contentsOf: file), isValidPNG(data) else {
            throw BridgeError.message("阅读稿第 \(pageNumber) 页背景文件不可用或校验失败。")
        }
        let pathKey = file.resolvingSymlinksInPath().standardizedFileURL.path
        let stamp = VerifiedBackgroundStamp(size: Int64(lst.st_size), mtimeSec: lst.st_mtimespec.tv_sec,
                                            mtimeNsec: lst.st_mtimespec.tv_nsec, inode: UInt64(lst.st_ino), digest: digest)
        verifiedLock.lock()
        let hit = verifiedStamps[pathKey] == stamp
        verifiedLock.unlock()
        if hit { return data }
        guard SHA256.hash(data: data).map({ String(format: "%02x", $0) }).joined() == digest else {
            throw BridgeError.message("阅读稿第 \(pageNumber) 页背景文件不可用或校验失败。")
        }
        verifiedLock.lock()
        verifiedStamps[pathKey] = stamp
        verifiedOrder.removeAll { $0 == pathKey }
        verifiedOrder.append(pathKey)
        while verifiedOrder.count > 256 {
            let evicted = verifiedOrder.removeFirst()
            verifiedStamps.removeValue(forKey: evicted)
        }
        verifiedLock.unlock()
        return data
    }

    private static func isValidPNG(_ data: Data) -> Bool {
        guard (24...maxPNGBytes).contains(data.count),
              data.starts(with: [137, 80, 78, 71, 13, 10, 26, 10]),
              let source = CGImageSourceCreateWithData(data as CFData, [kCGImageSourceShouldCache: false] as CFDictionary),
              CGImageSourceGetCount(source) == 1,
              let properties = CGImageSourceCopyPropertiesAtIndex(source, 0, nil) as? [CFString: Any],
              let width = properties[kCGImagePropertyPixelWidth] as? Int,
              let height = properties[kCGImagePropertyPixelHeight] as? Int,
              width > 0, height > 0, width <= 8_000, height <= 8_000,
              width * height <= 16_000_000 else { return false }
        return true
    }

    public static func image(_ encoded: String) -> NSImage? {
        pngData(encoded).flatMap(makeImage)
    }

    static func image(for page: StructuredReadingPage, readingPath: String?) -> NSImage? {
        if let digest = page.backgroundSHA256, let readingPath {
            let readingURL = URL(fileURLWithPath: readingPath)
            return (try? fileData(for: page.pageNumber, nextTo: readingURL, digest: digest)).flatMap(makeImage)
        }
        return page.backgroundImage.flatMap(image)
    }

    private static func makeImage(_ data: Data) -> NSImage? {
        guard let source = CGImageSourceCreateWithData(data as CFData, nil),
              let image = CGImageSourceCreateImageAtIndex(source, 0, [kCGImageSourceShouldCacheImmediately: true] as CFDictionary) else { return nil }
        return NSImage(cgImage: image, size: CGSize(width: image.width, height: image.height))
    }
}

// The Keychain holds only an enrollment signing key. Never handles the user's password.
import AppKit
import CryptoKit
import Foundation
import LocalAuthentication
import Security

private let origin = ProcessInfo.processInfo.environment["RECALL_STUDIO_ORIGIN"] ?? ""
private let service = "Recall 0.9 Beta · 首次设置 · \(origin)"

private func validOrigin() -> Bool {
    guard origin.range(of: #"\Ahttps://[a-z0-9.-]{1,253}(:[1-9][0-9]{0,4})?\z"#,
                       options: .regularExpression) != nil,
          let parts = URLComponents(string: origin), let host = parts.host,
          (1...65535).contains(parts.port ?? 443) else { return false }
    return host.components(separatedBy: ".").allSatisfy {
        !$0.isEmpty && $0.count <= 63 && !$0.hasPrefix("-") && !$0.hasSuffix("-")
    }
}
private let account = "Recall Studio Setup"
private enum Failure: Error {
    case invalid, missing, conflict, network, rejected, complete, limited, keychain(OSStatus)
}

private func item(_ name: String) -> [String: Any] {
    [kSecClass as String: kSecClassGenericPassword, kSecAttrAccount as String: account,
     kSecAttrService as String: name]
}

private func signingKey(_ data: Data) throws -> Curve25519.Signing.PrivateKey {
    guard data.count == 68, let raw = String(data: data, encoding: .ascii),
          raw.range(of: #"^rke_[0-9a-f]{64}$"#, options: .regularExpression) != nil else {
        throw Failure.invalid
    }
    var bytes = Data()
    for i in stride(from: 4, to: 68, by: 2) {
        guard let byte = UInt8(raw.dropFirst(i).prefix(2), radix: 16) else { throw Failure.invalid }
        bytes.append(byte)
    }
    return try Curve25519.Signing.PrivateKey(rawRepresentation: bytes)
}

private func read(_ name: String, interactive: Bool = false) throws -> Data {
    var query = item(name)
    query[kSecMatchLimit as String] = kSecMatchLimitOne
    query[kSecReturnData as String] = true
    if !interactive {
        let auth = LAContext()
        auth.interactionNotAllowed = true
        query[kSecUseAuthenticationContext as String] = auth
    }
    var result: CFTypeRef?
    let status = SecItemCopyMatching(query as CFDictionary, &result)
    if status == errSecItemNotFound { throw Failure.missing }
    guard status == errSecSuccess else { throw Failure.keychain(status) }
    guard let data = result as? Data else { throw Failure.invalid }
    _ = try signingKey(data)
    return data
}

private func store(_ data: Data, _ name: String) throws {
    _ = try signingKey(data)
    var record = item(name)
    record[kSecAttrLabel as String] = name
    record[kSecValueData as String] = data
    let status = SecItemAdd(record as CFDictionary, nil)
    guard status == errSecSuccess || status == errSecDuplicateItem else {
        throw Failure.keychain(status)
    }
    guard try read(name) == data else { throw Failure.conflict }
}

private final class NoRedirect: NSObject, URLSessionTaskDelegate {
    func urlSession(_ session: URLSession, task: URLSessionTask,
                    willPerformHTTPRedirection response: HTTPURLResponse, newRequest request: URLRequest,
                    completionHandler: @escaping @Sendable (URLRequest?) -> Void) {
        completionHandler(nil)
    }
}

private func signedBody(_ key: Curve25519.Signing.PrivateKey) throws -> Data {
    let stamp = Int(Date().timeIntervalSince1970)
    let nonce = UUID().uuidString.replacingOccurrences(of: "-", with: "").lowercased()
    let message = "Recall Studio setup v1\n\(origin)\n\(stamp)\n\(nonce)"
    let signature = try key.signature(for: Data(message.utf8))
    guard key.publicKey.isValidSignature(signature, for: Data(message.utf8)) else { throw Failure.invalid }
    let hex = signature.map { String(format: "%02x", $0) }.joined()
    return try JSONSerialization.data(withJSONObject: ["time": stamp, "nonce": nonce, "signature": hex])
}

private func request(_ session: URLSession, _ path: String, _ body: Data? = nil) async throws -> Data {
    guard let url = URL(string: origin + "/studio/" + path) else { throw Failure.invalid }
    var req = URLRequest(url: url, cachePolicy: .reloadIgnoringLocalCacheData, timeoutInterval: 12)
    req.httpMethod = body == nil ? "GET" : "POST"
    req.setValue("1", forHTTPHeaderField: "X-Recall-Studio")
    req.setValue(origin, forHTTPHeaderField: "Origin")
    req.setValue("application/json", forHTTPHeaderField: "Content-Type")
    req.httpBody = body
    let (data, response) = try await session.data(for: req)
    guard let http = response as? HTTPURLResponse, http.url == url, data.count < 4096 else { throw Failure.network }
    switch http.statusCode {
    case 200: return data
    case 401, 403: throw Failure.rejected
    case 409: throw Failure.complete
    case 429: throw Failure.limited
    default: throw Failure.network
    }
}

private func field(_ data: Data, _ name: String) throws -> String {
    guard let object = try JSONSerialization.jsonObject(with: data) as? [String: String],
          let result = object[name] else { throw Failure.network }
    return result
}

@MainActor
private func openPage(_ code: String? = nil) throws {
    var address = URLComponents(string: origin + "/")
    if let code {
        // A fragment is never part of the HTTP request; the page removes it before use.
        address?.fragment = "setup=" + code
    }
    guard let url = address?.url, NSWorkspace.shared.open(url) else { throw Failure.invalid }
    print("已向浏览器发送 Recall Studio 地址。请核对域名后继续。")
}

@MainActor
private func showCode(_ code: String) {
    let app = NSApplication.shared
    app.setActivationPolicy(.accessory)
    app.activate(ignoringOtherApps: true)
    let box = NSAlert()
    box.messageText = "Recall Studio 首次设置码"
    box.informativeText = "请在 \(origin) 输入下方数字。仅限本人设置口令，10 分钟内有效，只能使用一次。"
    let text = stride(from: 0, to: 12, by: 4).map { String(code.dropFirst($0).prefix(4)) }.joined(separator: " ")
    let label = NSTextField(labelWithString: text)
    label.font = .monospacedDigitSystemFont(ofSize: 25, weight: .semibold)
    label.alignment = .center
    label.frame = NSRect(x: 0, y: 0, width: 292, height: 42)
    box.accessoryView = label
    box.addButton(withTitle: "完成")
    box.runModal()
}

@MainActor
private func enroll(_ action: String) async throws {
    let config = URLSessionConfiguration.ephemeral
    config.urlCache = nil
    config.urlCredentialStorage = nil
    config.timeoutIntervalForResource = 18
    let session = URLSession(configuration: config, delegate: NoRedirect(), delegateQueue: nil)
    defer { session.invalidateAndCancel() }
    let mode = try field(await request(session, "status"), "mode")
    if mode == "login" { throw Failure.complete }
    guard mode == "verify" else { throw Failure.network }
    let key = try signingKey(read(service, interactive: action != "--diagnose"))
    let payload = try signedBody(key)
    let code = try field(await request(session, "setup-code", payload), "code")
    guard code.count == 12, code.allSatisfy({ $0.isASCII && $0.isNumber }) else { throw Failure.network }
    switch action {
    case "--open": try openPage(code)
    case "--code": showCode(code)
    case "--diagnose":
        let claim = try JSONSerialization.data(withJSONObject: ["code": code])
        _ = try await request(session, "verify-setup", claim)
        let claimed = try field(await request(session, "status"), "mode")
        _ = try await request(session, "cancel-setup", Data("{}".utf8))
        let reset = try field(await request(session, "status"), "mode")
        guard claimed == "setup", reset == "verify" else { throw Failure.invalid }
        print("已验证设备签名、首次设置码和取消操作。未写入管理口令。")
    default: throw Failure.invalid
    }
}

@main
struct Setup {
    @MainActor
    static func main() async {
        guard validOrigin() else {
            fputs("请设置 RECALL_STUDIO_ORIGIN 为 HTTPS 地址，不要附带路径。\n", stderr)
            exit(2)
        }
        let args = Array(CommandLine.arguments.dropFirst())
        do {
            switch args {
            case ["--provision"], ["--verify"]:
                guard isatty(STDIN_FILENO) == 0 else { throw Failure.invalid }
                let data = FileHandle.standardInput.readDataToEndOfFile()
                _ = try signingKey(data)
                if args[0] == "--provision" { try store(data, service) }
                guard try read(service) == data else { throw Failure.conflict }
                print("已核对 Mac 钥匙串中的首次设置签名密钥。")
            case ["--self-test"]:
                let name = service + " Test " + UUID().uuidString
                let data = Data(("rke_" + String(repeating: "a", count: 64)).utf8)
                defer { SecItemDelete(item(name) as CFDictionary) }
                try store(data, name)
                try store(data, name)
                _ = try signedBody(signingKey(read(name)))
                print("已用临时钥匙串条目验证配对和签名。")
            case ["--open"], ["--code"], ["--diagnose"]: try await enroll(args[0])
            default: throw Failure.invalid
            }
            return
        } catch Failure.complete {
            print("管理口令已设置，首次设置码已失效。请直接登录。")
            if args == ["--open"] { try? openPage() }
            return
        } catch Failure.keychain(let status) {
            fputs("钥匙串操作失败（\(status)），请解锁登录钥匙串。\n", stderr)
        } catch Failure.conflict {
            fputs("已有配对密钥不匹配，未覆盖。请核对设备。\n", stderr)
        } catch Failure.missing {
            fputs("此 Mac 尚未配对，需在可信网络完成首次配对。\n", stderr)
        } catch Failure.limited {
            fputs("请求过多，请稍后重试。\n", stderr)
        } catch Failure.rejected {
            fputs("设备验证未通过，请检查时间与配对信息。\n", stderr)
        } catch {
            fputs("未能连接 Recall 首次设置服务，请检查网络和 HTTPS 地址后重试。\n", stderr)
        }
        exit(1)
    }
}

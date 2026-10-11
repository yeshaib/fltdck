import Foundation

struct APIError: LocalizedError {
    let message: String
    var errorDescription: String? { message }
}

/// Thin client for the fltdck Python backend.
struct APIClient {
    var baseURL: URL
    var token: String?

    private var decoder: JSONDecoder {
        let d = JSONDecoder()
        d.keyDecodingStrategy = .convertFromSnakeCase
        return d
    }

    private func request(_ path: String, method: String = "GET", body: [String: String]? = nil,
                         timeout: TimeInterval = 15) -> URLRequest {
        var req = URLRequest(url: baseURL.appending(path: path), timeoutInterval: timeout)
        req.httpMethod = method
        if let token, !token.isEmpty { req.setValue(token, forHTTPHeaderField: "X-Token") }
        if let body {
            req.setValue("application/json", forHTTPHeaderField: "Content-Type")
            req.httpBody = try? JSONSerialization.data(withJSONObject: body)
        }
        return req
    }

    private func send<T: Decodable>(_ req: URLRequest) async throws -> T {
        let (data, resp) = try await URLSession.shared.data(for: req)
        let status = (resp as? HTTPURLResponse)?.statusCode ?? 0
        guard (200..<300).contains(status) else {
            let detail = (try? JSONSerialization.jsonObject(with: data) as? [String: Any])?["detail"] as? String
            if status == 401 { throw APIError(message: "The server needs an access token. Add it in Settings.") }
            throw APIError(message: detail ?? "HTTP \(status)")
        }
        do {
            return try decoder.decode(T.self, from: data)
        } catch {
            throw APIError(message: "Couldn't read server response: \(error)")
        }
    }

    func snapshot() async throws -> SnapshotResponse { try await send(request("api/snapshot")) }
    func status() async throws -> StatusResponse { try await send(request("api/status", timeout: 5)) }
    func refresh() async throws -> JobResponse { try await send(request("api/refresh", method: "POST")) }
    func fetchAll() async throws -> JobResponse { try await send(request("api/fetch", method: "POST")) }

    func clone(nameWithOwner: String, dest: String) async throws -> CloneResponse {
        try await send(request("api/clone", method: "POST",
                               body: ["nameWithOwner": nameWithOwner, "dest": dest], timeout: 900))
    }
}

extension APIClient {
    func claude() async throws -> ClaudeInfo {
        let d = JSONDecoder()
        d.keyDecodingStrategy = .convertFromSnakeCase
        var req = URLRequest(url: baseURL.appending(path: "api/claude"), timeoutInterval: 5)
        if let token, !token.isEmpty { req.setValue(token, forHTTPHeaderField: "X-Token") }
        let (data, resp) = try await URLSession.shared.data(for: req)
        guard (resp as? HTTPURLResponse)?.statusCode == 200 else { throw APIError(message: "claude sessions unavailable") }
        return try d.decode(ClaudeInfo.self, from: data)
    }
}

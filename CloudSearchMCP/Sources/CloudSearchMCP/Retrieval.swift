import CryptoKit
import Foundation

enum SearchMode: String {
    case exact, semantic, hybrid
}

struct SearchFilter: Sendable {
    let role: String?
    let project: String?
    let since: Double?
    let until: Double?

    func includes(project name: String?, updated: Double?) -> Bool {
        if let project, name?.range(of: project, options: .caseInsensitive) == nil { return false }
        if let since, (updated ?? 0) < since { return false }
        if let until, (updated ?? .infinity) >= until { return false }
        return true
    }
}

enum RetrievalError: String, Error {
    case disabled = "Local RAG is disabled or not indexed. Use exact or run make rag-index."
    case unavailable = "Local EmbeddingGemma 2 or Qdrant unavailable. Run make rag-up or use exact."
    case indexing = "Local RAG index is incomplete. Finish make rag-index or use exact."
}

private final class LocalOnly: NSObject, URLSessionTaskDelegate {
    func urlSession(_ session: URLSession, task: URLSessionTask,
                    willPerformHTTPRedirection response: HTTPURLResponse, newRequest request: URLRequest,
                    completionHandler: @escaping @Sendable (URLRequest?) -> Void) {
        completionHandler(nil)
    }
}

enum Retrieval {
    struct Point: Decodable, Sendable {
        struct Metadata: Decodable, Sendable {
            let conversation_id: UUID
            let revision: String
            let message_index: Int
            let message_id: String?
            let offset: Int
            let role: String
        }
        let payload: Metadata
        let score: Double
    }

    struct Manifest: Decodable {
        struct Version: Decodable {
            let revision: String
        }
        let collection: String
        let model: String
        let dialogs: [String: Version]
    }

    private struct Embeddings: Decodable {
        struct Row: Decodable { let embedding: [Float] }
        let data: [Row]
    }

    private struct Response: Decodable {
        struct Results: Decodable { let points: [Point] }
        let result: [Results]
    }

    private static let session: URLSession = {
        let config = URLSessionConfiguration.ephemeral
        config.connectionProxyDictionary = [:]
        config.timeoutIntervalForRequest = 15
        return URLSession(configuration: config, delegate: LocalOnly(), delegateQueue: nil)
    }()

    private static func post<T: Decodable>(_ url: String, _ body: [String: Any]) async throws -> T {
        var request = URLRequest(url: URL(string: url)!)
        request.httpMethod = "POST"
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.httpBody = try JSONSerialization.data(withJSONObject: body)
        let (data, response) = try await session.data(for: request)
        guard (response as? HTTPURLResponse)?.statusCode == 200 else { throw RetrievalError.unavailable }
        return try JSONDecoder().decode(T.self, from: data)
    }

    static func revision(hash: String, project: String) -> String {
        SHA256.hash(data: Data(("eg2-q8-v1" + hash + project).utf8))
            .map { String(format: "%02x", $0) }.joined()
    }

    static func words(_ input: String) -> Set<String> {
        let text = input.lowercased().replacingOccurrences(of: "ё", with: "е")
        return Set(text.split(whereSeparator: { !$0.isLetter && !$0.isNumber }).map(String.init))
    }

    // Same SHA-256 token IDs as the offline sparse index in cloud_rag.py.
    private static func lexical(_ input: String) -> [String: Any] {
        let ids = Set(words(input).map { term in
            SHA256.hash(data: Data(term.utf8)).prefix(4).reversed().reduce(UInt32(0)) {
                ($0 << 8) | UInt32($1)
            }
        })
        return ["indices": Array(ids), "values": Array(repeating: 1.0, count: ids.count)]
    }

    static func lookup(_ query: String, mode: SearchMode, manifest: Manifest,
                       filter: SearchFilter, projects: [String]) async throws -> [[Point]] {
        guard manifest.collection.range(of: "^dialogs_[a-f0-9]{24}$", options: .regularExpression) != nil,
              manifest.model == "embeddinggemma-2-Q8_0.gguf" else { throw RetrievalError.disabled }
        var conditions: [[String: Any]] = []
        if let role = filter.role {
            conditions.append(["key": "role", "match": ["value": role]])
        }
        if filter.project != nil {
            guard !projects.isEmpty else { return [] }
            conditions.append(["key": "project", "match": ["any": projects]])
        }
        var dates: [String: Double] = [:]
        dates["gte"] = filter.since
        dates["lt"] = filter.until
        if !dates.isEmpty { conditions.append(["key": "updated", "range": dates]) }

        let model: Embeddings = try await post("http://127.0.0.1:18081/v1/embeddings", [
            "model": manifest.model, "input": ["task: search result | query: " + query]
        ])
        guard let vector = model.data.first?.embedding, vector.count == 768 else {
            throw RetrievalError.unavailable
        }
        func queryBody(_ field: String, vector: Any) -> [String: Any] {
            ["query": vector, "using": field, "limit": 150, "filter": ["must": conditions],
             "with_payload": ["include": ["conversation_id", "message_id", "message_index", "offset", "role", "revision"]]]
        }
        var requests = [queryBody("dense", vector: vector)]
        if mode == .hybrid && !words(query).isEmpty {
            requests.append(queryBody("lexical", vector: lexical(query)))
        }
        let url = "http://127.0.0.1:16333/collections/\(manifest.collection)/points/query/batch"
        let response: Response = try await post(url, ["searches": requests])
        return response.result.map(\.points)
    }
}

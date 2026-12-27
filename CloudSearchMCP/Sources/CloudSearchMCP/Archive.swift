import Foundation

private struct Dialog: Decodable {
    struct Message: Decodable {
        let role: String
        let content: String
        let message_id: String
    }

    let conversation_id: UUID
    let title: String
    let update_time: Double?
    let create_time: Double?
    let gizmo_id: String?
    let source_file: String?
    let messages: [Message]
}

struct Hit: Encodable {
    let conversation_id: UUID
    let title: String
    let role: String
    let message_index: Int?
    let message_id: String?
    let offset: Int?
    let snippet: String
    let update_time: Double?
    var project: String?
    var project_id: String?
    var updated_at: String?
    var matched_by: [String] = []
}

struct Page: Encodable {
    struct Entry: Encodable {
        let index: Int
        let message_id: String
        let role: String
        let content: String
    }

    let conversation_id: UUID
    let title: String
    let message_count: Int
    let messages: [Entry]
    let next_start: Int?
    let next_offset: Int?
}

enum ArchiveError: String, Error {
    case unavailable = "Archive unavailable. Check the dialogs directory and mounted drive."
    case invalid = "Invalid or duplicate dialog JSON. Check the backup with verify."
    case missing = "Unknown conversation_id. Search for the dialog again."
    case range = "Invalid message index or character offset."
}

/// Keep the current branch in memory. Atomic JSON replacements from sync
/// invalidate just the corresponding file on the next request.
actor Archive {
    private struct Snapshot {
        let modified: Date
        let size: Int
        let dialog: Dialog
        let searchable: [Data]
        let rawHash: String
    }

    private let directory: URL
    private var cache: [URL: Snapshot] = [:]

    init(directory: URL) {
        self.directory = directory
    }

    private func refresh() throws {
        let keys: Set<URLResourceKey> = [
            .isRegularFileKey, .isSymbolicLinkKey, .contentModificationDateKey, .fileSizeKey
        ]
        let files = try FileManager.default.contentsOfDirectory(
            at: directory, includingPropertiesForKeys: Array(keys), options: [.skipsHiddenFiles])
        var updated: [URL: Snapshot] = [:]
        var ids = Set<UUID>()
        for file in files where file.pathExtension == "json" {
            let metadata = try file.resourceValues(forKeys: keys)
            guard metadata.isRegularFile == true, metadata.isSymbolicLink == false,
                  let modified = metadata.contentModificationDate, let size = metadata.fileSize else {
                continue
            }
            let snapshot: Snapshot
            if let old = cache[file], old.modified == modified, old.size == size {
                snapshot = old
            } else {
                let data = try Data(contentsOf: file)
                let dialog = try JSONDecoder().decode(Dialog.self, from: data)
                let searchable = dialog.messages.map { Data($0.content.lowercased().utf8) }
                let rawHash = URL(fileURLWithPath: dialog.source_file ?? "").lastPathComponent
                    .replacingOccurrences(of: ".json.gz", with: "")
                snapshot = Snapshot(modified: modified, size: size, dialog: dialog,
                                    searchable: searchable, rawHash: rawHash)
            }
            guard ids.insert(snapshot.dialog.conversation_id).inserted else { throw ArchiveError.invalid }
            updated[file] = snapshot
        }
        cache = updated
    }

    private func literal(_ query: String, role: String?, eligible: [UUID: Snapshot]) -> [Hit] {
        let needle = Data(query.lowercased().utf8)
        var results: [Hit] = []
        for snapshot in eligible.values {
            let dialog = snapshot.dialog
            func hit(_ body: String, _ index: Int?) -> Hit? {
                guard let match = body.range(of: query, options: .caseInsensitive) else { return nil }
                let start = body.index(match.lowerBound, offsetBy: -80, limitedBy: body.startIndex) ?? body.startIndex
                let message = index.map { dialog.messages[$0] }
                return Hit(conversation_id: dialog.conversation_id, title: dialog.title,
                           role: message?.role ?? "title", message_index: index,
                           message_id: message?.message_id,
                           offset: index == nil ? nil : body.distance(from: body.startIndex, to: start),
                           snippet: String(body[start...].prefix(320)),
                           update_time: dialog.update_time)
            }
            if role == nil || role == "title", let title = hit(dialog.title, nil) {
                results.append(title)
                continue
            }
            if role == "title" { continue }
            for (index, message) in dialog.messages.enumerated() where role == nil || message.role == role {
                if snapshot.searchable[index].range(of: needle) != nil, let match = hit(message.content, index) {
                    results.append(match)
                    break
                }
            }
        }
        return results.sorted {
            if ($0.role == "title") != ($1.role == "title") { return $0.role == "title" }
            if $0.update_time != $1.update_time { return ($0.update_time ?? 0) > ($1.update_time ?? 0) }
            return $0.conversation_id.uuidString < $1.conversation_id.uuidString
        }
    }

    private struct Catalog: Decodable {
        let projects: [String: String]
    }

    private func semanticHit(_ meta: Retrieval.Point.Metadata, dialog: Dialog) -> Hit? {
        let index = meta.message_index
        let id = dialog.conversation_id
        if index == -1 {
            return Hit(conversation_id: id, title: dialog.title, role: "title", message_index: nil,
                       message_id: nil, offset: nil, snippet: dialog.title, update_time: dialog.update_time)
        }
        guard dialog.messages.indices.contains(index), meta.offset >= 0 else { return nil }
        let message = dialog.messages[index]
        guard message.message_id == meta.message_id, message.role == meta.role else { return nil }
        // Python chunk offsets count Unicode scalars. read_dialog uses Swift characters.
        let scalars = message.content.unicodeScalars
        guard let start = scalars.index(scalars.startIndex, offsetBy: meta.offset, limitedBy: scalars.endIndex)
        else { return nil }
        let prefix = message.content[..<start].count
        let begin = message.content.index(message.content.startIndex, offsetBy: prefix)
        return Hit(conversation_id: id, title: dialog.title, role: message.role, message_index: index,
                   message_id: message.message_id, offset: prefix, snippet: String(message.content[begin...].prefix(320)),
                   update_time: dialog.update_time)
    }

    func search(_ query: String, mode: SearchMode, filter: SearchFilter, limit: Int) async throws -> [Hit] {
        try refresh()
        let root = directory.deletingLastPathComponent()
        let catalogURL = root.appendingPathComponent("catalog.json")
        let projects = try FileManager.default.fileExists(atPath: catalogURL.path)
            ? JSONDecoder().decode(Catalog.self, from: Data(contentsOf: catalogURL)).projects : [:]
        let eligible = Dictionary(uniqueKeysWithValues: cache.values.compactMap { snapshot -> (UUID, Snapshot)? in
            let d = snapshot.dialog
            let project = d.gizmo_id.flatMap { projects[$0] }
            guard filter.includes(project: project, updated: d.update_time) else { return nil }
            return (d.conversation_id, snapshot)
        })
        let exact = mode == .semantic ? [] : literal(query, role: filter.role, eligible: eligible)
        var lists: [(String, [Hit])] = []
        if mode != .semantic { lists.append(("exact", exact)) }
        if mode != .exact {
            let folder = root.appendingPathComponent("rag")
            guard FileManager.default.fileExists(atPath: folder.appendingPathComponent("enabled").path),
                  let data = try? Data(contentsOf: folder.appendingPathComponent("manifest.json")),
                  let manifest = try? JSONDecoder().decode(Retrieval.Manifest.self, from: data)
            else { throw RetrievalError.disabled }
            guard !FileManager.default.fileExists(atPath: folder.appendingPathComponent("dirty").path),
                  cache.count == manifest.dialogs.count else { throw RetrievalError.indexing }
            for snapshot in cache.values {
                let d = snapshot.dialog
                let project = d.gizmo_id.flatMap { projects[$0] } ?? ""
                let revision = Retrieval.revision(hash: snapshot.rawHash, project: project)
                guard manifest.dialogs[d.conversation_id.uuidString.lowercased()]?.revision == revision else {
                    throw RetrievalError.indexing
                }
            }
            let names = Set(eligible.values.compactMap { $0.dialog.gizmo_id.flatMap { projects[$0] } })
            let rankings = try await Retrieval.lookup(query, mode: mode, manifest: manifest,
                                                      filter: filter, projects: Array(names))
            for (name, points) in zip(["semantic", "lexical"], rankings) {
                var seen = Set<UUID>()
                var hits: [Hit] = []
                for point in points where point.score > 0 {
                    let meta = point.payload
                    let id = meta.conversation_id
                    guard let dialog = eligible[id]?.dialog, !seen.contains(id),
                          manifest.dialogs[id.uuidString.lowercased()]?.revision == meta.revision,
                          let hit = semanticHit(meta, dialog: dialog),
                          filter.role == nil || hit.role == filter.role else { continue }
                    seen.insert(id)
                    hits.append(hit)
                }
                lists.append((name, hits))
            }
        }
        return rank(lists, query: query, projects: projects, eligible: eligible, limit: limit)
    }

    /// Fuse ranks per conversation. Recency has the largest metadata weight.
    private func rank(_ lists: [(String, [Hit])], query: String, projects: [String: String],
                      eligible: [UUID: Snapshot], limit: Int) -> [Hit] {
        var hits: [UUID: Hit] = [:]
        var scores: [UUID: Double] = [:]
        for (source, results) in lists {
            for (rank, hit) in results.enumerated() {
                let id = hit.conversation_id
                if hits[id] == nil { hits[id] = hit }
                hits[id]?.matched_by.append(source)
                scores[id, default: 0] += 12 / Double(12 + rank)
            }
        }
        let now = Date().timeIntervalSince1970
        let terms = Retrieval.words(query)
        let format = ISO8601DateFormatter()
        for (id, var hit) in hits {
            guard let dialog = eligible[id]?.dialog else { continue }
            hit.project_id = dialog.gizmo_id
            hit.project = dialog.gizmo_id.flatMap { projects[$0] }
            let updated = dialog.update_time ?? dialog.create_time ?? 0
            hit.updated_at = format.string(from: Date(timeIntervalSince1970: updated))
            let fresh = exp2(-max(0, now - updated) / (120 * 86400))
            func coverage(_ value: String) -> Double {
                Double(terms.intersection(Retrieval.words(value)).count) / Double(max(1, terms.count))
            }
            let context = 0.30 * fresh + 0.18 * coverage(hit.title) + 0.10 * coverage(hit.project ?? "")
            scores[id, default: 0] *= 1 + context
            hits[id] = hit
        }
        return hits.values.sorted {
            let left = scores[$0.conversation_id] ?? 0, right = scores[$1.conversation_id] ?? 0
            if left != right { return left > right }
            return $0.conversation_id.uuidString < $1.conversation_id.uuidString
        }.prefix(limit).map { $0 }
    }

    func read(_ id: UUID, start: Int, offset: Int, limit: Int) throws -> Page {
        try refresh()
        guard let dialog = cache.values.first(where: { $0.dialog.conversation_id == id })?.dialog else {
            throw ArchiveError.missing
        }
        if !dialog.messages.indices.contains(start) && !(dialog.messages.isEmpty && start == 0 && offset == 0) {
            throw ArchiveError.range
        }
        var position = start
        var skip = offset
        var remaining = 12_000
        var entries: [Page.Entry] = []
        while position < dialog.messages.count && entries.count < limit && remaining > 0 {
            let message = dialog.messages[position]
            guard let begin = message.content.index(message.content.startIndex, offsetBy: skip,
                                                     limitedBy: message.content.endIndex),
                  begin < message.content.endIndex || skip == 0 else { throw ArchiveError.range }
            let end = message.content.index(begin, offsetBy: remaining, limitedBy: message.content.endIndex)
                ?? message.content.endIndex
            let part = String(message.content[begin..<end])
            entries.append(.init(index: position, message_id: message.message_id,
                                 role: message.role, content: part))
            if end < message.content.endIndex {
                skip += part.count
                break
            }
            remaining -= part.count
            position += 1
            skip = 0
        }
        let more = position < dialog.messages.count
        return Page(conversation_id: id, title: dialog.title, message_count: dialog.messages.count,
                    messages: entries, next_start: more ? position : nil, next_offset: more ? skip : nil)
    }
}

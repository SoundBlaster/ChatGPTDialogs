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
                snapshot = Snapshot(modified: modified, size: size, dialog: dialog, searchable: searchable)
            }
            guard ids.insert(snapshot.dialog.conversation_id).inserted else { throw ArchiveError.invalid }
            updated[file] = snapshot
        }
        cache = updated
    }

    func search(_ query: String, role: String?, limit: Int) throws -> [Hit] {
        try refresh()
        let needle = Data(query.lowercased().utf8)
        var results: [Hit] = []
        for snapshot in cache.values {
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
        return Array(results.sorted {
            if ($0.role == "title") != ($1.role == "title") { return $0.role == "title" }
            if $0.update_time != $1.update_time { return ($0.update_time ?? 0) > ($1.update_time ?? 0) }
            return $0.conversation_id.uuidString < $1.conversation_id.uuidString
        }.prefix(limit))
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

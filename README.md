# ChatGPTDialogs

[![Archive tests](https://github.com/SoundBlaster/ChatGPTDialogs/actions/workflows/archive-tests.yml/badge.svg)](https://github.com/SoundBlaster/ChatGPTDialogs/actions/workflows/archive-tests.yml)
[![Swift MCP](https://github.com/SoundBlaster/ChatGPTDialogs/actions/workflows/swift-mcp.yml/badge.svg)](https://github.com/SoundBlaster/ChatGPTDialogs/actions/workflows/swift-mcp.yml)
[![Qdrant restore](https://github.com/SoundBlaster/ChatGPTDialogs/actions/workflows/qdrant-restore.yml/badge.svg)](https://github.com/SoundBlaster/ChatGPTDialogs/actions/workflows/qdrant-restore.yml)
[![Release bundle](https://github.com/SoundBlaster/ChatGPTDialogs/actions/workflows/bundle.yml/badge.svg)](https://github.com/SoundBlaster/ChatGPTDialogs/actions/workflows/bundle.yml)

**Back up your ChatGPT history. Find the conversation behind a decision.**

ChatGPTDialogs saves new and edited conversations, keeps earlier versions, and
builds a searchable HTML page you can open offline. With the read-only MCP
server, Codex can search that archive from any project and show you the
original messages.

[Quick start](#quick-start) · [Search](#search-your-history) · [Recovery](#recovery-and-accidental-deletion) · [Codex and MCP](#codex-and-mcp) · [Saved HTML](#extract-saved-html)

| What you remember | Where to look |
| --- | --- |
| The phrase *retry budget* | Open the offline page and search for `"retry budget"`. |
| An API name like `URLSession` | Ask Codex to find the exact name in your own messages. |
| Why you changed the way an app handles network failures | Use semantic search to find the discussion, then read the surrounding conversation. |
| A project and roughly when you worked on it | Use hybrid search with the project name and a date range. |

The Python tools use the standard library. The offline page needs only a
browser. Add the Swift MCP server for literal search in Codex. Add Qdrant
and a local embedding model to search by meaning.

## Quick start

Use the **source checkout** for cloud backup, offline search, and MCP.
The [standalone ZIP](#extract-saved-html) converts saved HTML files to JSON.

You need macOS or Linux, Python 3.10+, Make, and the Codex CLI signed in with
your ChatGPT account. Run the commands from the repository root.
If you use an external drive, [choose the storage paths](#storage-locations)
before the first sync. To sign in, run `codex login` and choose ChatGPT.

```bash
codex login status
make sync
make verify
make search  # macOS
```

The first sync lists your conversations and downloads their message trees.
Later runs fetch new and changed dialogs. Run `make resume` to finish an
interrupted download.

`make search` opens the generated HTML page on macOS. You can also open the
HTML file in your account directory directly in Safari or Chrome.

> [!IMPORTANT]
> The search page contains your messages. Anyone with a copy can read them
> offline. Keep the archive, recovery store, and search indexes private.

## Search your history

### In a browser

Type `retry back` to match word prefixes such as *retry* and *backoff* in the
same message or title. Use `"exponential backoff"` for a phrase. Filter by
ChatGPT project or author, then use the arrows to move between matches.

Each sync reuses the index for unchanged dialogs. Reload an open tab after
syncing. If the page is missing, `make index` rebuilds it from local files
without contacting ChatGPT.

### From an MCP client

[Connect Codex](#codex-and-mcp) to search your history from the project
you are working on. For example, ask it to find your original question.

> Find the conversation where I decided which uploads to retry. Look in
> the Uploader project and quote my message with the date and chat title.

The `search_dialogs` tool returns one excerpt per conversation. All three
modes search the most recently saved branch visible in ChatGPT. You can filter by
`role` (`user`, `assistant`, or `title`), project name, and inclusive UTC update
dates with `since` and `until`.

| Mode | Example query | How it finds a match |
| --- | --- | --- |
| `exact` (default) | `URLSession` | Finds a case-insensitive substring in a title or message. Works offline. |
| `semantic` | `Why did we stop retrying failed uploads?` | Uses local embeddings to find passages with similar meaning. |
| `hybrid` | `URLSession retry policy` | Combines literal, keyword, and semantic matches. |

The optional [local RAG setup](CloudSearchMCP/RAG.md) uses EmbeddingGemma 2
and Qdrant. Ranking accounts for the conversation's last update, title, and
ChatGPT project. Once enabled, each sync updates the index for changed dialogs.

<details>
<summary><strong>Search parameters and how to read the original dialog</strong></summary>

Here is a `search_dialogs` request for the *Uploader* example.

```json
{
  "query": "when to stop retrying uploads",
  "mode": "hybrid",
  "project": "Uploader",
  "role": "user",
  "since": "2026-01-01",
  "limit": 5
}
```

To check a quote in context, pass the result's `conversation_id` to
`read_dialog`. Use `message_index` as `start` and copy `offset` when present.
For a title match, start at the beginning. Each page holds up to 12,000
characters. Continue with `next_start` and `next_offset` until both disappear.

</details>

### Enable semantic and hybrid search

Follow the [Apple Silicon setup guide](CloudSearchMCP/RAG.md#setup-on-apple-silicon)
to install the model and services. Then start the services and index the archive.

```bash
make rag-up
make rag-index
```

The first run indexes all saved dialogs. Run `make rag-down` to stop the
services. Use `make rag-off` to pause automatic indexing and keep the stored
vectors. The [RAG guide](CloudSearchMCP/RAG.md#search) explains ranking and
how to compare the three modes on your own history.

If Qdrant stops responding or uses several CPU cores while idle, see
[Troubleshooting local search](CloudSearchMCP/RAG.md#troubleshooting).

## Storage locations

New archives live outside the checkout. Each account has a separate directory.

| Data | Default location | Make variable |
| --- | --- | --- |
| Working archive | `~/.local/share/ChatGPTDialogs/backups/` | `ARCHIVE_DIR` |
| Versioned recovery points | `~/.local/share/ChatGPTDialogs/recovery/` | `SNAPSHOT_DIR` |
| Optional Qdrant storage | `~/.local/share/ChatGPTDialogs/storage/` | `RAG_HOME` sets the parent directory |

**Both copies use your home drive by default.** For protection against
drive failure, put one copy on a second physical disk. For example, save the
following settings in the ignored file `import/cloud_backup.mk` to keep the
working archive on an external SSD and recovery points on the internal drive.

```make
ARCHIVE_VOLUME := /Volumes/MySSD
ARCHIVE_DIR := $(ARCHIVE_VOLUME)/Backups/ChatGPTDialogs
SNAPSHOT_DIR := $(HOME)/.local/share/ChatGPTDialogs/recovery
```

Make checks the configured archive volume before syncing. The CLI also checks
mounts under `/Volumes` on macOS. For direct Python commands, pass
`--archive-dir` and `--snapshot-dir` before the subcommand.
Only Make reads `import/cloud_backup.mk`.

<details>
<summary><strong>What is inside an account directory?</strong></summary>

| Path | Contents |
| --- | --- |
| `catalog.json` | Conversation IDs, titles, dates, and projects from the latest listing. |
| `raw/<conversation-id>/<sha256>.json.gz` | Each distinct response, including the returned message tree, alternate branches, tool data, and attachment metadata. |
| `dialogs/` | One JSON file per dialog with the latest visible branch. The offline page and MCP server search this text. |
| `state/` | The last completed version and file references for each dialog. |
| `*.html` | The self-contained search page. Its filename and interface are in Russian. |
| `rag/` | Optional indexing state and a manifest that tracks dialog revisions. |

When a conversation changes, the archive keeps the earlier raw versions.
You can still search a saved dialog after it disappears from the cloud catalog.

</details>

<details>
<summary><strong>Using an existing archive from an older checkout</strong></summary>

If the CLI finds account state under `import/cloud_backup/`, it stops before
using the new default. Set `ARCHIVE_DIR := import/cloud_backup` to keep using
the existing path, or copy the entire archive to a new location. Run
`make verify ARCHIVE_DIR=/absolute/path/to/copy` before switching. Update
explicit MCP paths and keep a verified recovery point outside the checkout.

</details>

## Recovery and accidental deletion

`make sync`, `make resume`, and successful single-dialog downloads save recovery
points automatically. After an interruption, the archive can be incomplete. Run
`make resume` to finish it and `make verify` to check catalog coverage, raw
checksums, and normalized messages.

### Test a restore

With the working archive connected, run `make snapshot` to save or recheck
a recovery point. Keep the recovery disk connected for the two commands
below. They work offline even if you disconnect the original drive.

```bash
make restore RESTORE_DIR="$HOME/ChatGPTDialogs-restored"
make verify ARCHIVE_DIR="$HOME/ChatGPTDialogs-restored" ARCHIVE_VOLUME=
```

Restore checks the latest recovery point for each account and rebuilds the
HTML search page. It requires a **new destination** and refuses to overwrite
an existing directory. To recover an earlier version of one account, add
`POINT=/absolute/path/to/timestamp-hash.json.gz` to `make restore`.

The recovery store checks files with SHA-256 and shares identical files
across versions. Keep the entire store, including `objects/`. It requires a
filesystem with hard links. Recovery points stay on disk indefinitely.
Sync stops if files recorded in the previous recovery point go missing.

### Recover the search index

You can rebuild the vector index from the messages in the archive.
For a faster restart, run `make rag-snapshot` **manually** while Qdrant is
running and up to date. It saves a collection snapshot, its checksum, and
the matching manifest. If local files go missing, the indexer
stops before removing those dialogs from Qdrant.

Follow the [Qdrant recovery guide](CloudSearchMCP/RAG.md#recovery) to test
a snapshot in isolation or rebuild the index from restored JSON.

## Desktop sync

A trusted desktop client can run `make sync-ui` in this checkout with
`CHATGPTDIALOGS_EXPECTED_FOLDER` set to the full path of the open `dialogs`
directory. The command checks that it belongs to the configured archive and
signed-in account before downloading or writing anything. It uses this
checkout’s script even if `CLOUD_SCRIPT` points to a different worktree.
It honors the Make volume, Python, snapshot and worker settings. Rate-limit
retries are bounded so the UI can report a failure.

Read only stdout lines prefixed with `sync-v1 ` as JSON. Other diagnostics
may contain private paths. The `phase` field reports checking, catalog,
optional compare (checked and total catalog entries), download (saved, failed
and total new or changed dialogs), snapshot, index (optional updated, reused
and total local dialogs, with final counts after publication) and
optional rag (fragments). A waiting event gives the retry delay in seconds.
Only `done` and a zero process exit status together signal success. A partial
download or an index error may leave new local files. Retry after resolving
the failure. Ordinary `make sync` retains its original behavior.

## Sync and resume

| Command | When to use it |
| --- | --- |
| `make sync` | Refresh the cloud catalog and download new or changed dialogs. |
| `make resume` | Finish the saved catalog without listing the account again. |
| `make sync WORKERS=2` | Download two dialogs concurrently. The Make default is one worker. |
| `make verify` | Check all local accounts offline. A partial catalog can report missing dialogs. |
| `make index` | Regenerate offline HTML search from the saved dialogs. |

<details>
<summary><strong>Preview ten conversations, fetch one dialog, or force a refresh</strong></summary>

To try a small download first, fetch the ten newest dialogs. Run `make resume`
to finish the catalog using the same archive and recovery paths.

```bash
python3 scripts/cloud_backup.py sync --limit 10
```

For a single conversation, save the catalog and set `CONVERSATION_ID` to a
UUID from it.

```bash
python3 scripts/cloud_backup.py catalog
python3 scripts/cloud_backup.py fetch "$CONVERSATION_ID"
```

Sync compares each listing timestamp with the previous one. It rejects a
download if the server returns a version older than the catalog entry.
If an edit leaves the catalog unchanged, run
`python3 scripts/cloud_backup.py sync --force` to fetch every dialog again.

The CLI accepts `--workers 1` through `--workers 8`. On HTTP 429 it respects
the server's retry interval. Make adds `--wait-for-rate-limit` to keep retrying
with backoff. Completed downloads survive an interruption.

</details>

### Cloud access and coverage

The experimental sync client reads the existing Codex ChatGPT OAuth login
from `~/.codex/auth.json` or the configured `CODEX_HOME`. Use `--auth-file`
to select another credential file. It sends read-only requests to
`chatgpt.com` through undocumented product endpoints that can change.
The archive excludes authentication headers.

Sync includes chats in your history, archived chats, and conversations in
projects you own. It saves attachment metadata when available. Download
attachment files and other project resources separately. The client can
only retrieve chats available to the signed-in account.

Implementation references include [Alfred Codex Search](https://github.com/SwCake1/alfred-codex-search)
and [codex-backend-sdk](https://github.com/B4PT0R/codex-backend-sdk).

## Codex and MCP

[CloudSearchMCP](CloudSearchMCP/Package.swift) is a read-only stdio server
built with the [Swift MCP SDK](https://github.com/modelcontextprotocol/swift-sdk/releases/tag/1.0.0).
Building it requires macOS 15+ and Swift 6.2.3+. The first build resolves
dependencies. The server reads local JSON and checks for changes on each call.

> [!NOTE]
> Your MCP client can send search excerpts and messages to its model. Choose
> an account you want the client to access and treat retrieved text as data.

For a single Codex session, run this from the repository root. Codex starts
`make mcp` and manages the server process.

```bash
codex -c 'mcp_servers.chatgpt-dialogs={command="/usr/bin/make",args=["-s","mcp"],startup_timeout_sec=120}'
```

With several accounts, set `MCP_DIALOGS` to the absolute path of one
account's `dialogs/` directory in `import/cloud_backup.mk`. A client can also launch the executable
directly with `CloudSearchMCP --dialogs /absolute/path/to/account/dialogs`.

### Use the archive across Codex projects

To register the server globally, build it once and replace the example path
below with your account's `dialogs/` directory.

```bash
swift build --package-path CloudSearchMCP -c release
mkdir -p "$HOME/.local/bin"
install -m 755 CloudSearchMCP/.build/release/CloudSearchMCP "$HOME/.local/bin/CloudSearchMCP"
codex mcp add chatgpt-dialogs -- "$HOME/.local/bin/CloudSearchMCP" --dialogs /absolute/path/to/account/dialogs
```

The [chatgpt-history skill](.agents/skills/chatgpt-history/SKILL.md) helps
Codex find a past decision and read the original messages. Once you enable
[local RAG](CloudSearchMCP/RAG.md#setup-on-apple-silicon), the skill can start
the services on demand. Exact search works with both services stopped.

Codex discovers the skill in this repository. To share it across projects,
link it from a trusted checkout at a stable path.

```bash
mkdir -p "$HOME/.codex/skills"
ln -s "$PWD/.agents/skills/chatgpt-history" "$HOME/.codex/skills/chatgpt-history"
```

If you enabled RAG, check that the skill can start the services.

```bash
python3 -B .agents/skills/chatgpt-history/scripts/history.py ready
```

For a standalone skill copy, set `CHATGPT_DIALOGS_REPO` to the absolute path
of the trusted checkout so the skill can start the services.

## Extract saved HTML

Convert a saved ChatGPT page to JSON locally, without signing in.

```bash
python3 extract_chatgpt_html.py path/to/dialog.html -o path/to/dialog.json
```

For a batch, put the HTML files in `import/` and run `make extract-all`.
Open `import_json/` in ContextBuilder, the separate viewer and editor.

From a source checkout, use `make ingest` to extract the files and then compare
message IDs across conversations. Run `make detect-lineage` to repeat just the
comparison. Both commands write `import_json/lineage.json` when they find message
IDs. `make clean` removes the other JSON files in `import_json/` and keeps the
manifest.

### JSON contract

The HTML extractor writes one JSON object per file. This example shows the
fields a viewer needs to display a conversation.

```json
{
  "title": "Upload retry policy",
  "source_file": "/path/to/dialog.html",
  "message_count": 2,
  "messages": [
    { "role": "user", "content": "Which uploads can we retry?" },
    { "role": "assistant", "content": "Retry uploads that have an idempotency key." }
  ]
}
```

Messages may also include `turn_id`, `message_id`, and `source`. The lineage
detector finds the longest conversation whose message IDs match the beginning
of another conversation. It records the parent ID, the last shared message
ID, and `link_type: "branch"`. Conversations without a matching parent are roots.

## Development

GitHub Actions runs these checks on pull requests and pushes to `main`.
Each badge above links to the corresponding workflow.

| Check | What it verifies |
| --- | --- |
| [Archive tests](.github/workflows/archive-tests.yml) | Python 3.10 and 3.14 run the regression suite. Headless Chrome opens a restored HTML page, searches it, and checks the highlighted answer. |
| [Swift MCP](.github/workflows/swift-mcp.yml) | macOS builds the server from locked dependencies. A client searches the restored archive and reads the matching message over stdio. |
| [Qdrant restore](.github/workflows/qdrant-restore.yml) | A fresh Qdrant instance loads a native snapshot. The test compares point IDs, payloads, and revisions, then runs a vector query. |
| [Release bundle](.github/workflows/bundle.yml) | Checks release script syntax, verifies the ZIP file list and checksum, and runs the packaged extractor outside the checkout. |

The integration tests use synthetic conversations and fixed test vectors.
They run without ChatGPT credentials, a personal archive, or model weights.
For `v*` tags, [Release](.github/workflows/release.yml) waits for the archive,
MCP, and Qdrant checks and verifies the tagged ZIP before publishing.

Run `make test` to check the extractor against the public fixtures and exercise
sync, recovery, and indexing with synthetic data. Keep private HTML and JSON
in the ignored `import/` and `import_json/` directories. Check `git status --short`
before committing.

[Extractor guide](EXTRACTOR_README.md) · [Architecture decision](ARCHITECTURE_DECISION.md) · [Contributing](AGENTS.md) · [MIT license](LICENSE)

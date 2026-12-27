# ChatGPTDialogs

ChatGPTDialogs is an extractor-first repository for converting saved ChatGPT HTML pages into normalized JSON dialogs and validating the parser against a checked-in regression corpus.

The viewer/editor now lives in the separate `ContextBuilder` repository. This repository keeps the extractor, its fixtures, and the HTML/JSON contract. The browser-capture scripts remain here for now as local workflow helpers, but they are not part of the `ContextBuilder` boundary.

Quick start:

```bash
python3 extract_chatgpt_html.py path/to/dialog.html -o path/to/dialog.json
```

## Main Workflows

### 1. Extract saved HTML into JSON

Convert a single saved ChatGPT page:

```bash
python3 extract_chatgpt_html.py import/example.html -o import_json/example.json
```

Batch-extract all local HTML files from `import/` into `import_json/`:

```bash
make extract-all
```

### 2. Run extractor regression tests

```bash
make test
```

Tests use the checked-in public corpus under `tests/fixtures/`.

### 3. Detect lineage and generate relationships

When exporting ChatGPT conversations at different times or from branches, exported JSON files often share identical `message_id` sequences at the beginning. The lineage detection script identifies these relationships and generates a manifest:

```bash
make detect-lineage
```

This outputs `import_json/lineage.json` with detected prefix relationships in ContextBuilder-compatible format:
- Files with no shared messages are marked as roots
- Files where another file's entire sequence is a prefix are marked as branches
- Each branch records the parent conversation_id and the branch point (last shared message_id)
- All relationships use `link_type: "branch"` (both continuations and divergences are branches)

Example:
```json
{
  "conversation_id": "SpecGraph_-_DB_Schema_Query_Language",
  "file": "SpecGraph_-_DB_Schema_Query_Language.json",
  "message_count": 10,
  "lineage": {
    "parents": [
      {
        "conversation_id": "SpecGraph_-_Модель",
        "message_id": "a25d74ee-fc64-4d83-b7cd-bf8dc7309219",
        "link_type": "branch"
      }
    ]
  }
}
```

### 4. Optional local browser capture

If you still use the legacy local capture flow, you can save the active ChatGPT tab into `import/` and optionally extract it into `import_json/`:

```bash
make capture-browser
make capture-browser-extract
```

Supported browsers:

- `Safari`
- `Google Chrome`
- `Brave Browser`
- `Chromium`

Safari note:

- Safari capture requires `Allow JavaScript from Apple Events` in the `Developer` section of Safari Settings.

You can tune timing with variables such as:

```bash
ACTIVATION_DELAY=2 SCROLL_PAUSE=2 MAX_SCROLLS=30 make capture-browser
```

### 5. Open extracted JSON in ContextBuilder

`ContextBuilder` is the local viewer/editor for extracted dialogs. Point it at `import_json/` or at another directory containing compatible dialog JSON files.

### 6. Back up cloud conversations directly

The experimental cloud backup CLI reads the personal ChatGPT history using
the existing Codex CLI ChatGPT login. It requires Python 3.10+ and uses only
the standard library.

```bash
codex login status
# If necessary, use codex login and sign in with ChatGPT.

python3 scripts/cloud_backup.py catalog
python3 scripts/cloud_backup.py fetch <conversation-uuid>
python3 scripts/cloud_backup.py sync
python3 scripts/cloud_backup.py index  # optional offline repair or migration
python3 scripts/cloud_backup.py verify
```

To store backups on a separate drive, pass the same archive directory to each
command. To try the newest ten conversations first, use:

```bash
python3 scripts/cloud_backup.py --archive-dir /path/to/backup sync --limit 10
python3 scripts/cloud_backup.py --archive-dir /path/to/backup verify
```

From the repository root, run `make sync` to refresh history and search,
`make resume` to finish a previous catalog, `make search` to open the saved
page on macOS, `make index` for offline indexing, or `make verify` for offline
integrity checks. Sync uses one worker and waits on rate limits. Override with
`make sync WORKERS=2`. Set `ARCHIVE_DIR` on the command line or save settings
in the ignored file `import/cloud_backup.mk` for a personal archive. For example:

```make
ARCHIVE_VOLUME := /Volumes/MyDrive
ARCHIVE_DIR := $(ARCHIVE_VOLUME)/Backups/ChatGPTDialogs
```

The Make targets check the configured volume directory before starting.
New archives default to `~/.local/share/ChatGPTDialogs/backups/`. If the
old `import/cloud_backup/` contains account state, the CLI stops before using
the new default. Set `ARCHIVE_DIR := import/cloud_backup` to keep using it,
or copy the whole archive outside the checkout and run `make verify` there.
Update any explicit MCP paths when switching archives. Each account has its
own directory containing the following files.

- `catalog.json` with ordinary, archived and owned-project conversation IDs,
  timestamps and titles;
- `raw/<conversation-id>/<sha256>.json.gz` with the complete returned
  conversation object, including message trees, alternate branches, IDs,
  timestamps, and tool and attachment metadata;
- `dialogs/` with normalized JSON for the visible current branch, compatible
  with ContextBuilder and `scripts/detect_lineage.py`;
- `state/` with the last completed snapshot for each conversation;
- `Поиск.html` with local full-text search and the visible messages of each
  saved conversation. This private file contains the searchable archive.

### Recovery and accidental deletion

Successful `sync`, `resume` and `fetch` save local recovery points under
`~/.local/share/ChatGPTDialogs/recovery/<account>/`. A partial sync can also
save completed dialogs. Run `make verify` to check raw hashes, normalized
messages and catalog coverage. Run `make snapshot` to create or recheck a
point offline. These commands require Python 3.10+ and a local filesystem
supporting hard links for atomic publication. Keep the recovery store private.
It contains the conversation text and prior versions.

For drive failure protection, place the copy on a second physical disk.
Both defaults use the home drive. For example, when the archive is on an
external SSD, keep the default recovery store on the internal disk. To
configure a different store for Make, add this to `import/cloud_backup.mk`:

```make
SNAPSHOT_DIR := /Volumes/RecoveryDisk/ChatGPTDialogs
```

For direct CLI runs, pass `--snapshot-dir /Volumes/RecoveryDisk/ChatGPTDialogs`
before the command. The store deduplicates identical files by SHA-256 and
publishes a dated manifest only after checking every copied file. Keep the
whole store, including `objects/`. Old recovery points share objects. Retention
is unbounded. A missing mounted macOS drive or missing files from the previous
point stop sync before it starts downloading into a replacement archive.

```bash
make snapshot
make restore RESTORE_DIR="$HOME/ChatGPTDialogs-restored"
make verify ARCHIVE_DIR="$HOME/ChatGPTDialogs-restored"
```

Restore works offline with the source drive disconnected. It verifies the
latest point for each account, rebuilds HTML search and publishes the result
in a new directory. An existing destination fails. Select an older point
with `POINT=/absolute/path/to/timestamp-hash.json.gz`. That restores just
its account. Check the result before switching the live archive path.
Recovery points include raw history, dialog JSON, state, catalog when present
and an optional RAG manifest. The generated search page is reproducible.
See [Qdrant snapshots and rebuilding](CloudSearchMCP/RAG.md#recovery) for
recovering the optional vector index.

### Offline search and synchronization

Open `Поиск.html` in a current version of Safari or Chrome. Type word prefixes
or wrap a phrase in double quotes. Terms must occur together in a single
message or title. Filter by project or author and use the arrows to jump
between matching messages. Reload an open tab after syncing.

Every `sync` (including `--resume` and partial downloads) and successful
`fetch` updates the offline page under the archive lock. Each dialog has its
own compressed postings and text inside the page. Changed dialogs replace their
previous searchable branch. Unchanged fragments are reused when publishing
the single HTML file. An unchanged run skips the write. The first run with an
older archive builds this format once. The offline `index` command also repairs
a missing page without making requests. Search covers all completed local
snapshots, including conversations that have disappeared from the catalog.
The active branch of the latest version is searchable for each conversation.

`sync` refreshes the catalog and downloads conversations that are new or
updated. Sync compares the catalog timestamp with the prior listing recorded
for each saved conversation because detail timestamps can run ahead of the
catalog. A response older than the requested catalog revision is rejected for
retry. Changes that leave all catalog fields identical require `sync --force`.
Previous raw versions are retained even when the cloud conversation
changes or disappears. An interrupted sync can be resumed with the same
command, or use `sync --resume` to reuse the previous catalog without
listing history again. Use `sync --force` to re-fetch every selected
conversation, or `--workers 1` to reduce concurrent requests. On HTTP 429,
the client waits for the server's Retry-After interval and retries; if all
attempts fail, sync stops new requests and preserves completed snapshots.
For a long initial backup, `sync --resume --workers 1 --wait-for-rate-limit`
keeps retrying with additional backoff when the server remains rate-limited.
The offline `verify` command
checks snapshot hashes and normalized JSON against the current raw versions.

The tool reads ChatGPT OAuth credentials from `~/.codex/auth.json` (or
`--auth-file`) and sends read-only requests to `chatgpt.com`. Exported data
does not contain the authentication headers. The product API is undocumented
and its availability can change. Attachment references and metadata are
retained when present in the conversation object. Attachment binaries,
deleted or temporary chats unavailable to the catalog, and project resources
other than conversations are outside the current backup scope.

The read-only routes were independently verified against the service.
References:
[Alfred Codex Search](https://github.com/SwCake1/alfred-codex-search)
and [codex-backend-sdk](https://github.com/B4PT0R/codex-backend-sdk).

### 7. Search the local archive from an MCP client

`make mcp` launches a read-only stdio server using the official
[Swift MCP SDK 1.0.0](https://github.com/modelcontextprotocol/swift-sdk/releases/tag/1.0.0).
It requires macOS 15+ and Swift 6.2.3+ to build. The first build resolves dependencies.
Set `ARCHIVE_DIR` as for `make sync`. With multiple accounts, choose one explicitly
with `MCP_DIALOGS=/absolute/path/to/account/dialogs` in `import/cloud_backup.mk`.
For a direct executable launch, run `CloudSearchMCP --dialogs /absolute/path/to/account/dialogs`.

To enable the archive for a single Codex CLI session, run this in the repository root
after configuring the archive. The MCP client manages the server process.

```bash
codex -c 'mcp_servers.chatgpt-dialogs={command="/usr/bin/make",args=["-s","mcp"],startup_timeout_sec=120}'
```

- `search_dialogs` looks for a literal substring, ignoring case, in a title or one
  message. Use `{"query":"Swift","role":"user","limit":5}` for your own questions.
  Omit `role` for all matches or choose `assistant` or `title`. Results contain
  one excerpt per dialog. Title hits come first, then recent conversations.
- `read_dialog` accepts a `conversation_id` from search. To start near the hit,
  pass `message_index` as `start` and copy `offset` if present. Continue with
  `next_start` and `next_offset` until they are omitted. Each page contains up to
  12,000 characters of message text.

The server reads the normalized visible branch from local JSON. It caches text
in memory and checks for changed files on each call. The HTML page and cloud
credentials are independent of this server. Tool results contain private excerpts
and are available to the calling client and its model.

#### Codex skill for searching past conversations

[chatgpt-history](.agents/skills/chatgpt-history/SKILL.md) starts the local
services on demand for semantic and hybrid requests. Literal search and reading
a known dialog work with the services stopped. Set up the global stdio server
named `chatgpt-dialogs` with `~/.local/bin/CloudSearchMCP --dialogs /absolute/path/to/account/dialogs`
and enable [local RAG](CloudSearchMCP/RAG.md) for that account first.

Codex discovers the skill in this checkout. For other projects, link it once
from a trusted, stable checkout if the skill name is available:

```sh
mkdir -p ~/.codex/skills
ln -s "$PWD/.agents/skills/chatgpt-history" ~/.codex/skills/chatgpt-history
```

A symlink shares one skill across projects. Point it at a permanent checkout
before retiring a temporary worktree. A standalone copy needs the absolute
path to the trusted checkout in `CHATGPT_DIALOGS_REPO` for service startup.
To check readiness from the repository root, run:

```sh
python3 -B .agents/skills/chatgpt-history/scripts/history.py ready
```

#### Optional local semantic and hybrid retrieval

The default `exact` mode works offline. For local EmbeddingGemma 2 and
Qdrant, see [RAG setup and evaluation](CloudSearchMCP/RAG.md). Use
`mode=semantic` for meaning or `mode=hybrid` to combine meaning, words and
literal matches. All modes support `project` (part of the ChatGPT project
name), `since` and `until` (inclusive UTC update dates in YYYY-MM-DD format).

## JSON Contract

Extracted JSON files are expected to contain:

```json
{
  "title": "Conversation Title",
  "source_file": "/absolute/path/to/file.html",
  "message_count": 42,
  "messages": [
    {
      "role": "user",
      "content": "..."
    },
    {
      "role": "assistant",
      "content": "..."
    }
  ]
}
```

Each message may also include `turn_id`, `message_id`, and `source`.

Any viewer or downstream tool should treat this JSON shape as the stable file-level contract.

## Working Conventions

- There is no package manager or compiled build step.
- Runtime capture outputs in `import/` and `import_json/` are local working files; checked-in public fixtures live under `tests/fixtures/`.
- Prefer ASCII unless the file already contains non-ASCII text.
- Do not overwrite checked-in exports unless that is the explicit goal.
- Before finishing work, verify the worktree with:

```bash
git status --short
```

## Current Caveats

- Browser capture on macOS depends on Automation permissions for the terminal app controlling the browser.
- ChatGPT DOM structure changes over time, so extractor regressions should be guarded with `make test`.
- `import/` and `import_json/` are ignored runtime directories; fixtures belong under `tests/fixtures/`.

## Repository Layout

- `extract_chatgpt_html.py`: converts saved ChatGPT HTML pages into normalized JSON dialog files.
- `tests/fixtures/`: public HTML/JSON regression corpus for the extractor.
- `tests/test_extract_chatgpt_html.py`: extractor regression tests.
- `tests/test_detect_lineage.py`: lineage detection tests.
- `scripts/capture_chatgpt_tab.sh`: local macOS capture helper that saves the current browser conversation HTML into `import/`.
- `scripts/browser_eval.js`: JXA bridge used by the capture script to run JavaScript in the active browser tab.
- `scripts/detect_lineage.py`: detects shared message-ID prefixes and generates ContextBuilder-compatible lineage metadata.
- `scripts/cloud_backup.py`: archives cloud conversations and their message trees using the existing Codex login.
- `.github/workflows/release.yml`: GitHub Actions workflow that publishes minimal release bundles for `v*` tags.
- `import/`: local runtime directory for captured ChatGPT HTML.
- `import_json/`: local runtime directory for extracted JSON.
- `page_example/`: example HTML reference material.
- `pre_ideal_example_markdown/`: draft/reference markdown content.
- `EXTRACTOR_README.md`: detailed notes for the extraction flow.
- `CAPTURE_README.md`: local browser-capture manual for the legacy Mac workflow.
- `ARCHITECTURE_DECISION.md`: current extractor/viewer/capture boundary decision.

## Related Documents

- `EXTRACTOR_README.md`: extractor usage details and JSON contract notes.
- `CAPTURE_README.md`: Mac browser-capture workflow for saving live ChatGPT tabs into `import/` and `import_json/`.
- `ARCHITECTURE_DECISION.md`: practical repo split between `ChatGPTDialogs`, `ContextBuilder`, and future `capture-browser`.
- `AGENTS.md`: contributor instructions for coding style, validation, and export handling.

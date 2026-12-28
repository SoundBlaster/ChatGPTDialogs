# Local RAG for ChatGPTDialogs

RAG is opt-in for each archive. `search_dialogs` defaults to literal search
and works without either service. In RAG modes the Swift server sends the
query only to loopback ports. All three modes return the latest saved visible
branch and the same identifiers for `read_dialog`. The MCP client can send
returned snippets to its model.

## Setup on Apple Silicon

Set `RAG_HOME` in the ignored `import/cloud_backup.mk` to a private directory
outside the checkout on a mounted drive. Use the same `ARCHIVE_DIR` as sync.
Choose `MCP_DIALOGS` when several accounts are present. Install the following
files under `RAG_HOME` from the indicated publishers and verify release checksums.

- `bin/qdrant` from [Qdrant v1.21.0](https://github.com/qdrant/qdrant/releases/tag/v1.21.0), macOS arm64.
- `llama-b13729/llama-server` with its sibling libraries from [llama.cpp b13729](https://github.com/ggml-org/llama.cpp/releases/tag/b13729).
- `embeddinggemma-2-Q8_0.gguf` from [ggml-org](https://huggingface.co/ggml-org/embeddinggemma-2-GGUF).
  Use the text weights. The launcher checks the file's SHA-256 digest before startup.
  See the [EmbeddingGemma 2 model card](https://gemma.ai/models/embeddinggemma/model-card-v2/)
  for task prompts and model terms.

Run these commands at the repository root:

```sh
make rag-up
make rag-index
```

Qdrant listens on 127.0.0.1:16333 (gRPC 16334). llama-server listens on
127.0.0.1:18081. These are local, unauthenticated processes intended for one
trusted Mac user. Qdrant storage and logs are under `RAG_HOME`. Protect the
directory like the original backup. It contains embeddings, conversation IDs,
titles, projects and timestamps. The server reads message text from local JSON.

The first index covers every completed conversation. Subsequent `sync`,
`resume` and `fetch` runs update changed dialogs when enabled. A source
snapshot hash or project rename invalidates a dialog. The indexer stores an
atomic manifest after completed batches and retries deterministic point IDs
on restart. An incomplete refresh blocks semantic and hybrid calls. Run
`make rag-up` after reboot and `make rag-index` to catch up. Use `make rag-off`
to disable retrieval and automatic refresh while keeping stored points.
`make rag-down` stops only the managed processes. To resume, run both startup
commands again.

## Troubleshooting

### Qdrant uses several CPU cores while idle

During one incident on macOS, Activity Monitor showed roughly 800% CPU
(about eight cores). Qdrant still listened on port 16333, but HTTP requests
timed out. `lsof` showed a missing working directory and revoked log file
descriptors. The external drive was already visible again. These symptoms
suggest the process lost access to its original mount. The exact trigger
was not confirmed. High CPU alone can also occur during indexing.

**Check both services.** Run these commands from the repository root.
Set the shell variable to the actual directory configured in
`import/cloud_backup.mk`. Make variables do not automatically reach your shell.

```bash
RAG_HOME="$HOME/.local/share/ChatGPTDialogs"  # replace if using another drive
curl -fsS --max-time 3 http://127.0.0.1:16333/readyz
curl -fsS --max-time 3 http://127.0.0.1:18081/health
if pid=$(cat "$RAG_HOME/qdrant.pid") && [[ "$pid" =~ ^[0-9]+$ ]]; then
  ps -p "$pid" -o pid,pcpu,etime,comm
  lsof -nP -a -p "$pid" -d cwd,1,2
fi
```

If the PID file is missing or stale, check the listener with
`lsof -nP -iTCP:16333 -sTCP:LISTEN`. A ready Qdrant with an unreachable
port 18081 means the embedding service also needs attention. Keep logs and
collection names private.

**Recover without deleting the index.**

1. Pause archive sync and indexing. Verify that the expected volume is mounted
   and that `$RAG_HOME/storage` contains the original collection. For an
   external drive, compare the volume UUID from `diskutil info /Volumes/YourDrive`
   with the known drive. Stop if unsure.
2. Run `make rag-down` to stop both managed services. The helper checks the
   executable path and waits up to ten seconds after sending SIGTERM.
   If it reports that Qdrant is still running, recheck the PID, executable
   path and listener immediately. Only for a confirmed unresponsive instance,
   force quit that PID in Activity Monitor as a last resort. This can
   interrupt writes. Never kill all processes by name.
3. Run `make rag-up`. Repeat both health checks above. If startup fails,
   inspect `qdrant.log` and `embedding.log` under `RAG_HOME`. Avoid starting a
   second instance against the same storage.
4. List collections and inspect the existing one. Replace the example name
   with the value returned by the first command.

```bash
curl -fsS --max-time 5 http://127.0.0.1:16333/collections
collection='replace_with_collection_name'
curl -fsS --max-time 5 "http://127.0.0.1:16333/collections/$collection"
```

Check `status`, `optimizer_status` and `points_count` against the previous
index. In the incident, the restarted process settled at 0% CPU while idle,
all shards were ready and the point count matched the last indexing run.
If data is missing or indexing was interrupted, follow [Recovery](#recovery)
before resuming sync. Test a semantic search to verify the full path.

**Before ejecting a drive**, finish active writes and run `make rag-down`.
After remounting, verify the volume and run `make rag-up`. The helper checks
readiness at startup only. It does not monitor mount changes or automatically
restart an unhealthy service.

## Recovery

`make rag-index` stops if a previously indexed dialog loses its local state,
a dialog file is missing, or a populated collection loses its manifest.
An interrupted run keeps the index marked dirty. Check the mounted drive
and run `make verify` before repairing the archive.

The [archive recovery points](../README.md#recovery-and-accidental-deletion)
contain the source data for rebuilding Qdrant. After an offline restore,
exact search is available immediately. Use `make rag-up` and `make rag-index`
with the restored account and a fresh Qdrant storage directory to re-embed.
Use the original account directory name. It determines the collection ID.
A previous recovery point can represent older versions of the same dialogs,
so test recovery against an isolated instance.

For a faster recovery, run `make rag-snapshot` while the local Qdrant service
is running and the index is current. This manual command takes an archive
recovery point, checks the exact point count, creates a native collection
snapshot under `RAG_HOME/snapshots/` and copies it to
`SNAPSHOT_DIR/<account>/qdrant/<name>.snapshot/` with the matching manifest.
It checks the SHA-256 of the decompressed copy against Qdrant's checksum.
Allow disk space for the native snapshot and the compressed copy on every run.

To test a native snapshot, use a new directory and an unused pair of ports.
Set `COPY` to the snapshot directory printed by the command. Keep the
uncompressed file private. Run this with the same Qdrant version.

```bash
umask 077
TEST_DIR="$(mktemp -d)"
NAME="$(basename "$COPY")"
gzip -dc "$COPY/$NAME.gz" > "$TEST_DIR/$NAME"
(cd "$TEST_DIR" && shasum -a 256 -c "$COPY/$NAME.sha256") || exit 1
COLLECTION="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["collection"])' "$COPY/manifest.json")"
QDRANT__STORAGE__STORAGE_PATH="$TEST_DIR/storage" \
QDRANT__STORAGE__SNAPSHOTS_PATH="$TEST_DIR/snapshots" \
QDRANT__SERVICE__HOST=127.0.0.1 QDRANT__SERVICE__HTTP_PORT=26333 \
QDRANT__SERVICE__GRPC_PORT=26334 "$RAG_HOME/bin/qdrant" --disable-telemetry \
  --snapshot "$TEST_DIR/$NAME:$COLLECTION"
```

Compare the recovered point count and revisions with the saved manifest
before connecting clients. Stop the test instance with Ctrl+C.

## Search

Examples of arguments to `search_dialogs`:

```json
{"mode":"exact","query":"URLSession","role":"user"}
{"mode":"semantic","query":"Как я собирался сохранять контекст между сессиями?"}
{"mode":"hybrid","query":"решения по архитектуре","project":"Example","since":"2026-01-01","until":"2026-12-31"}
```

- **exact** matches a case-insensitive substring in one message or title.
- **semantic** retrieves dense cosine neighbors from EmbeddingGemma 2
  (768 dimensions). Each title and current-branch message has its own
  point or points. Long messages split at whitespace or a hard cap of
  1250 Unicode code points with 100 characters of overlap.
- **hybrid** combines those lists with an IDF-weighted sparse term search
  in Qdrant. Both embedding and sparse indexing run locally. The sparse
  weights use BM25 term saturation, 32-bit hashed terms and an assumed
  average length of 150 tokens. See [Qdrant hybrid queries](https://qdrant.tech/documentation/search/hybrid-queries/).

The server deduplicates by conversation and fuses ranks in Swift with
`12 / (12 + zeroBasedRank)` per contributing list. Each mode applies the same
metadata multiplier. The update date adds up to 30% with a half-life of 120 days.
Title and project token coverage add up to 18% and 10%. Project membership
comes from the ChatGPT catalog. Unassigned conversations use their title
and date. Filters use case-insensitive project substrings, inclusive update
dates in UTC and optional user/assistant/title roles. Results include
`updated_at`, `project` and `project_id` when available, `matched_by`, and the
source message position. Message-level citations can be checked with
`read_dialog`.

## Private comparison

Prepare a private JSON array outside Git. Each row needs `query`, a known
`target` conversation UUID and a `kind` label. Optional `filters` are passed
to every mode. Fix targets before collecting results. Separate copied questions
from paraphrases because the former occur verbatim in the archive.

```sh
python3 scripts/evaluate_rag.py /path/to/CloudSearchMCP /path/to/account /private/cases.json /private/results.json
```

The client calls MCP over stdio and reports Hit@1, Hit@5, MRR@10 and median
latency after a warmup. It measures retrieval of a specific conversation.
Other useful dialogs can rank above that target. Store both files privately.

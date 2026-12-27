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

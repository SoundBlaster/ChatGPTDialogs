PYTHON ?= python3
EXTRACTOR := extract_chatgpt_html.py
IMPORT_DIR := import
OUTPUT_DIR := import_json
RELEASE_BUILD_SCRIPT := scripts/build-release-bundle.sh
RELEASE_VERIFY_SCRIPT := scripts/verify-release-bundle.sh
-include import/cloud_backup.mk
ARCHIVE_DIR ?= $(HOME)/.local/share/ChatGPTDialogs/backups
SNAPSHOT_DIR ?= $(HOME)/.local/share/ChatGPTDialogs/recovery
CLOUD_SCRIPT ?= scripts/cloud_backup.py
WORKERS ?= 1
MCP_PACKAGE ?= CloudSearchMCP
MCP_DIALOGS ?=
RAG_HOME ?= $(HOME)/.local/share/ChatGPTDialogs
RAG_SCRIPT ?= scripts/cloud_rag.py
RAG_SERVICES ?= scripts/rag_services.py
MCP_FLAGS ?=
CLOUD_BACKUP = $(PYTHON) -B "$(CLOUD_SCRIPT)" --archive-dir "$(ARCHIVE_DIR)" --snapshot-dir "$(SNAPSHOT_DIR)"

VERSION ?= v0.0.1
RELEASE_ARTIFACT := dist/release/ChatGPTDialogs-$(patsubst v%,%,$(VERSION)).zip

HTML_FILES := $(wildcard $(IMPORT_DIR)/*.html)
JSON_FILES := $(patsubst $(IMPORT_DIR)/%.html,$(OUTPUT_DIR)/%.json,$(HTML_FILES))

.PHONY: help dirs extract-all detect-lineage ingest test release-bundle verify-release-bundle clean

.PHONY: sync resume index search verify snapshot restore check-archive mcp rag-up rag-down rag-index rag-snapshot rag-off

help:
	@echo "Targets:"
	@echo "  make sync         Sync new and updated chats and refresh offline search"
	@echo "  make resume       Continue using the saved catalog"
	@echo "  make index        Update offline search from local snapshots"
	@echo "  make search       Open offline search in the browser (macOS)"
	@echo "  make verify       Check local backup integrity"
	@echo "  make snapshot     Save a verified recovery point in $(SNAPSHOT_DIR)"
	@echo "  make restore RESTORE_DIR=/new/path  Recover into a new directory"
	@echo "  make mcp          Serve local archive search over MCP stdio"
	@echo "  make rag-up       Start local Qdrant and the embedding model"
	@echo "  make rag-index    Enable local RAG and update changed dialogs"
	@echo "  make rag-snapshot Copy a verified Qdrant snapshot to the recovery directory"
	@echo "  make rag-off      Disable RAG for this archive and keep its index"
	@echo "  make rag-down     Stop the two managed local processes"
	@echo "  Archive directory: $(ARCHIVE_DIR)"
	@echo "  make extract-all  Extract all HTML files from $(IMPORT_DIR)/ into $(OUTPUT_DIR)/"
	@echo "  make detect-lineage Detect shared prefixes and write lineage.json"
	@echo "  make ingest       Extract saved HTML, then detect shared message prefixes"
	@echo "  make test         Run extractor regression tests"
	@echo "  make release-bundle VERSION=v0.0.1 Build a minimal release bundle"
	@echo "  make verify-release-bundle VERSION=v0.0.1 Verify a built release bundle"
	@echo "  make clean        Remove extracted JSON files and keep lineage.json"

check-archive:
	@test -n "$(ARCHIVE_DIR)" || { echo "ARCHIVE_DIR is empty" >&2; exit 1; }
	@if [ -n "$(ARCHIVE_VOLUME)" ] && [ ! -d "$(ARCHIVE_VOLUME)" ]; then \
		echo "Archive volume unavailable: $(ARCHIVE_VOLUME)" >&2; exit 1; \
	fi

# Use the adapter shipped with this checkout, even when CLOUD_SCRIPT points
# to an older worktree. The expected directory travels only in the environment.
.PHONY: sync-ui
sync-ui: check-archive
	@$(PYTHON) -B scripts/cloud_backup.py --archive-dir "$(ARCHIVE_DIR)" --snapshot-dir "$(SNAPSHOT_DIR)" sync --ui --workers "$(WORKERS)"

sync resume: check-archive
	@$(CLOUD_BACKUP) sync $(if $(filter resume,$@),--resume )--workers "$(WORKERS)" --wait-for-rate-limit

index verify snapshot: check-archive
	@$(CLOUD_BACKUP) $@

restore:
	@test -n "$(RESTORE_DIR)" || { echo "Set RESTORE_DIR to a new directory" >&2; exit 1; }
	@$(CLOUD_BACKUP) restore --to "$(RESTORE_DIR)" $(if $(POINT),--point "$(POINT)")

rag-up rag-down: check-archive
	@$(PYTHON) -B "$(RAG_SERVICES)" $(patsubst rag-%,%,$@) "$(RAG_HOME)"

rag-index rag-snapshot rag-off: check-archive
	@if [ -n "$(MCP_DIALOGS)" ]; then set -- "$(MCP_DIALOGS)"; else set -- "$(ARCHIVE_DIR)"/*/dialogs; fi; \
	if [ "$$#" -ne 1 ] || [ ! -d "$$1" ]; then \
		echo "Set MCP_DIALOGS to one account's dialogs directory." >&2; exit 1; \
	fi; \
	exec $(PYTHON) -B "$(RAG_SCRIPT)" "$$1/.." $(if $(filter rag-off,$@),--disable) $(if $(filter rag-snapshot,$@),--snapshot-dir "$(SNAPSHOT_DIR)" --home "$(RAG_HOME)")

mcp: check-archive
	@if [ -n "$(MCP_DIALOGS)" ]; then set -- "$(MCP_DIALOGS)"; else set -- "$(ARCHIVE_DIR)"/*/dialogs; fi; \
	if [ "$$#" -ne 1 ] || [ ! -d "$$1" ]; then \
		echo "Set MCP_DIALOGS to one account's dialogs directory." >&2; exit 1; \
	fi; \
	exec swift run --quiet --package-path "$(MCP_PACKAGE)" $(MCP_FLAGS) CloudSearchMCP --dialogs "$$1"

search: check-archive
	@set -- "$(ARCHIVE_DIR)"/*/Поиск.html; \
	if [ ! -f "$$1" ]; then echo "No search page found. Run make sync or make index." >&2; exit 1; fi; \
	open "$$@"

dirs:
	@mkdir -p $(IMPORT_DIR) $(OUTPUT_DIR)

extract-all: dirs $(JSON_FILES)
	@echo "Extracted $(words $(JSON_FILES)) file(s) into $(OUTPUT_DIR)/"

$(OUTPUT_DIR)/%.json: $(IMPORT_DIR)/%.html $(EXTRACTOR) | dirs
	@$(PYTHON) $(EXTRACTOR) "$<" -o "$@"

detect-lineage: dirs
	@$(PYTHON) scripts/detect_lineage.py $(OUTPUT_DIR)

ingest: extract-all
	@$(MAKE) detect-lineage

test:
	@$(PYTHON) -m unittest discover -s tests -p 'test_*.py'

release-bundle:
	@./$(RELEASE_BUILD_SCRIPT) "$(VERSION)" .

verify-release-bundle:
	@./$(RELEASE_VERIFY_SCRIPT) "$(RELEASE_ARTIFACT)"

clean:
	@if [ -d "$(OUTPUT_DIR)" ]; then \
		find "$(OUTPUT_DIR)" -maxdepth 1 -type f -name '*.json' ! -name 'lineage.json' -delete; \
	fi

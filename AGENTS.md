# Repository Guidelines

## Project Structure & Module Organization

This repository stores ChatGPTDialogs source material, extraction utilities, and exported conversation artifacts.

- `README.md`: project overview.
- `EXTRACTOR_README.md`: usage notes for the extraction scripts.
- `extract_chatgpt_html.py`: Python script that converts saved ChatGPT HTML pages into normalized JSON.
- `scripts/build-release-bundle.sh` and `scripts/verify-release-bundle.sh`: release bundle builder and policy checker.
- `tests/fixtures/`: checked-in public HTML/JSON regression corpus for the extractor.
- `import/` and `import_json/`: local runtime directories for saved HTML and extracted JSON.
- `ARCHITECTURE_DECISION.md`: current extractor and viewer responsibilities.
- `.github/workflows/release.yml`: GitHub Actions release workflow for `v*` tags.
- `page_example/` and `pre_ideal_example_markdown/`: example reference material.

## Build, Test, and Development Commands

There is no package manager or compiled build step. Use the scripts directly:

- `make extract-all`: converts local HTML files from `import/` into JSON in `import_json/`.
- `make test`: runs the extractor regression suite against checked-in fixtures.
- `make release-bundle VERSION=v0.0.1`: builds a minimal release asset locally.
- `make verify-release-bundle VERSION=v0.0.1`: validates the local release asset for that version.
- `./scripts/build-release-bundle.sh v0.0.1 .`: builds a minimal release asset locally.
- `./scripts/verify-release-bundle.sh dist/release/ChatGPTDialogs-0.0.1.zip`: validates a built release asset.
- `git status --short`: verify only the intended export or documentation files changed.

## Coding Style & Naming Conventions

- Use ASCII unless a file already contains Russian or other non-ASCII text.
- Python: 4-space indentation, small focused functions, standard library only when practical.
- File naming for generated artifacts should follow the current title-derived slug format used in `import/` and `import_json/`.

## Testing Guidelines

Validate changes with the checked-in regression corpus:

- Run `make test`.
- Confirm the output JSON parses and contains `title`, `source_file`, `message_count`, and `messages`.

## Commit & Pull Request Guidelines

Git history uses short, imperative commit messages such as `Add page example`. Keep commits focused and present tense.

For pull requests:

- Summarize what changed and why.
- Mention any updated export files or scripts.
- Include screenshots only if you changed rendered markdown or example content.

## Contributor Notes

Do not overwrite existing exported data unless that is the explicit goal. Keep local runtime output in `import/` and `import_json/`; add only stable public fixtures under `tests/fixtures/`. The viewer/editor lives in the separate `ContextBuilder` repository and should not be reintroduced here.

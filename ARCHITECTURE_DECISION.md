# Architecture Decision: Separate HTML Extraction from the Viewer

## Status

Accepted for the current repository split.

## Context

ChatGPT markup can change independently of the viewer. Keeping the HTML
parser and its regression fixtures together lets us test changes against
the JSON format that the viewer reads.

## Decision

1. `ChatGPTDialogs` converts saved HTML to dialog JSON and maintains the
   file contract, regression fixtures, and batch import commands.
2. `ContextBuilder` provides the viewer and editing API for those JSON files.
   It reads an explicitly configured directory.

## Functional Module Mapping

The conceptual modules still matter, but they map to repositories differently:

### `dialog-domain`

Purpose:

- define the stable dialog JSON contract shared between repos

Lives primarily in:

- `ChatGPTDialogs` documentation and extractor output

### `extract-html`

Purpose:

- transform saved ChatGPT HTML into normalized dialog JSON

Lives in:

- `ChatGPTDialogs`

### `viewer-api`

Purpose:

- expose list/read/write/delete operations for dialog JSON files

Lives in:

- `ContextBuilder`

### `viewer-web`

Purpose:

- browse and edit extracted dialogs through a local UI

Lives in:

- `ContextBuilder`

## Interface Contract To Freeze Early

`ContextBuilder` should read any directory containing JSON files with this minimum shape:

### `Dialog`

- `title`
- `source_file`
- `message_count`
- `messages[]`

### `Message`

- `role`
- `content`
- optional `message_id`
- optional `turn_id`
- optional `source`

This file-level contract is the integration point between the two repositories.

## Practical Repo Split

### Keep in `ChatGPTDialogs`

- `extract_chatgpt_html.py`
- `tests/fixtures/`
- `tests/test_extract_chatgpt_html.py`
- documentation about the HTML-to-JSON extraction flow
- minimal local import workflow around `import/` and `import_json/`

### Move to `ContextBuilder`

- `viewer/server.py`
- `viewer/index.html`
- viewer usage documentation
- local viewer-oriented `Makefile` or CLI entrypoints

## Current File Mapping

- `extract_chatgpt_html.py`
  - stays in `ChatGPTDialogs`
  - remains the main extractor entry point

- `tests/fixtures/` and `tests/test_extract_chatgpt_html.py`
  - stay in `ChatGPTDialogs`
  - remain the regression corpus and extractor test suite

- `viewer/server.py`
  - moves to `ContextBuilder`
  - represents `viewer-api`

- `viewer/index.html`
  - moves to `ContextBuilder`
  - represents `viewer-web`

## Operational Contract Between Repositories

- `ChatGPTDialogs` produces JSON files in `import_json/` or another chosen output directory
- `ContextBuilder` reads JSON files from an explicitly configured directory
- the default collaboration path can be `ChatGPTDialogs/import_json/`, but the viewer must not hardcode that repository

## What Not To Do

- do not make the viewer depend on raw HTML parsing
- do not make extractor tests depend on viewer code
- do not duplicate the dialog contract informally across repos without documenting it

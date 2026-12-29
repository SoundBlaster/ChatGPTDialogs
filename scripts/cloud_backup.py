#!/usr/bin/env python3
"""Archive authenticated ChatGPT history locally, without a browser."""

import argparse
import base64
import contextlib
import datetime as dt
import email.utils
import fcntl
import gzip
import hashlib
import json
import os
import re
import sys
import tempfile
import threading
import urllib.error
import urllib.parse
import urllib.request
import uuid
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path


if __package__:
    from .cloud_snapshots import Snapshots, check_volume
else:
    from cloud_snapshots import Snapshots, check_volume


ORIGIN = "https://chatgpt.com"
DATA_HOME = Path.home() / ".local" / "share" / "ChatGPTDialogs"
DEFAULT_ARCHIVE = DATA_HOME / "backups"
LEGACY_ARCHIVE = Path(__file__).resolve().parents[1] / "import" / "cloud_backup"
DEFAULT_AUTH = Path(os.environ.get("CODEX_HOME", Path.home() / ".codex")) / "auth.json"


class BackupError(Exception):
    pass


class ArchiveBusy(BackupError):
    pass


class AuthenticationError(BackupError):
    pass


class RequestError(BackupError):
    def __init__(self, path, status, retry_after=None):
        self.status = status
        self.retry_after = retry_after
        super().__init__(f"{path}: HTTP {status}")


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def account_scope(tokens):
    subject = ""
    try:
        claims = tokens["id_token"].split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(claims + "=" * (-len(claims) % 4)))
        subject = claims.get("sub", "")
    except (KeyError, ValueError, IndexError, TypeError):
        pass
    identity = tokens["account_id"] + "\0" + (subject if isinstance(subject, str) else "")
    return hashlib.sha256(identity.encode()).hexdigest()[:24]


def no_progress(phase, **counts):
    pass


def ui_progress(phase, **counts):
    print("sync-v1 " + json.dumps(dict(phase=phase, **counts)), flush=True)


class ChatGPT:
    def __init__(self, auth_file, wait_for_rate_limit=False):
        self.progress = no_progress
        self.auth_file = auth_file
        self.wait_for_rate_limit = wait_for_rate_limit
        self.cancelled = threading.Event()
        self.scope, _, _ = self.credentials()

    def credentials(self):
        try:
            tokens = json.loads(self.auth_file.read_text(encoding="utf-8"))["tokens"]
            token, account_id = tokens["access_token"], tokens["account_id"]
            if not isinstance(token, str) or not token or not isinstance(account_id, str) or not account_id:
                raise ValueError
            return account_scope(tokens), token, account_id
        except (OSError, KeyError, TypeError, ValueError):
            raise AuthenticationError("No ChatGPT OAuth credentials found. Run codex login or specify --auth-file.") from None

    def request(self, path, **params):
        url = ORIGIN + "/backend-api/" + path
        if params:
            url += "?" + urllib.parse.urlencode(params)
        rate_retries = 0
        transient_retries = 0
        while not self.cancelled.is_set():
            # Read again so Codex can refresh its credentials during a long
            # backup or a server-requested pause.
            scope, token, account_id = self.credentials()
            if scope != self.scope:
                raise AuthenticationError("The authenticated account changed during backup.")
            request = urllib.request.Request(url, headers={
                "Authorization": "Bearer " + token,
                "ChatGPT-Account-ID": account_id,
                "Accept": "application/json",
                "User-Agent": "ChatGPTDialogs/1.0",
            })
            try:
                with urllib.request.build_opener(NoRedirect()).open(request, timeout=60) as response:
                    data = json.load(response)
                if not isinstance(data, dict):
                    raise BackupError(f"{path}: expected a JSON object")
                return data
            except urllib.error.HTTPError as error:
                with contextlib.closing(error):
                    status = error.code
                    retry = error.headers.get("Retry-After")
                if status == 429 and (self.wait_for_rate_limit or rate_retries < 2):
                    delay = retry_delay(retry)
                    if self.wait_for_rate_limit:
                        delay = max(delay, min(900, 60 * 2 ** min(rate_retries, 4)))
                    rate_retries += 1
                    print(f"Rate limit reached. Waiting {delay:.0f}s before retry.", file=sys.stderr, flush=True)
                    self.progress("waiting", seconds=round(delay))
                    self.cancelled.wait(delay)
                    continue
                if status == 401 and transient_retries < 2:
                    fresh_scope, fresh_token, _ = self.credentials()
                    if fresh_scope == self.scope and fresh_token != token:
                        transient_retries += 1
                        continue
                if status < 500 or transient_retries == 2:
                    raise RequestError(path, status, retry) from None
            except (OSError, ValueError):
                if transient_retries == 2:
                    raise BackupError(f"{path}: request or JSON decoding failed") from None
            self.cancelled.wait(2 ** transient_retries)
            transient_retries += 1
        raise BackupError("Download cancelled.")

    def conversation(self, conversation_id):
        return self.request("conversation/" + str(uuid.UUID(conversation_id)))

    def offset_pages(self, archived):
        offset = 0
        previous_ids = set()
        while True:
            page = self.request("conversations", offset=offset, limit=100,
                                order="updated", is_archived=str(archived).lower())
            items = page_items(page)
            if not items:
                return
            ids = {canonical_id(item) for item in items}
            if not ids - previous_ids:
                raise BackupError("Conversation listing repeated a page.")
            previous_ids.update(ids)
            yield from items
            offset += len(items)
            if isinstance(page.get("total"), int) and offset >= page["total"]:
                return

    def cursor_pages(self, path, **params):
        cursor = None
        seen_cursors = set()
        while True:
            query = dict(params)
            if cursor:
                query["cursor"] = cursor
            page = self.request(path, **query)
            yield from page_items(page)
            cursor = page.get("cursor")
            if cursor is None or cursor == "":
                return
            if not isinstance(cursor, str) or not cursor or cursor in seen_cursors:
                raise BackupError(f"{path}: invalid or repeated cursor")
            seen_cursors.add(cursor)

    def catalog(self):
        conversations = {}
        projects = {}
        for archived in (False, True):
            for row in self.offset_pages(archived):
                conversations[canonical_id(row)] = row
            self.progress("catalog", total=len(conversations))
            print(f"Catalog: {len(conversations)} conversations after archived={archived}", flush=True)
        for item in self.cursor_pages("gizmos/snorlax/sidebar", conversations_per_gizmo=0,
                                      limit=20, owned_only="true"):
            try:
                project = item["gizmo"]["gizmo"]
                project_id = project["id"]
            except (KeyError, TypeError):
                raise BackupError("Unrecognized project catalog item.") from None
            if not isinstance(project_id, str) or not project_id.startswith("g-p-"):
                continue
            projects[project_id] = project["display"]["name"]
            for row in self.cursor_pages("gizmos/" + urllib.parse.quote(project_id, safe="") + "/conversations",
                                         limit=20, owned_only="true"):
                conversations[canonical_id(row)] = row
        print(f"Catalog: {len(conversations)} unique conversations, {len(projects)} projects", flush=True)
        # Save only the index fields needed for a backup.
        entries = [catalog_entry(row) for row in conversations.values()]
        return {
            "captured_at": utc_now(),
            "projects": projects,
            "conversations": sorted(entries, key=lambda row: timestamp(row["update_time"]) or 0, reverse=True),
        }


def page_items(page):
    items = page.get("items")
    if not isinstance(items, list) or any(not isinstance(item, dict) for item in items):
        raise BackupError("Unexpected catalog response.")
    return items


def retry_delay(value):
    if value and value.isdigit():
        return max(1, int(value))
    if value:
        try:
            when = email.utils.parsedate_to_datetime(value)
            return max(1, (when - dt.datetime.now(dt.timezone.utc)).total_seconds())
        except (ValueError, TypeError, OverflowError):
            pass
    return 60


def canonical_id(row):
    try:
        return str(uuid.UUID(row["id"]))
    except (KeyError, TypeError, ValueError, AttributeError):
        raise BackupError("Invalid conversation ID in catalog.") from None


def catalog_entry(row):
    return {
        "id": canonical_id(row),
        "title": row.get("title"),
        "create_time": row.get("create_time"),
        "update_time": row.get("update_time"),
        "gizmo_id": row.get("gizmo_id"),
        "is_archived": row.get("is_archived"),
    }


def timestamp(value):
    if isinstance(value, (int, float)):
        return value
    if isinstance(value, str):
        try:
            return dt.datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
        except ValueError:
            pass
    return None


def utc_now():
    return dt.datetime.now(dt.timezone.utc).isoformat()


def title_slug(title):
    slug = re.sub(r"[^\w.-]+", "_", title or "", flags=re.UNICODE).strip("._-")
    # Bound the UTF-8 byte length for filesystems with a 255-byte filename limit.
    return slug.encode()[:150].decode("utf-8", errors="ignore") or "Conversation"


def raw_bytes(data):
    return json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                      allow_nan=False).encode()


def digest(data):
    return hashlib.sha256(data).hexdigest()


def atomic_write(path, content):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as file:
        temp = Path(file.name)
        try:
            file.write(content)
            file.flush()
            os.fsync(file.fileno())
            os.replace(temp, path)
        finally:
            temp.unlink(missing_ok=True)


def write_json(path, value, *, skip_identical=False):
    content = (json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode()
    if skip_identical and path.is_file() and path.read_bytes() == content:
        return
    atomic_write(path, content)


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def active_branch(data):
    mapping = data.get("mapping")
    current = data.get("current_node")
    if not isinstance(mapping, dict):
        raise BackupError("Conversation response has no valid message tree.")
    if current is None and not any(node.get("message") for node in mapping.values()):
        return iter(())
    if current not in mapping:
        raise BackupError("Conversation response has no valid message tree or current node.")
    branch = []
    seen = set()
    while current is not None:
        if current in seen or current not in mapping:
            raise BackupError("Conversation contains an invalid parent chain.")
        seen.add(current)
        node = mapping[current]
        if not isinstance(node, dict):
            raise BackupError("Conversation contains an invalid node.")
        branch.append(node)
        current = node.get("parent")
    return reversed(branch)


def message_text(content):
    parts = content.get("parts")
    if isinstance(parts, list):
        text = []
        for part in parts:
            if isinstance(part, str):
                text.append(part)
            elif isinstance(part, dict):
                if isinstance(part.get("text"), str):
                    text.append(part["text"])
                else:
                    text.append("[" + str(part.get("content_type") or "structured content") + "]")
        return "\n\n".join(part for part in text if part)
    if isinstance(content.get("text"), str):
        return content["text"]
    return ""


def normalize(data, source_file):
    messages = []
    for node in active_branch(data):
        message = node.get("message") or {}
        role = (message.get("author") or {}).get("role")
        metadata = message.get("metadata") or {}
        content = message.get("content") or {}
        if role not in ("user", "assistant") or message.get("recipient") not in (None, "all"):
            continue
        if metadata.get("is_visually_hidden_from_conversation") or metadata.get("is_message_fragment"):
            continue
        if content.get("content_type") not in ("text", "multimodal_text", "code"):
            continue
        text = message_text(content)
        if not text:
            continue
        message_id = message.get("id") or node["id"]
        messages.append({
            "role": role,
            "content": text,
            "message_id": message_id,
            "turn_id": metadata.get("turn_id") or metadata.get("turn_exchange_id") or message_id,
            "source": "chatgpt-cloud",
            "create_time": message.get("create_time"),
        })
    return {
        "title": (data.get("title") or "Conversation").strip() or "Conversation",
        "source_file": str(source_file.resolve()),
        "message_count": len(messages),
        "messages": messages,
        "source_url": ORIGIN + "/c/" + data["conversation_id"],
        "conversation_id": data["conversation_id"],
        "create_time": data.get("create_time"),
        "update_time": data.get("update_time"),
        "gizmo_id": data.get("gizmo_id"),
        "is_archived": data.get("is_archived"),
    }


class Archive:
    def __init__(self, root):
        self.root = root.resolve()

    @contextlib.contextmanager
    def locked(self):
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        with (self.root / ".lock").open("a") as lock:
            os.chmod(lock.name, 0o600)
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise ArchiveBusy("Another backup process is using this archive.") from None
            yield

    def projects(self):
        path = self.root / "catalog.json"
        return read_json(path).get("projects", {}) if path.is_file() else {}

    def state_path(self, conversation_id):
        return self.root / "state" / (conversation_id + ".json")

    def read_state(self, conversation_id):
        path = self.state_path(conversation_id)
        return read_json(path) if path.is_file() else None

    def current(self, row, *, record_baseline=False):
        state = self.read_state(row["id"])
        if not state:
            return False
        remote = timestamp(row["update_time"])
        local = timestamp(state["update_time"])
        if remote is None or local is None or remote > local + 0.000001:
            return False
        # Detail and listing timestamps can differ by days. Compare successive
        # listings as well, so a newer catalog entry below local is detected.
        if "catalog_time" in state and remote != state["catalog_time"]:
            return False
        if ((row.get("title") or "").strip() or "Conversation") != state["title"]:
            return False
        if row.get("is_archived") != state["is_archived"] or row.get("gizmo_id") != state["gizmo_id"]:
            return False
        # A crash can replace the visible branch before committing its state.
        # Match the raw revision, even after the archive moves to another disk.
        if not (self.root / state["raw"]).is_file():
            return False
        try:
            dialog = read_json(self.root / state["dialog"])
        except (OSError, ValueError):
            return False
        source = dialog.get("source_file") if isinstance(dialog, dict) else None
        if not isinstance(source, str) or not source.endswith(state["raw"]):
            return False
        if record_baseline and "catalog_time" not in state:
            state["catalog_time"] = remote
            write_json(self.state_path(row["id"]), state)
        return True

    def save(self, conversation_id, data, catalog_time=None):
        if data.get("conversation_id") != conversation_id:
            raise BackupError("Conversation response ID differs from the requested ID.")
        detail_time = timestamp(data.get("update_time"))
        if catalog_time is not None and (detail_time is None or detail_time + 0.000001 < catalog_time):
            raise BackupError("Conversation response predates its catalog entry. Retry sync.")
        payload = raw_bytes(data)
        checksum = digest(payload)
        raw = self.root / "raw" / conversation_id / (checksum + ".json.gz")
        if not raw.exists():
            atomic_write(raw, gzip.compress(payload, mtime=0))
        elif digest(gzip.decompress(raw.read_bytes())) != checksum:
            raise BackupError("Existing raw snapshot is corrupted.")
        normalized = normalize(data, raw)
        state = self.read_state(conversation_id)
        filename = title_slug(normalized["title"]) + "--" + conversation_id + ".json"
        destination = self.root / (state["dialog"] if state else "dialogs/" + filename)
        # A forced refresh of identical data should preserve the existing
        # normalized file and its cached search fragment.
        write_json(destination, normalized, skip_identical=True)
        write_json(self.state_path(conversation_id), {
            "conversation_id": conversation_id,
            "title": normalized["title"],
            "update_time": normalized["update_time"],
            **({"catalog_time": catalog_time} if catalog_time is not None else {}),
            "is_archived": normalized["is_archived"],
            "gizmo_id": normalized["gizmo_id"],
            "raw": str(raw.relative_to(self.root)),
            "dialog": str(destination.relative_to(self.root)),
            "sha256": checksum,
            "saved_at": utc_now(),
        })
        return normalized["message_count"], len(data["mapping"])

    def verify(self, *, allow_pending=False):
        versions = 0
        raw_ids = set()
        for path in sorted((self.root / "raw").glob("*/*.json.gz")):
            payload = gzip.decompress(path.read_bytes())
            checksum = path.name.removesuffix(".json.gz")
            if digest(payload) != checksum or json.loads(payload).get("conversation_id") != path.parent.name:
                raise BackupError(f"Corrupt snapshot: {path.relative_to(self.root)}")
            raw_ids.add(path.parent.name)
            versions += 1
        completed = set()
        for path in sorted((self.root / "state").glob("*.json")):
            state = read_json(path)
            if state["conversation_id"] != path.stem:
                raise BackupError(f"Invalid conversation state: {path.name}")
            if (state["raw"] != f"raw/{path.stem}/{state['sha256']}.json.gz"
                    or Path(state["dialog"]).parent != Path("dialogs")
                    or not state["dialog"].endswith(f"--{path.stem}.json")):
                raise BackupError(f"Unexpected archive paths: {path.name}")
            raw = self.root / state["raw"]
            payload = gzip.decompress(raw.read_bytes())
            detail = json.loads(payload)
            if digest(payload) != state["sha256"] or detail["conversation_id"] != path.stem:
                raise BackupError(f"Checksum mismatch: {path.name}")
            expected = normalize(detail, raw)
            dialog = read_json(self.root / state["dialog"])
            # A backup can be moved to another drive. The original absolute
            # source path is provenance, while the raw snapshot remains local.
            source_file = dialog.get("source_file")
            if not isinstance(source_file, str) or not source_file.endswith(state["raw"]):
                raise BackupError(f"Invalid source reference: {path.name}")
            expected["source_file"] = source_file
            if dialog != expected:
                raise BackupError(f"Normalized JSON mismatch: {path.name}")
            raw_ids.discard(state["conversation_id"])
            completed.add(path.stem)
        conversations = len(completed)
        if (self.root / "catalog.json").is_file():
            listed = {row["id"] for row in read_json(self.root / "catalog.json")["conversations"]}
            if listed - completed:
                notice = f"{len(listed - completed)} catalog entries missing. Re-run sync."
                if not allow_pending:
                    raise BackupError(notice)
                print(f"Partial archive: {notice}", file=sys.stderr)
        if raw_ids:
            raise BackupError(f"{len(raw_ids)} conversation(s) have raw data but no completed state. Re-run sync.")
        if not conversations:
            raise BackupError("Empty archive. Check the drive or restore a recovery point.")
        print(f"Verified {conversations} conversations and {versions} raw versions in {self.root}")
        return conversations, versions


SEARCH_PATH = "Поиск.html"
SEARCH_MARKER = b'<script id="data" type="application/json">'
WORD = re.compile(r"[^\W_]+")


def search_fragment(dialog, project):
    rows = [["title", dialog["title"]]]
    rows.extend([message["role"], message["content"]] for message in dialog["messages"])
    postings = defaultdict(list)
    for offset, (_, body) in enumerate(rows):
        for word in set(WORD.findall(body.lower().replace("ё", "е"))):
            postings[word].append(offset)
    data = raw_bytes([project, timestamp(dialog.get("update_time")), rows, postings])
    return base64.b64encode(gzip.compress(data, compresslevel=5, mtime=0)).decode("ascii")


def cached_fragments(page):
    # Only reuse data, never executable HTML from a previous export.
    payload = page.partition(SEARCH_MARKER)[2].partition(b"</script>")[0]
    if not payload:
        return {}
    try:
        return {cid: (key, block) for cid, key, block in json.loads(payload)
                if isinstance(block, str) and re.fullmatch(r"[A-Za-z0-9+/]+=*", block)}
    except (TypeError, ValueError):
        return {}


def update_search(archive, projects, progress=no_progress):
    output = archive.root / SEARCH_PATH
    previous = output.read_bytes() if output.is_file() else b""
    cached = cached_fragments(previous)
    fragments = []
    changed = 0
    paths = sorted((archive.root / "state").glob("*.json"))
    for path in paths:
        if len(paths) > 50 and len(fragments) % 50 == 0:
            progress("index", updated=changed, reused=len(fragments) - changed, total=len(paths))
        state = read_json(path)
        cid = state["conversation_id"]
        if cid != path.stem:
            raise BackupError(f"Invalid conversation state: {path.name}")
        project_id = state.get("gizmo_id")
        project = projects.get(project_id) or ("Другие GPT" if project_id else "Без проекта")
        source = archive.root / state["dialog"]
        stat = source.stat()
        signature = raw_bytes([1, state["sha256"], stat.st_mtime_ns, stat.st_size, project])
        key, block = cached.get(cid, (None, ""))
        if key != digest(signature + block.encode()):
            dialog = read_json(source)
            if (dialog["conversation_id"] != cid or dialog["message_count"] != len(dialog["messages"])
                    or not dialog["source_file"].endswith(state["raw"])):
                raise BackupError(f"Dialog differs from completed snapshot: {cid}")
            block = search_fragment(dialog, project)
            key = digest(signature + block.encode())
            changed += 1
        fragments.append([str(uuid.UUID(cid)), key, block])

    # file:// readers need a single self-contained page. Copy unchanged
    # compressed indexes verbatim and publish the entire page atomically.
    template = Path(__file__).with_name("cloud_search.html").read_bytes()
    page = template.replace(b"SEARCH_DATA", raw_bytes(fragments))
    if page != previous:
        atomic_write(output, page)
    print(f"Search: {changed} indexed, {len(fragments) - changed} reused in {output}", flush=True)
    progress("index", updated=changed, reused=len(fragments) - changed, total=len(paths))
    return changed


def refresh_indexes(archive, projects, progress=no_progress):
    update_search(archive, projects, progress)
    if (archive.root / "rag" / "enabled").is_file():
        if __package__:
            from .cloud_rag import refresh
        else:
            from cloud_rag import refresh
        try:
            refresh(archive, progress=progress)
        except (OSError, ValueError, KeyError, TypeError) as error:
            raise BackupError("Offline search saved. Local RAG refresh failed. "
                              "Run make rag-up and make rag-index.") from error


def fetch_one(client, archive, conversation_id, catalog_time=None):
    return archive.save(conversation_id, client.conversation(conversation_id), catalog_time)


def sync(client, archive, catalog, limit, force, workers, progress=no_progress):
    return sync_phase(client, archive, catalog, limit, force, workers, progress) == "done"


def sync_phase(client, archive, catalog, limit, force, workers, progress):
    outcome = "done"
    rows = catalog["conversations"][:limit] if limit is not None else catalog["conversations"]
    pending = []
    for checked, row in enumerate(rows):
        if len(rows) > 50 and checked % 50 == 0:
            progress("compare", checked=checked, total=len(rows))
        if force or not archive.current(row, record_baseline=True):
            pending.append(row)
    if len(rows) > 50:
        progress("compare", checked=len(rows), total=len(rows))
    print(f"Sync: {len(rows)} selected, {len(rows) - len(pending)} unchanged, {len(pending)} to fetch", flush=True)
    progress("download", saved=0, total=len(pending), failed=0)
    succeeded = 0
    failed = []
    pool = ThreadPoolExecutor(max_workers=workers)
    try:
        # Submit at most one batch. Authentication or rate-limit failures stop
        # further requests; successful in-flight downloads are still saved.
        for start in range(0, len(pending), workers):
            batch = pending[start:start + workers]
            futures = [(row["id"], pool.submit(fetch_one, client, archive, row["id"],
                                               timestamp(row["update_time"]))) for row in batch]
            stop = False
            for conversation_id, future in futures:
                try:
                    future.result()
                    succeeded += 1
                except (BackupError, OSError, ValueError, KeyError, TypeError) as error:
                    failed.append(conversation_id)
                    if outcome == "done":
                        outcome = "partial"
                    print(f"Failed {conversation_id}: {error}", file=sys.stderr, flush=True)
                    if isinstance(error, AuthenticationError) or (isinstance(error, RequestError) and error.status == 401):
                        stop = True
                        outcome = "login"
                    elif isinstance(error, RequestError) and error.status in (403, 429):
                        stop = True
                        if error.status == 429:
                            if outcome != "login":
                                outcome = "limited"
                            retry = error.retry_after
                            delay = f" Retry after {retry} seconds." if retry and retry.isdigit() else ""
                            print("Rate limit reached; retry later to resume." + delay,
                                  file=sys.stderr, flush=True)
            progress("download", saved=succeeded, total=len(pending), failed=len(failed))
            if succeeded % 25 < workers or stop or start + workers >= len(pending):
                print(f"Sync: {succeeded} saved, {len(failed)} failed, {len(pending) - start - len(batch)} remaining", flush=True)
            if stop:
                break
    finally:
        # Wake workers before joining them, including when Ctrl-C interrupts
        # the main thread while a worker is waiting for an HTTP 429 retry.
        client.cancelled.set()
        pool.shutdown(wait=True, cancel_futures=True)
        client.cancelled.clear()
    print(f"Finished: {succeeded} saved, {len(rows) - len(pending)} unchanged, {len(failed)} failed, "
          f"{len(pending) - succeeded - len(failed)} unattempted", flush=True)
    return outcome


def restore(directory, destination, point):
    check_volume(destination)
    if destination.is_symlink():
        raise BackupError("Choose a new restore directory outside the recovery store.")
    destination = destination.resolve()
    directory = directory.resolve(strict=True)
    if destination.exists() or destination.is_relative_to(directory):
        raise BackupError("Choose a new restore directory outside the recovery store.")
    if point:
        points = [point.resolve(strict=True)]
    else:
        points = []
        for folder in sorted(directory.iterdir()):
            if folder.is_dir() and (folder / "objects").is_dir():
                latest = Snapshots(directory, folder.name).latest()
                if not latest:
                    raise BackupError(f"No recovery point in {folder}. Check the store.")
                points.append(latest)
    if not points:
        raise BackupError("No recovery points found.")
    destination.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with tempfile.TemporaryDirectory(dir=destination.parent) as temporary:
        staging = Path(temporary)
        for selected in points:
            account = selected.parent.name
            store = Snapshots(directory, account)
            archive = Archive(staging / account)
            store.restore(selected, archive.root)
            archive.verify(allow_pending=True)
            if (archive.root / "rag/manifest.json").exists():
                atomic_write(archive.root / "rag/dirty", b"Restored. Run make rag-index.\n")
            update_search(archive, archive.projects())
        if destination.exists():
            raise BackupError("Restore destination already exists.")
        staging.rename(destination)
    print(f"Restored and verified in {destination}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive-dir", type=Path, default=DEFAULT_ARCHIVE)
    parser.add_argument("--snapshot-dir", type=Path, default=DATA_HOME / "recovery")
    parser.add_argument("--auth-file", type=Path, default=DEFAULT_AUTH)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("catalog", help="Save the available conversation/project index")
    fetch = commands.add_parser("fetch", help="Download a single conversation")
    fetch.add_argument("conversation_id", type=uuid.UUID)
    synchronize = commands.add_parser("sync", help="Save new and changed conversations")
    synchronize.add_argument("--ui", action="store_true",
                             help="Require CHATGPTDIALOGS_EXPECTED_FOLDER and report sync-v1 progress")
    synchronize.add_argument("--limit", type=int, help="Select only the newest N conversations")
    synchronize.add_argument("--force", action="store_true", help="Re-fetch even unchanged conversations")
    synchronize.add_argument("--resume", action="store_true", help="Use the existing catalog without re-listing")
    synchronize.add_argument("--wait-for-rate-limit", action="store_true",
                             help="Continue waiting and retrying if server rate limits persist")
    synchronize.add_argument("--workers", type=int, choices=range(1, 9), default=4)
    commands.add_parser("index", help="Update offline search from saved dialogs")
    commands.add_parser("verify", help="Check every local archive without using the network")
    commands.add_parser("snapshot", help="Save an offline recovery point")
    recovery = commands.add_parser("restore", help="Recover into a new directory")
    recovery.add_argument("--to", type=Path, required=True)
    recovery.add_argument("--point", type=Path)
    args = parser.parse_args()
    ui = args.command == "sync" and args.ui
    progress = ui_progress if ui else no_progress
    os.umask(0o077)
    try:
        if args.command == "restore":
            restore(args.snapshot_dir, args.to, args.point)
            return 0
        check_volume(args.archive_dir)
        if (args.archive_dir.resolve() == DEFAULT_ARCHIVE.resolve()
                and (any(LEGACY_ARCHIVE.glob("*/state")) or any(LEGACY_ARCHIVE.glob("*/raw")))):
            raise BackupError("Existing archive in import/cloud_backup. Set ARCHIVE_DIR explicitly "
                              "to that location or move it to the new default first.")
        if args.command in ("verify", "index", "snapshot"):
            roots = {path.parent for path in args.archive_dir.glob("*/state")}
            roots.update(path.parent for path in args.archive_dir.glob("*/raw"))
            archives = [Archive(root) for root in sorted(roots)]
            if not archives:
                raise BackupError("No local conversation archive found.")
            for archive in archives:
                with archive.locked():
                    if args.command == "snapshot":
                        Snapshots(args.snapshot_dir, archive.root.name).save(archive)
                    elif args.command == "verify":
                        archive.verify()
                    else:
                        update_search(archive, archive.projects())
            return 0
        if args.command == "sync" and args.limit is not None and args.limit < 1:
            parser.error("--limit must be positive")
        client = ChatGPT(args.auth_file, wait_for_rate_limit=args.command == "sync" and args.wait_for_rate_limit)
        archive = Archive(args.archive_dir / client.scope)
        if ui:
            expected = os.environ.get("CHATGPTDIALOGS_EXPECTED_FOLDER")
            folder = archive.root / "dialogs"
            if (not expected or not folder.is_dir() or folder.is_symlink()
                    or Path(expected).resolve() != folder):
                progress("mismatch")
                return 1
            client.progress = progress
            progress("checking")
        snapshots = Snapshots(args.snapshot_dir, client.scope)
        print(f"Archive: {archive.root}", flush=True)
        if not archive.root.is_dir():
            snapshots.preflight(archive.root)
        with archive.locked():
            snapshots.preflight(archive.root)
            if args.command == "fetch":
                messages, nodes = fetch_one(client, archive, str(args.conversation_id))
                snapshots.save(archive, allow_pending=True)
                refresh_indexes(archive, archive.projects())
                print(f"Saved {messages} visible messages and {nodes} raw tree nodes")
                return 0
            catalog_path = archive.root / "catalog.json"
            if args.command == "sync" and args.resume:
                if not catalog_path.is_file():
                    raise BackupError("No previous catalog. Run sync without --resume.")
                catalog = read_json(catalog_path)
            else:
                progress("catalog")
                catalog = client.catalog()
                write_json(catalog_path, catalog)
            if args.command == "catalog":
                return 0
            outcome = sync_phase(client, archive, catalog, args.limit, args.force, args.workers, progress)
            success = outcome == "done"
            if success or any((archive.root / "state").glob("*.json")):
                progress("snapshot")
                snapshots.save(archive, allow_pending=not success or args.limit is not None)
                progress("index")
                try:
                    refresh_indexes(archive, catalog.get("projects", {}), progress)
                except (BackupError, OSError, ValueError, KeyError, TypeError, EOFError) as error:
                    progress("indexError")
                    print(f"Backup error: {error}", file=sys.stderr)
                    return 1
            progress(outcome)
            return 0 if success else 1
    except (BackupError, OSError, ValueError, KeyError, TypeError, EOFError) as error:
        if isinstance(error, AuthenticationError) or (isinstance(error, RequestError) and error.status == 401):
            progress("login")
        elif isinstance(error, ArchiveBusy):
            progress("busy")
        elif isinstance(error, RequestError) and error.status == 429:
            progress("limited")
        else:
            progress("error")
        print(f"Backup error: {error}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("Interrupted. Completed snapshots have been preserved.", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())

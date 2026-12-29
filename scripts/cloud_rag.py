"""Incremental, local-only Qdrant index of the normalized dialog branch."""
import argparse
import collections
import gzip
import hashlib
import json
import math
import os
import re
import tempfile
import time
import urllib.request
import uuid
from pathlib import Path

if __package__:
    from .cloud_backup import Archive, atomic_write, read_json, write_json
    from .cloud_snapshots import Snapshots, check_volume
else:
    from cloud_backup import Archive, atomic_write, read_json, write_json
    from cloud_snapshots import Snapshots, check_volume

MODEL = "embeddinggemma-2-Q8_0.gguf"
SCHEMA = "eg2-q8-v1"


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())


def request(port, path, body=None, method=None):
    data = json.dumps(body, ensure_ascii=False, allow_nan=False).encode() if body is not None else None
    req = urllib.request.Request(f"http://127.0.0.1:{port}/{path}", data=data,
                                 headers={"Content-Type": "application/json"}, method=method)
    with OPENER.open(req, timeout=90) as response:
        return json.load(response)


def embed(texts):
    data = request(18081, "v1/embeddings", {"model": MODEL, "input": texts})
    vectors = [row["embedding"] for row in sorted(data["data"], key=lambda row: row["index"])]
    if len(vectors) != len(texts) or any(len(v) != 768 or not all(map(math.isfinite, v)) for v in vectors):
        raise ValueError("Invalid EmbeddingGemma 2 batch")
    return vectors


def sparse(text):
    terms = re.findall(r"[^\W_]+", text.lower().replace("ё", "е"))
    frequencies = collections.Counter(int.from_bytes(hashlib.sha256(t.encode()).digest()[:4], "little")
                                      for t in terms)
    weights = [tf * 2.2 / (tf + 1.2 * (0.25 + 0.75 * len(terms) / 150))
               for tf in frequencies.values()]
    return {"indices": list(frequencies), "values": weights}


def fragments(text):
    start = 0
    while start < len(text):
        end = min(start + 1250, len(text))
        if end < len(text):
            cut = max(text.rfind("\n", start + 800, end), text.rfind(" ", start + 800, end))
            if cut > start:
                end = cut
        yield start, text[start:end]
        if end == len(text):
            break
        start = end - 100


def chunks(dialog, project, revision):
    cid = dialog["conversation_id"]
    title = dialog["title"]
    topic = (project + " · " if project else "") + title
    common = dict(conversation_id=cid, title=title, project=project, project_id=dialog.get("gizmo_id"),
                  updated=dialog.get("update_time"), created=dialog.get("create_time"), revision=revision)
    yield dict(common, role="title", message_index=-1, offset=0), topic
    for i, message in enumerate(dialog["messages"]):
        for start, content in fragments(message["content"]):
            if content.strip():
                yield dict(common, role=message["role"], message_index=i, offset=start,
                           message_id=message["message_id"]), content


def collection_name(archive):
    return "dialogs_" + hashlib.sha256((archive.root.name + SCHEMA).encode()).hexdigest()[:24]


def source_revision(entry, project):
    return hashlib.sha256((SCHEMA + entry["sha256"] + project).encode()).hexdigest()


def save_snapshot(archive, home, directory):
    folder = archive.root / "rag"
    if (folder / "dirty").exists():
        raise ValueError("Incomplete index. Run make rag-index before saving Qdrant.")
    store = Snapshots(directory, archive.root.name)
    store.save(archive)
    collection = collection_name(archive)
    manifest = read_json(folder / "manifest.json")
    projects = archive.projects()
    expected = {}
    for path in (archive.root / "state").glob("*.json"):
        entry = read_json(path)
        expected[path.stem] = source_revision(entry, projects.get(entry.get("gizmo_id"), ""))
    actual = {cid: record["revision"] for cid, record in manifest["dialogs"].items()}
    if manifest["collection"] != collection or actual != expected:
        raise ValueError("RAG manifest differs from the archive. Check the index.")
    prefix = "collections/" + collection
    count = request(16333, prefix + "/points/count", {"exact": True})["result"]["count"]
    if count != sum(record["count"] for record in manifest["dialogs"].values()):
        raise ValueError("Point count differs from the manifest. Check the collection.")
    target = store.root / "qdrant"
    target.mkdir(parents=True, exist_ok=True, mode=0o700)
    result = request(16333, prefix + "/snapshots", {})["result"]
    name = result["name"]
    if not re.fullmatch(r"[a-zA-Z0-9_.-]+\.snapshot", name):
        raise ValueError("Unexpected Qdrant snapshot name")
    source = home / "snapshots" / collection / name
    checksum = hashlib.sha256()
    with tempfile.TemporaryDirectory(dir=target) as temporary:
        staging = Path(temporary)
        with source.open("rb") as reader, gzip.open(staging / (name + ".gz"), "wb", compresslevel=2) as output:
            for block in iter(lambda: reader.read(1024 * 1024), b""):
                checksum.update(block)
                output.write(block)
        if checksum.hexdigest() != result["checksum"]:
            raise ValueError("Qdrant snapshot checksum mismatch")
        with gzip.open(staging / (name + ".gz"), "rb") as reader:
            copied = hashlib.sha256()
            for block in iter(lambda: reader.read(1024 * 1024), b""):
                copied.update(block)
        if copied.digest() != checksum.digest():
            raise ValueError("Qdrant snapshot copy differs")
        (staging / (name + ".sha256")).write_text(checksum.hexdigest() + "  " + name + "\n")
        write_json(staging / "manifest.json", manifest)
        staging.rename(target / name)
    print(f"Verified {count} Qdrant points. Snapshot saved in {target / name}")


def index(archive, progress=None):
    base = archive.root / "rag"
    base.mkdir(mode=0o700, exist_ok=True)
    manifest = base / "manifest.json"
    collection = collection_name(archive)
    prefix = "collections/" + collection
    existing = {item["name"] for item in request(16333, "collections")["result"]["collections"]}
    state = read_json(manifest) if manifest.exists() else {}
    saved = state.get("dialogs", {})
    if state.get("collection", collection) != collection:
        raise ValueError("Index schema differs. Choose a new index directory.")
    projects = archive.projects()
    paths = sorted((archive.root / "state").glob("*.json"))
    current_ids = {path.stem for path in paths}
    if not paths or set(saved) - current_ids:
        raise ValueError("Missing local dialog state. Check the archive and restore before reindexing.")
    if collection in existing and not manifest.exists():
        count = request(16333, prefix + "/points/count", {"exact": True})["result"]["count"]
        if count:
            raise ValueError("Missing RAG manifest for a populated collection. Check the archive.")
    if collection not in existing:
        saved = {}
    pending = []
    for path in paths:
        entry = read_json(path)
        if entry["conversation_id"] != path.stem or not (archive.root / entry["dialog"]).is_file():
            raise ValueError(f"Missing or inconsistent dialog for {path.stem}. Check the archive.")
        project = projects.get(entry.get("gizmo_id"), "")
        revision = source_revision(entry, project)
        if saved.get(path.stem, {}).get("revision") != revision:
            pending.append((entry, project, revision))
    if collection not in existing:
        request(16333, prefix, {"vectors": {"dense": {"size": 768, "distance": "Cosine"}},
                                "sparse_vectors": {"lexical": {"modifier": "idf"}},
                                "optimizers_config": {"indexing_threshold": 0}}, "PUT")
        write_json(manifest, {"collection": collection, "model": MODEL, "dialogs": saved})
    if progress:
        progress("rag", fragments=0)
    print(f"RAG: {len(paths)} dialogs, {len(pending)} pending", flush=True)
    if pending:
        models = request(18081, "v1/models")["data"]
        if not any(Path(item["id"]).name == MODEL for item in models):
            raise ValueError("Expected " + MODEL + " on port 18081")
    start = time.monotonic()
    batch = []
    complete = {}
    downloaded = 0

    def flush():
        nonlocal downloaded
        if not batch:
            return
        texts = ["title: " + ((m["project"] + " · ") if m["project"] else "") + m["title"]
                 + " | text: " + body for m, body in batch]
        vectors = embed(texts)
        points = []
        for (meta, body), vector in zip(batch, vectors):
            identity = f"{meta['conversation_id']}/{meta['revision']}/{meta['message_index']}/{meta['offset']}"
            pid = str(uuid.uuid5(uuid.NAMESPACE_URL, identity))
            points.append({"id": pid, "payload": meta,
                           "vector": {"dense": vector, "lexical": sparse(body)}})
        request(16333, prefix + "/points?wait=true", {"points": points}, "PUT")
        downloaded += len(points)
        if progress:
            progress("rag", fragments=downloaded)
        batch.clear()
        for cid, record in complete.items():
            if cid in saved:
                request(16333, prefix + "/points/delete?wait=true", {"filter": {
                    "must": [{"key": "conversation_id", "match": {"value": cid}}],
                    "must_not": [{"key": "revision", "match": {"value": record["revision"]}}]}})
            saved[cid] = record
        if complete:
            write_json(manifest, {"collection": collection, "model": MODEL, "dialogs": saved})
            complete.clear()
        print(f"RAG: {len(saved)} dialogs, {downloaded} fragments in {time.monotonic()-start:.1f}s", flush=True)

    for entry, project, revision in pending:
        dialog = read_json(archive.root / entry["dialog"])
        if dialog["conversation_id"] != entry["conversation_id"] or len(dialog["messages"]) != dialog["message_count"]:
            raise ValueError("Dialog differs from local state. Run make verify before reindexing.")
        count = 0
        for meta, body in chunks(dialog, project, revision):
            if len(batch) >= 32:
                flush()
            batch.append((meta, body))
            count += 1
        complete[dialog["conversation_id"]] = {"revision": revision, "count": count}
    flush()
    total = sum(item["count"] for item in saved.values())
    actual = request(16333, prefix + "/points/count", {"exact": True})["result"]["count"]
    if actual != total:
        raise ValueError(f"Qdrant has {actual} points, expected {total}. Check the collection before enabling RAG.")
    print("Indexed fragments:", total)


def refresh(archive, progress=None):
    folder = archive.root / "rag"
    folder.mkdir(mode=0o700, exist_ok=True)
    dirty = folder / "dirty"
    atomic_write(dirty, b"Indexing\n")
    index(archive, progress=progress)
    atomic_write(folder / "enabled", b"EmbeddingGemma 2\n")
    dirty.unlink(missing_ok=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("account", type=Path)
    parser.add_argument("--disable", action="store_true", help="Keep the index but stop refreshing or querying it")
    parser.add_argument("--snapshot-dir", type=Path)
    parser.add_argument("--home", type=Path)
    args = parser.parse_args()
    if args.snapshot_dir and (args.disable or not args.home):
        parser.error("Snapshot requires --home and an active collection")
    check_volume(args.account)
    os.umask(0o077)
    if not (args.account / "dialogs").is_dir():
        parser.error("Expected an account folder with dialogs/")
    archive = Archive(args.account)
    with archive.locked():
        if args.snapshot_dir:
            save_snapshot(archive, args.home.resolve(strict=True), args.snapshot_dir)
        elif args.disable:
            (archive.root / "rag" / "enabled").unlink(missing_ok=True)
            print("Local RAG disabled.")
        else:
            archive.verify(allow_pending=True)
            refresh(archive)

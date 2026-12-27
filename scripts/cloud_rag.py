"""Incremental, local-only Qdrant index of the normalized dialog branch."""
import argparse
import collections
import hashlib
import json
import math
import os
import re
import time
import urllib.request
import uuid
from pathlib import Path

if __package__:
    from .cloud_backup import Archive, atomic_write, read_json, write_json
else:
    from cloud_backup import Archive, atomic_write, read_json, write_json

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


def index(archive):
    base = archive.root / "rag"
    base.mkdir(mode=0o700, exist_ok=True)
    manifest = base / "manifest.json"
    collection = "dialogs_" + hashlib.sha256((archive.root.name + SCHEMA).encode()).hexdigest()[:24]
    prefix = "collections/" + collection
    existing = {item["name"] for item in request(16333, "collections")["result"]["collections"]}
    if collection not in existing:
        request(16333, prefix, {"vectors": {"dense": {"size": 768, "distance": "Cosine"}},
                                "sparse_vectors": {"lexical": {"modifier": "idf"}},
                                "optimizers_config": {"indexing_threshold": 0}}, "PUT")
    state = read_json(manifest) if manifest.exists() and collection in existing else {}
    saved = state.get("dialogs", {})
    if state.get("collection", collection) != collection:
        raise ValueError("Index schema differs. Choose a new index directory.")
    projects = archive.projects()
    paths = sorted((archive.root / "state").glob("*.json"))
    current_ids = {path.stem for path in paths}
    removed = set(saved) - current_ids
    pending = []
    for path in paths:
        entry = read_json(path)
        project = projects.get(entry.get("gizmo_id"), "")
        revision = hashlib.sha256((SCHEMA + entry["sha256"] + project).encode()).hexdigest()
        if saved.get(path.stem, {}).get("revision") != revision:
            pending.append((entry, project, revision))
    print(f"RAG: {len(paths)} dialogs, {len(pending)} pending", flush=True)
    if pending:
        models = request(18081, "v1/models")["data"]
        if not any(Path(item["id"]).name == MODEL for item in models):
            raise ValueError("Expected " + MODEL + " on port 18081")
    if removed:
        request(16333, prefix + "/points/delete?wait=true", {"filter": {
            "must": [{"key": "conversation_id", "match": {"any": sorted(removed)}}]}})
        for cid in removed:
            del saved[cid]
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
    if removed or not manifest.exists():
        write_json(manifest, {"collection": collection, "model": MODEL, "dialogs": saved})
    print("Indexed fragments:", total)


def refresh(archive):
    folder = archive.root / "rag"
    folder.mkdir(mode=0o700, exist_ok=True)
    dirty = folder / "dirty"
    atomic_write(dirty, b"Indexing\n")
    index(archive)
    atomic_write(folder / "enabled", b"EmbeddingGemma 2\n")
    dirty.unlink(missing_ok=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("account", type=Path)
    parser.add_argument("--disable", action="store_true", help="Keep the index but stop refreshing or querying it")
    args = parser.parse_args()
    os.umask(0o077)
    if not (args.account / "dialogs").is_dir():
        parser.error("Expected an account folder with dialogs/")
    archive = Archive(args.account)
    with archive.locked():
        if args.disable:
            (archive.root / "rag" / "enabled").unlink(missing_ok=True)
            print("Local RAG disabled.")
        else:
            refresh(archive)

"""Round-trip a native Qdrant snapshot using synthetic messages and deterministic vectors."""
import contextlib
import gzip
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
from pathlib import Path
from unittest.mock import patch

from scripts import cloud_rag as rag
from scripts.cloud_backup import Archive, read_json
from test_cloud_backup import CONVERSATION_ID, conversation


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@contextlib.contextmanager
def server(binary, root, *options):
    root.mkdir()
    port = free_port()
    env = dict(os.environ, QDRANT__SERVICE__HOST="127.0.0.1", QDRANT__LOG_LEVEL="WARN",
               QDRANT__SERVICE__HTTP_PORT=str(port), QDRANT__SERVICE__GRPC_PORT=str(free_port()),
               QDRANT__STORAGE__STORAGE_PATH=str(root / "storage"),
               QDRANT__STORAGE__SNAPSHOTS_PATH=str(root / "snapshots"))
    process = subprocess.Popen([binary, "--disable-telemetry", *options], cwd=root, env=env)
    try:
        for _ in range(80):
            if process.poll() is not None:
                raise RuntimeError(f"Qdrant exited with status {process.returncode}")
            try:
                rag.request(port, "collections")
                break
            except urllib.error.URLError:
                time.sleep(0.25)
        else:
            raise TimeoutError("Qdrant did not start")
        yield port
    finally:
        if process.poll() is None:
            process.terminate()
        process.wait(timeout=30)


def exercise(binary, base):
    archive = Archive(base / "live/account")
    archive.save(CONVERSATION_ID, conversation())
    name = rag.collection_name(archive)
    prefix = f"collections/{name}/points/"
    live = base / "qdrant"
    copies = base / "recovery"
    request = rag.request
    with server(binary, live) as port:
        def route(service, path, body=None, method=None):
            if path == "v1/models":
                return {"data": [{"id": rag.MODEL}]}
            if service != 16333:
                raise AssertionError(f"Unexpected service request: {service}")
            return request(port, path, body, method)

        with patch.object(rag, "request", side_effect=route), \
                patch.object(rag, "embed", side_effect=lambda texts: [[0.5] * 768 for _ in texts]):
            rag.refresh(archive)
            rag.save_snapshot(archive, live, copies)
        scroll = {"limit": 10, "with_payload": True}
        original = request(port, prefix + "scroll", scroll)["result"]["points"]

    compressed, = (copies / archive.root.name / "qdrant").glob("*/*.snapshot.gz")
    snapshot = base / "recovered.snapshot"
    with gzip.open(compressed, "rb") as source, snapshot.open("xb") as destination:
        shutil.copyfileobj(source, destination)
    manifest = read_json(compressed.parent / "manifest.json")
    expected = manifest["dialogs"][CONVERSATION_ID]
    with server(binary, base / "isolated", "--snapshot", f"{snapshot}:{name}") as port:
        restored = request(port, prefix + "scroll", scroll)["result"]["points"]
        if not restored or restored != original or len(restored) != expected["count"]:
            raise AssertionError("Recovered point IDs or payloads differ")
        if any(point["payload"]["revision"] != expected["revision"] for point in restored):
            raise AssertionError("Recovered revision differs from saved manifest")
        result = request(port, prefix + "query", {"query": [0.5] * 768, "using": "dense", "limit": 1})
        if not result["result"]["points"]:
            raise AssertionError("No vector matches after restoring the snapshot")
    print(f"Recovered and queried {len(restored)} points in a separate Qdrant instance")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as folder:
        exercise(Path(sys.argv[1]).resolve(strict=True), Path(folder))

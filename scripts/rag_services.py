"""Start or stop a private pair of local retrieval services on macOS."""
import argparse
import hashlib
import os
from pathlib import Path
import signal
import socket
import subprocess
import time
import urllib.request


def healthy(port, path):
    try:
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(
                f"http://127.0.0.1:{port}/{path}", timeout=2) as response:
            return response.status == 200
    except OSError:
        return False


def owned_pid(file, executable):
    if not file.is_file():
        return None
    pid = int(file.read_text())
    if pid < 2:
        raise ValueError("Invalid PID")
    command = subprocess.run(["ps", "-p", str(pid), "-o", "comm="],
                             capture_output=True, text=True, check=False).stdout.strip()
    if command == str(executable):
        return pid
    return None


def manage(root, name, args, port, health, env, stop):
    pidfile = root / (name + ".pid")
    pid = owned_pid(pidfile, args[0])
    if stop:
        if pid:
            os.kill(pid, signal.SIGTERM)
            for _ in range(100):
                if not owned_pid(pidfile, args[0]):
                    pidfile.unlink(missing_ok=True)
                    break
                time.sleep(0.1)
            else:
                raise SystemExit(name + " still running")
        return
    if pid is None:
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", port))
        with (root / (name + ".log")).open("ab") as output:
            child = subprocess.Popen(args, cwd=root, env=dict(os.environ, **env),
                                     stdin=subprocess.DEVNULL, stdout=output, stderr=output,
                                     start_new_session=True)
        pidfile.write_text(str(child.pid))
    for _ in range(100):
        if healthy(port, health):
            print(f"{name} ready on 127.0.0.1:{port}")
            return
        time.sleep(0.3)
    raise SystemExit(f"Check {root / (name + '.log')}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["up", "down"])
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    root = args.directory.resolve(strict=True)
    os.umask(0o077)
    stop = args.action == "down"
    model = root / "embeddinggemma-2-Q8_0.gguf"
    if not stop:
        with model.open("rb") as source:
            checksum = hashlib.sha256()
            for part in iter(lambda: source.read(1024 * 1024), b""):
                checksum.update(part)
        if checksum.hexdigest() != "2188ac1deca4b77dffefd603c2776a9d76d9d74ec01841392982ebb840b09135":
            raise SystemExit("Unexpected EmbeddingGemma 2 Q8_0 checksum")
    manage(root, "qdrant", [str(root / "bin/qdrant"), "--disable-telemetry"], 16333, "readyz", {
        "QDRANT__SERVICE__HOST": "127.0.0.1",
        "QDRANT__SERVICE__HTTP_PORT": "16333",
        "QDRANT__SERVICE__GRPC_PORT": "16334",
        "QDRANT__SERVICE__ENABLE_CORS": "false",
        "QDRANT__SERVICE__ENABLE_STATIC_CONTENT": "false",
        "QDRANT__STORAGE__STORAGE_PATH": str(root / "storage"),
        "QDRANT__STORAGE__SNAPSHOTS_PATH": str(root / "snapshots"),
    }, stop)
    manage(root, "embedding", [str(root / "llama-b13729/llama-server"), "-m", str(model),
                              "--host", "127.0.0.1", "--port", "18081", "--embedding",
                              "--pooling", "mean", "--ctx-size", "8192", "--batch-size", "8192",
                              "--ubatch-size", "8192", "--parallel", "1", "--no-webui",
                              "--log-disable"], 18081, "health", {}, stop)


if __name__ == "__main__":
    main()

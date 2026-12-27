#!/usr/bin/env python3
"""Start the configured private RAG stack when needed and call the existing MCP over stdio."""
import argparse
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

HOME_DIR = Path.home()
BINARY = HOME_DIR / ".local/bin/CloudSearchMCP"


def transport():
    config = json.loads(subprocess.check_output(
        ["codex", "mcp", "get", "chatgpt-dialogs", "--json"], cwd=HOME_DIR, timeout=15))
    spec = config["transport"]
    args = spec.get("args") or []
    if (not config["enabled"] or spec["type"] != "stdio" or spec["command"] != str(BINARY)
            or len(args) != 2 or args[0] != "--dialogs"):
        raise ValueError("Check the global chatgpt-dialogs stdio configuration.")
    directory = Path(args[1]).resolve(strict=True)
    if directory.name != "dialogs" or not directory.is_dir():
        raise ValueError("Check the mounted ChatGPT dialogs directory.")
    return directory


def ready(folder, repair=False):
    rag = folder.parent / "rag"
    if not (rag / "enabled").is_file():
        raise ValueError("RAG disabled for this account. Exact search is available.")
    if not (rag / "manifest.json").is_file():
        raise ValueError("Missing RAG manifest. Exact search is available.")
    # Resolve symlinked skills against their checkout even when Codex runs elsewhere.
    skills = Path(__file__).resolve().parent.parent.parent
    repo = skills.parent.parent if skills.name == "skills" and skills.parent.name == ".agents" else None
    if os.environ.get("CHATGPT_DIALOGS_REPO"):
        repo = Path(os.environ["CHATGPT_DIALOGS_REPO"]).expanduser()
    if not repo or not repo.is_absolute() or not (repo / "scripts/rag_services.py").is_file():
        raise ValueError("Set CHATGPT_DIALOGS_REPO to the trusted ChatGPTDialogs checkout. Exact search is available.")
    targets = ["rag-up"]
    if repair or (rag / "dirty").exists():
        targets.append("rag-index")
    command = ["/usr/bin/make", "-s", "-C", str(repo), *targets, "MCP_DIALOGS=" + str(folder)]
    # macOS may keep a loopback port busy briefly after a clean shutdown.
    for delay in (0, 3, 10):
        if delay:
            time.sleep(delay)
        result = subprocess.run(command, cwd=HOME_DIR, stdout=sys.stderr, stderr=subprocess.PIPE,
                                text=True, timeout=600 if len(targets) > 1 else 80)
        if result.returncode == 0:
            return
        if "Address already in use" not in result.stderr:
            break
    raise ValueError("RAG startup or indexing failed. Check the archive drive and local service logs. Exact search remains available.")


def invoke(directory, tool, arguments):
    child = subprocess.Popen([str(BINARY), "--dialogs", str(directory)], cwd=HOME_DIR,
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    def call(method, params, seq):
        request = {"jsonrpc": "2.0", "method": method, "params": params}
        if seq is not None:
            request["id"] = seq
        child.stdin.write(json.dumps(request).encode() + b"\n")
        child.stdin.flush()
        if seq is None:
            return
        for line in child.stdout:
            response = json.loads(line)
            if response.get("id") == seq:
                if response.get("error"):
                    raise ValueError("MCP request rejected. Check tool arguments.")
                return response["result"]
        raise ValueError("Local MCP closed its output.")

    def timeout(*_):
        raise TimeoutError("Local MCP did not respond within 45 seconds.")

    signal.signal(signal.SIGALRM, timeout)
    signal.alarm(45)
    try:
        call("initialize", {"protocolVersion": "2025-11-25", "capabilities": {},
                            "clientInfo": {"name": "chatgpt-history", "version": "1.0"}}, 1)
        call("notifications/initialized", {}, None)
        result = call("tools/call", {"name": tool, "arguments": arguments}, 2)
        content = result["content"][0]["text"]
        if result.get("isError"):
            raise ValueError(content)
        return json.loads(content)
    finally:
        signal.alarm(0)
        child.stdin.close()
        try:
            child.wait(timeout=5)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["ready", "search", "read"])
    parser.add_argument("params", nargs="?", default="{}", help="MCP arguments as a JSON object")
    parser.add_argument("--repair", action="store_true", help="Catch up an enabled but stale index")
    opts = parser.parse_args()
    args = json.loads(opts.params)
    if not isinstance(args, dict):
        parser.error("Expected JSON object")
    folder = transport()
    if opts.action == "ready" or (opts.action == "search" and args.get("mode", "semantic") != "exact"):
        ready(folder, opts.repair)
    if opts.action == "ready":
        print("RAG ready")
        return
    if opts.action == "search":
        args.setdefault("mode", "semantic")
    response = invoke(folder, "read_dialog" if opts.action == "read" else "search_dialogs", args)
    print(json.dumps(response, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    try:
        main()
    except (ValueError, KeyError, OSError, subprocess.SubprocessError) as error:
        sys.exit(str(error))

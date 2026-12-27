"""Compare the three search modes through a local MCP process using private relevance labels."""
import argparse
import collections
import json
import os
import statistics
import subprocess
import time
import uuid
from pathlib import Path


class Client:
    def __init__(self, executable, dialogs):
        self.process = subprocess.Popen([str(executable.resolve()), "--dialogs", str(dialogs)],
                                        stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        self.seq = 0

    def call(self, method, params, notify=False):
        self.seq += 1
        msg = {"jsonrpc": "2.0", "method": method, "params": params}
        if not notify:
            msg["id"] = self.seq
        self.process.stdin.write(json.dumps(msg).encode() + b"\n")
        self.process.stdin.flush()
        if notify:
            return
        for line in self.process.stdout:
            reply = json.loads(line)
            if reply.get("id") == self.seq:
                if "error" in reply:
                    raise ValueError("MCP protocol error")
                return reply["result"]
        raise RuntimeError("MCP process exited before responding")

    def search(self, **args):
        result = self.call("tools/call", {"name": "search_dialogs", "arguments": args})
        if result.get("isError"):
            raise RuntimeError(result["content"][0]["text"])
        return json.loads(result["content"][0]["text"])


def evaluate(client, cases):
    results = []
    client.call("initialize", {"protocolVersion": "2025-11-25", "capabilities": {},
                               "clientInfo": {"name": "archive-comparison", "version": "1"}})
    client.call("notifications/initialized", {}, notify=True)
    client.search(query="warmup", mode="hybrid")
    for number, case in enumerate(cases):
        target = str(uuid.UUID(case["target"]))
        modes = ["exact", "semantic", "hybrid"]
        # Rotate to distribute cache warm-up across modes.
        shift = number % len(modes)
        for mode in modes[shift:] + modes[:shift]:
            start = time.monotonic()
            hits = client.search(query=case["query"], mode=mode, limit=10, **case.get("filters", {}))
            elapsed = 1000 * (time.monotonic() - start)
            ids = [str(uuid.UUID(hit["conversation_id"])) for hit in hits]
            assert len(ids) == len(set(ids))
            results.append({"case": number, "kind": case["kind"], "mode": mode, "ids": ids,
                            "rank": ids.index(target) + 1 if target in ids else None, "ms": round(elapsed, 2)})
    return results


def report(results):
    groups = collections.defaultdict(list)
    for row in results:
        groups[row["kind"], row["mode"]].append(row)
        groups["overall", row["mode"]].append(row)
    for (kind, mode), rows in sorted(groups.items()):
        ranks = [r["rank"] for r in rows if r["rank"]]
        print(f"{kind:12} {mode:9} n={len(rows)} top1={ranks.count(1)} top5={sum(r <= 5 for r in ranks)} "
              f"MRR@10={sum(1/r for r in ranks)/len(rows):.3f} "
              f"median={statistics.median(r['ms'] for r in rows):.1f}ms")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    parser.add_argument("account", type=Path)
    parser.add_argument("cases", type=Path)
    parser.add_argument("results", type=Path)
    args = parser.parse_args()
    os.umask(0o077)
    cases = json.loads(args.cases.read_text(encoding="utf-8"))
    client = Client(args.binary, args.account / "dialogs")
    try:
        data = evaluate(client, cases)
        with args.results.open("x") as file:
            json.dump(data, file, indent=2)
        report(data)
    finally:
        client.process.stdin.close()
        client.process.wait(timeout=10)

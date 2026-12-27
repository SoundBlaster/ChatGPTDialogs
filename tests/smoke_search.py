"""Exercise the generated search page and the actual MCP process on a restored fixture."""
import argparse
import json
import subprocess
import tempfile
from pathlib import Path
from xml.etree import ElementTree

from scripts import cloud_backup as backup
from scripts.cloud_snapshots import Snapshots
from scripts.evaluate_rag import Client
from test_cloud_backup import CONVERSATION_ID, conversation


def browser(archive, executable):
    page = archive.root / backup.SEARCH_PATH
    # Prefill the query so the normal page startup searches the compressed index.
    html = page.read_text(encoding="utf-8")
    page.write_text(html.replace('id="query"', 'id="query" value="curr ans"'), encoding="utf-8")
    result = subprocess.run(
        [executable, "--headless", "--disable-gpu", "--no-first-run", "--disable-background-networking",
         f"--user-data-dir={archive.root.parent / 'chrome'}", "--virtual-time-budget=5000",
         "--dump-dom", page.as_uri()],
        capture_output=True, text=True, timeout=45, check=True,
    )
    # Inspect rendered text rather than the script or the embedded data block.
    reader = result.stdout.split('<article id="reader">', 1)[1].split("</article>", 1)[0]
    message = ElementTree.fromstring("<reader>" + reader + "</reader>").find("section[@class='assistant focus']")
    if message is None or "Current answer" not in "".join(message.itertext()):
        raise AssertionError("Offline search did not select and highlight the expected answer")
    if len(message.findall(".//mark")) != 2:
        raise AssertionError("Both query prefixes must be highlighted")


def mcp(archive, executable):
    client = Client(Path(executable), archive.root / "dialogs")
    try:
        client.call("initialize", {"protocolVersion": "2025-11-25", "capabilities": {},
                                   "clientInfo": {"name": "smoke-test", "version": "1"}})
        client.call("notifications/initialized", {}, notify=True)
        tools = client.call("tools/list", {})["tools"]
        if {tool["name"] for tool in tools} != {"search_dialogs", "read_dialog"}:
            raise AssertionError("Unexpected MCP tools")
        hits = client.search(query="CURRENT answer", mode="exact", role="assistant", project="Uploader")
        if len(hits) != 1 or hits[0]["conversation_id"].lower() != CONVERSATION_ID:
            raise AssertionError("Expected one match in the restored conversation")
        if client.search(query="Previous answer") or client.search(query="Current answer", role="user"):
            raise AssertionError("MCP returned a hidden branch or a message with the wrong role")
        hit = hits[0]
        args = {"conversation_id": hit["conversation_id"], "start": hit["message_index"],
                "offset": hit["offset"], "limit": 1}
        reply = client.call("tools/call", {"name": "read_dialog", "arguments": args})
        page = json.loads(reply["content"][0]["text"])
        if page["messages"][0]["content"] != "Current answer":
            raise AssertionError("read_dialog did not return the original message")
    finally:
        client.process.stdin.close()
        client.process.wait(timeout=10)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("test", choices=["browser", "mcp"])
    parser.add_argument("executable")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as folder:
        base = Path(folder)
        source = backup.Archive(base / "live/account")
        data = conversation()
        data["gizmo_id"] = "sample-project"
        source.save(CONVERSATION_ID, data)
        backup.write_json(source.root / "catalog.json", {"projects": {"sample-project": "Uploader"},
                                                         "conversations": [{"id": CONVERSATION_ID}]})
        Snapshots(base / "copies", "account").save(source)
        backup.restore(base / "copies", base / "restored", None)
        restored = backup.Archive(base / "restored/account")
        if args.test == "browser":
            browser(restored, args.executable)
        else:
            mcp(restored, args.executable)
        print(f"{args.test} search passed on a restored archive")

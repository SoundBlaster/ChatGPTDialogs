import gzip
import io
import json
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import Mock, patch

from scripts.cloud_backup import Archive, BackupError, ChatGPT, normalize, raw_bytes


CONVERSATION_ID = "12345678-1234-1234-1234-123456789abc"


def node(node_id, parent, role=None, parts=None, **metadata):
    return {
        "id": node_id,
        "parent": parent,
        "children": [],
        "message": {
            "id": node_id,
            "author": {"role": role},
            "recipient": "all",
            "content": {"content_type": "multimodal_text", "parts": parts},
            "metadata": metadata,
        } if role else None,
    }


def conversation():
    mapping = {
        "root": node("root", None),
        "user": node("user", "root", "user", ["Question", {"content_type": "image_asset_pointer"}]),
        "alternate": node("alternate", "user", "assistant", ["Previous answer"]),
        "answer": node("answer", "user", "assistant", ["Current answer"]),
        "fragment": node("fragment", "answer", "assistant", ["Current"], is_message_fragment=True),
    }
    mapping["root"]["children"] = ["user"]
    mapping["user"]["children"] = ["alternate", "answer"]
    mapping["answer"]["children"] = ["fragment"]
    return {
        "conversation_id": CONVERSATION_ID,
        "title": "A dialog",
        "mapping": mapping,
        "current_node": "fragment",
        "update_time": 1700000000,
        "gizmo_id": None,
        "is_archived": False,
    }


class TestCloudBackup(unittest.TestCase):
    def test_normalization_selects_visible_messages_on_current_branch(self):
        data = conversation()
        result = normalize(data, Path("raw.json.gz"))
        self.assertEqual(result["message_count"], 2)
        self.assertEqual([message["message_id"] for message in result["messages"]], ["user", "answer"])
        self.assertEqual(result["messages"][0]["content"], "Question\n\n[image_asset_pointer]")
        self.assertEqual(result["messages"][1]["content"], "Current answer")
        self.assertEqual(len(data["mapping"]), 5)

    def test_snapshot_versions_and_resume(self):
        with tempfile.TemporaryDirectory() as directory:
            archive = Archive(Path(directory))
            data = conversation()
            self.assertEqual(archive.save(CONVERSATION_ID, data), (2, 5))
            initial = archive.read_state(CONVERSATION_ID)
            row = {
                "id": CONVERSATION_ID,
                "title": "A dialog",
                "update_time": "2023-11-14T22:13:20Z",
                "gizmo_id": None,
                "is_archived": False,
            }
            self.assertTrue(archive.current(row))
            archive.save(CONVERSATION_ID, data)
            self.assertEqual(archive.verify(), (1, 1))

            data["title"] = "Renamed dialog"
            data["update_time"] += 1
            data["mapping"]["answer"]["message"]["content"]["parts"] = ["Edited answer"]
            row.update(title=data["title"], update_time="2023-11-14T22:13:21Z")
            self.assertFalse(archive.current(row))
            archive.save(CONVERSATION_ID, data)
            latest = archive.read_state(CONVERSATION_ID)
            self.assertTrue(archive.current(row))
            self.assertEqual(initial["dialog"], latest["dialog"])
            self.assertNotEqual(initial["sha256"], latest["sha256"])
            self.assertEqual(archive.verify(), (1, 2))
            original = gzip.decompress((archive.root / initial["raw"]).read_bytes())
            self.assertEqual(json.loads(original)["title"], "A dialog")
            self.assertEqual(gzip.decompress((archive.root / latest["raw"]).read_bytes()), raw_bytes(data))

            (archive.root / latest["dialog"]).unlink()
            self.assertFalse(archive.current(row))
            archive.save(CONVERSATION_ID, data)
            self.assertEqual(archive.verify(), (1, 2))

    def test_raw_survives_failed_normalization(self):
        with tempfile.TemporaryDirectory() as directory:
            archive = Archive(Path(directory))
            data = conversation()
            data["current_node"] = "missing"
            with self.assertRaises(BackupError):
                archive.save(CONVERSATION_ID, data)
            self.assertEqual(len(list(archive.root.glob("raw/*/*.json.gz"))), 1)
            with self.assertRaises(BackupError):
                archive.verify()
            data = conversation()
            archive.save(CONVERSATION_ID, data)
            self.assertEqual(archive.verify(), (1, 2))

    def test_catalog_pagination_uses_server_sentinel(self):
        client = object.__new__(ChatGPT)
        requested = []

        def request(path, **params):
            requested.append(params["offset"])
            offset = params["offset"]
            if offset == 0:
                return {"items": [{"id": CONVERSATION_ID}], "total": 2, "limit": 1}
            return {"items": [{"id": "22345678-1234-1234-1234-123456789abc"}], "total": 2, "limit": 1}

        client.request = request
        self.assertEqual(len(list(client.offset_pages(False))), 2)
        self.assertEqual(requested, [0, 1])

    def test_repeated_cursor_fails_explicitly(self):
        client = object.__new__(ChatGPT)
        client.request = lambda path, **params: {"items": [], "cursor": "same"}
        with self.assertRaises(BackupError):
            list(client.cursor_pages("projects"))

    def test_rate_limit_waits_for_retry_after_and_retries(self):
        client = object.__new__(ChatGPT)
        client.scope = "test"
        client.wait_for_rate_limit = False
        client.credentials = lambda: ("test", "synthetic-token", "synthetic-account")
        response = Mock()
        response.__enter__ = Mock(return_value=response)
        response.__exit__ = Mock(return_value=False)
        response.read.return_value = b'{"items":[]}'
        error = urllib.error.HTTPError("https://chatgpt.com", 429, "rate limit",
                                      {"Retry-After": "15"}, io.BytesIO())
        opener = Mock()
        opener.open.side_effect = [error, response]
        with patch("scripts.cloud_backup.urllib.request.build_opener", return_value=opener):
            with patch("scripts.cloud_backup.time.sleep") as sleep:
                self.assertEqual(client.request("conversations"), {"items": []})
        sleep.assert_called_once_with(15)
        self.assertEqual(opener.open.call_count, 2)


if __name__ == "__main__":
    unittest.main()

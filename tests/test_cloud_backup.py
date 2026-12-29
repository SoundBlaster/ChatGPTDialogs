import base64
import gzip
import io
import json
import tempfile
import threading
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import Mock, patch

from scripts import cloud_backup as backup, cloud_snapshots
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
    def test_compare_counts_do_not_include_unchanged_dialogs_in_download(self):
        client, archive, progress = Mock(), Mock(), Mock()
        archive.current.return_value = True
        catalog = {"conversations": [{} for _ in range(101)]}
        self.assertTrue(backup.sync(client, archive, catalog, None, False, 1, progress))
        checks = [c.kwargs["checked"] for c in progress.call_args_list if c.args == ("compare",)]
        self.assertEqual(checks, [0, 50, 100, 101])
        progress.assert_called_with("download", saved=0, total=0, failed=0)
        client.conversation.assert_not_called()

    def test_ui_sync_checks_account_before_writes_and_reports_progress(self):
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            dialogs = base / "live/account/dialogs"
            dialogs.mkdir(parents=True)
            args = ["cloud_backup", "--archive-dir", str(base / "live"),
                    "--snapshot-dir", str(base / "copies"), "sync", "--ui"]
            client = Mock(scope="account")
            client.catalog.return_value = {"conversations": [{"id": CONVERSATION_ID, "update_time": 100}],
                                           "projects": {}}
            client.conversation.return_value = conversation()
            with patch.object(backup, "ChatGPT", return_value=client), patch("sys.argv", args), \
                    patch.dict(backup.os.environ, {"CHATGPTDIALOGS_EXPECTED_FOLDER": str(base / "other")}), \
                    patch.object(backup, "ui_progress") as progress:
                self.assertEqual(backup.main(), 1)
                progress.assert_called_once_with("mismatch")
                client.catalog.assert_not_called()
                self.assertFalse((dialogs.parent / ".lock").exists())
                progress.reset_mock()
                backup.os.environ["CHATGPTDIALOGS_EXPECTED_FOLDER"] = str(dialogs)
                self.assertEqual(backup.main(), 0)
                self.assertEqual([call.args[0] for call in progress.call_args_list],
                                 ["checking", "catalog", "download", "download", "snapshot", "index", "index", "done"])
                self.assertEqual(progress.call_args_list[-2].kwargs, dict(updated=1, reused=0, total=1))
                backup.update_search(Archive(dialogs.parent), {}, progress)
                progress.assert_called_with("index", updated=0, reused=1, total=1)
                self.assertEqual(progress.call_args_list[3].kwargs, dict(saved=1, total=1, failed=0))
                with patch.object(backup, "refresh_indexes", side_effect=BackupError("offline")):
                    self.assertEqual(backup.main(), 1)
                    progress.assert_called_with("indexError")
                with Archive(dialogs.parent).locked():
                    self.assertEqual(backup.main(), 1)
                    progress.assert_called_with("busy")

    def test_ui_download_failure_keeps_snapshot_and_reports_cause(self):
        for error, phase in [(backup.AuthenticationError("expired"), "login"),
                             (backup.RequestError("dialog", 401), "login"),
                             (backup.RequestError("dialog", 429), "limited"),
                             (backup.RequestError("dialog", 500), "partial")]:
            with self.subTest(phase=phase), tempfile.TemporaryDirectory() as folder:
                base = Path(folder)
                dialogs = base / "live/account/dialogs"
                dialogs.mkdir(parents=True)
                args = ["cloud_backup", "--archive-dir", str(base / "live"),
                        "--snapshot-dir", str(base / "copies"), "sync", "--ui", "--workers", "1"]
                client = Mock(scope="account")
                client.catalog.return_value = {"conversations": [
                    {"id": CONVERSATION_ID, "update_time": 100},
                    {"id": "12345678-1234-1234-1234-123456789abd", "update_time": 100},
                ], "projects": {}}
                client.conversation.side_effect = [conversation(), error]
                with (patch.object(backup, "ChatGPT", return_value=client), patch("sys.argv", args),
                      patch.dict(backup.os.environ, {"CHATGPTDIALOGS_EXPECTED_FOLDER": str(dialogs)}),
                      patch.object(backup, "ui_progress") as progress,
                      patch.object(backup.Snapshots, "save") as save,
                      patch.object(backup, "refresh_indexes") as refresh):
                    self.assertEqual(backup.main(), 1)
                    self.assertTrue(save.call_args.kwargs["allow_pending"])
                    refresh.assert_called_once()
                    self.assertEqual([c.args[0] for c in progress.call_args_list[-3:]],
                                     ["snapshot", "index", phase])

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

    def test_resume_repairs_dialog_written_before_state_commit(self):
        with tempfile.TemporaryDirectory() as folder:
            archive = Archive(Path(folder))
            data = conversation()
            row = backup.catalog_entry(dict(data, id=CONVERSATION_ID))
            archive.save(CONVERSATION_ID, data, row["update_time"])
            previous = archive.read_state(CONVERSATION_ID)
            data["current_node"] = "alternate"
            write = backup.write_json

            def interrupted(path, *args, **kwargs):
                if path == archive.state_path(CONVERSATION_ID):
                    raise OSError("interrupted state write")
                write(path, *args, **kwargs)

            with patch.object(backup, "write_json", side_effect=interrupted):
                with self.assertRaises(OSError):
                    archive.save(CONVERSATION_ID, data, row["update_time"])
            self.assertEqual(archive.read_state(CONVERSATION_ID), previous)
            self.assertFalse(archive.current(row, record_baseline=True))
            client = Mock()
            client.conversation.return_value = data
            self.assertTrue(backup.sync(client, archive, {"conversations": [row]}, None, False, 1))
            client.conversation.assert_called_once_with(CONVERSATION_ID)
            self.assertTrue(archive.current(row))
            self.assertEqual(archive.verify(), (1, 2))

    def test_listing_can_advance_while_detail_timestamp_is_still_ahead(self):
        with tempfile.TemporaryDirectory() as folder:
            archive = Archive(Path(folder))
            data = conversation()
            row = backup.catalog_entry(dict(data, id=CONVERSATION_ID))
            row["update_time"] -= 60
            archive.save(CONVERSATION_ID, data)
            self.assertTrue(archive.current(row, record_baseline=True))
            row["update_time"] += 10
            self.assertFalse(archive.current(row))
            original = archive.read_state(CONVERSATION_ID)
            with self.assertRaises(BackupError):
                archive.save(CONVERSATION_ID, data, data["update_time"] + 10)
            self.assertEqual(archive.read_state(CONVERSATION_ID), original)
            archive.save(CONVERSATION_ID, data, row["update_time"])
            self.assertTrue(archive.current(row))

    def test_sync_replaces_only_changed_search_branch_and_recovers(self):
        with tempfile.TemporaryDirectory() as folder:
            folder = str(Path(folder) / "live")
            archive = Archive(Path(folder) / "scope")
            client = Mock(scope="scope")
            first = conversation()
            other = conversation()
            other["conversation_id"] = "22345678-1234-1234-1234-123456789abc"
            other["title"] = "Separate"
            other["current_node"] = "user"
            ids = [CONVERSATION_ID, other["conversation_id"]]
            records = dict(zip(ids, [first, other]))
            client.conversation.side_effect = records.__getitem__
            client.catalog.side_effect = lambda: {
                "projects": {},
                "conversations": [backup.catalog_entry(dict(data, id=cid))
                                  for cid, data in records.items()],
            }
            output = archive.root / backup.SEARCH_PATH

            def run(*args_to_run):
                args = ["cloud_backup", "--archive-dir", folder, "--snapshot-dir", folder + "-recovery"]
                with patch("sys.argv", args + list(args_to_run)):
                    with patch.object(backup, "ChatGPT", return_value=client):
                        return backup.main()

            self.assertEqual(run("sync"), 0)
            self.assertIsNotNone(cloud_snapshots.Snapshots(Path(folder + "-recovery"), "scope").latest())
            before = backup.cached_fragments(output.read_bytes())
            self.assertEqual(set(before), set(ids))
            old = archive.read_state(CONVERSATION_ID)
            first["update_time"] += 1
            first["current_node"] = "alternate"
            first["title"] = "Новый заголовок"
            self.assertEqual(run("sync"), 0)
            self.assertEqual(client.conversation.call_count, 3)
            after = backup.cached_fragments(output.read_bytes())
            self.assertEqual(before[ids[1]], after[ids[1]])
            self.assertNotEqual(before[ids[0]], after[ids[0]])
            _, _, rows, postings = json.loads(gzip.decompress(base64.b64decode(after[ids[0]][1])))
            self.assertEqual(rows[0][1], first["title"])
            self.assertEqual(rows[-1][1], "Previous answer")
            self.assertNotIn("current", postings)
            self.assertEqual(postings["previous"], [2])
            self.assertTrue((archive.root / old["raw"]).is_file())
            modified = output.stat().st_mtime_ns
            with patch.object(backup, "search_fragment", side_effect=AssertionError):
                self.assertEqual(run("sync"), 0)
                self.assertEqual(run("sync", "--force"), 0)
            self.assertEqual(output.stat().st_mtime_ns, modified)
            self.assertEqual(client.conversation.call_count, 5)

            # One failed download must not hide a successfully appended reply.
            first["mapping"]["follow"] = node("follow", "alternate", "user", ["Уточнение"])
            first["current_node"] = "follow"
            first["update_time"] += 1
            other["update_time"] += 1
            client.conversation.side_effect = lambda cid: first if cid == ids[0] else {}
            self.assertEqual(run("sync", "--workers", "1"), 1)
            partial = backup.cached_fragments(output.read_bytes())
            self.assertEqual(partial[ids[1]], before[ids[1]])
            self.assertIn("уточнение", json.loads(gzip.decompress(base64.b64decode(partial[ids[0]][1])))[3])
            client.conversation.side_effect = records.__getitem__
            self.assertEqual(run("sync", "--resume"), 0)
            self.assertEqual(archive.verify(), (2, 5))

    def test_fetch_and_offline_index(self):
        with tempfile.TemporaryDirectory() as folder:
            folder = str(Path(folder) / "live")
            client = Mock(scope="scope")
            client.conversation.return_value = conversation()
            args = ["cloud_backup", "--archive-dir", folder, "--snapshot-dir", folder + "-recovery"]
            with patch.object(backup, "ChatGPT", return_value=client):
                with patch("sys.argv", args + ["fetch", CONVERSATION_ID]):
                    self.assertEqual(backup.main(), 0)
            page = Path(folder) / "scope" / backup.SEARCH_PATH
            expected = page.read_bytes()
            page.unlink()
            with patch("sys.argv", args + ["index"]):
                self.assertEqual(backup.main(), 0)
            self.assertEqual(page.read_bytes(), expected)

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

    def test_recovery_point_survives_failed_write_and_restores_old_version(self):
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            archive = Archive(base / "live/account")
            store = cloud_snapshots.Snapshots(base / "copies", archive.root.name)
            original = conversation()
            archive.save(CONVERSATION_ID, original)
            store.save(archive)
            first = store.latest()
            store.save(archive)
            self.assertEqual(len(list(store.root.glob("*.json.gz"))), 1)
            changed = conversation()
            changed["title"] = "Revised"
            archive.save(CONVERSATION_ID, changed)
            with patch.object(cloud_snapshots, "publish", side_effect=OSError("Disk full")):
                with self.assertRaises(OSError):
                    store.save(archive)
            self.assertEqual(store.latest(), first)
            store.save(archive)
            latest = store.latest()
            self.assertNotEqual(first, latest)
            for point, title, count in [(first, original["title"], 1), (None, "Revised", 2)]:
                destination = base / str(count)
                backup.restore(base / "copies", destination, point)
                recovered = Archive(destination / "account")
                self.assertEqual(recovered.verify(), (1, count))
                self.assertEqual(recovered.read_state(CONVERSATION_ID)["title"], title)
                self.assertTrue((recovered.root / backup.SEARCH_PATH).exists())
                with self.assertRaises(BackupError):
                    backup.restore(base / "copies", destination, point)
            self.assertEqual(archive.read_state(CONVERSATION_ID)["title"], "Revised")

    def test_missing_volume_and_nested_recovery_directory(self):
        with patch.object(Path, "is_mount", return_value=False):
            with self.assertRaisesRegex(ValueError, "mount"):
                cloud_snapshots.check_volume(Path("/Volumes/AbsentTestVolume/backups"))
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder).resolve() / "archive/account"
            with self.assertRaisesRegex(ValueError, "separate"):
                cloud_snapshots.Snapshots(source / "recovery", "account").preflight(source)

    def test_corrupt_object_cannot_publish_restore(self):
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            archive = Archive(base / "live/account")
            archive.save(CONVERSATION_ID, conversation())
            store = cloud_snapshots.Snapshots(base / "copies", archive.root.name)
            store.save(archive)
            first = store.latest()
            next(store.objects.iterdir()).write_bytes(b"truncated")
            with self.assertRaisesRegex(ValueError, "Damaged"):
                backup.restore(base / "copies", base / "restore", None)
            self.assertFalse((base / "restore").exists())
            with self.assertRaisesRegex(ValueError, "Damaged"):
                store.save(archive)
            self.assertEqual(store.latest(), first)

    def test_missing_archive_blocks_sync_and_empty_verify(self):
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            archive = Archive(base / "live/account")
            archive.save(CONVERSATION_ID, conversation())
            store = cloud_snapshots.Snapshots(base / "copies", archive.root.name)
            store.save(archive)
            archive.root.rename(base / "disconnected")
            with patch.object(backup, "ChatGPT", return_value=Mock(scope="account")) as client:
                args = ["cloud_backup", "--archive-dir", str(base / "live"),
                        "--snapshot-dir", str(base / "copies"), "sync"]
                with patch("sys.argv", args):
                    self.assertEqual(backup.main(), 1)
                client.return_value.catalog.assert_not_called()
            self.assertFalse(archive.root.exists())
            with self.assertRaisesRegex(BackupError, "Empty archive"):
                archive.verify()
            backup.write_json(archive.root / "catalog.json", {"conversations": [{"id": CONVERSATION_ID}]})
            with self.assertRaisesRegex(BackupError, "catalog entries"):
                archive.verify()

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

    def test_interrupt_wakes_rate_limited_worker_before_join(self):
        with patch.object(ChatGPT, "credentials", return_value=("test", "fake", "account")):
            client = ChatGPT(None, wait_for_rate_limit=True)
            waiting = threading.Event()
            cancelled = threading.Event()
            wait = client.cancelled.wait

            def backoff(delay):
                waiting.set()
                if wait(timeout=3):
                    cancelled.set()
                return cancelled.is_set()

            def interrupt():
                self.assertTrue(waiting.wait(timeout=3))
                raise KeyboardInterrupt

            opener = Mock()
            opener.open.side_effect = [urllib.error.HTTPError(
                "https://chatgpt.com", 429, "limit", {"Retry-After": "900"}, io.BytesIO())]
            data = conversation()
            row = backup.catalog_entry(dict(data, id=CONVERSATION_ID))
            with tempfile.TemporaryDirectory() as folder, \
                    patch("urllib.request.build_opener", return_value=opener), \
                    patch.object(client.cancelled, "wait", side_effect=backoff), \
                    patch("concurrent.futures.Future.result", side_effect=interrupt):
                archive = Archive(Path(folder))
                with self.assertRaises(KeyboardInterrupt):
                    with archive.locked():
                        backup.sync(client, archive, {"conversations": [row]}, None, False, 1)
                self.assertTrue(cancelled.is_set())
                opener.open.assert_called_once()
                with archive.locked():
                    self.assertIsNone(archive.read_state(CONVERSATION_ID))

    def test_rate_limit_waits_for_retry_after_and_retries(self):
        client = object.__new__(ChatGPT)
        client.scope = "test"
        client.progress = Mock()
        client.wait_for_rate_limit = False
        client.cancelled = threading.Event()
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
            with patch.object(client.cancelled, "wait", return_value=False) as wait:
                self.assertEqual(client.request("conversations"), {"items": []})
        wait.assert_called_once_with(15)
        client.progress.assert_called_once_with("waiting", seconds=15)
        self.assertEqual(opener.open.call_count, 2)


if __name__ == "__main__":
    unittest.main()

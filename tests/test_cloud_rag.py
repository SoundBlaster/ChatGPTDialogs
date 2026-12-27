import gzip
import hashlib
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts import cloud_rag as rag
from scripts.cloud_backup import Archive, read_json, write_json


class LocalRetrievalTests(unittest.TestCase):
    def test_chunk_offsets_are_in_source_text(self):
        text = ("Пример 🌳 с разметкой\n" * 150) + "конец"
        fragments = list(rag.fragments(text))
        self.assertGreater(len(fragments), 1)
        self.assertEqual(fragments[0][0], 0)
        for start, part in fragments:
            self.assertEqual(text[start:start + len(part)], part)
            self.assertLessEqual(len(part), 1250)
        self.assertEqual(fragments[-1][0] + len(fragments[-1][1]), len(text))
        self.assertEqual(rag.sparse("ЕЖ")["indices"], rag.sparse("ёж")["indices"])

    def test_qdrant_snapshot_checks_server_checksum_before_publication(self):
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            archive = Archive(base / "live/account")
            collection = rag.collection_name(archive)
            home = base / "service"
            source = home / "snapshots" / collection / "one.snapshot"
            source.parent.mkdir(parents=True)
            source.write_bytes(b"synthetic test snapshot")
            entry = {"sha256": "original"}
            revision = rag.source_revision(entry, "")
            write_json(archive.state_path("chat"), entry)
            manifest = {"collection": collection, "dialogs": {"chat": {"count": 1, "revision": revision}}}
            write_json(archive.root / "rag/manifest.json", manifest)
            result = {"name": source.name, "checksum": "0" * 64}
            responses = [{"result": {"count": 1}}, {"result": result}]
            output = base / "copies/account/qdrant"
            with patch.object(rag.Snapshots, "save"), patch.object(rag, "request", side_effect=responses * 2):
                with self.assertRaisesRegex(ValueError, "checksum"):
                    rag.save_snapshot(archive, home, base / "copies")
                self.assertEqual(list(output.iterdir()), [])
                result["checksum"] = hashlib.sha256(source.read_bytes()).hexdigest()
                rag.save_snapshot(archive, home, base / "copies")
            recovered = output / source.name
            self.assertEqual(gzip.decompress((recovered / "one.snapshot.gz").read_bytes()), source.read_bytes())
            self.assertEqual(read_json(recovered / "manifest.json"), manifest)

    def test_resume_change_project_and_refuse_missing_state(self):
        with tempfile.TemporaryDirectory() as folder:
            archive = Archive(Path(folder) / "account")
            cid = "22345678-1234-1234-1234-123456789abc"
            entry = {"conversation_id": cid, "gizmo_id": "p", "sha256": "original",
                     "dialog": "dialogs/one.json"}
            dialog = {"conversation_id": cid, "gizmo_id": "p", "title": "Synthetic title", "message_count": 1,
                      "update_time": 42, "create_time": 40,
                      "messages": [{"message_id": "m", "role": "user", "content": "Some text"}]}
            write_json(archive.root / "catalog.json", {"projects": {"p": "Example"}})
            write_json(archive.state_path(cid), entry)
            write_json(archive.root / entry["dialog"], dialog)
            points = {}
            names = set()

            def request(port, path, body=None, method=None):
                if path == "collections":
                    return {"result": {"collections": [{"name": name} for name in names]}}
                if method == "PUT" and path.count("/") == 1:
                    names.add(path.split("/")[1])
                elif path == "v1/models":
                    return {"data": [{"id": rag.MODEL}]}
                elif path.endswith("/points/count"):
                    return {"result": {"count": len(points)}}
                elif "points/delete" in path:
                    old = body["filter"].get("must_not", [])
                    for key, fields in list(points.items()):
                        if not old or fields["revision"] != old[0]["match"]["value"]:
                            del points[key]
                elif "points?wait" in path:
                    for point in body["points"]:
                        points[point["id"]] = point["payload"]
                else:
                    self.fail(path)

            folder = archive.root / "rag"
            with patch.object(rag, "request", side_effect=request), \
                    patch.object(rag, "embed", side_effect=lambda texts: [[0.5] * 768 for _ in texts]) as embed:
                rag.refresh(archive)
                self.assertEqual(len(points), 2)
                self.assertTrue((folder / "enabled").exists())
                self.assertFalse((folder / "dirty").exists())
                original = read_json(folder / "manifest.json")
                rag.refresh(archive)
                self.assertEqual(embed.call_count, 1)
                entry["sha256"] = "edited"
                dialog["messages"][0]["content"] = "Changed answer"
                write_json(archive.state_path(cid), entry)
                write_json(archive.root / entry["dialog"], dialog)
                with patch.object(rag, "embed", side_effect=OSError):
                    with self.assertRaises(OSError):
                        rag.refresh(archive)
                self.assertTrue((folder / "dirty").exists())
                self.assertEqual(original, read_json(folder / "manifest.json"))
                rag.refresh(archive)
                self.assertFalse((folder / "dirty").exists())
                self.assertEqual(len(points), 2)
                self.assertNotEqual(original, read_json(folder / "manifest.json"))
                write_json(archive.root / "catalog.json", {"projects": {"p": "Renamed"}})
                rag.refresh(archive)
                self.assertEqual({p["project"] for p in points.values()}, {"Renamed"})
                self.assertTrue(all("content" not in p for p in points.values()))
                original = read_json(folder / "manifest.json")
                (folder / "manifest.json").unlink()
                with self.assertRaisesRegex(ValueError, "Missing RAG manifest"):
                    rag.refresh(archive)
                write_json(folder / "manifest.json", original)
                names.clear()
                points.clear()
                rag.refresh(archive)
                self.assertEqual(len(points), 2)
                self.assertEqual(original, read_json(folder / "manifest.json"))
                archive.state_path(cid).unlink()
                before = dict(points)
                with self.assertRaisesRegex(ValueError, "Missing local"):
                    rag.refresh(archive)
                self.assertEqual(points, before)
                self.assertIn(cid, read_json(folder / "manifest.json")["dialogs"])
                self.assertTrue((folder / "dirty").exists())

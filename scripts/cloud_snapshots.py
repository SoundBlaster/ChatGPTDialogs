"""Append-only recovery points for one locked cloud archive."""
import datetime as dt
import gzip
import hashlib
import json
import os
import re
import tempfile
from pathlib import Path


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def check_volume(path):
    parts = path.resolve().parts
    if parts[:2] == ("/", "Volumes") and len(parts) >= 3:
        volume = Path(*parts[:3])
        if not volume.is_mount():
            raise ValueError(f"Volume is not mounted: {volume}")


def publish(path, data):
    """Make a complete file visible without replacing any earlier copy."""
    with tempfile.NamedTemporaryFile(dir=path.parent) as temp:
        temp.write(data)
        temp.flush()
        os.fsync(temp.fileno())
        os.link(temp.name, path)


def checked_bytes(path, expected):
    content = path.read_bytes()
    if sha256(content) != expected:
        raise ValueError(f"Damaged recovery file: {path}")
    return content


def checked_name(name):
    if not re.fullmatch(r"[A-Za-z0-9_-]+", name):
        raise ValueError("Invalid account directory")
    return name


def checked_path(name):
    path = Path(name)
    if (path.is_absolute() or ".." in path.parts or not path.parts
            or (name not in ("catalog.json", "rag/manifest.json")
                and path.parts[0] not in ("state", "dialogs", "raw"))):
        raise ValueError("Invalid archive path in recovery point")
    return path


class Snapshots:
    def __init__(self, directory, scope):
        self.scope = checked_name(scope)
        self.root = directory.resolve() / self.scope
        self.objects = self.root / "objects"
        if self.root.is_symlink() or self.objects.is_symlink():
            raise ValueError("Unexpected symlink in recovery store")

    def latest(self):
        return max(self.root.glob("*.json.gz"), default=None)

    def manifest(self, point):
        if point.parent.resolve() != self.root or point.is_symlink():
            raise ValueError("Select a recovery point in the account's snapshot directory")
        content = checked_bytes(point, point.name.split("-")[-1].removesuffix(".json.gz"))
        data = json.loads(gzip.decompress(content))
        if data["format"] != 1 or data["account"] != self.scope or not data["files"]:
            raise ValueError("Invalid recovery point")
        for name, checksum in data["files"].items():
            checked_path(name)
            if not re.fullmatch("[0-9a-f]{64}", checksum):
                raise ValueError("Invalid file hash in recovery point")
        return data["files"]

    def preflight(self, source):
        check_volume(self.root)
        if source.is_relative_to(self.root.parent) or self.root.parent.is_relative_to(source.parent):
            raise ValueError("Keep the recovery directory separate from the live archive.")
        point = self.latest()
        if point is None:
            if self.objects.is_dir() and not (source / "state").exists():
                raise ValueError("Missing live archive and recovery manifest. Check both drives.")
            return {}
        previous = self.manifest(point)
        missing = [name for name in previous if not name.startswith("rag/") and not (source / name).is_file()]
        if missing:
            raise ValueError(f"Missing {len(missing)} previously backed up files. "
                             f"Check the drive or restore {point} into a new directory.")
        return previous

    def save(self, archive, *, allow_pending=False):
        source = archive.root
        previous = self.preflight(source)
        archive.verify(allow_pending=allow_pending)
        paths = sorted(source.glob("raw/*/*.json.gz"))
        paths.extend(sorted(source.glob("state/*.json")))
        paths.extend(sorted(source.glob("dialogs/*.json")))
        if (source / "catalog.json").exists():
            paths.append(source / "catalog.json")
        if (source / "rag/manifest.json").is_file():
            paths.append(source / "rag/manifest.json")
        self.root.mkdir(parents=True, mode=0o700, exist_ok=True)
        self.objects.mkdir(mode=0o700, exist_ok=True)
        files = {}
        for path in paths:
            if path.is_symlink() or path.parent.resolve() != path.parent:
                raise ValueError("Unexpected symlink in archive")
            content = path.read_bytes()
            checksum = sha256(content)
            target = self.objects / checksum
            if not target.exists():
                publish(target, content)
            checked_bytes(target, checksum)
            files[str(path.relative_to(source))] = checksum
        if files == previous:
            print(f"Recovery point unchanged: {self.latest()}")
            return
        manifest = {"format": 1, "account": self.scope, "files": files}
        data = gzip.compress(json.dumps(manifest, sort_keys=True).encode(), mtime=0)
        stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        point = self.root / f"{stamp}-{sha256(data)}.json.gz"
        publish(point, data)
        print(f"Recovery point: {point}")

    def restore(self, point, destination):
        files = self.manifest(point)
        for name, checksum in files.items():
            path = destination / name
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            publish(path, checked_bytes(self.objects / checksum, checksum))
            checked_bytes(path, checksum)

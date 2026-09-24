"""Keep a verified SQLite snapshot before the execution ledger upgrade."""
import datetime
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import uuid


_VERSION = "execution-ledger-20260914"


def _digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def backup_before_upgrade(database):
    """Called under the scheduler process lock, before schema or fill replay writes.

    SQLite's backup API includes committed WAL records. Keep the first snapshot
    across restarts; a missing or changed saved snapshot requires investigation.
    """
    source_path = Path(database).resolve()
    backups = source_path.parent / "backups"
    manifest = backups / f"{_VERSION}.json"
    if manifest.exists():
        record = json.loads(manifest.read_text(encoding="utf-8"))
        saved = backups / record["file"]
        if saved.parent.resolve() != backups.resolve() or not saved.is_file():
            raise RuntimeError("The saved pre-upgrade database backup is missing")
        if _digest(saved) != record["sha256"]:
            raise RuntimeError("The saved pre-upgrade database backup has changed")
        return saved
    if not source_path.exists():
        return None
    backups.mkdir(parents=True, exist_ok=True)
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    saved = backups / f"{_VERSION}-{stamp}-{uuid.uuid4().hex[:8]}.db"
    source = sqlite3.connect(source_path.as_uri() + "?mode=ro", uri=True, timeout=10)
    destination = sqlite3.connect(saved, timeout=10)
    try:
        source.backup(destination)
        if destination.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise RuntimeError("Pre-upgrade database backup failed integrity verification")
    finally:
        destination.close()
        source.close()
    record = dict(file=saved.name, sha256=_digest(saved), source=str(source_path),
                  created_at_utc=stamp, sqlite_version=sqlite3.sqlite_version)
    temporary = manifest.with_suffix(".tmp")
    temporary.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    os.replace(temporary, manifest)
    return saved

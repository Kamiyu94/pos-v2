"""Online SQLite backups. Do not depend on the version being replaced."""

import hashlib
import os
import sqlite3
import time
from contextlib import closing
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4


class MaintenanceError(Exception):
    """A message suitable for the operator."""


def read(path, *, sealed=False):
    uri = Path(path).resolve().as_uri() + "?mode=ro"
    return sqlite3.connect(uri + ("&immutable=1" if sealed else ""), uri=True)


def check(db, *, full=False):
    if (
        db.execute("PRAGMA application_id").fetchone() != (0x50445632,)
        or db.execute("PRAGMA user_version").fetchone() != (3,)
        or db.execute("SELECT environment FROM store").fetchall() != [("test",)]
        or db.execute("SELECT count(*) FROM users").fetchone() != (2,)
    ):
        raise MaintenanceError("這不是相容的 POS 測試帳本，已停止操作。")
    if full and (
        db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]
        or db.execute("PRAGMA foreign_key_check").fetchone()
    ):
        raise MaintenanceError("帳本完整性檢查失敗。請保留原始資料，聯絡維護人員。")


def require_closed(path):
    with closing(read(path)) as db:
        check(db)
        if db.execute("SELECT 1 FROM shifts WHERE last_seq IS NULL").fetchone():
            raise MaintenanceError("還有班次營業中，請先完成同步與關帳，再按更新。")
        if db.execute("SELECT 1 FROM quarantined").fetchone():
            raise MaintenanceError("主機還有待查紀錄，請先核對再更新。")


def checksum(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def verify(path):
    expected = path.with_suffix(".sha256").read_text("ascii").strip()
    if checksum(path) != expected:
        raise MaintenanceError("備份檔驗證碼不符，請保留原帳本並改用其他備份。")
    with closing(read(path, sealed=True)) as db:
        check(db, full=True)
    return expected


def online_copy(source, destination, *, restore=False):
    # A fixed read snapshot includes all committed WAL frames. Never open a missing source rw.
    deadline = time.monotonic() + 120

    def progress(status, remaining, total):
        if time.monotonic() > deadline:
            raise MaintenanceError("備份逾時，請檢查磁碟後再試。")

    with closing(read(source, sealed=restore)) as src:
        src.execute("BEGIN")
        check(src)
        destination.touch(mode=0o600, exist_ok=False)
        with closing(sqlite3.connect(destination)) as target:
            target.execute("PRAGMA synchronous=FULL")
            src.backup(target, pages=256, progress=progress, sleep=0.1)
            mode = "wal" if restore else "delete"
            if target.execute("PRAGMA journal_mode=" + mode).fetchone() != (mode,):
                raise MaintenanceError("無法完成備份檔的安全寫入。")
            check(target, full=True)


def backup(source, folder, kind="manual"):
    folder.mkdir(parents=True, exist_ok=True)
    name = datetime.now().strftime("%Y%m%d-%H%M%S-") + kind + "-" + uuid4().hex[:12]
    with TemporaryDirectory(dir=folder, prefix=".writing-") as tmp:
        pair = Path(tmp) / "snapshot"
        pair.mkdir()
        staged = pair / "ledger.sqlite3"
        online_copy(source, staged)
        with staged.with_suffix(".sha256").open("x", encoding="ascii") as f:
            f.write(checksum(staged) + "\n")
            f.flush()
            os.fsync(f.fileno())
        verify(staged)
        ready = folder / name
        pair.rename(ready)
    return ready / staged.name


def restore(source, destination):
    """Restore only to a new directory. No overwrite, no stale SQLite sidecars."""
    before = verify(source)
    destination.parent.mkdir(parents=True, exist_ok=False)
    online_copy(source, destination, restore=True)
    if checksum(source) != before:
        raise MaintenanceError("還原期間備份檔已變動，請勿使用此次還原結果。")
    with closing(read(destination)) as db:
        check(db, full=True)

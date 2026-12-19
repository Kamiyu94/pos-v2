"""One explicit TEST database. Opening the server never creates a replacement ledger."""

import re
import sqlite3
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from .contracts import DomainError

APPLICATION_ID = 0x50445632
VERSION = 3


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="microseconds")


def uid() -> str:
    return str(uuid4())


def _connect(path: Path):
    # mode=rw refuses a missing file, including after an accidental move.
    db = sqlite3.connect(path.resolve().as_uri() + "?mode=rw", uri=True, isolation_level=None)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    db.execute("PRAGMA recursive_triggers=ON")
    db.execute("PRAGMA synchronous=FULL")
    return db


def prepare_menu_visibility(db):
    # Additive for existing TEST ledgers. ERP documents and sale events stay unchanged.
    db.execute("""CREATE TABLE IF NOT EXISTS menu_changes (
        seq INTEGER PRIMARY KEY, actor_id TEXT NOT NULL REFERENCES users(id),
        changed_at TEXT NOT NULL, batch_id TEXT NOT NULL,
        hidden INTEGER NOT NULL CHECK(hidden IN (0,1)),
        items TEXT NOT NULL CHECK(json_valid(items))
    ) STRICT""")
    db.execute("""CREATE TABLE IF NOT EXISTS hidden_skus (
        sku_id TEXT PRIMARY KEY, change_seq INTEGER NOT NULL REFERENCES menu_changes(seq)
    ) STRICT""")


def initialize(path: Path, store_id: str, owner_password: str, worker_password: str):
    from .auth import hash_password

    if not re.fullmatch(r"[A-Z0-9_-]{1,32}", store_id):
        raise DomainError("STORE_ID_INVALID")
    if owner_password == worker_password:
        raise DomainError("PASSWORDS_MUST_DIFFER")
    users = [
        (uid(), "owner", hash_password(owner_password)),
        (uid(), "worker", hash_password(worker_password)),
    ]
    path.parent.mkdir(parents=True, exist_ok=True)
    if any(Path(str(path) + suffix).exists() for suffix in ("-wal", "-shm", "-journal")):
        raise DomainError("DATABASE_SIDECAR_EXISTS")
    path.touch(mode=0o600, exist_ok=False)
    with closing(_connect(path)) as db:
        if db.execute("PRAGMA journal_mode=WAL").fetchone()[0] != "wal":
            raise DomainError("WAL_REQUIRED")
        ddl = Path(__file__).with_name("schema.sql").read_text(encoding="utf-8")
        db.executescript("BEGIN IMMEDIATE;\n" + ddl)
        prepare_menu_visibility(db)
        db.execute(f"PRAGMA application_id={APPLICATION_ID}")
        db.execute(f"PRAGMA user_version={VERSION}")
        db.execute("INSERT INTO store VALUES (1,?,?,'test')", (store_id, uid()))
        db.executemany("INSERT INTO users(id,username,password_hash) VALUES (?,?,?)", users)
        db.execute("COMMIT")


@contextmanager
def connection(path: Path, *, write=False):
    with closing(_connect(path)) as db:
        if db.execute("PRAGMA application_id").fetchone()[0] != APPLICATION_ID:
            raise DomainError("DATABASE_WRONG_APPLICATION")
        if db.execute("PRAGMA user_version").fetchone()[0] != VERSION:
            raise DomainError("DATABASE_VERSION_MISMATCH")
        if db.execute("PRAGMA journal_mode").fetchone()[0] != "wal":
            raise DomainError("WAL_REQUIRED")
        if not write:
            db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        if not db.execute("SELECT 1 FROM store WHERE environment='test'").fetchone():
            raise DomainError("TEST_ONLY")
        yield db
        db.execute("COMMIT")
        # closing() rolls back on errors, including failures at COMMIT.

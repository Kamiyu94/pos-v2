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


def prepare_cash_exchanges(db):
    # Drawer denomination changes are local custody records, not ERP movements.
    db.execute("""CREATE TABLE IF NOT EXISTS cash_exchanges (
        seq INTEGER PRIMARY KEY, command_id TEXT NOT NULL UNIQUE, request_hash TEXT NOT NULL,
        shift_id TEXT NOT NULL REFERENCES shifts(id), details TEXT NOT NULL CHECK(json_valid(details))
    ) STRICT""")
    db.execute("CREATE INDEX IF NOT EXISTS drawer_history ON cash_exchanges(shift_id,seq)")


def prepare_menu_visibility(db):
    # Existing add-on versions remain available for previously collected offline orders.
    if not any(c["name"] == "sku_ids" for c in db.execute("PRAGMA table_info(addons)")):
        db.execute(
            "ALTER TABLE addons ADD COLUMN sku_ids TEXT CHECK(sku_ids IS NULL OR json_valid(sku_ids))"
        )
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

    db.execute("""CREATE TABLE IF NOT EXISTS menu_orders (
        seq INTEGER PRIMARY KEY, actor_id TEXT NOT NULL REFERENCES users(id),
        changed_at TEXT NOT NULL, layout TEXT CHECK(layout IS NULL OR json_valid(layout))
    ) STRICT""")
    prepare_ingredient_policies(db)


def prepare_ingredient_policies(db):
    # Store-approved ingredients only. A ledger upgraded from an earlier TEST build starts empty.
    db.execute("""CREATE TABLE IF NOT EXISTS ingredient_policies (
        seq INTEGER PRIMARY KEY, actor_id TEXT NOT NULL REFERENCES users(id),
        changed_at TEXT NOT NULL, allowed TEXT NOT NULL CHECK(json_valid(allowed)),
        origin TEXT NOT NULL DEFAULT 'owner'
    ) STRICT""")
    if not any(c["name"] == "origin" for c in db.execute("PRAGMA table_info(ingredient_policies)")):
        db.execute(
            "ALTER TABLE ingredient_policies ADD COLUMN origin TEXT NOT NULL DEFAULT 'owner'"
        )

    db.execute("""CREATE TABLE IF NOT EXISTS ingredient_payment_policies (
        command_id TEXT PRIMARY KEY REFERENCES commands(command_id) DEFERRABLE INITIALLY DEFERRED,
        policy_seq INTEGER NOT NULL REFERENCES ingredient_policies(seq),
        inferred INTEGER NOT NULL CHECK(inferred IN (0,1))
    ) STRICT""")
    columns = {c["name"] for c in db.execute("PRAGMA table_info(ingredient_payment_policies)")}
    if "client_policy_seq" not in columns:
        db.execute(
            "ALTER TABLE ingredient_payment_policies ADD COLUMN client_policy_seq INTEGER REFERENCES ingredient_policies(seq)"
        )
        # Before this migration every explicit version had to equal the effective version.
        db.execute(
            "UPDATE ingredient_payment_policies SET client_policy_seq=policy_seq WHERE inferred=0"
        )
    if "price_reviewed" not in columns:
        db.execute(
            "ALTER TABLE ingredient_payment_policies ADD COLUMN price_reviewed INTEGER NOT NULL DEFAULT 0 CHECK(price_reviewed IN (0,1))"
        )
    if not db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='menu_cutovers'"
    ).fetchone():
        db.execute("""CREATE TABLE menu_cutovers (
            effective_at TEXT PRIMARY KEY, actor_id TEXT NOT NULL REFERENCES users(id)
        ) STRICT""")
        # On upgrade replay gaps since the last grant as well as future cutovers.
        # The store has a single owner and only that account can import menus.
        latest = db.execute(
            "SELECT changed_at FROM ingredient_policies ORDER BY seq DESC LIMIT 1"
        ).fetchone()
        since = latest[0] if latest else now()
        for row in db.execute("""SELECT json_extract(p.value,'$.effective_at') AS starts,
            json_extract(m.receipt,'$.imported_at') AS imported, u.id
            FROM menu_imports m, json_each(m.document,'$.data.products') p, users u
            WHERE u.username='owner'"""):
            starts = (
                datetime.fromisoformat(row["starts"])
                .astimezone(UTC)
                .isoformat(timespec="microseconds")
            )
            for at in (row["imported"], starts):
                if at > since and at >= row["imported"]:
                    db.execute("INSERT OR IGNORE INTO menu_cutovers VALUES (?,?)", (at, row["id"]))


def initialize(path: Path, store_id: str, owner_password: str, worker_password: str):
    from . import transfers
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
        prepare_cash_exchanges(db)
        transfers.prepare(db)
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

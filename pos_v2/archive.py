"""One immutable ERP ZIP per closed shift. Historical downloads never rebuild sales."""

from datetime import datetime
from hashlib import sha256
from pathlib import Path

from . import auth
from .contracts import DomainError, canonical, parse_json
from .db import connection, now
from .exchange import validate_package, verify_receipt
from .shifts import Shift


def prepare(db):
    # Additive tables also work with an existing Phase 2 TEST ledger.
    db.execute("""CREATE TABLE IF NOT EXISTS cleared_menu_imports (
        reset_revision INTEGER NOT NULL, cleared_at TEXT NOT NULL,
        cleared_by TEXT NOT NULL REFERENCES users(id),
        version INTEGER NOT NULL, batch_id TEXT NOT NULL,
        document TEXT NOT NULL CHECK(json_valid(document)),
        receipt TEXT NOT NULL CHECK(json_valid(receipt)),
        PRIMARY KEY(reset_revision, version)
    ) STRICT""")
    db.execute("""CREATE TABLE IF NOT EXISTS closing_exports (
        shift_id TEXT PRIMARY KEY REFERENCES shifts(id), batch_id TEXT NOT NULL UNIQUE,
        checksum TEXT NOT NULL, content BLOB NOT NULL, downloaded_at TEXT NOT NULL
    ) STRICT""")
    db.execute("""CREATE TABLE IF NOT EXISTS signed_receipts (
        checksum TEXT PRIMARY KEY, batch_id TEXT NOT NULL REFERENCES closing_exports(batch_id),
        content TEXT NOT NULL, received_at TEXT NOT NULL
    ) STRICT""")


def owner(db, token):
    actor = auth.current(db, token)
    if actor["username"] != "owner":
        raise DomainError("OWNER_REQUIRED")
    return actor


def closed_shifts(db, day=None):
    rows = db.execute(
        """SELECT s.id,s.business_date,s.first_seq,s.last_seq,s.retained,e.body_json,
        (SELECT content FROM signed_receipts WHERE batch_id=x.batch_id ORDER BY rowid DESC LIMIT 1) receipt
        FROM shifts s JOIN events e ON s.last_seq=e.event_seq
        LEFT JOIN closing_exports x ON x.shift_id=s.id WHERE (? IS NULL OR s.business_date=?) ORDER BY s.last_seq DESC""",
        (day, day),
    )
    result = []
    for row in rows:
        closing = parse_json(row["body_json"])["payload"]
        receipt = parse_json(row["receipt"]) if row["receipt"] else {}
        result.append(
            {
                **{k: row[k] for k in ("id", "business_date", "first_seq", "last_seq")},
                **{
                    k: closing[k]
                    for k in (
                        "status",
                        "opening_minor",
                        "expected_minor",
                        "actual_minor",
                        "difference_minor",
                        "retained_minor",
                        "withdrawn_minor",
                    )
                },
                "bank_reconciliation": closing.get("bank_reconciliation"),
                "difference_reason": next(
                    (e["reason"] for e in closing["exceptions"] if e["kind"] == "cash_difference"),
                    None,
                ),
                "denominations": closing["count"]["denominations"],
                "retained": parse_json(row["retained"]),
                "financial_state": receipt.get("financial_state"),
                "inventory_state": receipt.get("inventory_state"),
            }
        )
    return result


def report(path: Path, token):
    with connection(path) as db:
        owner(db, token)
        summaries = closed_shifts(db)
        for row in summaries:
            stats = db.execute(
                """SELECT count(*) FILTER (WHERE event_type='payment_confirmed'),
                sum(json_extract(body_json,'$.effects.revenue_delta_minor')),
                sum(json_extract(body_json,'$.effects.cash_delta_minor')),
                sum(json_extract(body_json,'$.effects.bank_delta_minor')),
                sum(CASE WHEN event_type='refund_delivered' THEN json_extract(body_json,'$.payload.movement.amount_minor') ELSE 0 END)
                FROM events WHERE event_seq BETWEEN ? AND ?""",
                (row["first_seq"], row["last_seq"]),
            ).fetchone()
            row.update(zip(("sales", "revenue", "cash", "bank", "refund"), stats, strict=True))
        return summaries


def download(path, token, shift_id):
    with connection(path) as db:
        owner(db, token)
        row = db.execute("SELECT * FROM closing_exports WHERE shift_id=?", (shift_id,)).fetchone()
    if not row:
        # Build outside a writer transaction. A concurrent winner is reused below.
        raw = Shift(path, token, None, shift_id).export()
        batch = validate_package(raw)["manifest"]["export_batch_id"]
        with connection(path, write=True) as db:
            owner(db, token)
            db.execute(
                """INSERT INTO closing_exports VALUES (?,?,?,?,?)
                        ON CONFLICT(shift_id) DO NOTHING""",
                (shift_id, batch, sha256(raw).hexdigest(), raw, now()),
            )
            row = db.execute(
                "SELECT * FROM closing_exports WHERE shift_id=?", (shift_id,)
            ).fetchone()
    if sha256(row["content"]).hexdigest() != row["checksum"]:
        raise DomainError("EXPORT_CHECKSUM_INVALID")
    return row["content"]


def import_receipt(path, token, raw, trust):
    with connection(path) as db:
        owner(db, token)
        if trust is None:
            raise DomainError("ERP_KEY_NOT_CONFIGURED")
        receipt = parse_json(raw)
        if not isinstance(receipt, dict) or not isinstance(receipt.get("export_batch_id"), str):
            raise DomainError("INVALID_INPUT")
        batch = receipt["export_batch_id"]
        row = db.execute("SELECT * FROM closing_exports WHERE batch_id=?", (batch,)).fetchone()
        if not row:
            raise DomainError("EXPORT_NOT_FOUND")
    pack = validate_package(row["content"])
    public, key_id, instance = trust
    result = verify_receipt(receipt, public, pack, key_id, instance)
    body = canonical(receipt)
    with connection(path, write=True) as db:
        owner(db, token)
        prior = db.execute(
            "SELECT content FROM signed_receipts WHERE batch_id=? ORDER BY rowid DESC LIMIT 1",
            (batch,),
        ).fetchone()
        if prior:
            last = parse_json(prior["content"])
            if datetime.fromisoformat(receipt["committed_at"]) < datetime.fromisoformat(
                last["committed_at"]
            ) or any(
                last[field] == "posted" and receipt[field] == "pending"
                for field in ("financial_state", "inventory_state")
            ):
                raise DomainError("RECEIPT_OUTDATED")
        db.execute(
            "INSERT OR IGNORE INTO signed_receipts VALUES (?,?,?,?)",
            (sha256(body).hexdigest(), batch, body.decode(), now()),
        )
    return result

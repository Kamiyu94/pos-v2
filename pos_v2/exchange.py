"""Bounded exchange validation and an isolated source inbox, not ERP posting."""

import base64
from contextlib import closing
from hashlib import sha256
import io
import sqlite3
import stat
import zipfile

from cryptography.exceptions import InvalidSignature

from .contracts import Contracts, DomainError, canonical, event_digest, parse_json


FILES = {"manifest.json", "data.json", "orders.csv", "order_items.csv",
         "payments_refunds.csv", "cash_and_closings.csv", "reconciliation.json", "README.txt"}
MONEY_EFFECTS = ("revenue_delta_minor", "cash_delta_minor", "bank_delta_minor",
                 "refund_payable_delta_minor")
STATUS_EVENTS = {"catalog_published", "campaign_published", "campaign_stopped",
                 "availability_changed", "day_opened", "shift_opened", "shift_closed",
                 "kitchen_received", "item_started", "item_paused", "item_completed",
                 "item_reopened", "drink_ready", "drink_reopened", "order_handed_over",
                 "handover_reopened", "remedy_created", "remedy_completed", "cash_counted",
                 "closing_recorded", "closing_corrected", "offline_reconciled", "bank_reconciled"}


def check_basic_effects(event):
    """Cross-field checks supported by the foundation; posting needs source context."""
    kind, p, actual = event["event_type"], event["payload"], event["effects"]
    expected = {field: 0 for field in MONEY_EFFECTS}
    if kind in STATUS_EVENTS or kind == "refund_uncertain":
        pass
    elif kind == "order_placed":
        order = p["order"]
        active = [line for line in order["items"] if not line["cancelled"]]
        gross = discount = 0
        for line in active:
            modifiers = sum(x["count"] * x["unit_price_minor"] for x in line["addons"])
            if line["due_minor"] != line["base_minor"] + modifiers - line["discount_minor"]:
                raise DomainError("ORDER_TOTAL_MISMATCH")
            gross += line["base_minor"] + modifiers
            discount += line["discount_minor"]
        if (order["gross_minor"], order["discount_minor"], order["due_minor"]) != (
                gross, discount, gross - discount):
            raise DomainError("ORDER_TOTAL_MISMATCH")
        expected["revenue_delta_minor"] = order["due_minor"]
    elif kind == "payment_confirmed":
        movement = p["movement"]
        if movement["direction"] != "in" or movement["account"] not in ("cash", "bank"):
            raise DomainError("PAYMENT_INVALID")
        if movement["account"] == "cash":
            if p["tendered_minor"] is None or p["change_minor"] is None or (
                    p["tendered_minor"] - p["change_minor"] != movement["amount_minor"]):
                raise DomainError("CASH_CHANGE_MISMATCH")
        elif p["bank_observed_at"] is None:
            raise DomainError("BANK_CONFIRMATION_MISSING")
        expected[movement["account"] + "_delta_minor"] = movement["amount_minor"]
    elif kind == "refund_approved":
        calc = p["calculation"]
        refund = calc["confirmed_receipts_minor"] - calc["delivered_refunds_minor"] - (
            calc["reserved_refunds_minor"]) - calc["remaining_due_minor"]
        if calc["reserved_refunds_minor"] or refund != calc["refund_minor"] or (
                refund <= 0 or calc["extra_due_minor"]):
            raise DomainError("REFUND_CALCULATION_MISMATCH")
        expected["revenue_delta_minor"] = calc["remaining_due_minor"] - calc["prior_due_minor"]
        expected["refund_payable_delta_minor"] = refund
    elif kind == "refund_delivered":
        movement = p["movement"]
        if movement["account"] != "cash" or movement["direction"] != "out":
            raise DomainError("REFUND_MUST_BE_CASH")
        expected["cash_delta_minor"] = -movement["amount_minor"]
        expected["refund_payable_delta_minor"] = -movement["amount_minor"]
    else:
        return False  # Deliberately left pending for the full ERP domain adapter.
    if any(actual[field] != expected[field] for field in MONEY_EFFECTS):
        raise DomainError("EVENT_EFFECT_MISMATCH")
    return True


def validate_package(raw, contracts=None):
    contracts = contracts or Contracts()
    if not isinstance(raw, bytes) or len(raw) > 32 * 1024 * 1024:
        raise DomainError("PACKAGE_TOO_LARGE")
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            entries = archive.infolist()
            if len(entries) != 8 or {x.filename for x in entries} != FILES:
                raise DomainError("PACKAGE_FILE_SET_INVALID")
            if sum(x.file_size for x in entries) > 64 * 1024 * 1024:
                raise DomainError("PACKAGE_EXPANSION_TOO_LARGE")
            for entry in entries:
                mode = entry.external_attr >> 16
                if (entry.flag_bits & 1 or stat.S_ISLNK(mode) or
                        entry.file_size > 64 * 1024 * 1024 or
                        entry.file_size > max(1, entry.compress_size) * 100):
                    raise DomainError("PACKAGE_ENTRY_INVALID")
            files = {entry.filename: archive.read(entry) for entry in entries}
    except (zipfile.BadZipFile, RuntimeError, EOFError, NotImplementedError) as exc:
        raise DomainError("PACKAGE_INVALID") from exc
    manifest = contracts.validate("manifest", parse_json(files["manifest.json"]))
    data = contracts.validate("data", parse_json(files["data.json"]))
    recorded = manifest["files"]
    if len(recorded) != 7 or {f["path"] for f in recorded} != FILES - {"manifest.json"}:
        raise DomainError("MANIFEST_FILE_SET_INVALID")
    for entry in recorded:
        content = files[entry["path"]]
        if entry["bytes"] != len(content) or entry["sha256"] != sha256(content).hexdigest():
            raise DomainError("FILE_HASH_MISMATCH")
    start, end = manifest["sequence_from_exclusive"], manifest["sequence_to_inclusive"]
    events = data["events"]
    if end < start or end - start != len(events) or any(
            ev["event_seq"] != start + i for i, ev in enumerate(events, 1)):
        raise DomainError("EVENT_SEQUENCE_GAP")
    if len({ev["event_id"] for ev in events}) != len(events):
        raise DomainError("EVENT_ID_DUPLICATE")
    basic_checked = []
    for event in events:
        if any(event[field] != manifest[field] for field in (
                "source_system", "source_instance_id", "store_id", "environment")):
            raise DomainError("SOURCE_MISMATCH")
        if event_digest(event) != event["body_sha256"]:
            raise DomainError("EVENT_HASH_MISMATCH")
        if check_basic_effects(event):
            basic_checked.append(event["event_id"])
    if next(f["rows"] for f in recorded if f["path"] == "data.json") != len(events):
        raise DomainError("EVENT_COUNT_MISMATCH")
    return {"manifest": manifest, "data": data, "files": files,
            "manifest_sha256": sha256(files["manifest.json"]).hexdigest(),
            "basic_semantics_checked_ids": basic_checked}


class SourceInbox:
    """Test/prototype source receipt ledger. Does not modify the existing ERP."""
    APPLICATION_ID = 0x5044494E

    def __init__(self, path, *, environment="test", contracts=None):
        from pathlib import Path
        self.path = Path(path)
        self.environment, self.contracts = environment, contracts or Contracts()
        if environment not in {"test", "production"}:
            raise DomainError("ENVIRONMENT_INVALID")
        if self.path.exists():
            with closing(sqlite3.connect(self.path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
                app = db.execute("PRAGMA application_id").fetchone()[0]
                tables = db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
                if app != self.APPLICATION_ID and (app != 0 or tables):
                    raise DomainError("DATABASE_WRONG_APPLICATION")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as db:
            db.execute(f"PRAGMA application_id={self.APPLICATION_ID}")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS inbox_settings(singleton INTEGER PRIMARY KEY CHECK(singleton=1),
                    environment TEXT NOT NULL CHECK(environment IN ('test','production')));
                CREATE TABLE IF NOT EXISTS sources(instance TEXT PRIMARY KEY,store TEXT NOT NULL,
                    environment TEXT NOT NULL,through_seq INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS batches(id TEXT PRIMARY KEY,source TEXT NOT NULL,
                    manifest_hash TEXT NOT NULL,result TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS received(source TEXT NOT NULL,id TEXT NOT NULL,
                    seq INTEGER NOT NULL,body_hash TEXT NOT NULL,body TEXT NOT NULL,
                    finance_state TEXT NOT NULL,inventory_state TEXT NOT NULL,
                    PRIMARY KEY(source,id),UNIQUE(source,seq));
            """)
            setting = db.execute("SELECT environment FROM inbox_settings WHERE singleton=1").fetchone()
            if setting and setting[0] != self.environment:
                raise DomainError("INBOX_ENVIRONMENT_MISMATCH")
            db.execute("INSERT OR IGNORE INTO inbox_settings VALUES (1,?)", (self.environment,))

    def _connect(self):
        db = sqlite3.connect(self.path, isolation_level=None, timeout=5)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA synchronous=FULL")
        return db

    def receive(self, raw):
        pack = validate_package(raw, self.contracts)
        m, events = pack["manifest"], pack["data"]["events"]
        if m["environment"] != self.environment:
            raise DomainError("ENVIRONMENT_MISMATCH")
        if m["package_type"] == "provisional":
            raise DomainError("PROVISIONAL_PREVIEW_ONLY")
        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                batch = db.execute("SELECT * FROM batches WHERE id=?", (m["export_batch_id"],)).fetchone()
                if batch:
                    if batch["manifest_hash"] != pack["manifest_sha256"] or batch["source"] != m["source_instance_id"]:
                        raise DomainError("BATCH_CONTENT_CONFLICT")
                    db.execute("COMMIT")
                    return parse_json(batch["result"])
                source = db.execute("SELECT * FROM sources WHERE instance=?", (m["source_instance_id"],)).fetchone()
                if source and (source["store"], source["environment"]) != (m["store_id"], m["environment"]):
                    raise DomainError("SOURCE_MISMATCH")
                through = source["through_seq"] if source else 0
                if m["sequence_from_exclusive"] > through:
                    raise DomainError("SOURCE_SEQUENCE_GAP")
                created = duplicate = 0
                for event in events:
                    prior = db.execute("SELECT * FROM received WHERE source=? AND id=?",
                                       (m["source_instance_id"], event["event_id"])).fetchone()
                    if prior:
                        if prior["body_hash"] != event["body_sha256"] or prior["seq"] != event["event_seq"]:
                            raise DomainError("EVENT_CONTENT_CONFLICT")
                        duplicate += 1
                    else:
                        if event["event_seq"] != through + 1:
                            raise DomainError("SOURCE_SEQUENCE_GAP")
                        db.execute("INSERT INTO received VALUES (?,?,?,?,?,'pending','pending')",
                                   (m["source_instance_id"], event["event_id"], event["event_seq"],
                                    event["body_sha256"], canonical(event).decode()))
                        created += 1
                        through += 1
                result = {"export_batch_id": m["export_batch_id"], "created": created,
                          "duplicate": duplicate, "received_through_seq": through,
                          "financial_state": "pending", "inventory_state": "pending"}
                db.execute("INSERT INTO sources VALUES (?,?,?,?) ON CONFLICT(instance) "
                           "DO UPDATE SET through_seq=excluded.through_seq",
                           (m["source_instance_id"], m["store_id"], m["environment"], through))
                db.execute("INSERT INTO batches VALUES (?,?,?,?)",
                           (m["export_batch_id"], m["source_instance_id"],
                            pack["manifest_sha256"], canonical(result).decode()))
                db.execute("COMMIT")
                return result
            except BaseException:
                if db.in_transaction:
                    db.execute("ROLLBACK")
                raise


def sign_receipt(receipt, private_key):
    unsigned = {k: v for k, v in receipt.items() if k != "signature_base64"}
    return {**unsigned, "signature_base64": base64.b64encode(private_key.sign(canonical(unsigned))).decode("ascii")}


def verify_receipt(receipt, public_key, pack, expected_key_id, expected_erp_instance):
    Contracts().validate("receipt", receipt)
    manifest = pack["manifest"]
    if (receipt["signature_key_id"] != expected_key_id or
            receipt["erp_instance_id"] != expected_erp_instance or
            receipt["source_instance_id"] != manifest["source_instance_id"] or
            receipt["export_batch_id"] != manifest["export_batch_id"] or
            receipt["package_manifest_sha256"] != pack["manifest_sha256"]):
        raise DomainError("RECEIPT_IDENTITY_MISMATCH")
    try:
        signature = base64.b64decode(receipt["signature_base64"], validate=True)
        public_key.verify(signature, canonical({k: v for k, v in receipt.items() if k != "signature_base64"}))
    except (InvalidSignature, ValueError) as exc:
        raise DomainError("RECEIPT_SIGNATURE_INVALID") from exc
    expected = {(ev["event_id"], ev["event_seq"]) for ev in pack["data"]["events"]}
    actual = [(r["event_id"], r["event_seq"]) for r in receipt["results"]]
    if len(actual) != len(set(actual)) or set(actual) != expected:
        raise DomainError("RECEIPT_EVENT_SET_MISMATCH")
    for status, count in (("created", "created_count"), ("duplicate", "duplicate_count"), ("pending", "pending_count")):
        if sum(row["status"] == status for row in receipt["results"]) != receipt[count]:
            raise DomainError("RECEIPT_COUNT_MISMATCH")
    for field in ("financial_state", "inventory_state"):
        states = {row[field] for row in receipt["results"]}
        expected_state = "pending" if "pending" in states else (
            "posted" if "posted" in states else "not_applicable")
        if receipt[field] != expected_state:
            raise DomainError("RECEIPT_STATE_MISMATCH")
    if receipt["received_through_seq"] < manifest["sequence_to_inclusive"]:
        raise DomainError("RECEIPT_SEQUENCE_GAP")
    return {"source_received": True, "financial_state": receipt["financial_state"],
            "inventory_state": receipt["inventory_state"]}

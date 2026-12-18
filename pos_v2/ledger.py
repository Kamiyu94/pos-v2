"""Internal events only. No client endpoint can submit an arbitrary ledger entry."""

from functools import cache
from sqlite3 import Connection
from uuid import UUID

from .contracts import Contracts, DomainError, canonical, digest, event_digest, parse_json
from .db import now
from .exchange import check_basic_effects


@cache
def contracts():
    return Contracts()


def read_events(db: Connection, start=0, end=None) -> list[dict]:
    rows = db.execute(
        "SELECT body_json FROM events WHERE event_seq>? AND (? IS NULL OR event_seq<=?) "
        "ORDER BY event_seq",
        (start, end, end),
    )
    return [parse_json(row[0]) for row in rows]


def append(db: Connection, command_id: str, entries: list[dict], *, request=None) -> list[dict]:
    """Append an atomic command group inside connection(write=True).

    Callers supply stable business fields (including event_id), never the server sequence.
    A replay returns the original rows. A changed payload under an existing key fails.
    """
    if not db.in_transaction:
        raise RuntimeError("transaction required")
    try:
        valid = isinstance(command_id, str) and str(UUID(command_id)) == command_id
    except ValueError:
        valid = False
    if not valid or not entries:
        raise DomainError("COMMAND_INVALID")
    if any({"event_seq", "body_sha256"} & e.keys() for e in entries):
        raise DomainError("SERVER_FIELDS_FORBIDDEN")
    request_hash = digest(entries if request is None else request)
    prior = db.execute("SELECT * FROM commands WHERE command_id=?", (command_id,)).fetchone()
    if prior:
        if request_hash != prior["request_hash"]:
            raise DomainError("IDEMPOTENCY_CONFLICT")
        return read_events(db, prior["first_seq"] - 1, prior["last_seq"])

    source = db.execute("SELECT id,source_instance_id,environment FROM store").fetchone()
    head = db.execute("SELECT coalesce(max(event_seq),0) FROM events").fetchone()[0]
    prepared = []
    for seq, entry in enumerate(entries, head + 1):
        event = dict(entry, event_seq=seq, body_sha256=event_digest(entry))
        contracts().validate("event", event)
        if (event["store_id"], event["source_instance_id"], event["environment"]) != tuple(source):
            raise DomainError("SOURCE_MISMATCH")
        if event["event_type"] == "meal_maintenance_settled":
            raise DomainError("ERP_MEAL_MAINTENANCE_CONTRACT_REQUIRED")
        check_basic_effects(event)
        prepared.append(event)

    # A failed insert must undo the entire group even if a caller handles the exception.
    db.execute("SAVEPOINT append_group")
    try:
        db.execute(
            "INSERT INTO commands VALUES (?,?,?,?,?)",
            (command_id, request_hash, head + 1, head + len(prepared), now()),
        )
        db.executemany(
            "INSERT INTO events(event_seq,command_id,body_json) VALUES (?,?,?)",
            [(e["event_seq"], command_id, canonical(e).decode()) for e in prepared],
        )
    except Exception:
        db.execute("ROLLBACK TO append_group")
        raise
    finally:
        db.execute("RELEASE append_group")
    return prepared

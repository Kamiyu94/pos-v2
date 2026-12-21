"""Durable kitchen tickets before a transfer becomes a sale.

The ERP accepts only paid orders, including for exception closings. Never omit,
renumber or reverse published ledger events to represent an unpaid cancellation.
"""

from .contracts import DomainError, canonical, digest, event_digest, parse_json
from .exchange import check_basic_effects
from .ledger import append, contracts, read_events


def prepare(db):
    db.execute("""CREATE TABLE IF NOT EXISTS transfer_tickets (
        seq INTEGER PRIMARY KEY, shift_id TEXT NOT NULL REFERENCES shifts(id),
        order_id TEXT NOT NULL, command_id TEXT NOT NULL UNIQUE,
        request TEXT NOT NULL CHECK(json_valid(request)),
        entries TEXT NOT NULL CHECK(json_valid(entries)),
        grants TEXT CHECK(json_valid(grants))
    ) STRICT""")
    db.execute("CREATE INDEX IF NOT EXISTS ticket_shift ON transfer_tickets(shift_id,seq)")
    db.execute("CREATE INDEX IF NOT EXISTS ticket_order ON transfer_tickets(order_id,seq)")
    for operation in ("UPDATE", "DELETE"):
        db.execute(f"""CREATE TRIGGER IF NOT EXISTS keep_transfer_{operation}
            BEFORE {operation} ON transfer_tickets BEGIN SELECT RAISE(ABORT,'APPEND_ONLY'); END""")


def replay(db, command_id, request):
    row = db.execute(
        "SELECT request,entries FROM transfer_tickets WHERE command_id=?", (command_id,)
    ).fetchone()
    if row is None:
        return None
    if digest(parse_json(row["request"])) != digest(request):
        raise DomainError("IDEMPOTENCY_CONFLICT")
    return parse_json(row["entries"])[-1]["payload"]


def staged(db, oid):
    return (
        db.execute(
            """SELECT 1 FROM transfer_tickets WHERE order_id=?
        AND NOT EXISTS(SELECT 1 FROM events WHERE entity_id=? AND event_type='order_placed') LIMIT 1""",
            (oid, oid),
        ).fetchone()
        is not None
    )


def history(db, shift):
    """Merge local-only preparation with the financial ledger for POS screens."""
    events = read_events(db, shift["first_seq"] - 1, shift["last_seq"])
    for row in db.execute(
        """SELECT entries FROM transfer_tickets t WHERE shift_id=?
        AND NOT EXISTS(SELECT 1 FROM events WHERE entity_id=t.order_id AND event_type='order_placed')
        ORDER BY t.seq""",
        (shift["id"],),
    ):
        # Local entries have no ERP sequence. The ledger high-water mark remains unchanged.
        events.extend(
            dict(e, event_seq=events[-1]["event_seq"], local_ticket=True)
            for e in parse_json(row[0])
        )
    return events


def hold(db, command_id, request, entries, grants):
    # Check the contract now, before sending food to the kitchen. Do not allocate an ERP sequence.
    for e in entries:
        if e["event_type"] != "transfer_voided":
            contracts().validate("event", dict(e, event_seq=1, body_sha256=event_digest(e)))
            check_basic_effects(e)
    first = entries[0]
    db.execute(
        """INSERT INTO transfer_tickets(shift_id,order_id,command_id,request,entries,grants)
        VALUES(?,?,?,?,?,?)""",
        (
            first["shift_id"],
            first["entity_id"],
            command_id,
            canonical(request).decode(),
            canonical(entries).decode(),
            canonical(grants).decode() if grants else None,
        ),
    )
    return entries[-1]["payload"]


def record_grant(db, command_id, grants):
    db.execute(
        """INSERT INTO ingredient_payment_policies
        (command_id,policy_seq,inferred,client_policy_seq,price_reviewed) VALUES (?,?,?,?,?)""",
        (command_id, *grants),
    )


def settle(db, oid):
    """Commit the unchanged ticket and preparation commands with the first actual receipt."""
    for row in db.execute("SELECT * FROM transfer_tickets WHERE order_id=? ORDER BY seq", (oid,)):
        entries = parse_json(row["entries"])
        if any(e["event_type"] == "transfer_voided" for e in entries):
            raise DomainError("BANK_ALREADY_RESOLVED")
        append(db, row["command_id"], entries, request=parse_json(row["request"]))
        if row["grants"]:
            record_grant(db, row["command_id"], parse_json(row["grants"]))

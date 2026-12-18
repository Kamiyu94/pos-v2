"""SSE invalidations carry no order data. Both reconnects and polling use the same snapshot."""

import asyncio
from uuid import UUID, uuid5

from fastapi.concurrency import run_in_threadpool
from fastapi.responses import StreamingResponse

from .auth import current, token_hash
from .catalog import catalog
from .contracts import DomainError
from .db import connection
from .ledger import read_events
from .orders import addons, project, unchecked
from .shifts import _approval, _balance


def terminal(db, actor):
    # One logical station per role on this store. A new browser never strands an open shift.
    source = db.execute("SELECT source_instance_id FROM store").fetchone()[0]
    return str(uuid5(UUID(source), actor["username"]))


def cursor(db):
    row = db.execute("""SELECT coalesce(max(event_seq),0),
        (SELECT coalesce(max(version),0) FROM menu_imports),
        (SELECT coalesce(max(seq),0) FROM addons),
        (SELECT count(*) FROM bank_checks), (SELECT count(*) FROM quarantined)
        FROM events""").fetchone()
    return "-".join(map(str, row))


def _view(row, owner, unverified, sauces):
    order = row["order"]
    lines = []
    for item in order["items"]:
        key = item["item_instance_id"]
        if not owner and item["route"] != "kitchen":
            continue
        line = {k: item[k] for k in ("name", "size", "note", "route")}
        line.update(
            id=key,
            status=row["items"][key],
            cancelled=key in row["cancelled"],
            addons=[{"name": a["name"], "count": a["count"]} for a in item["addons"]],
            sauces=[
                {"name": sauces.get((key, s["sauce_id"]), s["sauce_id"]), "level": s["level"]}
                for s in item["sauces"]
                if s["level"] != "normal"
            ],
        )
        if owner:
            line["due_minor"] = item["due_minor"]
        lines.append(line)
    result = {k: row[k] for k in ("id", "revision", "number", "at", "status")}
    result.update(
        lines=lines,
        remake_reason=row["remedy"]["reason"] if row["remedy"] else None,
        refund_pending=bool(row["refund"]),
    )
    if owner:
        payment = row["payment"]
        result.update(
            method=order["payment_method"],
            received_minor=order["received_minor"],
            refunded_minor=row["delivered"],
            bank_suffix=payment["bank_suffix"],
            needs_check=row["id"] in unverified,
            refund_id=row["refund"]["refund_id"] if row["refund"] else None,
            reserved_minor=row["refund"]["calculation"]["refund_minor"] if row["refund"] else 0,
        )
    return result


def state(path, token):
    with connection(path) as db:
        actor = current(db, token)
        owner = actor["username"] == "owner"
        menu = catalog(db)
        shift = db.execute("SELECT * FROM shifts WHERE last_seq IS NULL").fetchone()
        sold = {r[0] for r in db.execute("SELECT sku_id FROM availability WHERE unavailable=1")}
        variants = []
        for sku, p in menu.items():
            if not p["sellable"]:
                continue
            item = {
                "sku_id": sku,
                "name": p["product_name"],
                "size": p["name"],
                "route": p["route"],
                "sold_out": sku in sold,
            }
            if owner:
                item.update(
                    price_minor=p["price_minor"],
                    catalog_version_id=p["catalog_version_id"],
                    sauces=p["sauces"],
                )
            variants.append(item)
        result = {
            "actor": actor,
            "cursor": cursor(db),
            "menu": variants,
            "shift_id": shift["id"] if shift else None,
            "orders": [],
            "counted": False,
        }
        if owner:
            result["addons"] = list(addons(db).values())
            result["expires_at"] = db.execute(
                "SELECT expires_at FROM sessions WHERE token_hash=?", (token_hash(token),)
            ).fetchone()[0]
            last = db.execute(
                "SELECT id FROM shifts WHERE last_seq IS NOT NULL ORDER BY last_seq DESC LIMIT 1"
            ).fetchone()
            result["last_closed_id"] = last[0] if last else None
        if shift:
            sauces = {
                (i, s): name
                for i, s, name in db.execute(
                    "SELECT item_id,sauce_id,name FROM ordered_sauces WHERE shift_id=?",
                    (shift["id"],),
                )
            }
            history = read_events(db, shift["first_seq"] - 1)
            unverified = {e["entity_id"] for e in unchecked(db, history)} if owner else set()
            for row in project(history).values():
                visible = _view(row, owner, unverified, sauces)
                if owner or visible["lines"]:
                    result["orders"].append(visible)
            result["counted"] = any(e["event_type"] == "cash_counted" for e in history)
            if owner and result["counted"]:
                count, _, expected, delta = _balance(history)
                result["balance"] = {
                    "count": count,
                    "expected_minor": expected,
                    "difference_minor": delta,
                    "approved": bool(_approval(history, count)),
                }
        return result


def _head(path, token):
    with connection(path) as db:
        current(db, token)
        return cursor(db)


def stream(path, token, stopping=None):
    _head(path, token)  # Reject unauthenticated requests before sending response headers.

    async def changes():
        previous = None
        heartbeat = 0
        while stopping is None or not stopping.is_set():
            try:
                value = await run_in_threadpool(_head, path, token)
            except DomainError:
                yield "event: expired\ndata: {}\n\n"
                return
            # Always send the current head first, even with a Last-Event-ID. A lost
            # fetch after the last notification must not leave the client stale.
            if value != previous:
                yield f"retry: 1500\nid: {value}\ndata: {value}\n\n"
                previous = value
            elif heartbeat % 30 == 0:
                yield ": keepalive\n\n"
            heartbeat += 1
            await asyncio.sleep(0.4)

    return StreamingResponse(
        changes(), media_type="text/event-stream", headers={"X-Accel-Buffering": "no"}
    )

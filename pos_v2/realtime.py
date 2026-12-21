"""SSE invalidations carry no order data. Both reconnects and polling use the same snapshot."""

import asyncio
from contextlib import contextmanager
from threading import Lock
from time import monotonic, time
from uuid import UUID, uuid5

from fastapi.concurrency import run_in_threadpool
from fastapi.responses import StreamingResponse

from . import transfers
from .auth import current, token_hash
from .catalog import SaleMenus, catalog, hidden_skus, recipe_labels, settle_cutovers
from .contracts import DomainError, digest, parse_json
from .db import connection, now
from .menu_order import display_menu
from .orders import (
    addons,
    ingredient_options,
    ingredient_policy,
    preparation_status,
    prior_orders,
    project,
    refund_label,
    unchecked,
)
from .shifts import (
    _approval,
    _balance,
    bank_balance,
    business_day,
    drawer,
    exchanges,
    last_closing,
    opening_token,
)


class KitchenPresence:
    """Single-process heartbeat. Never infer liveness from a saved login or client clock."""

    def __init__(self):
        self.seen = {}
        self.lock = Lock()
        self.started = False

    def beat(self, db, token):
        if current(db, token)["username"] != "worker":
            raise DomainError("KITCHEN_REQUIRED")
        with self.lock:
            self.started = True
            stamp = monotonic()
            self.seen = {key: t for key, t in self.seen.items() if stamp - t < 12}
            self.seen[token_hash(token)] = stamp

    def status(self, db):
        with self.lock:
            stamp = monotonic()
            for key, t in self.seen.items():
                if (
                    stamp - t < 12
                    and db.execute(
                        "SELECT 1 FROM sessions WHERE token_hash=? AND expires_at>?",
                        (key, int(time())),
                    ).fetchone()
                ):
                    return "online"
            return "offline" if self.started else "unknown"


def terminal(db, actor):
    # One logical station per role on this store. A new browser never strands an open shift.
    source = db.execute("SELECT source_instance_id FROM store").fetchone()[0]
    return str(uuid5(UUID(source), actor["username"]))


def menu_revision(db):
    # The tablet rejects decreasing cursors. ERP versions can restart at 1 after a reset.
    return db.execute("""SELECT
        coalesce((SELECT max(reset_revision) FROM cleared_menu_imports),0) +
        coalesce((SELECT max(version) FROM menu_imports),0)""").fetchone()[0]


def menu_edits(db):
    return db.execute("""SELECT
        coalesce((SELECT max(seq) FROM menu_orders),0) +
        coalesce((SELECT max(seq) FROM menu_changes),0) +
        coalesce((SELECT max(seq) FROM ingredient_policies),0)""").fetchone()[0]


def menu_token(db, menu):
    # Also catch scheduled price changes without invalidating selections on unrelated orders.
    seq = menu_edits(db)
    active = sorted((sku, p["catalog_version_id"]) for sku, p in menu.items() if p["sellable"])
    return digest([menu_revision(db), seq, [list(pair) for pair in active]])


def cursor(db):
    row = db.execute(
        """SELECT coalesce(max(event_seq),0), ?,
        (SELECT coalesce(max(seq),0) FROM addons),
        (SELECT coalesce(max(seq),0) FROM transfer_tickets) + (SELECT count(*) FROM bank_checks) + (SELECT count(*) FROM cash_exchanges), (SELECT count(*) FROM quarantined)
        FROM events""",
        (menu_revision(db) + menu_edits(db),),
    ).fetchone()
    return "-".join(map(str, row))


def _view(row, owner, unverified, sauces, menus, *, record):
    full = owner or record
    order = row["order"]
    lines = []
    for position, item in enumerate(order["items"], 1):
        key = item["item_instance_id"]
        selected = key in row["remake_items"]
        if not full and (item["route"] != "kitchen" or (row["remake_items"] and not selected)):
            continue
        line = {k: item[k] for k in ("name", "size", "note", "route")}
        line.update(
            id=key,
            position=position,
            remake=selected,
            status=row["items"][key],
            cancelled=key in row["cancelled"],
            ingredients=item.get("ingredient_changes", []),
            addons=[{"name": a["name"], "count": a["count"]} for a in item["addons"]],
            sauces=[
                {"name": sauces.get((key, s["sauce_id"]), s["sauce_id"]), "level": s["level"]}
                for s in item["sauces"]
                if s["level"] != "normal"
            ],
        )
        if not record and item["route"] == "kitchen" and not line["cancelled"]:
            line["recipe"] = recipe_labels(menus.resolve(item, row["at"])[2])
        if full:
            line["due_minor"] = item["due_minor"]
        lines.append(line)
    result = {k: row[k] for k in ("id", "revision", "number", "at", "status")}
    result.update(
        lines=lines,
        remake_number=len(row["remakes"]),
        remake=row["remakes"][-1] if row["remake_items"] else None,
        remake_reason=row["remedy"]["reason"] if row["remedy"] else None,
        refund_pending=bool(row["refund"]),
    )
    if row.get("resolution"):
        result["transfer_action"] = row["resolution"]["action"]
    if not full and order["payment_method"] == "bank":
        result["needs_check"] = row["id"] in unverified
    if not full and row["status"] not in ("handed", "cancelled", "ready"):
        states = {line["status"] for line in lines if not line["cancelled"]}
        if states:
            stage = preparation_status(states)
            result["status"] = "kitchen_ready" if stage == "ready" else stage
    if record:
        result["remakes"] = row["remakes"]
    if owner:
        result["kitchen_ready_seq"] = row["kitchen_ready_seq"]
        result["kitchen_ready_id"] = row.get("kitchen_ready_id")
        if row.get("resolution"):
            result["resolution"] = row["resolution"]
        result["can_resolve"] = bool(row.get("local_ticket") and not row.get("resolution"))
    if full:
        result.update(
            method=order["payment_method"],
            due_minor=order["due_minor"],
            received_minor=order["received_minor"],
            refunded_minor=row["delivered"],
            needs_check=row["id"] in unverified,
            reserved_minor=row["refund"]["calculation"]["refund_minor"] if row["refund"] else 0,
        )
    if owner:
        result.update(
            bank_suffix=row.get("payment", {}).get("bank_suffix"),
            refund_id=row["refund"]["refund_id"] if row["refund"] else None,
        )
    return result


def _shift_orders(db, shift_id, history, owner, *, record=False):
    sauces = {
        (i, s): name
        for i, s, name in db.execute(
            "SELECT item_id,sauce_id,name FROM ordered_sauces WHERE shift_id=?", (shift_id,)
        )
    }
    unverified = {e["entity_id"] for e in unchecked(db, history)}
    orders = []
    menus = SaleMenus(db) if not record else None
    for row in project(history).values():
        visible = _view(row, owner, unverified, sauces, menus, record=record)
        if owner or visible["lines"]:
            orders.append(visible)
    return sorted(orders, key=lambda row: int(row["number"]))


def today():
    return business_day(now())


def shift_number(db, sid):
    return db.execute(
        """SELECT count(*) FROM shifts s JOIN shifts target
           ON s.business_date=target.business_date AND s.first_seq<=target.first_seq
           WHERE target.id=?""",
        (sid,),
    ).fetchone()[0]


def _cross_refunds(db, events, owner):
    sales = prior_orders(db, events)
    deliveries = {
        e["payload"]["refund_id"]: e["occurred_at"]
        for e in events
        if e["event_type"] == "refund_delivered"
    }
    for e in events:
        if e["event_type"] != "refund_approved" or not e["original_event_id"]:
            continue
        row = sales[e["entity_id"]]
        p = e["payload"]
        calc = p["calculation"]
        entry = {
            "original_day": e["original_sale_business_date"],
            "original_number": shift_number(db, row["original_shift_id"]),
            "number": row["number"],
            "order_id": row["id"],
            "amount_minor": calc["refund_minor"],
            "at": e["occurred_at"],
            "delivered_at": deliveries.get(p["refund_id"]),
            "items": [
                refund_label(i)
                for i in row["order"]["items"]
                if i["item_instance_id"] in p["item_ids"]
            ],
        }
        if owner:
            entry.update(reason=calc["decision_note"], refund_id=p["refund_id"])
        yield entry


def _later_refunds(db, shift, orders, owner):
    # Attach a reference to subsequent returns, never change amounts at the old cutoff.
    refunds = {}
    for (body,) in db.execute(
        """SELECT r.body_json FROM events sale JOIN events r ON r.entity_id=sale.entity_id
           WHERE sale.event_seq BETWEEN ? AND ? AND sale.event_type='order_placed'
           AND r.event_seq>? AND r.event_type IN ('refund_approved','refund_delivered')
           ORDER BY r.event_seq""",
        (shift["first_seq"], shift["last_seq"], shift["last_seq"]),
    ):
        event = parse_json(body)
        p = event["payload"]
        order = orders[event["entity_id"]]
        if owner:
            order["refund_revision"] = event["entity_revision"]
        if event["event_type"] == "refund_approved":
            entry = {
                "day": event["business_date"],
                "shift": shift_number(db, event["shift_id"]),
                "amount_minor": p["calculation"]["refund_minor"],
                "item_ids": p["item_ids"],
                "at": event["occurred_at"],
                "delivered_at": None,
            }
            if owner:
                entry["reason"] = p["calculation"]["decision_note"]
            order.setdefault("later_refunds", []).append(entry)
            refunds[p["refund_id"]] = entry
        else:
            refunds[p["refund_id"]]["delivered_at"] = event["occurred_at"]


def _record_shift(db, shift, number, owner, cashier):
    events = transfers.history(db, shift)
    # Both roles may reconcile complete sales here. Keep payment identifiers owner-only.
    orders = _shift_orders(db, shift["id"], events, owner, record=True)
    by_id = {o["id"]: o for o in orders}
    lines = {(o["id"], i["id"]): i for o in orders for i in o["lines"]}
    rounds = {}
    for order in orders:
        order["handovers"] = []
    for event in events:
        order = by_id.get(event["entity_id"])
        if not order:
            continue
        kind, payload, at = event["event_type"], event["payload"], event["occurred_at"]
        if kind == "remedy_created":
            rounds[order["id"]] = rounds.get(order["id"], 0) + 1
        elif kind in ("item_completed", "drink_ready"):
            item = lines[(order["id"], payload["item_id"])]
            item.setdefault("completions", []).append(
                {
                    "at": at,
                    "round": rounds.get(order["id"], 0),
                    "cashier": event["actor_id"] == cashier,
                    "reason": event.get("correction_reason"),
                }
            )
        elif kind == "order_handed_over":
            order["handovers"].append(at)
            if not rounds.get(order["id"]):
                order["original_handed_at"] = at
        elif kind == "refund_approved":
            refund = {"at": at, "amount_minor": payload["calculation"]["refund_minor"]}
            if owner:
                refund["reason"] = payload["calculation"]["decision_note"]
            order.setdefault("refunds", []).append(refund)
        elif kind == "refund_delivered":
            order["refunds"][-1]["delivered_at"] = at
    # Same deltas as closing. Approval reduces revenue before cash is returned.
    totals = {
        key: sum(e["effects"][key + "_delta_minor"] for e in events)
        for key in ("cash", "bank", "revenue")
    }
    if shift["last_seq"] is not None:
        _later_refunds(db, shift, by_id, owner)
    cross = list(_cross_refunds(db, events, owner))
    totals["refund"] = sum(
        e["payload"]["movement"]["amount_minor"]
        for e in events
        if e["event_type"] == "refund_delivered"
    )
    totals["pending"] = sum(e["effects"]["refund_payable_delta_minor"] for e in events)
    return {
        "id": shift["id"],
        "number": number,
        "closed": shift["last_seq"] is not None,
        "orders": orders[::-1],
        "cross_refunds": cross,
        "totals": totals,
    }


def fulfillment(path, token, business_date=None):
    """Use the same Taiwan business day as the reports, even for overnight shifts."""
    with connection(path) as db:
        actor = current(db, token)
        owner = actor["username"] == "owner"
        day = business_date.isoformat() if business_date else today()
        cashier = db.execute("SELECT id FROM users WHERE username='owner'").fetchone()[0]
        shifts = db.execute(
            "SELECT id,first_seq,last_seq FROM shifts WHERE business_date=? ORDER BY first_seq",
            (day,),
        ).fetchall()
        return {
            "actor_id": actor["id"],
            "cursor": cursor(db),
            "business_date": day,
            "shifts": [
                _record_shift(db, row, n, owner, cashier) for n, row in enumerate(shifts, 1)
            ],
        }


@contextmanager
def _menu_snapshot(path, token):
    # Reads normally stay read-only. Upgrade only for a due recipe, rechecking in the writer.
    for write in (False, True):
        with connection(path, write=write) as db:
            actor = current(db, token)
            instant = now()
            if (
                not write
                and db.execute(
                    "SELECT 1 FROM menu_cutovers WHERE effective_at<=?", (instant,)
                ).fetchone()
            ):
                continue
            if write:
                settle_cutovers(db, instant)
            yield db, actor, instant
            return


def state(path, token, *, kitchen=None):
    with _menu_snapshot(path, token) as (db, actor, instant):
        owner = actor["username"] == "owner"
        menu = catalog(db, include_hidden=True, at=instant)
        hidden = hidden_skus(db)
        version, grants = ingredient_policy(db) if owner else (0, frozenset())
        removed = []
        shift = db.execute("SELECT * FROM shifts WHERE last_seq IS NULL").fetchone()
        sold = {r[0] for r in db.execute("SELECT sku_id FROM availability WHERE unavailable=1")}
        variants = []
        for p in display_menu(db, menu):
            sku = p["sku_id"]
            if sku in hidden and not owner:
                continue
            item = {
                "sku_id": sku,
                "product_id": p["product_id"],
                "category_id": p["category_id"],
                "category_name": p["category_name"],
                "category_order": p["category_order"],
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
                    ingredients=ingredient_options(p, grants),
                )
            if sku in hidden:
                removed.append(item)
            else:
                variants.append(item)
        result = {
            "actor": actor,
            "today": today(),
            "cursor": cursor(db),
            "menu": variants,
            "shift_id": shift["id"] if shift else None,
            "shift_day": shift["business_date"] if shift else None,
            "orders": [],
            "counted": False,
        }
        if owner:
            if kitchen is not None:
                result["kitchen_status"] = kitchen.status(db)
            result["ingredient_policy_version"] = version
            result["removed_menu"] = removed
            result["menu_token"] = menu_token(db, menu)
            result["menu_version"] = db.execute("SELECT max(version) FROM menu_imports").fetchone()[
                0
            ]
            options = addons(db, include_inactive=True).values()
            result["addons"] = [a for a in options if a["active"]]
            result["inactive_addons"] = [a for a in options if not a["active"]]
            result["expires_at"] = db.execute(
                "SELECT expires_at FROM sessions WHERE token_hash=?", (token_hash(token),)
            ).fetchone()[0]
            last = last_closing(db)
            result["last_closed_id"] = last["id"] if last else None
            if shift:
                result["shift_number"] = shift_number(db, shift["id"])
            else:
                result["opening"] = {
                    "token": opening_token(result["today"], last),
                    "previous_day": last["business_date"] if last else None,
                    "retained": parse_json(last["retained"]) if last else [],
                }
        if shift:
            history = transfers.history(db, shift)
            result["orders"] = _shift_orders(db, shift["id"], history, owner)
            result["counted"] = any(e["event_type"] == "cash_counted" for e in history)
            if owner:
                result["bank_reconciliation"] = bank_balance(history)
                if sum(e["effects"]["refund_payable_delta_minor"] for e in history):
                    result["pending_cross"] = [
                        r for r in _cross_refunds(db, history, True) if not r["delivered_at"]
                    ]
            if owner and result["counted"]:
                count, _, expected, delta = _balance(history)
                changes = exchanges(db, shift["id"])
                available, last = drawer(count, changes)
                result["balance"] = {
                    "available": available,
                    "exchange_id": last,
                    "exchanges": changes,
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

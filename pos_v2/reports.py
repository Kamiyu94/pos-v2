"""Owner-only, read-only projections. Monetary values are integer minor units."""

from collections import Counter

from . import archive, realtime, transfers
from .catalog import SaleMenus
from .contracts import DomainError
from .db import connection
from .orders import prior_orders, project, refund_label, unchecked
from .shifts import bank_balance, drawer, exchanges


def _count_audit(events, users):
    approvals = {
        e["payload"]["count_id"]: e for e in events if e["event_type"] == "cash_difference_recorded"
    }
    expected = events[0]["payload"]["count"]["total_minor"] + sum(
        e["effects"]["cash_delta_minor"] for e in events
    )
    counts, checks = [], []
    for event in events:
        kind, p = event["event_type"], event["payload"]
        if kind == "cash_counted":
            approval = approvals.get(p["count_id"])
            counts.append(
                {
                    **p,
                    "at": event["occurred_at"],
                    "difference_minor": p["total_minor"] - expected,
                    "approval": _approval(approval, users) if approval else None,
                }
            )
        elif kind == "bank_reconciled":
            checks.append({**p, "at": event["occurred_at"], "approval": _approval(event, users)})
    return counts, checks


def _approval(event, users):
    actor = event.get("authorized_by_id")
    if not actor:
        return None
    return {
        "actor": users.get(actor, actor),
        "at": event["occurred_at"],
        "reason": event["payload"].get("reason"),
    }


def _shift(db, shift, number, closing, users):
    events = transfers.history(db, shift)
    orders = project(events)
    unchecked_ids = {e["entity_id"] for e in unchecked(db, events)}
    counts, checks = _count_audit(events, users)
    row = (
        dict(closing)
        if closing
        else {"id": shift["id"], "status": "open", "bank_reconciliation": bank_balance(events)}
    )
    # Keep the expected drawer balance hidden until the first count is committed.
    if counts:
        row["opening_minor"] = events[0]["payload"]["count"]["total_minor"]
        row["exchanges"] = exchanges(db, shift["id"])
        if closing:
            row["available"] = drawer(counts[-1], row["exchanges"])[0]
    row.update(
        number=number,
        opened_at=events[0]["occurred_at"],
        closed_at=events[-1]["occurred_at"] if closing else None,
        counts=counts,
        checks=checks,
    )
    row["transfers"] = []
    row["resolutions"] = []
    stats = Counter(
        dict.fromkeys(("sales", "valid", "cash", "bank", "refund", "pending", "revenue"), 0)
    )
    for e in events:
        for key in ("revenue", "cash", "bank"):
            stats[key] += e["effects"][key + "_delta_minor"]
        stats["pending"] += e["effects"]["refund_payable_delta_minor"]
        if e["event_type"] == "refund_delivered":
            stats["refund"] += e["payload"]["movement"]["amount_minor"]
        elif e["event_type"] == "refund_approved" and e["original_event_id"]:
            # Earlier sales affect this drawer and net revenue, never this shift's sales mix.
            stats["cross_refund"] += e["payload"]["calculation"]["refund_minor"]
    for order in orders.values():
        sale = order["order"]
        if resolution := order.get("resolution"):
            row["resolutions"].append(
                dict(resolution, number=order["number"], amount=sale["due_minor"])
            )
            if resolution["action"] == "cancel":
                continue
        stats["received"] += sale["received_minor"]
        stats["sales"] += 1
        pending = order["refund"]["calculation"]["refund_minor"] if order["refund"] else 0
        if sale["payment_method"] == "bank":
            row["transfers"].append(
                {
                    "number": order["number"],
                    "suffix": order.get("payment", {}).get("bank_suffix"),
                    "amount": sale["due_minor"],
                    "refund": order["delivered"],
                    "pending": pending,
                    "checked": order["id"] not in unchecked_ids,
                }
            )
        if len(order["cancelled"]) < len(sale["items"]):
            stats["valid"] += 1
            if order["cancelled"]:
                stats["partial"] += 1
        else:
            stats["cancelled"] += 1
    row.update(stats)
    return row, events, orders, stats


def _accumulate(store, key, identity, quantity=1):
    row = store.setdefault(key, {**identity, "quantity": 0, "amount": 0})
    row["quantity"] += quantity
    row["amount"] += quantity * row["price"]


def _sales(menus, orders, number, categories, products, addons, remakes):
    for order in orders.values():
        items = {i["item_instance_id"]: i for i in order["order"]["items"]}
        for n, remake in enumerate(order["remakes"], 1):
            remakes.append(
                {
                    "shift": number,
                    "order": order["number"],
                    "round": n,
                    "at": remake["at"],
                    "reason": remake["reason"],
                    "items": [refund_label(items[k]) for k in remake["item_ids"]],
                }
            )
        for key, item in items.items():
            groups, category, _ = menus.resolve(item, order["at"])
            # Category names can change independently of the product version.
            for cid, name in groups.items():
                categories.setdefault(
                    (cid, name), {"name": name, "quantity": 0, "amount": 0, "sizes": Counter()}
                )
            if key in order["cancelled"]:
                continue
            label = groups.get(category, "分類待核對")
            group_key = (category, label)
            group = categories.setdefault(
                group_key, {"name": label, "quantity": 0, "amount": 0, "sizes": Counter()}
            )
            price = item["base_minor"] - item["discount_minor"]
            group["quantity"] += 1
            group["amount"] += price
            group["sizes"][item["size"]] += 1
            identity = {
                "sku_id": item["sku_id"],
                "version": item["catalog_version_id"],
                "name": item["name"],
                "size": item["size"],
                "price": price,
            }
            _accumulate(products.setdefault(group_key, {}), tuple(identity.values()), identity)
            for addon in item["addons"]:
                identity = {
                    "id": addon["addon_id"],
                    "version": addon["version_id"],
                    "name": addon["name"],
                    "price": addon["unit_price_minor"],
                }
                _accumulate(addons, tuple(identity.values()), identity, addon["count"])


def _refunds(db, events, orders, number):
    orders = orders | prior_orders(db, events)
    delivered = {
        e["payload"]["refund_id"]: e["occurred_at"]
        for e in events
        if e["event_type"] == "refund_delivered"
    }
    for e in events:
        if e["event_type"] != "refund_approved":
            continue
        p = e["payload"]
        order = orders[e["entity_id"]]
        items = [i for i in order["order"]["items"] if i["item_instance_id"] in p["item_ids"]]
        yield {
            "shift": number,
            **(
                {
                    "original_day": e["original_sale_business_date"],
                    "original_number": realtime.shift_number(db, order["original_shift_id"]),
                }
                if e["original_event_id"]
                else {}
            ),
            "order": order["number"],
            "at": e["occurred_at"],
            "reason": p["calculation"]["decision_note"],
            "amount": p["calculation"]["refund_minor"],
            "items": [{"name": refund_label(i), "amount": i["due_minor"]} for i in items],
            "delivered_at": delivered.get(p["refund_id"]),
        }


def daily(path, token, business_date=None, shift_id=None):
    with connection(path) as db:
        actor = archive.owner(db, token)
        day = business_date.isoformat() if business_date else realtime.today()
        shifts = db.execute(
            "SELECT * FROM shifts WHERE business_date=? ORDER BY first_seq", (day,)
        ).fetchall()
        choices = [
            {"id": s["id"], "number": n, "closed": s["last_seq"] is not None}
            for n, s in enumerate(shifts, 1)
        ]
        if shift_id and not any(s["id"] == shift_id for s in shifts):
            raise DomainError("SHIFT_NOT_FOUND")
        closed = {s["id"]: s for s in archive.closed_shifts(db, day)}
        users = dict(db.execute("SELECT id,username FROM users"))
        menus = SaleMenus(db)
        rows, refunds, remakes = [], [], []
        categories, products, addons = {}, {}, {}
        totals = Counter(
            dict.fromkeys(
                (
                    "sales",
                    "valid",
                    "cancelled",
                    "partial",
                    "received",
                    "refund",
                    "pending",
                    "cash",
                    "bank",
                    "revenue",
                ),
                0,
            )
        )
        for n, shift in enumerate(shifts, 1):
            if shift_id and shift["id"] != shift_id:
                continue
            row, events, orders, stats = _shift(db, shift, n, closed.get(shift["id"]), users)
            rows.append(row)
            totals.update(stats)
            _sales(menus, orders, n, categories, products, addons, remakes)
            refunds.extend(_refunds(db, events, orders, n))
        for key, group in categories.items():
            group["products"] = list(products.get(key, {}).values())
        totals["quantity"] = sum(g["quantity"] for g in categories.values())
        totals["product_amount"] = sum(g["amount"] for g in categories.values())
        totals["addon_amount"] = sum(a["amount"] for a in addons.values())
        totals["cancelled_items"] = sum(len(r["items"]) for r in refunds if "original_day" not in r)
        totals["remade_items"] = sum(len(r["items"]) for r in remakes)
        return {
            "actor_id": actor["id"],
            "business_date": day,
            "cursor": realtime.cursor(db),
            "choices": choices,
            "shift_id": shift_id,
            "shifts": rows[::-1],
            "totals": dict(totals),
            "categories": list(categories.values()),
            "addons": list(addons.values()),
            "refunds": refunds,
            "remakes": remakes,
        }

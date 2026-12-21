"""Order projections use original sale lines. Preparation never rewrites an ERP snapshot."""

import json
import re

from . import transfers
from .auth import SensitiveAction, current
from .contracts import DomainError, canonical, digest, parse_json
from .db import connection, now, uid


def addons(db, *, include_inactive=False):
    return {
        r["addon_id"]: dict(r, sku_ids=json.loads(r["sku_ids"]) if r["sku_ids"] else None)
        for r in db.execute(
            "SELECT * FROM addons WHERE seq IN (SELECT max(seq) FROM addons GROUP BY addon_id) ORDER BY seq"
        )
        if include_inactive or r["active"]
    }


def ingredient_policy(db, *, at=None):
    """One whole policy in force at a server UTC instant, never the union of past grants."""
    row = db.execute(
        """SELECT seq,allowed FROM ingredient_policies
        WHERE (? IS NULL OR changed_at<=?) ORDER BY seq DESC LIMIT 1""",
        (at, at),
    ).fetchone()
    return (row["seq"], frozenset(json.loads(row["allowed"]))) if row else (0, frozenset())


def payment_policy(db, seen, *, at, review):
    """All extras must be allowed by the tablet snapshot and at capture, plus now for normal sales."""
    seq, grants = ingredient_policy(db, at=at)
    if seen is not None and seen != seq:
        row = db.execute(
            """SELECT allowed FROM ingredient_policies WHERE seq=? AND seq<=?
            AND seq > coalesce((SELECT max(seq) FROM ingredient_policies
                                WHERE origin='menu_clear' AND seq<=?), 0)""",
            (seen, seq, seq),
        ).fetchone()
        grants = grants.intersection(json.loads(row["allowed"])) if row else frozenset()
    if at and not review:
        grants &= ingredient_policy(db)[1]
    return seq, grants


def _extra_key(ingredient):
    # Bind consent to the ERP identity and the exact label/unit shown to the owner.
    return digest([ingredient["id"], ingredient["name"], ingredient.get("unit")])


def _ingredient_choices(variants):
    return {
        _extra_key(i): {k: i[k] for k in ("id", "name", "unit")}
        for p in variants
        if p["sellable"] and p["route"] == "kitchen"
        for i in p["ingredients"]
    }


def record_ingredient_policy(db, actor_id, allowed, origin, *, at=None):
    db.execute(
        "INSERT INTO ingredient_policies(actor_id,changed_at,allowed,origin) VALUES (?,?,?,?)",
        (actor_id, at or now(), canonical(allowed).decode(), origin),
    )


def sync_ingredient_policy(db, actor_id, variants, *, at):
    # Only prune. Never grant a new or returning key on import.
    _, current = ingredient_policy(db)
    if current:
        choices = _ingredient_choices(variants)
        if current - choices.keys():
            retained = {key: choices[key] for key in current & choices.keys()}
            record_ingredient_policy(db, actor_id, retained, "menu_sync", at=at)


def save_ingredient_policy(db, actor_id, menu, keys, *, at):
    choices = _ingredient_choices(menu.values())
    selected = set(keys)
    if len(selected) != len(keys) or selected - choices.keys():
        raise DomainError("MENU_SELECTION_STALE")
    if ingredient_policy(db)[1] != selected:
        record_ingredient_policy(db, actor_id, {key: choices[key] for key in keys}, "owner", at=at)


def ingredient_options(product, grants=frozenset()):
    if product["route"] != "kitchen":
        return []
    return [
        {
            "id": i["id"],
            "name": i["name"],
            "unit": i.get("unit"),
            "extra_key": (key := _extra_key(i)),
            "free_extra": key in grants,
        }
        for i in product["ingredients"]
    ]


def customize(db, shift_id, item, product, spec, *, historical=False, grants=frozenset()):
    if not product or spec["catalog_version_id"] != product["catalog_version_id"]:
        raise DomainError("MENU_CHANGED")
    ingredients = {i["id"]: i for i in ingredient_options(product, grants)}
    for k, level in (spec.get("ingredients") or {}).items():
        if k not in ingredients or level not in ("normal", "none", "less", "extra"):
            raise DomainError("INGREDIENT_INVALID")
        if level == "extra" and not ingredients[k]["free_extra"]:
            raise DomainError("INGREDIENT_PAID")
        if level != "normal":
            item.setdefault("ingredient_changes", []).append(
                {"ingredient_id": k, "name": ingredients[k]["name"], "level": level}
            )
    allowed = {s["id"]: s for s in product["sauces"]}
    levels = spec["sauces"]
    if set(levels) - allowed.keys():
        raise DomainError("SAUCE_INVALID")
    for s in item["sauces"]:
        k = s["sauce_id"]
        level = levels.get(k, "normal")
        if level not in ("normal", "none", "less", "extra"):
            raise DomainError("SAUCE_INVALID")
        s["level"] = level
        if level != "normal":
            db.execute(
                "INSERT INTO ordered_sauces VALUES (?,?,?,?)",
                (shift_id, item["item_instance_id"], k, allowed[k]["name"]),
            )
    choices = addons(db)
    seen = set()
    for spec_addon in spec["addons"]:
        if spec_addon["addon_id"] in seen:
            raise DomainError("ADDON_INVALID")
        seen.add(spec_addon["addon_id"])
        row = choices.get(spec_addon["addon_id"])
        if historical:
            row = db.execute(
                "SELECT * FROM addons WHERE addon_id=? AND version_id=? AND active=1",
                (spec_addon["addon_id"], spec_addon["version_id"]),
            ).fetchone()
        if not row or row["version_id"] != spec_addon["version_id"]:
            raise DomainError("MENU_CHANGED")
        scope = row["sku_ids"]
        if historical and scope:
            scope = json.loads(scope)
        if (scope and item["sku_id"] not in scope) or (
            product["route"] != "kitchen" and not historical
        ):
            raise DomainError("ADDON_INVALID")
        count = spec_addon["count"]
        item["addons"].append(
            {
                **{k: row[k] for k in ("addon_id", "version_id", "name", "unit_price_minor")},
                "count": count,
            }
        )
        item["due_minor"] += count * row["unit_price_minor"]
    item["note"] = spec["note"]


def preparation_status(states):
    if states == {"completed"}:
        return "ready"
    if "started" in states or "completed" in states:
        return "started"
    return "accepted" if "accepted" in states else "queued"


def resolution(event, action, tendered=None, change=None):
    return {
        "action": action,
        "at": event["occurred_at"],
        "actor_id": event["authorized_by_id"],
        "reason": event["correction_reason"],
        "tendered_minor": tendered,
        "change_minor": change,
    }


def project(events):
    orders = {}
    for e in events:
        kind, p = e["event_type"], e["payload"]
        oid = e["entity_id"]
        if kind == "order_placed":
            order = p["order"]
            orders[oid] = {
                "id": oid,
                "local_ticket": e.get("local_ticket", False),
                "order": order,
                "at": e["occurred_at"],
                "number": order["pickup_number"],
                "items": {i["item_instance_id"]: "queued" for i in order["items"]},
                "handed": False,
                "cancelled": set(),
                "delivered": 0,
                "refund": None,
                "remedy": None,
                "remake_items": set(),
                "remakes": [],
                "kitchen_pending": {
                    i["item_instance_id"] for i in order["items"] if i["route"] == "kitchen"
                },
                "kitchen_ready_seq": None,
            }
        if oid not in orders:
            continue
        row = orders[oid]
        row["revision"] = e["entity_revision"]
        if kind == "payment_confirmed":
            row["payment"] = p
            if row["order"]["payment_state"] == "pending_bank":
                # Project actual receipts without changing the original order_placed event.
                row["order"] = dict(
                    row["order"],
                    payment_state="confirmed",
                    payment_method=p["movement"]["account"],
                    received_minor=p["movement"]["amount_minor"],
                )
                if p["movement"]["account"] == "cash":
                    row["resolution"] = resolution(
                        e, "cash", p["tendered_minor"], p["change_minor"]
                    )
        elif kind == "transfer_voided":
            row["resolution"] = resolution(e, "cancel")
            row["cancelled"].update(row["items"])
            row["kitchen_pending"].clear()
        elif kind == "kitchen_received":
            for key in p["item_ids"]:
                row["items"][key] = "accepted"
        elif kind in ("item_started", "drink_ready", "item_completed"):
            row["items"][p["item_id"]] = "started" if kind == "item_started" else "completed"
            if kind == "item_completed":
                row["kitchen_pending"].discard(p["item_id"])
                if not row["kitchen_pending"] and e["device_id"] != events[0]["device_id"]:
                    row["kitchen_ready_seq"] = e["event_seq"]
                    row["kitchen_ready_id"] = e["event_id"]
        elif kind == "order_handed_over":
            if row["remake_items"]:
                row["remakes"][-1]["handed_at"] = e["occurred_at"]
            row["handed"] = True
            row["remake_items"].clear()
        elif kind == "refund_approved":
            row["cancelled"].update(p["item_ids"])
            row["kitchen_pending"].difference_update(p["item_ids"])
            row["refund"] = p
        elif kind == "refund_delivered":
            row["delivered"] += p["movement"]["amount_minor"]
            row["refund"] = None
        elif kind == "remedy_created":
            row["handed"] = False  # A replacement requires its own physical handover.
            row["remedy"] = p
            # Keep the ticket scoped to this batch until its physical handover.
            row["remake_items"] = set(p["item_ids"])
            row["remakes"].append(
                {
                    "at": e["occurred_at"],
                    "reason": p["reason"],
                    "item_ids": p["item_ids"],
                }
            )
            kitchen = {
                i["item_instance_id"] for i in row["order"]["items"] if i["route"] == "kitchen"
            }
            if pending := kitchen & row["remake_items"]:
                row["kitchen_pending"].update(pending)
                row["kitchen_ready_seq"] = None
                row.pop("kitchen_ready_id", None)
            for key in p["item_ids"]:
                row["items"][key] = "queued"
        elif kind == "remedy_completed":
            row["remakes"][-1]["completed_at"] = e["occurred_at"]
            row["remedy"] = None
    for row in orders.values():
        active = set(row["items"]) - row["cancelled"]
        # Completed, unselected lines must not make a new remake look started.
        preparing = row["remake_items"] & active or active
        states = {row["items"][k] for k in preparing}
        if not active:
            status = "cancelled"
        elif row["handed"] and not row["remedy"]:
            status = "handed"
        else:
            status = preparation_status(states)
        row["status"] = status
    return orders


def snapshot(row):
    order = dict(
        row["order"],
        revision=row["revision"],
        state="closed",
        handover_state="handed_over" if row["handed"] else "unready",
    )
    if row["cancelled"]:
        lines = [
            dict(i, cancelled=True, preparation_state="cancelled")
            if i["item_instance_id"] in row["cancelled"]
            else i
            for i in order["items"]
        ]
        due = sum(i["due_minor"] for i in lines if not i["cancelled"])
        order.update(
            items=lines,
            state="cancelled" if len(lines) == len(row["cancelled"]) else "part_cancelled",
            due_minor=due,
            gross_minor=due,
            refund_delivered_minor=row["delivered"],
        )
    return order


def _get(history, order_id, revision=None):
    row = project(history).get(order_id)
    if not row:
        raise DomainError("ORDER_UNAVAILABLE")
    if revision is not None and revision != row["revision"]:
        raise DomainError("ORDER_CHANGED")
    return row


def refund_label(item):
    return " · ".join(
        [item["name"], item["size"], *(f"{a['name']} × {a['count']}" for a in item["addons"])]
    )


def _order_events(db, order_id, end):
    return [
        parse_json(row[0])
        for row in db.execute(
            "SELECT body_json FROM events WHERE entity_id=? AND event_seq<=? ORDER BY event_seq",
            (order_id, end),
        )
    ]


def _refund_target(db, history, order_id, revision, original_shift_id):
    if original_shift_id is None:
        return _get(history, order_id, revision), None
    # Original items and all prior returns, including those made in intermediate shifts.
    events = _order_events(db, order_id, history[-1]["event_seq"])
    if (
        not events
        or events[0]["event_type"] != "order_placed"
        or events[0]["shift_id"] != original_shift_id
        or not db.execute(
            "SELECT 1 FROM shifts WHERE id=? AND last_seq<?",
            (original_shift_id, history[0]["event_seq"]),
        ).fetchone()
    ):
        raise DomainError("ORDER_UNAVAILABLE")
    row = _get(events, order_id, revision)
    return row, events[0]


def prior_orders(db, events):
    """Only the original sales adjusted here, as they stood at this range's cutoff."""
    ids = dict.fromkeys(
        e["entity_id"]
        for e in events
        if e["event_type"] == "refund_approved" and e["original_event_id"]
    )
    result = {}
    for oid in ids:
        history = _order_events(db, oid, events[-1]["event_seq"])
        row = _get(history, oid)
        row["original_shift_id"] = history[0]["shift_id"]
        result[oid] = row
    return result


def _quote(row, item_ids):
    if row["refund"] or row["remedy"]:
        raise DomainError("ORDER_BUSY")
    selected = set(item_ids)
    if (
        not selected
        or len(selected) != len(item_ids)
        or selected - set(row["items"])
        or selected & row["cancelled"]
    ):
        raise DomainError("REFUND_ITEMS_INVALID")
    amount = sum(i["due_minor"] for i in row["order"]["items"] if i["item_instance_id"] in selected)
    if amount <= 0:
        raise DomainError("REFUND_AMOUNT_INVALID")
    received = row["order"]["received_minor"]
    prior = received - row["delivered"]
    return {
        "prior_due_minor": prior,
        "remaining_due_minor": prior - amount,
        "confirmed_receipts_minor": received,
        "delivered_refunds_minor": row["delivered"],
        "reserved_refunds_minor": 0,
        "refund_minor": amount,
        "extra_due_minor": 0,
        "campaign_version_id": None,
    }


def unchecked(db, events):
    """Include deferred orders and receipts from older tablets awaiting verification."""
    checked = {r[0] for r in db.execute("SELECT payment_id FROM bank_checks")}
    verified = {
        e["entity_id"]
        for e in events
        if e["event_type"] == "transfer_voided"
        or (
            e["event_type"] == "payment_confirmed"
            and (
                e["payload"]["movement"]["account"] == "cash"
                or e["payload"]["payment_id"] in checked
            )
        )
    }
    return [
        e
        for e in events
        if e["event_type"] == "order_placed"
        and e["payload"]["order"]["payment_method"] == "bank"
        and e["entity_id"] not in verified
    ]


def require_payment(db, row):
    if row["order"]["payment_method"] == "bank" and (
        "payment" not in row
        or not db.execute(
            "SELECT 1 FROM bank_checks WHERE payment_id=?", (row["payment"]["payment_id"],)
        ).fetchone()
    ):
        raise DomainError("BANK_PENDING")


def validate_bank(customer, suffix, amount, expected):
    if (
        not isinstance(suffix, str)
        or not re.fullmatch(r"[0-9]{4,5}", suffix)
        or suffix != customer
        or type(amount) is not int
        or amount != expected
    ):
        raise DomainError("BANK_MISMATCH")


def record_payment(emit, shift, order_id, total, *, cash=None, suffix=None):
    bank = suffix is not None
    emit(
        "payment_confirmed",
        {
            "order_id": order_id,
            "payment_id": uid(),
            "movement": {
                "account": "bank" if bank else "cash",
                "direction": "in",
                "amount_minor": total,
                "custody_shift_id": shift,
                "purpose": "sale",
            },
            "tendered_minor": cash,
            "change_minor": None if bank else cash - total,
            "bank_suffix": suffix,
            "bank_observed_at": now() if bank else None,
            "payment_state": "confirmed",
        },
        entity=order_id,
        cash=0 if bank else total,
        bank=total if bank else 0,
    )


class OrderActions:
    def progress(
        self,
        command_id,
        order_id,
        action,
        *,
        revision=None,
        item_id=None,
        password=None,
        reason=None,
    ):
        if action not in ("accept", "start", "complete", "complete_drinks", "kitchen_fallback"):
            raise DomainError("ACTION_INVALID")

        def run(db, history, emit, actor, date):
            row = _get(history, order_id, revision)
            if row["status"] in ("handed", "cancelled") or row["refund"]:
                raise DomainError("ORDER_UNAVAILABLE")
            cashier = (
                self.device == history[0]["device_id"]
                and current(db, self.token)["username"] == "owner"
            )
            if action == "kitchen_fallback" and not reason:
                raise DomainError("FALLBACK_REASON_REQUIRED")
            if (
                action == "kitchen_fallback"
                and self.kitchen
                and self.kitchen.status(db) == "online"
            ):
                raise DomainError("KITCHEN_ONLINE")
            route = "cashier_drink" if action == "complete_drinks" else "kitchen"
            if action in ("complete_drinks", "kitchen_fallback") and not cashier:
                raise DomainError("OWNER_REQUIRED")
            selected = []
            for i in row["order"]["items"]:
                k = i["item_instance_id"]
                state = row["items"][k]
                if (item_id and k != item_id) or k in row["cancelled"] or state == "completed":
                    continue
                if i["route"] != route:
                    continue
                if (
                    action == "accept"
                    and state != "queued"
                    or action == "start"
                    and state == "started"
                ):
                    continue
                selected.append(i)
            if not selected:
                raise DomainError("NO_ITEMS_TO_COMPLETE")
            keys = [i["item_instance_id"] for i in selected]
            if action == "accept":
                emit(
                    "kitchen_received",
                    {
                        "order_id": order_id,
                        "order_revision": row["revision"],
                        "item_ids": keys,
                        "manual_handoff": cashier,
                    },
                    entity=order_id,
                )
                return
            for i in selected:
                payload = {
                    "order_id": order_id,
                    "item_id": i["item_instance_id"],
                    "content_revision": i["content_revision"],
                }
                if action == "start":
                    emit("item_started", payload, entity=order_id)
                else:
                    kind = "item_completed" if i["route"] == "kitchen" else "drink_ready"
                    emit(kind, dict(payload, checked=True), entity=order_id)
            if (
                action in ("complete", "complete_drinks", "kitchen_fallback")
                and row["remedy"]
                and set(row["remedy"]["item_ids"])
                <= set(keys) | {k for k, s in row["items"].items() if s == "completed"}
            ):
                emit(
                    "remedy_completed",
                    {
                        "order_id": order_id,
                        "remedy_id": row["remedy"]["remedy_id"],
                        "consumption_ids": [],
                        "checked": True,
                    },
                    entity=order_id,
                )

        args = [order_id, revision, item_id]
        if action == "kitchen_fallback":
            reason = (reason or "").strip()
            return self._run(
                command_id,
                action,
                [*args, reason],
                run,
                confirmation=SensitiveAction.KITCHEN_FALLBACK,
                password=password,
                review_reason=reason,
            )
        return self._run(command_id, action, args, run)

    def complete(self, command_id, order_id):
        return self.progress(command_id, order_id, "complete")

    def handover(self, command_id, order_id, revision=None):
        def run(db, history, emit, actor, date):
            row = _get(history, order_id, revision)
            if row["status"] != "ready" or row["refund"] or row["remedy"]:
                raise DomainError("ORDER_NOT_READY")
            require_payment(db, row)
            emit(
                "order_handed_over",
                {"order_id": order_id, "order_revision": row["revision"], "checked": True},
                entity=order_id,
            )

        return self._run(command_id, "handover", [order_id, revision], run)

    def remake(self, command_id, order_id, revision, item_ids, reason):
        def run(db, history, emit, actor, date):
            row = _get(history, order_id, revision)
            if (
                row["status"] not in ("handed", "ready")
                or row["refund"]
                or row["remedy"]
                or reason.partition(" · ")[0] not in ("漏做", "製作錯誤", "其他")
            ):
                raise DomainError("ORDER_UNAVAILABLE")
            require_payment(db, row)
            selected = set(item_ids)
            if (
                not selected
                or len(selected) != len(item_ids)
                or selected - set(row["items"])
                or selected & row["cancelled"]
            ):
                raise DomainError("REMAKE_ITEMS_INVALID")
            emit(
                "remedy_created",
                {
                    "order_id": order_id,
                    "remedy_id": uid(),
                    "kind": "remake",
                    "item_ids": [k for k in row["items"] if k in selected],
                    "reason": reason,
                },
                entity=order_id,
            )

        return self._run(command_id, "remake", [order_id, revision, item_ids, reason], run)

    def availability(self, command_id, sku_id, unavailable):
        from .catalog import catalog

        def run(db, history, emit, actor, date):
            if sku_id not in catalog(db):
                raise DomainError("SKU_UNAVAILABLE")
            rev = db.execute(
                """INSERT INTO availability VALUES (?,?,1)
                ON CONFLICT(sku_id) DO UPDATE SET unavailable=excluded.unavailable,revision=revision+1 RETURNING revision""",
                (sku_id, unavailable),
            ).fetchone()[0]
            emit(
                "availability_changed",
                {
                    "sku_id": sku_id,
                    "ingredient_id": None,
                    "unavailable": unavailable,
                    "revision": rev,
                },
            )

        return self._run(command_id, "availability", [sku_id, unavailable], run)

    def quote_refund(self, order_id, revision, item_ids, *, original_shift_id=None):
        with connection(self.path) as db:
            if current(db, self.token)["username"] != "owner":
                raise DomainError("OWNER_REQUIRED")
            shift = db.execute(
                "SELECT * FROM shifts WHERE id=? AND last_seq IS NULL AND cashier_id=?",
                (self.id, self.device),
            ).fetchone()
            if not shift:
                raise DomainError("SHIFT_NOT_OPEN")
            history = transfers.history(db, shift)
            if any(e["event_type"] == "cash_counted" for e in history):
                raise DomainError("COUNT_LOCKED")
            row, _ = _refund_target(db, history, order_id, revision, original_shift_id)
            require_payment(db, row)
            return _quote(row, item_ids)

    def approve_refund(
        self,
        command_id,
        order_id,
        revision,
        item_ids,
        amount_minor,
        reason,
        password,
        *,
        original_shift_id=None,
    ):
        def run(db, history, emit, actor, date):
            row, sale = _refund_target(db, history, order_id, revision, original_shift_id)
            require_payment(db, row)
            calc = _quote(row, item_ids)
            if not reason.strip() or amount_minor != calc["refund_minor"]:
                raise DomainError("REFUND_MISMATCH")
            calc.update(reason_kind="customer", decision_note=reason)
            emit(
                "refund_approved",
                {
                    "order_id": order_id,
                    "item_ids": item_ids,
                    "refund_id": uid(),
                    "calculation": calc,
                },
                entity=order_id,
                original=sale,
                revenue=-amount_minor,
                payable=amount_minor,
            )

        return self._run(
            command_id,
            "refund",
            [order_id, revision, item_ids, amount_minor, reason]
            + ([original_shift_id] if original_shift_id else []),
            run,
            password=password,
            confirmation=SensitiveAction.REFUND,
        )

    def deliver_refund(self, command_id, order_id, refund_id):
        def run(db, history, emit, actor, date):
            # An approval can only be settled from the very same open drawer.
            approval = next(
                (
                    e
                    for e in reversed(history)
                    if e["entity_id"] == order_id and e["event_type"] == "refund_approved"
                ),
                None,
            )
            sale = None
            if approval and approval["original_event_id"]:
                events = _order_events(db, order_id, history[-1]["event_seq"])
                sale = events[0]
                refund = _get(events, order_id)["refund"]
            else:
                refund = _get(history, order_id)["refund"]
            if not refund or refund["refund_id"] != refund_id:
                raise DomainError("REFUND_UNAVAILABLE")
            amount = refund["calculation"]["refund_minor"]
            emit(
                "refund_delivered",
                {
                    "order_id": order_id,
                    "refund_id": refund_id,
                    "delivery_confirmed_by": actor,
                    "movement": {
                        "account": "cash",
                        "direction": "out",
                        "amount_minor": amount,
                        "purpose": "refund",
                        "custody_shift_id": self.id,
                    },
                },
                entity=order_id,
                original=sale,
                cash=-amount,
                payable=-amount,
            )

        return self._run(command_id, "deliver_refund", [order_id, refund_id], run)

    def resolve_transfer(
        self, command_id, order_id, revision, action, reason, password, tendered_minor=None
    ):
        reason = reason.strip()

        def run(db, history, emit, actor, date):
            row = _get(history, order_id, revision)
            order = row["order"]
            if (
                order["payment_state"] != "pending_bank"
                or row.get("resolution")
                or not transfers.staged(db, order_id)
                or row["refund"]
                or row["remedy"]
                or row["handed"]
                or row["cancelled"]
            ):
                raise DomainError("BANK_ALREADY_RESOLVED")
            if not reason:
                raise DomainError("BANK_REASON_REQUIRED")
            total = order["due_minor"]
            if action == "cash":
                if (
                    type(tendered_minor) is not int
                    or tendered_minor % 100
                    or tendered_minor < total
                ):
                    raise DomainError("INSUFFICIENT_CASH")
                record_payment(emit, self.id, order_id, total, cash=tendered_minor)
            elif action == "cancel" and tendered_minor is None:
                emit(
                    "transfer_voided",
                    {"order_id": order_id, "cancelled": True},
                    entity=order_id,
                    revenue=-total,
                )
            else:
                raise DomainError("INVALID_INPUT")

        return self._run(
            command_id,
            "resolve_transfer",
            [order_id, revision, action, reason, tendered_minor],
            run,
            confirmation=SensitiveAction.TRANSFER,
            password=password,
            review_reason=reason,
        )

    def check_bank(self, order_id, suffix, amount_minor, *, customer_suffix=None):
        def run(db, history, emit, actor, date):
            row = _get(history, order_id)
            if row["order"]["payment_method"] != "bank":
                raise DomainError("BANK_MISMATCH")
            if row.get("resolution"):
                raise DomainError("BANK_ALREADY_RESOLVED")
            paid = row.get("payment")
            if paid:
                # Old receipts have an immutable original suffix. Repeated checks never
                # create a second receipt, even after an acknowledgment was lost.
                if customer_suffix is not None and customer_suffix != suffix:
                    raise DomainError("BANK_MISMATCH")
                validate_bank(
                    paid["bank_suffix"], suffix, amount_minor, paid["movement"]["amount_minor"]
                )
                event = next(
                    e
                    for e in history
                    if e["entity_id"] == order_id and e["event_type"] == "payment_confirmed"
                )
                db.execute(
                    "INSERT INTO bank_checks VALUES (?,?,?,?) ON CONFLICT(payment_id) DO NOTHING",
                    (paid["payment_id"], event["event_id"], actor, now()),
                )
                return
            validate_bank(customer_suffix, suffix, amount_minor, row["order"]["due_minor"])
            record_payment(emit, self.id, order_id, amount_minor, suffix=suffix)

        self._run(uid(), "check_bank", [order_id, suffix, amount_minor, customer_suffix], run)
        return {"checked": True}

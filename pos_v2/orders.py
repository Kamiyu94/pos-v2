"""Order projections use original sale lines. Preparation never rewrites an ERP snapshot."""

from .auth import SensitiveAction, current
from .contracts import DomainError
from .db import connection, now, uid
from .ledger import read_events


def addons(db, *, include_inactive=False):
    return {
        r["addon_id"]: dict(r)
        for r in db.execute(
            "SELECT * FROM addons WHERE seq IN (SELECT max(seq) FROM addons GROUP BY addon_id) ORDER BY seq"
        )
        if include_inactive or r["active"]
    }


def customize(db, shift_id, item, product, spec, *, historical=False):
    if not product or spec["catalog_version_id"] != product["catalog_version_id"]:
        raise DomainError("MENU_CHANGED")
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
    for spec_addon in spec["addons"]:
        row = choices.get(spec_addon["addon_id"])
        if historical:
            row = db.execute(
                "SELECT * FROM addons WHERE addon_id=? AND version_id=? AND active=1",
                (spec_addon["addon_id"], spec_addon["version_id"]),
            ).fetchone()
        if not row or row["version_id"] != spec_addon["version_id"]:
            raise DomainError("MENU_CHANGED")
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


def project(events):
    orders = {}
    for e in events:
        kind, p = e["event_type"], e["payload"]
        oid = e["entity_id"]
        if kind == "order_placed":
            order = p["order"]
            orders[oid] = {
                "id": oid,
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
        elif kind == "kitchen_received":
            for key in p["item_ids"]:
                row["items"][key] = "accepted"
        elif kind in ("item_started", "drink_ready", "item_completed"):
            row["items"][p["item_id"]] = "started" if kind == "item_started" else "completed"
            if kind == "item_completed":
                row["kitchen_pending"].discard(p["item_id"])
                if not row["kitchen_pending"] and e["device_id"] != events[0]["device_id"]:
                    row["kitchen_ready_seq"] = e["event_seq"]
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
    checked = {r[0] for r in db.execute("SELECT payment_id FROM bank_checks")}
    return [
        e
        for e in events
        if e["event_type"] == "payment_confirmed"
        and e["payload"]["movement"]["account"] == "bank"
        and e["payload"]["payment_id"] not in checked
    ]


class OrderActions:
    def progress(self, command_id, order_id, action, *, revision=None, item_id=None):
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

        return self._run(command_id, action, [order_id, revision, item_id], run)

    def complete(self, command_id, order_id):
        return self.progress(command_id, order_id, "complete")

    def handover(self, command_id, order_id, revision=None):
        def run(db, history, emit, actor, date):
            row = _get(history, order_id, revision)
            if row["status"] != "ready" or row["refund"] or row["remedy"]:
                raise DomainError("ORDER_NOT_READY")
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

    def quote_refund(self, order_id, revision, item_ids):
        with connection(self.path) as db:
            if current(db, self.token)["username"] != "owner":
                raise DomainError("OWNER_REQUIRED")
            shift = db.execute(
                "SELECT * FROM shifts WHERE id=? AND last_seq IS NULL AND cashier_id=?",
                (self.id, self.device),
            ).fetchone()
            if not shift:
                raise DomainError("SHIFT_NOT_OPEN")
            history = read_events(db, shift["first_seq"] - 1)
            if any(e["event_type"] == "cash_counted" for e in history):
                raise DomainError("COUNT_LOCKED")
            return _quote(_get(history, order_id, revision), item_ids)

    def approve_refund(
        self, command_id, order_id, revision, item_ids, amount_minor, reason, password
    ):
        def run(db, history, emit, actor, date):
            calc = _quote(_get(history, order_id, revision), item_ids)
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
                revenue=-amount_minor,
                payable=amount_minor,
            )

        return self._run(
            command_id,
            "refund",
            [order_id, revision, item_ids, amount_minor, reason],
            run,
            password=password,
            confirmation=SensitiveAction.REFUND,
        )

    def deliver_refund(self, command_id, order_id, refund_id):
        def run(db, history, emit, actor, date):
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
                cash=-amount,
                payable=-amount,
            )

        return self._run(command_id, "deliver_refund", [order_id, refund_id], run)

    def check_bank(self, order_id, suffix, amount_minor):
        with connection(self.path, write=True) as db:
            actor = current(db, self.token)
            if actor["username"] != "owner":
                raise DomainError("OWNER_REQUIRED")
            shift = db.execute(
                "SELECT * FROM shifts WHERE id=? AND last_seq IS NULL AND cashier_id=?",
                (self.id, self.device),
            ).fetchone()
            if not shift:
                raise DomainError("SHIFT_NOT_OPEN")
            history = read_events(db, shift["first_seq"] - 1)
            event = next(
                (
                    e
                    for e in history
                    if e["event_type"] == "payment_confirmed" and e["entity_id"] == order_id
                ),
                None,
            )
            if (
                not event
                or event["payload"]["movement"]["account"] != "bank"
                or event["payload"]["bank_suffix"] != suffix
                or event["payload"]["movement"]["amount_minor"] != amount_minor
            ):
                raise DomainError("BANK_MISMATCH")

            db.execute(
                "INSERT INTO bank_checks VALUES (?,?,?,?) ON CONFLICT(payment_id) DO NOTHING",
                (event["payload"]["payment_id"], event["event_id"], actor["id"], now()),
            )
            return {"checked": True}

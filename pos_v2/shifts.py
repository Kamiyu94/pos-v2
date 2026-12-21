"""TEST shift operations with one atomic command boundary."""

import re
from datetime import UTC, datetime, timedelta, timezone

from . import transfers
from .auth import SensitiveAction, current, require_owner
from .catalog import catalog, historical_item, original_price_menu, settle_cutovers
from .contracts import DomainError, canonical, digest, parse_json
from .db import connection, now, uid
from .exporter import export_range
from .ledger import append, read_events
from .orders import (
    OrderActions,
    customize,
    payment_policy,
    prior_orders,
    project,
    record_payment,
    snapshot,
    unchecked,
    validate_bank,
)


def business_day(instant):
    return (
        datetime.fromisoformat(instant).astimezone(timezone(timedelta(hours=8))).date().isoformat()
    )


def last_closing(db):
    return db.execute(
        """SELECT id,business_date,retained FROM shifts
           WHERE last_seq IS NOT NULL ORDER BY last_seq DESC LIMIT 1"""
    ).fetchone()


def opening_token(day, previous):
    # Bind a displayed handover to the actual last closing and the host's calendar day.
    return digest(
        [day, previous["id"] if previous else None, previous["retained"] if previous else None]
    )


def _count(denominations, phase):
    if not isinstance(denominations, dict) or any(
        type(unit) is not int
        or unit not in (100, 500, 1000, 5000, 10000, 20000, 50000, 100000, 200000)
        or type(n) is not int
        or not 0 <= n <= 100000
        for unit, n in denominations.items()
    ):
        raise DomainError("COUNT_INVALID")
    return {
        "count_id": uid(),
        "phase": phase,
        "previous_count_id": None,
        "total_minor": sum(u * n for u, n in denominations.items()),
        "denominations": [
            {"denomination_minor": u, "count": n} for u, n in sorted(denominations.items())
        ],
    }


def exchanges(db, shift_id):
    return [
        parse_json(r[0])
        for r in db.execute(
            "SELECT details FROM cash_exchanges WHERE shift_id=? ORDER BY seq", (shift_id,)
        )
    ]


def drawer(count, changes):
    # A subsequent physical recount supersedes the previous drawer composition.
    if changes and changes[-1]["count_id"] == count["count_id"]:
        return changes[-1]["after"], changes[-1]["exchange_id"]
    return count["denominations"], None


def _item(item, position):
    if not item or not item["sellable"]:
        raise DomainError("SKU_UNAVAILABLE")
    price = item["price_minor"]
    if price % 100:
        raise DomainError("ERP_WHOLE_YUAN_REQUIRED")
    return {
        "item_instance_id": uid(),
        "position": position,
        "sku_id": item["sku_id"],
        "catalog_version_id": item["catalog_version_id"],
        "name": item["product_name"],
        "size": item["name"],
        "base_minor": price,
        "due_minor": price,
        "discount_minor": 0,
        "gift": False,
        "cancelled": False,
        "content_revision": 1,
        "received_revision": None,
        "route": item["route"],
        "preparation_state": "queued",
        "addons": [],
        "sauces": [{"sauce_id": s["id"], "level": "normal"} for s in item["sauces"]],
        "operating_quantities": item["operating_quantities"],
        "note": "",
        "promotion_selection": "none",
        "consent_substitution": False,
        "substitution_from": None,
        "substitution_to": None,
    }


def _orders(events):
    return {
        e["entity_id"]: e["payload"]["order"] for e in events if e["event_type"] == "order_placed"
    }


def _ids(events, kind):
    return {e["entity_id"] for e in events if e["event_type"] == kind}


def require_synced(db, pending):
    if type(pending) is not int or pending < 0:
        raise DomainError("SYNC_UNKNOWN")
    if pending or db.execute("SELECT 1 FROM quarantined LIMIT 1").fetchone():
        raise DomainError("SYNC_PENDING")


def _coverage(db, device, pending):
    require_synced(db, pending)
    at = now()
    return {
        "captured_at": at,
        "devices": [
            {"device_id": device, "last_seen_at": at, "pending_count": pending, "status": "online"}
        ],
        "complete": True,
        "unresolved_ids": [],
    }


class Shift(OrderActions):
    """A caller supplies a durable shift ID, a session and an explicit cashier report.

    The current TEST scope has a single synchronous cashier. Hold a write transaction
    across each decision and its events. Never use session data as a sync report.
    """

    def __init__(self, path, token, device_id, shift_id, *, kitchen=None):
        self.kitchen = kitchen
        self.path, self.token, self.device, self.id = path, token, device_id, shift_id

    def _run(
        self,
        command_id,
        operation,
        args,
        handler,
        *,
        password=None,
        confirmation=None,
        review_reason=None,
        captured_at=None,
        verified_bank=False,
    ):
        with connection(self.path, write=True) as db:
            actor = current(db, self.token)
            if actor["username"] != "owner" and operation not in (
                "complete",
                "start",
                "accept",
                "availability",
            ):
                raise DomainError("OWNER_REQUIRED")
            if confirmation:
                require_owner(db, self.token, confirmation, password)
            request = [actor["id"], self.device, self.id, operation, args]
            prior = db.execute(
                "SELECT * FROM commands WHERE command_id=?", (command_id,)
            ).fetchone()
            if prior:
                if prior["request_hash"] != digest(request):
                    raise DomainError("IDEMPOTENCY_CONFLICT")
                return read_events(db, prior["first_seq"] - 1, prior["last_seq"])[-1]["payload"]
            ticket = transfers.replay(db, command_id, request)
            if ticket is not None:
                return ticket
            previous = db.execute(
                "SELECT request_hash,details FROM cash_exchanges WHERE command_id=?", (command_id,)
            ).fetchone()
            if previous:
                if previous["request_hash"] != digest(request):
                    raise DomainError("IDEMPOTENCY_CONFLICT")
                return parse_json(previous["details"])
            timestamp = now()
            shift = db.execute("SELECT * FROM shifts WHERE id=?", (self.id,)).fetchone()
            if operation == "open":
                if shift or db.execute("SELECT 1 FROM shifts WHERE last_seq IS NULL").fetchone():
                    raise DomainError("SHIFT_EXISTS")
                date = business_day(timestamp)
                history = []
            else:
                if not shift or shift["last_seq"] is not None:
                    raise DomainError("SHIFT_NOT_OPEN")
                if (
                    operation not in ("complete", "start", "accept", "availability")
                    and shift["cashier_id"] != self.device
                ):
                    raise DomainError("WRONG_CASHIER")
                date = shift["business_date"]
                history = transfers.history(db, shift)
                counted = bool(_ids(history, "cash_counted"))
                if counted != (
                    operation in ("recount", "approve", "bank", "exchange", "close", "exception")
                ):
                    raise DomainError("COUNT_LOCKED" if counted else "COUNT_REQUIRED")
            store = db.execute("SELECT * FROM store").fetchone()
            events = []

            def emit(
                kind, payload, *, entity=None, revenue=0, cash=0, bank=0, payable=0, original=None
            ):
                entity = entity or self.id
                # A prior sale may have no events at all in this drawer yet.
                previous = 0
                if original:
                    previous = db.execute(
                        "SELECT max(entity_revision) FROM events WHERE entity_id=?", (entity,)
                    ).fetchone()[0]
                revision = 1 + max(
                    (e["entity_revision"] for e in (*history, *events) if e["entity_id"] == entity),
                    default=previous,
                )
                key = uid()
                payment = kind in ("payment_confirmed", "refund_delivered")
                events.append(
                    {
                        "source_system": "peiding-pos",
                        "source_instance_id": store["source_instance_id"],
                        "store_id": store["id"],
                        "environment": store["environment"],
                        "event_id": key,
                        "source_row_id": key,
                        "entity_id": entity,
                        "entity_revision": revision,
                        "event_type": kind,
                        "event_version": 1,
                        "business_date": date,
                        "occurred_at": captured_at or timestamp,
                        "created_at": timestamp,
                        "synced_at": None,
                        "original_sale_business_date": original["business_date"]
                        if original
                        else None,
                        "cash_business_date": date if payment else None,
                        "cash_occurred_at": (captured_at or timestamp) if payment else None,
                        "actor_id": actor["id"],
                        "authorized_by_id": actor["id"] if confirmation else None,
                        "device_id": self.device,
                        "shift_id": self.id,
                        "cash_custody_shift_id": self.id,
                        "offline_session_id": None,
                        "original_event_id": original["event_id"] if original else None,
                        "correction_reason": review_reason,
                        "payload": payload,
                        "effects": {
                            "revenue_delta_minor": revenue,
                            "cash_delta_minor": cash,
                            "bank_delta_minor": bank,
                            "refund_payable_delta_minor": payable,
                            "inventory": "none",
                        },
                    }
                )

            result = handler(db, history, emit, actor["id"], date)
            if operation == "exchange":
                db.execute(
                    "INSERT INTO cash_exchanges(command_id,request_hash,shift_id,details) VALUES (?,?,?,?)",
                    (command_id, digest(request), self.id, canonical(result).decode()),
                )
                return result
            if operation == "check_bank" and not events:
                return
            first = events[0]
            oid = first["entity_id"]
            if (
                first["event_type"] == "order_placed"
                and first["payload"]["order"]["payment_state"] == "pending_bank"
            ):
                return transfers.hold(db, command_id, request, events, result)
            if operation in {
                "accept",
                "start",
                "complete",
                "complete_drinks",
                "kitchen_fallback",
                "check_bank",
                "resolve_transfer",
            } and transfers.staged(db, oid):
                if first["event_type"] == "payment_confirmed":
                    transfers.settle(db, oid)
                else:
                    return transfers.hold(db, command_id, request, events, None)
            recorded = append(db, command_id, events, request=request)
            if operation == "check_bank" or verified_bank:
                paid = recorded[-1]
                db.execute(
                    "INSERT INTO bank_checks VALUES (?,?,?,?)",
                    (paid["payload"]["payment_id"], paid["event_id"], actor["id"], timestamp),
                )
            if operation == "open":
                db.execute(
                    "INSERT INTO shifts(id,cashier_id,business_date,first_seq) VALUES (?,?,?,?)",
                    (self.id, self.device, date, recorded[0]["event_seq"]),
                )
            if operation in ("close", "exception"):
                db.execute(
                    "UPDATE shifts SET last_seq=?,coverage=?,retained=? WHERE id=?",
                    (
                        recorded[-1]["event_seq"],
                        canonical(result).decode(),
                        canonical(args[0]).decode(),
                        self.id,
                    ),
                )
            return recorded[-1]["payload"]

    def open(self, command_id, denominations, *, expected_opening=None):
        count = _count(denominations, "opening")

        def run(db, history, emit, actor, date):
            if expected_opening is not None and expected_opening != opening_token(
                date, last_closing(db)
            ):
                raise DomainError("OPENING_CHANGED")
            emit(
                "shift_opened",
                {"shift_id": self.id, "kind": "sales", "custodian_id": actor, "count": count},
            )

        # Older tablets submit manual counts only. Preserve their original request hash.
        args = count["denominations"]
        if expected_opening is not None:
            args = [args, expected_opening]
        return self._run(command_id, "open", args, run)

    def pay_cash(self, command_id, order_id, skus, tendered_minor):
        return self.pay(command_id, order_id, skus, tendered_minor=tendered_minor)

    def pay(
        self,
        command_id,
        order_id,
        skus,
        *,
        tendered_minor=None,
        bank_suffix=None,
        bank_pending=False,
        customer_suffix=None,
        bank_received_minor=None,
        expected_minor=None,
        review_reason=None,
        password=None,
        captured_at=None,
        ingredient_policy_version=None,
        confirm_original_price=False,
    ):
        """A deferred transfer places the order without posting a bank receipt."""
        verified = customer_suffix is not None or bank_received_minor is not None

        def run(db, history, emit, actor, date):
            bank = bank_pending or bank_suffix is not None
            if bank_pending and (verified or bank_suffix is not None or tendered_minor is not None):
                raise DomainError("BANK_MISMATCH")
            if bank_suffix is not None and (
                tendered_minor is not None or not re.fullmatch(r"[0-9]{4,5}", bank_suffix)
            ):
                raise DomainError("BANK_MISMATCH")
            if not skus or (not bank and (type(tendered_minor) is not int or tendered_minor % 100)):
                raise DomainError("INVALID_SALE")
            if db.execute(
                "SELECT 1 FROM events WHERE entity_id=?", (order_id,)
            ).fetchone() or transfers.staged(db, order_id):
                raise DomainError("ORDER_ALREADY_PAID")
            instant = now()
            settle_cutovers(db, instant)
            extra = any(
                isinstance(s, dict) and "extra" in (s.get("ingredients") or {}).values()
                for s in skus
            )
            # Only password-confirmed reviews can use historical ingredient consent.
            # Legacy outbox rows have captured_at and SKU versions but no policy number.
            sale_at = None
            if extra and (review_reason or captured_at is not None):
                if captured_at is None:
                    raise DomainError("INGREDIENT_PAID")
                sale_at = (
                    datetime.fromisoformat(captured_at)
                    .astimezone(UTC)
                    .isoformat(timespec="microseconds")
                )
                if not history[0]["created_at"] <= sale_at <= instant:
                    raise DomainError("INGREDIENT_PAID")
            historical = bool(review_reason and extra)
            menu = catalog(db, include_hidden=historical, at=sale_at if historical else instant)
            price_reviewed = False
            if (
                historical
                and confirm_original_price
                and any(
                    menu.get(s["sku_id"], {}).get("catalog_version_id") != s["catalog_version_id"]
                    for s in skus
                )
            ):
                menu = original_price_menu(
                    db, skus, menu, opened=history[0]["created_at"], captured=sale_at
                )
                price_reviewed = True
            sold_out = {
                r[0] for r in db.execute("SELECT sku_id FROM availability WHERE unavailable=1")
            }
            policy_seq, grants = payment_policy(
                db, ingredient_policy_version, at=sale_at, review=historical
            )
            items = []
            for i, spec in enumerate(skus, 1):
                sku = spec if isinstance(spec, str) else spec["sku_id"]
                if sku in sold_out and not review_reason:
                    raise DomainError("SOLD_OUT")
                product = (
                    historical_item(db, sku, spec["catalog_version_id"])
                    if review_reason and not extra
                    else menu.get(sku)
                )
                if isinstance(spec, dict) and (
                    not product or spec["catalog_version_id"] != product["catalog_version_id"]
                ):
                    raise DomainError("MENU_CHANGED")
                line = _item(product, i)
                if isinstance(spec, dict):
                    customize(
                        db,
                        self.id,
                        line,
                        product,
                        spec,
                        historical=bool(review_reason),
                        grants=grants,
                    )
                items.append(line)
            total = sum(i["due_minor"] for i in items)
            if expected_minor is not None and total != expected_minor:
                raise DomainError("MENU_CHANGED")
            if verified:
                validate_bank(customer_suffix, bank_suffix, bank_received_minor, total)
            if not bank and tendered_minor < total:
                raise DomainError("INSUFFICIENT_CASH")
            policy = None
            if extra:
                policy = [
                    policy_seq,
                    int(ingredient_policy_version is None),
                    ingredient_policy_version,
                    int(price_reviewed),
                ]
                if not bank_pending:
                    transfers.record_grant(db, command_id, policy)
            order = {
                "order_id": order_id,
                "business_date": date,
                "items": items,
                "pickup_number": f"{len(_orders(history)) + 1:03d}",
                "state": "placed",
                "revision": 1,
                "payment_method": "bank" if bank else "cash",
                "payment_state": "pending_bank" if bank_pending else "confirmed",
                "gross_minor": total,
                "received_minor": 0 if bank_pending else total,
                "discount_minor": 0,
                "due_minor": total,
                "campaign_version_id": None,
                "handover_state": "unready",
                "sync_state": "synced",
                "refund_reserved_minor": 0,
                "refund_delivered_minor": 0,
            }
            emit(
                "order_placed", {"quote_id": uid(), "order": order}, entity=order_id, revenue=total
            )
            if bank_pending:
                return policy
            record_payment(emit, self.id, order_id, total, cash=tendered_minor, suffix=bank_suffix)

        args = [order_id, skus, tendered_minor, bank_suffix, expected_minor]
        if bank_pending:
            args.append({"bank_pending": True})
        if verified:
            args.append(
                {"customer_suffix": customer_suffix, "bank_received_minor": bank_received_minor}
            )
        if captured_at is not None:
            args.append(captured_at)
        if ingredient_policy_version is not None:
            args.append({"ingredient_policy_version": ingredient_policy_version})
        return self._run(
            command_id,
            "pay",
            args,
            run,
            password=password,
            review_reason=review_reason,
            confirmation=SensitiveAction.OFFLINE if review_reason else None,
            captured_at=captured_at,
            verified_bank=verified,
        )

    def count(self, command_id, denominations, *, pending):
        count = _count(denominations, "closing")

        def run(db, history, emit, actor, date):
            _coverage(db, self.device, pending)
            rows = project(history)
            if sum(e["effects"]["refund_payable_delta_minor"] for e in history):
                raise DomainError("REFUND_PENDING")
            if unchecked(db, history):
                raise DomainError("BANK_PENDING")
            waiting = {
                k
                for k, row in rows.items()
                if row["status"] not in ("handed", "cancelled") or row["remedy"]
            }
            if waiting:
                raise DomainError("HANDOVER_REQUIRED", f"待出餐 {sorted(waiting)}")
            emit("cash_counted", count)

        return self._run(command_id, "count", [count["denominations"], pending], run)

    def recount(self, command_id, denominations, *, pending):
        count = _count(denominations, "recount")

        def run(db, history, emit, actor, date):
            counts = [e["payload"] for e in history if e["event_type"] == "cash_counted"]
            if len(counts) > 1:
                raise DomainError("RECOUNT_LIMIT")
            _coverage(db, self.device, pending)
            count["previous_count_id"] = counts[0]["count_id"]
            emit("cash_counted", count)

        return self._run(command_id, "recount", [count["denominations"], pending], run)

    def counted_balance(self):
        """Reveal expected cash only after the blind count is committed."""
        with connection(self.path) as db:
            if current(db, self.token)["username"] != "owner":
                raise DomainError("OWNER_REQUIRED")
            shift = db.execute("SELECT * FROM shifts WHERE id=?", (self.id,)).fetchone()
            if not shift or shift["cashier_id"] != self.device:
                raise DomainError("WRONG_CASHIER")
            events = read_events(db, shift["first_seq"] - 1, shift["last_seq"])
            if not _ids(events, "cash_counted"):
                raise DomainError("COUNT_REQUIRED")
            count, _, expected, difference = _balance(events)
            return {
                "expected_minor": expected,
                "actual_minor": count["total_minor"],
                "difference_minor": difference,
            }

    def approve(self, command_id, reason, password, *, count_id=None):
        def run(db, history, emit, actor, date):
            count, _, _, difference = _balance(history)
            if count_id is not None and count["count_id"] != count_id:
                raise DomainError("COUNT_CHANGED")
            if not reason.strip() or not difference or _approval(history, count):
                raise DomainError("DIFFERENCE_INVALID")
            emit(
                "cash_difference_recorded",
                {
                    "difference_id": uid(),
                    "count_id": count["count_id"],
                    "difference_minor": difference,
                    "reason": reason,
                    "resolution": "approved_short" if difference < 0 else "approved_over",
                },
            )

        return self._run(
            command_id,
            "approve",
            [count_id, reason],
            run,
            password=password,
            confirmation=SensitiveAction.DIFFERENCE,
        )

    def reconcile_bank(
        self, command_id, actual_minor, *, previous_id=None, reason="", password=None
    ):
        """Record a separate check. Cash recounts never authorize or invalidate it."""

        def run(db, history, emit, actor, date):
            bank = bank_balance(history)
            if previous_id != bank["check_id"]:
                raise DomainError("BANK_CHECK_CHANGED")
            if (
                type(actual_minor) is not int
                or not 0 <= actual_minor <= 100_000_000_000
                or actual_minor % 100
            ):
                raise DomainError("BANK_AMOUNT_INVALID")
            delta = actual_minor - bank["expected_minor"]
            if delta and (not reason.strip() or not password):
                raise DomainError("BANK_APPROVAL_REQUIRED")
            if previous_id and not password:
                raise DomainError("OWNER_CONFIRMATION_FAILED")
            emit(
                "bank_reconciled",
                {
                    **bank,
                    "check_id": uid(),
                    "actual_minor": actual_minor,
                    "difference_minor": delta,
                    "reason": reason.strip() if delta else None,
                },
            )

        return self._run(
            command_id,
            "bank",
            [actual_minor, previous_id, reason],
            run,
            password=password,
            confirmation=SensitiveAction.DIFFERENCE if password else None,
        )

    def exchange(self, command_id, outgoing, incoming, *, count_id, previous_id, pending):
        give = _count(outgoing, "closing")
        take = _count(incoming, "closing")

        def run(db, history, emit, actor, date):
            require_synced(db, pending)
            count = _balance(history)[0]
            if count_id != count["count_id"]:
                raise DomainError("COUNT_CHANGED")
            before, last = drawer(count, exchanges(db, self.id))
            if previous_id != last:
                raise DomainError("EXCHANGE_CHANGED")
            if (
                not give["total_minor"]
                or give["total_minor"] != take["total_minor"]
                or any(incoming.get(u) and n for u, n in outgoing.items())
            ):
                raise DomainError("EXCHANGE_INVALID")
            available = {d["denomination_minor"]: d["count"] for d in before}
            if any(n > available.get(u, 0) for u, n in outgoing.items()):
                raise DomainError("EXCHANGE_UNAVAILABLE")
            for u, n in outgoing.items():
                available[u] = available.get(u, 0) - n
            for u, n in incoming.items():
                available[u] = available.get(u, 0) + n
            after = _count(available, "closing")
            if after["total_minor"] != count["total_minor"]:
                raise DomainError("EXCHANGE_INVALID")
            return {
                "exchange_id": command_id,
                "previous_id": last,
                "count_id": count_id,
                "actor_id": actor,
                "at": now(),
                "outgoing": give["denominations"],
                "incoming": take["denominations"],
                "amount_minor": give["total_minor"],
                "after": after["denominations"],
            }

        return self._run(
            command_id,
            "exchange",
            [count_id, previous_id, give["denominations"], take["denominations"], pending],
            run,
        )

    def close(
        self,
        command_id,
        retain,
        *,
        pending,
        exception=False,
        password=None,
        count_id=None,
        bank_check_id=None,
        exchange_id=None,
    ):
        retained = _count(retain, "closing")

        def run(db, history, emit, actor, date):
            coverage = _coverage(db, self.device, pending)
            count, opening, expected, difference = _balance(history)
            if count_id is not None and count["count_id"] != count_id:
                raise DomainError("COUNT_CHANGED")
            actual = count["total_minor"]
            denominations, last = drawer(count, exchanges(db, self.id))
            if exchange_id != last:
                raise DomainError("EXCHANGE_CHANGED")
            available = {r["denomination_minor"]: r["count"] for r in denominations}
            if any(n > available.get(unit, 0) for unit, n in retain.items()):
                raise DomainError("RETENTION_INVALID")
            exceptions = []
            bank = bank_balance(history)
            if bank["actual_minor"] is None:
                raise DomainError("BANK_CHECK_REQUIRED")
            if bank_check_id != bank["check_id"]:
                raise DomainError("BANK_CHECK_CHANGED")
            if exception is not bool(difference or bank["difference_minor"]):
                raise DomainError("CLOSURE_STATUS_MISMATCH")
            if difference:
                approval = _approval(history, count)
                if not approval or approval["payload"]["difference_minor"] != difference:
                    raise DomainError("APPROVAL_REQUIRED")
                exceptions = [
                    {
                        "exception_id": uid(),
                        "kind": "cash_difference",
                        "entity_id": approval["payload"]["difference_id"],
                        "amount_minor": abs(difference),
                        "responsible_actor_id": approval["authorized_by_id"],
                        "due_at": approval["created_at"],
                        "reason": approval["payload"]["reason"],
                        "resolved": True,
                    }
                ]
            if bank["difference_minor"]:
                approved = next(
                    e for e in reversed(history) if e["event_type"] == "bank_reconciled"
                )
                if not approved["authorized_by_id"] or not bank["reason"]:
                    raise DomainError("BANK_APPROVAL_REQUIRED")
                exceptions.append(
                    {
                        "exception_id": uid(),
                        "kind": "bank_difference",
                        "entity_id": bank["check_id"],
                        "amount_minor": abs(bank["difference_minor"]),
                        "responsible_actor_id": approved["authorized_by_id"],
                        "due_at": approved["created_at"],
                        "reason": bank["reason"],
                        "resolved": True,
                    }
                )
            emit(
                "shift_closed",
                {
                    "shift_id": self.id,
                    "count": count,
                    "difference_minor": difference,
                    "bank_reconciliation": bank,
                },
            )
            emit(
                "closing_recorded",
                {
                    "closing_id": uid(),
                    "bank_reconciliation": bank,
                    "version": 1,
                    "count": count,
                    "status": "exception" if exception else "normal",
                    "exceptions": exceptions,
                    "opening_minor": opening,
                    "expected_minor": expected,
                    "actual_minor": actual,
                    "difference_minor": difference,
                    "retained_minor": retained["total_minor"],
                    "withdrawn_minor": actual - retained["total_minor"],
                    "reserve_minor": 0,
                    "supersedes_closing_id": None,
                },
            )
            return coverage

        return self._run(
            command_id,
            "exception" if exception else "close",
            [retained["denominations"], pending, count_id]
            + ([bank_check_id] if bank_check_id else [])
            + ([{"exchange_id": exchange_id}] if exchange_id else []),
            run,
            password=password,
            confirmation=SensitiveAction.EXCEPTION if exception else None,
        )

    def export(self):
        with connection(self.path) as db:
            actor = current(db, self.token)
            if actor["username"] != "owner":
                raise DomainError("OWNER_REQUIRED")
            shift = db.execute("SELECT * FROM shifts WHERE id=?", (self.id,)).fetchone()
            if not shift or shift["last_seq"] is None:
                raise DomainError("CLOSING_WORKFLOW_REQUIRED")
            start, end = shift["first_seq"] - 1, shift["last_seq"]
            events = read_events(db, start, end)
            # ERP compares the item array byte-for-value against the original sale.
            orders = [snapshot(row) for row in project(events).values()]
            orders.extend(snapshot(row) for row in prior_orders(db, events).values())
            return export_range(
                db,
                actor["id"],
                orders,
                start=start,
                end=end,
                package_type="closing",
                coverage=parse_json(shift["coverage"]),
            )


def _approval(history, count):
    return next(
        (
            e
            for e in history
            if e["event_type"] == "cash_difference_recorded"
            and e["payload"]["count_id"] == count["count_id"]
        ),
        None,
    )


def _balance(history):
    count = next(e["payload"] for e in reversed(history) if e["event_type"] == "cash_counted")
    opening = history[0]["payload"]["count"]["total_minor"]
    expected = opening + sum(e["effects"]["cash_delta_minor"] for e in history)
    return count, opening, expected, count["total_minor"] - expected


def bank_balance(history):
    # Refunds are paid from the drawer, including refunds of bank purchases.
    for event in reversed(history):
        if event["event_type"] == "bank_reconciled":
            return event["payload"]
    payments = [
        e["payload"]["movement"]["amount_minor"]
        for e in history
        if e["event_type"] == "payment_confirmed" and e["payload"]["movement"]["account"] == "bank"
    ]
    return {
        "check_id": None,
        "transfer_count": len(payments),
        "expected_minor": sum(payments),
        "actual_minor": None if payments else 0,
        "difference_minor": None if payments else 0,
        "reason": None,
    }

"""Consistent event-range exports; CSV is for reconciliation, JSON for import."""

import csv
import io
import zipfile
from hashlib import sha256
from pathlib import Path

from .contracts import DomainError, canonical, parse_json
from .db import now, uid
from .exchange import MONEY_EFFECTS, validate_package


def yuan(value):
    sign = "-" if value < 0 else ""
    return f"{sign}{abs(value) // 100}.{abs(value) % 100:02d}"


def csv_bytes(headers, rows):
    out = io.StringIO(newline="")
    writer = csv.writer(out)
    writer.writerow(headers)
    for row in rows:
        # Spreadsheet formula neutralization applies only to text, not numeric amounts.
        values = []
        for key in headers:
            v = row.get(key, "")
            if v is None:
                v = ""
            if (
                isinstance(v, str)
                and not key.endswith("_yuan")
                and v.startswith(("=", "+", "-", "@", "\t", "\r", "\n"))
            ):
                v = "'" + v
            values.append(v)
        writer.writerow(values)
    return out.getvalue().encode("utf-8-sig")


def build_package(
    store,
    actor,
    events,
    orders,
    *,
    start=0,
    end=None,
    package_type="provisional",
    batch=None,
    coverage=None,
    campaigns=None,
    closings=None,
    closure_cutoffs=None,
):
    if store["environment"] != "test":
        raise DomainError("TEST_ONLY")
    if any(e["event_type"] == "meal_maintenance_settled" for e in events):
        raise DomainError("ERP_MEAL_MAINTENANCE_CONTRACT_REQUIRED")
    if len(orders) > 1000 or len({o["order_id"] for o in orders}) != len(orders):
        raise DomainError("ORDER_SNAPSHOTS_INVALID")
    if package_type == "closing":
        if (
            not coverage
            or coverage.get("complete") is not True
            or coverage.get("unresolved_ids") != []
        ):
            raise DomainError("COVERAGE_INCOMPLETE")
        if not coverage.get("devices") or any(
            d.get("pending_count") != 0
            or d.get("status") != "online"
            or d.get("last_seen_at") is None
            for d in coverage["devices"]
        ):
            raise DomainError("COVERAGE_INCOMPLETE")
        recorded = [
            e["payload"].get("closing", e["payload"])
            for e in events
            if e["event_type"] in ("closing_recorded", "closing_corrected")
        ]
        if not recorded or recorded != closings:
            raise DomainError("CLOSING_SNAPSHOT_MISMATCH")
    timestamp = now()
    batch = batch or uid()
    end = end if end is not None else (events[-1]["event_seq"] if events else start)
    layouts = parse_json(
        (
            Path(__file__).resolve().parents[1] / "docs/pos/v1.3/contracts/csv-layouts.json"
        ).read_bytes()
    )["files"]
    data = {
        "schema_version": "peiding-pos-erp/1.0",
        "events": events,
        "master_refs": [],
        "campaign_snapshots": campaigns or [],
        "order_snapshots": orders,
        "closing_snapshots": closings or [],
    }
    order_rows = []
    item_rows = []
    payment_rows = []
    for o in orders:
        row = {
            "schema_version": "1.0",
            "order_id": o["order_id"],
            "business_date": o["business_date"],
            "pickup_number": o["pickup_number"],
            "revision": o["revision"],
            "order_state": o["state"],
            "payment_method": o["payment_method"],
            "handover_state": o["handover_state"],
            "sync_state": o["sync_state"],
        }
        for source, target in [
            ("gross", "gross"),
            ("discount", "discount"),
            ("due", "due"),
            ("received", "received"),
            ("refund_reserved", "refund_reserved"),
            ("refund_delivered", "refund_delivered"),
        ]:
            row[target + "_yuan"] = yuan(o[source + "_minor"])
        order_rows.append(row)
        for i in o["items"]:
            item_rows.append(
                {
                    "schema_version": "1.0",
                    "order_id": o["order_id"],
                    "item_instance_id": i["item_instance_id"],
                    "position": i["position"],
                    "sku_id": i["sku_id"],
                    "catalog_version_id": i["catalog_version_id"],
                    "name": i["name"],
                    "size": i["size"],
                    "base_yuan": yuan(i["base_minor"]),
                    "paid_modifiers_yuan": yuan(
                        sum(a["count"] * a["unit_price_minor"] for a in i["addons"])
                    ),
                    "discount_yuan": yuan(i["discount_minor"]),
                    "due_yuan": yuan(i["due_minor"]),
                    "gift": str(i["gift"]).lower(),
                    "cancelled": str(i["cancelled"]).lower(),
                    "customization_summary": i["note"],
                }
            )
            data["master_refs"].append(
                {
                    "source_id": i["sku_id"],
                    "version_id": i["catalog_version_id"],
                    "kind": "sku",
                    "name": i["name"],
                    "unit": None,
                }
            )
    data["master_refs"] = list(
        {(r["source_id"], r["version_id"]): r for r in data["master_refs"]}.values()
    )
    for e in events:
        if e["event_type"] not in {"payment_confirmed", "refund_delivered"}:
            continue
        p = e["payload"]
        m = p["movement"]
        payment_rows.append(
            {
                "schema_version": "1.0",
                "event_id": e["event_id"],
                "event_seq": e["event_seq"],
                "order_id": p["order_id"],
                "payment_or_refund_id": p.get("payment_id", p.get("refund_id")),
                "event_type": e["event_type"],
                "original_sale_business_date": e["original_sale_business_date"]
                or e["business_date"],
                "cash_business_date": e["cash_business_date"],
                "occurred_at": e["occurred_at"],
                "account": m["account"],
                "direction": m["direction"],
                "amount_yuan": yuan(m["amount_minor"]),
                "bank_suffix": ("'" + p["bank_suffix"]) if p.get("bank_suffix") else None,
                "state": p.get("payment_state", "delivered"),
                "actor_id": e["actor_id"],
                "custody_shift_id": m["custody_shift_id"],
            }
        )
    cash_rows = []
    reconciled = []
    for e in events:
        p = e["payload"]
        row = {
            "schema_version": "1.0",
            "record_type": e["event_type"],
            "event_id": e["event_id"],
            "event_seq": e["event_seq"],
            "business_date": e["business_date"],
            "shift_id": e["cash_custody_shift_id"] or e["shift_id"],
        }
        if e["event_type"] in {"cash_moved", "reserve_moved", "expense_recorded"}:
            if e["event_type"] == "expense_recorded":
                row.update(
                    amount_yuan=yuan(p["movement"]["amount_minor"]),
                    direction=p["movement"]["direction"],
                    pool=p["movement"]["account"],
                    purpose=p["purpose"],
                )
            else:
                row.update(
                    amount_yuan=yuan(p["amount_minor"]),
                    direction=p.get("direction", "transfer"),
                    pool=p.get("to_account", "reserve"),
                    purpose=p["purpose"],
                )
            cash_rows.append(row)
        elif e["event_type"] in {"closing_recorded", "closing_corrected"}:
            c = p["closing"] if e["event_type"] == "closing_corrected" else p
            row.update(
                closing_id=c["closing_id"],
                closing_version=c["version"],
                expected_yuan=yuan(c["expected_minor"]),
                actual_yuan=yuan(c["actual_minor"]),
                difference_yuan=yuan(c["difference_minor"]),
                retained_yuan=yuan(c["retained_minor"]),
                withdrawn_yuan=yuan(c["withdrawn_minor"]),
                reserve_yuan=yuan(c["reserve_minor"]),
                state=c["status"],
            )
            if bank := c.get("bank_reconciliation"):
                reason = next(
                    (x["reason"] for x in c["exceptions"] if x["kind"] == "cash_difference"), None
                )
                row.update(
                    cash_difference_reason=reason,
                    bank_transfer_count=bank["transfer_count"],
                    bank_expected_yuan=yuan(bank["expected_minor"]),
                    bank_actual_yuan=yuan(bank["actual_minor"]),
                    bank_difference_yuan=yuan(bank["difference_minor"]),
                    bank_difference_reason=bank["reason"],
                )
                reconciled.append(
                    {
                        "closing_id": c["closing_id"],
                        "cash_difference_minor": c["difference_minor"],
                        "cash_difference_reason": reason,
                        "bank_reconciliation": bank,
                    }
                )
            cash_rows.append(row)
    totals = {k: sum(e["effects"][k] for e in events) for k in MONEY_EFFECTS}
    files = {
        "data.json": canonical(data),
        "orders.csv": csv_bytes(layouts["orders.csv"], order_rows),
        "order_items.csv": csv_bytes(layouts["order_items.csv"], item_rows),
        "payments_refunds.csv": csv_bytes(layouts["payments_refunds.csv"], payment_rows),
        "cash_and_closings.csv": csv_bytes(layouts["cash_and_closings.csv"], cash_rows),
        "reconciliation.json": canonical(
            {
                "event_count": len(events),
                "money_unit": "TWD minor (100 = 1 yuan)",
                "effects": totals,
                **({"closings": reconciled} if reconciled else {}),
            }
        ),
        "README.txt": "沛鼎 POS 交換檔\nTEST 測試資料；不得匯入正式 ERP。\nJSON 才是機器匯入來源；CSV 僅供核對。下載不表示已匯入，須驗簽回條。\n"
        "補做僅記錄於事件與出餐記錄，remedy_completed 不會自動扣 ERP 庫存，請於盤點時人工核對耗用。\n"
        "含付費加料的訂單請在 ERP 人工核對耗用。\n"
        "data.json 的 order_snapshots[].items[] 保留下單原始快照供 ERP 防竄改核對，"
        "preparation_state 不隨製作進度更新。實際完成與出餐狀態請看 events 與 handover_state。\n".encode(),
    }
    if any(e["event_type"] == "remedy_completed" for e in events):
        files["README.txt"] += (
            "新版 TEST ERP 匯入時，請店主逐份確認是否額外耗用。已確認的份量請勿重複扣料。\n"
        ).encode()
    if any(e["event_type"] == "refund_approved" and e["original_event_id"] for e in events):
        files["README.txt"] += (
            "本檔含跨班退款，請依事件順序先匯入原班。退款班附原單截至該班關帳的快照，"
            "已退品項標記取消，不重列成交。請依 payments_refunds.csv 的原營業日及退現營業日核對，"
            "跨班退現不沖減銀行入帳。\n"
        ).encode()
    rows = {
        "data.json": len(events),
        "orders.csv": len(order_rows),
        "order_items.csv": len(item_rows),
        "payments_refunds.csv": len(payment_rows),
        "cash_and_closings.csv": len(cash_rows),
        "reconciliation.json": 1,
        "README.txt": 1,
    }
    manifest = {
        "schema_version": "peiding-pos-erp/1.0",
        "source_system": "peiding-pos",
        "source_instance_id": store["source_instance_id"],
        "store_id": store["id"],
        "environment": store["environment"],
        "export_batch_id": batch,
        "package_type": package_type,
        "closure_status": (
            "exception" if any(c["status"] == "exception" for c in (closings or [])) else "normal"
        )
        if closings
        else "not_applicable",
        "created_at": timestamp,
        "exported_by_id": actor,
        "timezone": "Asia/Taipei",
        "currency": "TWD",
        "money_scale": 100,
        "business_dates": sorted({e["business_date"] for e in events}),
        "sequence_from_exclusive": start,
        "sequence_to_inclusive": end,
        "previous_package_id": None,
        "closure_refs": [
            {
                "business_date": e["business_date"],
                "closing_id": (e["payload"].get("closing", e["payload"]))["closing_id"],
                "version": (e["payload"].get("closing", e["payload"]))["version"],
                "cutoff_sequence": (closure_cutoffs or {}).get(
                    (e["payload"].get("closing", e["payload"]))["closing_id"], e["event_seq"]
                ),
                "status": (e["payload"].get("closing", e["payload"]))["status"],
            }
            for e in events
            if e["event_type"] in {"closing_recorded", "closing_corrected"}
        ],
        "coverage": coverage
        or {"captured_at": timestamp, "devices": [], "unresolved_ids": [], "complete": False},
        "files": [
            {"path": name, "bytes": len(raw), "sha256": sha256(raw).hexdigest(), "rows": rows[name]}
            for name, raw in sorted(files.items())
        ],
    }
    files["manifest.json"] = canonical(manifest)
    out = io.BytesIO()
    # ZIP_STORED avoids creating compression ratios rejected by the bounded importer.
    with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_STORED) as z:
        for name in sorted(files):
            z.writestr(name, files[name])
    raw = out.getvalue()
    validate_package(raw)
    return raw


def export_range(
    db,
    actor,
    orders,
    *,
    start=0,
    end=None,
    package_type="provisional",
    campaigns=None,
    coverage=None,
    batch=None,
):
    """Build from a consistent DB snapshot and caller-provided historical order revisions."""
    from .ledger import read_events

    if not db.in_transaction:
        raise RuntimeError("transaction required")
    store = db.execute("SELECT * FROM store").fetchone()
    head = db.execute("SELECT coalesce(max(event_seq),0) FROM events").fetchone()[0]
    end = head if end is None else end
    if type(start) is not int or type(end) is not int or not 0 <= start <= end <= head:
        raise DomainError("EXPORT_RANGE_INVALID")
    if end - start > 20000:
        raise DomainError("EXPORT_RANGE_TOO_LARGE")
    for boundary in (start, end):
        if db.execute(
            "SELECT 1 FROM commands WHERE first_seq<=? AND last_seq>?", (boundary, boundary)
        ).fetchone():
            raise DomainError("EXPORT_BOUNDARY_INSIDE_COMMAND")
    events = read_events(db, start, end)
    closings = [
        e["payload"].get("closing", e["payload"])
        for e in events
        if e["event_type"] in ("closing_recorded", "closing_corrected")
    ]
    if package_type == "closing" and not closings:
        raise DomainError("CLOSING_WORKFLOW_REQUIRED")
    if package_type == "non_trading" and any(e["event_type"] == "order_placed" for e in events):
        raise DomainError("NON_TRADING_PACKAGE_HAS_SALES")
    return build_package(
        store,
        actor,
        events,
        orders,
        start=start,
        end=end,
        package_type=package_type,
        campaigns=campaigns,
        coverage=coverage,
        closings=closings,
        batch=batch,
    )

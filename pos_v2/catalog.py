"""Versioned ERP menu documents, exact prices and recipe snapshots."""

import json
import re
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from hashlib import sha256
from uuid import UUID

from .auth import current
from .contracts import DomainError, canonical, parse_json
from .db import connection, now


def price_minor(value):
    if value is None:
        return None
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{1,10}(?:\.[0-9]{1,2})?", value):
        raise DomainError("MENU_PRICE_INVALID")
    result = int(Decimal(value) * 100)
    if result > 100_000_000_000:
        raise DomainError("MENU_PRICE_INVALID")
    return result


def _require(ok):
    if not ok:
        raise DomainError("MENU_INVALID")


def _index(rows):
    _require(isinstance(rows, list))
    indexed = {}
    for row in rows:
        key = row["id"]
        _require(str(UUID(key)) == key and key not in indexed and row["name"].strip())
        indexed[key] = row
    return indexed


def _timestamp(value):
    instant = datetime.fromisoformat(value)
    _require(instant.tzinfo is not None)
    return instant


def _quantity(value):
    if value is None:
        return None
    n = Decimal(str(value))
    _require(n.is_finite() and 0 < n <= 1_000_000_000 and n * 1000000 == int(n * 1000000))
    return format(n.normalize(), "f")


def _variants(data, *, current_categories=None):
    categories = _index(data["categories"])
    if current_categories is None:
        current_categories = categories
    positions = {key: i for i, key in enumerate(current_categories)}
    components = _index(data["components"])
    products = _index(data["products"])
    for component in components.values():
        _require(component["kind"] in ("ingredient", "sauce") and 0 < len(component["unit"]) <= 16)
    _require(
        products
        and all(type(x["active"]) is bool for x in [*categories.values(), *components.values()])
    )
    seen = set()
    statuses = {"draft", "published", "inactive"}
    for product in products.values():
        _require(str(UUID(product["version_id"])) == product["version_id"])
        _timestamp(product["effective_at"])
        category = current_categories.get(product["category_id"])
        _require(product["status"] in statuses and product["variants"])
        _require(product["category_id"] is None or product["category_id"] in categories)
        _require(product["sauce_policy"] in ("pending", "allow_pending", "require_confirmed"))
        _require(type(product["revision"]) is int and product["revision"] > 0)
        _require(all(type(product[k]) is bool for k in ("no_ingredients", "no_sauces")))
        for sku, v in _index(product["variants"]).items():
            _require(
                sku not in seen
                and v["route"] in {"kitchen", "cashier_drink"}
                and v["status"] in statuses
            )
            seen.add(sku)
            used = set()
            facts = []
            active = True
            for kind in ("ingredient", "sauce"):
                for line in v[kind + "s"]:
                    ref = components[line["id"]]
                    _require(
                        ref["kind"] == kind
                        and ref["id"] not in used
                        and ref["unit"] == line["unit"]
                        and ref["name"] == line["name"]
                    )
                    active &= ref["active"]
                    used.add(ref["id"])
                    qty = _quantity(line["quantity"])
                    if kind == "sauce":
                        _require(
                            all(
                                type(line[key]) is bool
                                for key in ("allow_omit", "allow_extra", "confirmed")
                            )
                        )
                        _require(line["confirmed"] == (qty is not None))
                    low = _quantity(line.get("minimum"))
                    high = _quantity(line.get("maximum"))
                    _require(
                        (low is high is None)
                        or (qty is None and low and high and Decimal(low) <= Decimal(high))
                    )
                    facts.append(
                        {
                            "ingredient_id": ref["id"],
                            "unit": ref["unit"],
                            "actual": qty,
                            "minimum": low,
                            "maximum": high,
                            "basis": "peiding-menu.v1",
                            "kind": "theoretical" if qty else "range" if low else "unknown",
                        }
                    )
            price = price_minor(v["price"])
            published = product["status"] == v["status"] == "published"
            if published:
                _require(v["ingredients"] or product["no_ingredients"])
                _require(v["sauces"] or product["no_sauces"])
                _require(product["sauce_policy"] != "pending")
                if product["sauce_policy"] == "require_confirmed":
                    _require(all(line["confirmed"] for line in v["sauces"]))
                _require(
                    all(
                        line["quantity"] is not None or line["minimum"] is not None
                        for line in v["ingredients"]
                    )
                )
            yield {
                **v,
                "sku_id": sku,
                "product_id": product["id"],
                "product_name": product["name"],
                "category_id": product["category_id"],
                "category_name": category["name"] if category else "",
                "category_order": positions.get(product["category_id"]),
                "catalog_version_id": product["version_id"],
                "price_minor": price,
                "operating_quantities": facts,
                "sellable": bool(
                    published and category and category["active"] and active and price is not None
                ),
            }


def _menu_json(value):
    # ERP dump() preserves numeric recipe quantities, including fractional quantities.
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    )


def _read_document(raw):
    def unique_pairs(pairs):
        obj = dict(pairs)
        _require(len(obj) == len(pairs))
        return obj

    doc = json.loads(raw, object_pairs_hook=unique_pairs)
    if sha256(_menu_json(doc["data"]).encode()).hexdigest() != doc["content_hash"]:
        raise DomainError("MENU_HASH_MISMATCH")
    # Keep the original JSON for re-verification. Only recipe quantities may be
    # fractional JSON numbers. Project those to decimal strings before POS validation.
    original = _menu_json(doc)
    for product in doc["data"]["products"]:
        for variant in product["variants"]:
            for line in variant["ingredients"] + variant["sauces"]:
                for field in ("quantity", "minimum", "maximum"):
                    if type(line.get(field)) is float:
                        line[field] = _quantity(line[field])
    canonical(doc)
    return original, doc


def apply_menu(path, token, raw: bytes):
    """Return the persisted receipt only after a successful commit."""
    try:
        original, doc = _read_document(raw)
        _require(doc["format"] == "peiding-menu.v1" and doc["currency"] == "TWD")
        _require(type(doc["version"]) is int and doc["version"] > 0)
        for key in ("source_instance_id", "batch_id"):
            _require(str(UUID(doc[key])) == doc[key])
        _timestamp(doc["exported_at"])
        list(_variants(doc["data"]))
    except DomainError:
        raise
    except (
        TypeError,
        ValueError,
        KeyError,
        AttributeError,
        InvalidOperation,
        RecursionError,
    ) as exc:
        raise DomainError("MENU_INVALID") from exc
    with connection(path, write=True) as db:
        if current(db, token)["username"] != "owner":
            raise DomainError("OWNER_REQUIRED")
        previous = db.execute(
            "SELECT * FROM menu_imports WHERE batch_id=?", (doc["batch_id"],)
        ).fetchone()
        if previous:
            if previous["document"] != original:
                raise DomainError("MENU_BATCH_CONFLICT")
            return parse_json(previous["receipt"])
        latest = db.execute("SELECT * FROM menu_imports ORDER BY version DESC LIMIT 1").fetchone()
        if latest:
            old = json.loads(latest["document"])
            if old["source_instance_id"] != doc["source_instance_id"]:
                raise DomainError("MENU_SOURCE_CHANGED")
            if doc["version"] <= old["version"]:
                raise DomainError("MENU_STALE")
        destination = db.execute("SELECT source_instance_id FROM store").fetchone()[0]
        receipt = {
            key: doc[key] for key in ("source_instance_id", "batch_id", "version", "content_hash")
        }
        receipt.update(
            format="peiding-menu-receipt.v1",
            status="applied",
            destination_instance_id=destination,
            imported_at=now(),
        )
        db.execute(
            "INSERT INTO menu_imports VALUES (?,?,?,?)",
            (doc["version"], doc["batch_id"], original, canonical(receipt).decode()),
        )
    return receipt


def hidden_skus(db):
    return {row[0] for row in db.execute("SELECT sku_id FROM hidden_skus")}


def catalog(db, *, include_hidden=False):
    """Latest effective version per product, retaining the previous one until cutover."""
    instant = datetime.now(UTC)
    pending = None
    items = {}
    for row in db.execute("SELECT document FROM menu_imports ORDER BY version DESC"):
        data = _read_document(row[0])[1]["data"]
        if pending is None:
            pending = {p["id"] for p in data["products"]}
            # A scheduled product may still use an older price, but categories apply immediately.
            current_categories = _index(data["categories"])
        active = [
            p
            for p in data["products"]
            if p["id"] in pending and _timestamp(p["effective_at"]) <= instant
        ]
        if active:
            for item in _variants(
                dict(data, products=active), current_categories=current_categories
            ):
                items[item["sku_id"]] = item
            pending.difference_update(p["id"] for p in active)
        if not pending:
            break
    if not include_hidden:
        for sku in hidden_skus(db):
            items.pop(sku, None)
    return items


def change_visibility(db, actor_id, menu, sku_ids, hidden):
    """Validate the whole selection before recording a single auditable batch."""
    removed = hidden_skus(db)
    if len(set(sku_ids)) != len(sku_ids):
        raise DomainError("INVALID_INPUT")
    items = []
    for sku in sku_ids:
        item = menu.get(sku)
        if not item or not item["sellable"] or (sku in removed) == hidden:
            raise DomainError("MENU_SELECTION_STALE")
        items.append(
            {
                key: item[key]
                for key in ("sku_id", "catalog_version_id", "product_name", "name", "price_minor")
            }
        )
    batch = db.execute("SELECT batch_id FROM menu_imports ORDER BY version DESC LIMIT 1").fetchone()
    change = db.execute(
        "INSERT INTO menu_changes(actor_id, changed_at, batch_id, hidden, items) VALUES (?,?,?,?,?)",
        (actor_id, now(), batch[0], hidden, canonical(items).decode()),
    )
    if hidden:
        db.executemany(
            "INSERT INTO hidden_skus VALUES (?,?)", [(s, change.lastrowid) for s in sku_ids]
        )
    else:
        db.executemany("DELETE FROM hidden_skus WHERE sku_id=?", [(s,) for s in sku_ids])


def historical_item(db, sku, version):
    """Recover an original, already effective price from imported ERP documents only."""
    instant = datetime.now(UTC)
    for row in db.execute("SELECT document FROM menu_imports ORDER BY version DESC"):
        data = _read_document(row[0])[1]["data"]
        products = [
            p
            for p in data["products"]
            if p["version_id"] == version and _timestamp(p["effective_at"]) <= instant
        ]
        if products:
            for item in _variants(dict(data, products=products)):
                if item["sku_id"] == sku and item["sellable"]:
                    return item
    raise DomainError("MENU_CHANGED")

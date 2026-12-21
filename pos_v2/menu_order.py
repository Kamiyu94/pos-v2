"""Store display preferences independently of ERP documents and sale snapshots."""

import json

from .contracts import DomainError


def _layout(db):
    row = db.execute("SELECT layout FROM menu_orders ORDER BY seq DESC LIMIT 1").fetchone()
    return json.loads(row[0]) if row and row[0] else None


def _record(db, actor, instant, layout):
    db.execute(
        "INSERT INTO menu_orders(actor_id,changed_at,layout) VALUES (?,?,?)",
        (actor, instant, json.dumps(layout, separators=(",", ":")) if layout else None),
    )


def _groups(items):
    # Namespace parent IDs: some ERP products and their first variant share an ID.
    groups = {}
    for item in items:
        category, product = item["category_id"], item["product_id"]
        groups.setdefault("categories", {})[category] = None
        groups.setdefault("products:" + category, {})[product] = None
        groups.setdefault("variants:" + product, {})[item["sku_id"]] = None
    return {key: list(ids) for key, ids in groups.items()}


def _extend(layout, menu):
    # Retain absent siblings. New arrivals follow existing ones in ERP order.
    sellable = (item for item in menu.values() if item["sellable"])
    groups = _groups(sorted(sellable, key=lambda item: item["category_order"]))
    changed = False
    for key, ids in groups.items():
        previous = layout.setdefault(key, [])
        known = set(previous)
        additions = [i for i in ids if i not in known]
        if additions:
            previous.extend(additions)
            changed = True
    return changed


def sync_menu_order(db, actor, instant, menu):
    layout = _layout(db)
    if layout is not None and _extend(layout, menu):
        _record(db, actor, instant, layout)


def reset_menu_order(db, actor, instant):
    if _layout(db) is not None:
        _record(db, actor, instant, None)


def save_menu_order(db, actor, instant, menu, hidden, sku_ids):
    if sku_ids is None:
        reset_menu_order(db, actor, instant)
        return
    visible = {sku for sku, item in menu.items() if item["sellable"] and sku not in hidden}
    if not visible or len(sku_ids) != len(visible) or set(sku_ids) != visible:
        raise DomainError("MENU_ORDER_INVALID")
    requested = _groups(menu[sku] for sku in sku_ids)
    # Only sibling permutations are legal. Reject interleaved categories or products.
    flattened = [
        sku
        for category in requested["categories"]
        for product in requested["products:" + category]
        for sku in requested["variants:" + product]
    ]
    if flattened != sku_ids:
        raise DomainError("MENU_ORDER_INVALID")
    layout = _layout(db) or {}
    _extend(layout, menu)
    for key, ids in requested.items():
        editable = set(ids)
        ordered = iter(ids)
        # Hidden and temporarily unavailable items keep their slots.
        layout[key] = [next(ordered) if i in editable else i for i in layout[key]]
    _record(db, actor, instant, layout)


def display_menu(db, menu):
    layout = _layout(db)
    items = [item for item in menu.values() if item["sellable"]]
    if layout is None:
        return items
    _extend(layout, menu)
    ranks = {key: {item: rank for rank, item in enumerate(ids)} for key, ids in layout.items()}

    def position(item):
        category, product = item["category_id"], item["product_id"]
        return (
            ranks["categories"][category],
            ranks["products:" + category][product],
            ranks["variants:" + product][item["sku_id"]],
        )

    return [
        dict(item, category_order=ranks["categories"][item["category_id"]])
        for item in sorted(items, key=position)
    ]

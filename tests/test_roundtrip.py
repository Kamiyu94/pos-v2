"""Live ERP imports only from the read-only sibling. Every DB and write is temporary."""

from copy import deepcopy

import pytest
from conftest import OWNER, WORKER
from test_exchange import check_adapter, check_layout

from pos_v2 import auth
from pos_v2.catalog import apply_menu, catalog, price_minor
from pos_v2.contracts import DomainError, canonical, digest
from pos_v2.db import connection, uid
from pos_v2.shifts import Shift


@pytest.fixture
def terminals(database):
    with connection(database, write=True) as db:
        owner = auth.login(db, "owner", OWNER, None)
        worker = auth.login(db, "worker", WORKER, None)
    shift = uid()
    return Shift(database, owner, uid(), shift), Shift(database, worker, uid(), shift)


def test_import_and_receipt(database, erp, terminals):
    cashier, kitchen = terminals
    with pytest.raises(DomainError, match="OWNER_REQUIRED"):
        apply_menu(database, kitchen.token, canonical(erp.doc))
    receipt = apply_menu(database, cashier.token, canonical(erp.doc))
    assert apply_menu(database, cashier.token, canonical(erp.doc)) == receipt
    with connection(database) as db:
        assert (
            receipt["destination_instance_id"]
            == db.execute("SELECT source_instance_id FROM store").fetchone()[0]
        )
        menu = catalog(db)
    small, large, draft = [menu[v["id"]] for v in erp.variants]
    assert small["price_minor"] == 6500 and large["price_minor"] == 8500
    assert small["sauces"] == erp.variants[0]["sauces"]
    assert small["sauces"][0]["quantity"] is None
    assert small["sauces"][0]["allow_omit"] and not large["sauces"][0]["allow_omit"]
    assert small["operating_quantities"][0]["kind"] == "range"
    assert large["operating_quantities"][0]["actual"] == "10"
    assert (
        draft["route"] == "cashier_drink" and draft["price_minor"] is None and not draft["sellable"]
    )
    cashier.open(uid(), {})
    with pytest.raises(DomainError, match="SKU_UNAVAILABLE"):
        cashier.pay_cash(uid(), uid(), [draft["sku_id"]], 10000)
    with pytest.raises(ValueError):
        erp.service.menu_receipt(erp.admin, {"receipt": dict(receipt, version=2)})


def test_menu_reject_invalid(database, erp, terminals):
    cashier, _ = terminals

    def apply(doc):
        return apply_menu(database, cashier.token, canonical(doc))

    doc = erp.doc
    apply(doc)
    changed = deepcopy(doc)
    changed["data"]["products"][0]["variants"][0]["price"] = "65.00"
    with pytest.raises(DomainError, match="MENU_HASH"):
        apply(changed)
    changed["content_hash"] = digest(changed["data"])
    with pytest.raises(DomainError, match="BATCH_CONFLICT"):
        apply(changed)
    with pytest.raises(DomainError, match="STALE"):
        apply(dict(changed, batch_id=uid()))
    with pytest.raises(DomainError, match="SOURCE_CHANGED"):
        apply(dict(changed, batch_id=uid(), version=2, source_instance_id=uid()))
    newer = dict(changed, batch_id=uid(), version=2)
    assert apply(newer)["version"] == 2
    newer["data"]["products"][0]["variants"][0]["ingredients"][0]["id"] = uid()
    with pytest.raises(DomainError, match="MENU_INVALID"):
        apply(dict(newer, version=3, batch_id=uid(), content_hash=digest(newer["data"])))
    with connection(database) as db:
        assert db.execute("SELECT max(version) FROM menu_imports").fetchone()[0] == 2
        assert catalog(db)[erp.variants[0]["id"]]["price_minor"] == 6500


def test_prices():
    assert [price_minor(v) for v in ("65", "65.00", "65.25", "0", None)] == [
        6500,
        6500,
        6525,
        0,
        None,
    ]
    for bad in ("65.001", "-1", "NaN", True, 65.0, ""):
        with pytest.raises(DomainError):
            price_minor(bad)


@pytest.mark.parametrize("exception", [False, True], ids=["normal", "exception"])
def test_erp_roundtrip(database, erp, terminals, exception, legacy, monkeypatch, tmp_path):
    cashier, kitchen = terminals
    receipt = apply_menu(database, cashier.token, canonical(erp.doc))
    assert erp.service.menu_receipt(erp.admin, {"receipt": receipt}) == receipt
    assert erp.service.menus(erp.admin)["exchange"]["synchronized"]
    cashier.open(uid(), {100000: 1})
    order, command = uid(), uid()
    sku = erp.variants[0]["id"]
    with pytest.raises(DomainError, match="OWNER_REQUIRED"):
        kitchen.pay_cash(command, order, [sku], 10000)
    payment = cashier.pay_cash(command, order, [sku], 10000)
    assert payment["change_minor"] == 3500
    assert cashier.pay_cash(command, order, [sku], 10000) == payment
    with pytest.raises(DomainError, match="IDEMPOTENCY_CONFLICT"):
        cashier.pay_cash(command, order, [sku], 20000)
    with pytest.raises(DomainError, match="ORDER_ALREADY_PAID"):
        cashier.pay_cash(uid(), order, [sku], 10000)
    with pytest.raises(DomainError, match="ORDER_NOT_READY"):
        cashier.handover(uid(), order)
    kitchen.complete(uid(), order)
    with pytest.raises(DomainError, match="待出餐"):
        cashier.count(uid(), {}, pending=0)
    cashier.handover(uid(), order)
    for pending in (None, True, 1):
        with pytest.raises(DomainError, match="SYNC_"):
            cashier.count(uid(), {}, pending=pending)
    with connection(database, write=True) as db:
        db.execute("INSERT INTO quarantined VALUES (?,?)", (uid(), "合成待查"))
    with pytest.raises(DomainError, match="SYNC_PENDING"):
        cashier.count(uid(), {}, pending=0)
    with connection(database, write=True) as db:
        db.execute("DELETE FROM quarantined")
    counted = {10000: 3, 1000: 1, 500: 1} if exception else {100000: 1, 5000: 1, 1000: 1, 500: 1}
    with pytest.raises(DomainError, match="COUNT_REQUIRED"):
        cashier.counted_balance()
    cashier.count(uid(), counted, pending=0)
    assert cashier.counted_balance()["difference_minor"] == (-75000 if exception else 0)
    with pytest.raises(DomainError, match="COUNT_LOCKED"):
        cashier.count(uid(), counted, pending=0)
    with pytest.raises(DomainError, match="SYNC_UNKNOWN"):
        cashier.close(uid(), {}, pending=None)
    if exception:
        with pytest.raises(DomainError, match="CLOSURE_STATUS_MISMATCH"):
            cashier.close(uid(), {}, pending=0)
        with pytest.raises(DomainError, match="APPROVAL_REQUIRED"):
            cashier.close(uid(), {}, pending=0, exception=True, password=OWNER)
        for password in (None, "incorrect"):
            with pytest.raises(DomainError, match="OWNER_CONFIRMATION_FAILED"):
                cashier.approve(uid(), "已逐項查核", password)
        cashier.approve(uid(), "已逐項查核", OWNER)
        for password in (None, "incorrect"):
            with pytest.raises(DomainError, match="OWNER_CONFIRMATION_FAILED"):
                cashier.close(uid(), {}, pending=0, exception=True, password=password)
    close_id = uid()

    def close():
        return cashier.close(
            close_id,
            {500: 1},
            pending=0,
            exception=exception,
            password=OWNER if exception else None,
        )

    closing = close()
    assert close() == closing
    with pytest.raises(DomainError, match="SHIFT_NOT_OPEN"):
        cashier.pay_cash(uid(), uid(), [sku], 10000)
    raw = cashier.export()
    pack = erp.package.inspect_package(raw)
    checked = check_layout(raw, legacy, monkeypatch)
    check_adapter(raw, checked, legacy.adapter, tmp_path, legacy)
    old = erp.package.inspect_package(legacy.last_package[0])
    assert old["closings"][0]["bank_reconciliation"] is None
    assert old["closings"][0]["difference_minor"] == closing["difference_minor"]
    assert checked["manifest_sha256"] == pack["digest"]
    manifest = pack["manifest"]
    assert manifest["coverage"]["complete"] is True and manifest["coverage"]["unresolved_ids"] == []
    status = "exception" if exception else "normal"
    assert manifest["closure_status"] == manifest["closure_refs"][0]["status"] == status
    assert pack["data"]["closing_snapshots"] == [closing]
    assert closing["expected_minor"] == 106500
    assert closing["actual_minor"] == (31500 if exception else 106500)
    assert closing["difference_minor"] == (-75000 if exception else 0)
    assert closing["withdrawn_minor"] == closing["actual_minor"] - 500
    events = pack["data"]["events"]
    assert sum(e["effects"]["cash_delta_minor"] for e in events) == 6500
    assert sum(e["event_type"] == "payment_confirmed" for e in events) == 1
    assert sum(e["event_type"] == "closing_recorded" for e in events) == 1
    (snapshot,) = pack["data"]["order_snapshots"]
    if exception:
        assert closing["exceptions"][0]["reason"] == "已逐項查核"
        assert events[-1]["authorized_by_id"] == events[-1]["actor_id"]
        with pytest.raises(ValueError, match="正常關帳"):
            erp.package.normalize_order(pack, snapshot)
    else:
        result = erp.package.normalize_order(pack, snapshot)
        assert result["gross"] == 6500 and result["order"] == order
        assert result["lines"] == [
            {"product_id": sku, "catalog_version": erp.product["version_id"], "quantity": 1}
        ]


def test_fractional_recipe_and_price(database, erp, terminals):
    import json

    cashier, _ = terminals
    product = deepcopy(erp.product)
    product.pop("effective_at")
    product["variants"][0]["price"] = "65.25"
    product["variants"][0]["ingredients"][0]["minimum"] = 6.25
    erp.service.save_menu(erp.admin, product)
    doc = erp.service.export_menu(erp.admin)
    receipt = apply_menu(database, cashier.token, json.dumps(doc).encode())
    assert erp.service.menu_receipt(erp.admin, {"receipt": receipt}) == receipt
    sku = erp.variants[0]["id"]
    with connection(database) as db:
        item = catalog(db)[sku]
        assert item["price_minor"] == 6525 and item["operating_quantities"][0]["minimum"] == "6.25"
    cashier.open(uid(), {})
    with pytest.raises(DomainError, match="WHOLE_YUAN"):
        cashier.pay_cash(uid(), uid(), [sku], 10000)
    with connection(database) as db:
        assert db.execute("SELECT count(*) FROM events").fetchone()[0] == 1


def test_stable_skus_and_sequence_across_shifts(database, erp, terminals):
    cashier, kitchen = terminals
    apply_menu(database, cashier.token, canonical(erp.doc))
    skus = [v["id"] for v in erp.variants[:2]]
    end = 0
    for step in range(2):
        if step:
            shift = uid()
            cashier = Shift(database, cashier.token, cashier.device, shift)
            kitchen = Shift(database, kitchen.token, kitchen.device, shift)
        cashier.open(uid(), {})
        order = uid()
        cashier.pay_cash(uid(), order, skus, 15000)
        kitchen.complete(uid(), order)
        cashier.handover(uid(), order)
        cashier.count(uid(), {10000: 1, 5000: 1}, pending=0)
        cashier.close(uid(), {5000: 1}, pending=0)
        pack = erp.package.inspect_package(cashier.export())
        assert pack["manifest"]["sequence_from_exclusive"] == end
        end = pack["manifest"]["sequence_to_inclusive"]
        (snapshot,) = pack["data"]["order_snapshots"]
        result = erp.package.normalize_order(pack, snapshot)
        assert [line["product_id"] for line in result["lines"]] == skus
        assert result["gross"] == 15000 and result["order"] == order
        with connection(database) as db:
            assert (
                db.execute("SELECT retained FROM shifts WHERE id=?", (cashier.id,)).fetchone()[0]
                == canonical([{"denomination_minor": 5000, "count": 1}]).decode()
            )


def test_recount_and_sequential_revisions(database, erp, terminals, legacy, tmp_path, monkeypatch):
    cashier, kitchen = terminals
    apply_menu(database, cashier.token, canonical(erp.doc))
    cashier.open(uid(), {})
    order = uid()
    cashier.pay_cash(uid(), order, [v["id"] for v in erp.variants[:2]], 15000)
    kitchen.complete(uid(), order)
    cashier.handover(uid(), order)
    with pytest.raises(DomainError, match="COUNT_REQUIRED"):
        cashier.recount(uid(), {}, pending=0)
    initial = cashier.count(uid(), {10000: 1}, pending=0)
    assert cashier.counted_balance()["difference_minor"] == -5000
    key = uid()
    latest = cashier.recount(key, {10000: 1, 5000: 1}, pending=0)
    assert cashier.recount(key, {10000: 1, 5000: 1}, pending=0) == latest
    assert latest["phase"] == "recount" and latest["previous_count_id"] == initial["count_id"]
    with pytest.raises(DomainError, match="RECOUNT_LIMIT"):
        cashier.recount(uid(), {}, pending=0)
    assert cashier.counted_balance()["difference_minor"] == 0
    closing = cashier.close(uid(), {5000: 1}, pending=0)
    assert closing["status"] == "normal" and closing["count"] == latest
    with pytest.raises(DomainError, match="SHIFT_NOT_OPEN"):
        cashier.recount(uid(), {}, pending=0)
    raw = cashier.export()
    package = erp.package.inspect_package(raw)
    data = package["data"]
    assert erp.package.normalize_order(package, data["order_snapshots"][0])["gross"] == 15000
    assert [e["payload"] for e in data["events"] if e["event_type"] == "cash_counted"] == [
        initial,
        latest,
    ]
    for entity in (cashier.id, order):
        assert [e["entity_revision"] for e in data["events"] if e["entity_id"] == entity] == [
            1,
            2,
            3,
            4,
            5,
        ]
    check_adapter(raw, check_layout(raw, legacy, monkeypatch), legacy.adapter, tmp_path, legacy)


def test_recount_requires_new_approval_even_for_same_difference(terminals):
    cashier, _ = terminals
    cashier.open(uid(), {10000: 1})
    cashier.count(uid(), {}, pending=0)
    cashier.approve(uid(), "初點查核", OWNER)
    second = cashier.recount(uid(), {}, pending=0)
    with pytest.raises(DomainError, match="APPROVAL_REQUIRED"):
        cashier.close(uid(), {}, pending=0, exception=True, password=OWNER)
    assert cashier.approve(uid(), "覆點查核", OWNER)["count_id"] == second["count_id"]
    result = cashier.close(uid(), {}, pending=0, exception=True, password=OWNER)
    assert result["exceptions"][0]["reason"] == "覆點查核"

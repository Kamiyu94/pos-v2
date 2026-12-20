"""Synthetic field cases. No store documents, credentials or ledgers are required."""

from copy import deepcopy

import pytest
from conftest import OWNER, WORKER
from test_online import client, post, state

from pos_v2 import archive, auth
from pos_v2.api import create_app
from pos_v2.catalog import apply_menu
from pos_v2.contracts import DomainError, canonical, digest
from pos_v2.db import connection, uid
from pos_v2.realtime import fulfillment
from pos_v2.realtime import state as live
from pos_v2.reports import daily
from pos_v2.shifts import Shift


def _menu(doc):
    # Reconstruct the published aggregate and per-order totals, without copying store data.
    items = [
        ("麵線", "大腸麵線", "小碗", 50),
        ("麵線", "大腸麵線", "大碗", 65),
        ("麵線", "蚵仔麵線", "小碗", 55),
        ("麵線", "四喜麵線", "大碗", 110),
        ("麵線", "豪華麵線", "大碗", 85),
        ("麵線", "綜合羹麵線", "大碗", 65),
        ("羹湯", "綜合羹湯", "大碗", 65),
        ("飲品", "紅茶", "單杯", 20),
        ("飲品", "檸檬汁", "單瓶", 50),
        ("飲品", "金桔檸檬汁", "單瓶", 50),
    ]
    data = doc["data"]
    cats = {name: uid() for name in ("麵線", "羹湯", "小菜", "飲品")}
    data["categories"] = [{"id": id_, "name": name, "active": True} for name, id_ in cats.items()]
    model = data["products"][0]
    skus = []
    data["products"] = []
    for category, name, size, price in items:
        product = deepcopy(model)
        sku = uid()
        product.update(id=sku, version_id=uid(), category_id=cats[category], name=name)
        v = product["variants"][0]
        v.update(
            id=sku,
            name=size,
            price=str(price),
            route="cashier_drink" if category == "飲品" else "kitchen",
        )
        product["variants"] = [v]
        data["products"].append(product)
        skus.append(sku)
    doc["content_hash"] = digest(data)
    return skus


def _refund(cashier, row, keys):
    oid, rev = row["id"], row["revision"]
    amount = cashier.quote_refund(oid, rev, keys)["refund_minor"]
    result = cashier.approve_refund(uid(), oid, rev, keys, amount, "合成取消", OWNER)
    return result["refund_id"]


def test_day_reconciles_two_remakes_two_banks_and_cash_refunds(database, erp):
    sid = uid()
    with connection(database, write=True) as db:
        cashier = Shift(database, auth.login(db, "owner", OWNER, None), uid(), sid)
        kitchen = Shift(database, auth.login(db, "worker", WORKER, None), uid(), sid)
    create_app(database, "https://example.test")
    skus = _menu(erp.doc)
    apply_menu(database, cashier.token, canonical(erp.doc))
    cashier.open(uid(), {100000: 5})
    # 27 portions, 7 cancelled, 2 free remakes. The last item of #007 is refunded in cash.
    orders = [
        [0, 1, 1, 7],
        [0, 1, 7],
        [7, 8],
        [7, 8],
        [2, 4],
        [1, 3, 4, 5],
        [4, 6, 9, 2],
        [2, 4],
        [4, 1, 7, 2],
    ]
    for n, items in enumerate(orders, 1):
        oid = uid()
        lines = [skus[i] for i in items]
        if n in (6, 7):
            suffix = str(1000 + n)
            cashier.pay(uid(), oid, lines, bank_suffix=suffix)
            cashier.check_bank(oid, suffix, 32500 if n == 6 else 25500)
        else:
            cashier.pay_cash(uid(), oid, lines, 50000)
        if n >= 7:
            row = live(database, cashier.token)["orders"][-1]
            keys = [i["id"] for i in row["lines"]]
            refund = _refund(cashier, row, keys[-1:] if n == 7 else keys)
            if n == 7:
                before = daily(database, cashier.token)
                assert before["totals"]["pending"] == 5500
                assert before["totals"]["refund"] == 0
                assert before["shifts"][0]["transfers"][-1]["amount"] == 25500
                assert "opening_minor" not in before["shifts"][0]
                assert before["totals"]["product_amount"] == 114000
            cashier.deliver_refund(uid(), oid, refund)
        if n >= 8:
            continue
        if any(i < 7 for i in items):
            kitchen.complete(uid(), oid)
        if any(i >= 7 for i in items):
            cashier.progress(uid(), oid, "complete_drinks")
        cashier.handover(uid(), oid)
        if n in (4, 5):
            row = live(database, cashier.token)["orders"][-1]
            cashier.remake(uid(), oid, row["revision"], [row["lines"][0]["id"]], "漏做")
            if n == 4:
                cashier.progress(uid(), oid, "complete_drinks")
            else:
                kitchen.complete(uid(), oid)
            cashier.handover(uid(), oid)
    cashier.count(uid(), {100000: 5, 10000: 4, 1000: 4}, pending=0)
    cashier.recount(uid(), {50000: 5, 10000: 16, 5000: 21, 1000: 41, 500: 20}, pending=0)
    cashier.approve(uid(), "覆點後溢收", OWNER)
    check = cashier.reconcile_bank(uid(), 58000)
    cashier.close(
        uid(),
        {50000: 4, 10000: 15, 5000: 20, 1000: 40, 500: 20},
        pending=0,
        exception=True,
        password=OWNER,
        bank_check_id=check["check_id"],
    )
    before = archive.download(database, cashier.token, cashier.id)
    result = daily(database, cashier.token)
    assert result["totals"] == {
        "sales": 9,
        "valid": 7,
        "cancelled": 2,
        "partial": 1,
        "received": 156000,
        "refund": 42000,
        "pending": 0,
        "cash": 56000,
        "bank": 58000,
        "revenue": 114000,
        "quantity": 20,
        "product_amount": 114000,
        "addon_amount": 0,
        "cancelled_items": 7,
        "remade_items": 2,
    }
    assert [(g["name"], g["quantity"], g["amount"]) for g in result["categories"]] == [
        ("麵線", 12, 84500),
        ("羹湯", 1, 6500),
        ("小菜", 0, 0),
        ("飲品", 7, 23000),
    ]
    assert result["categories"][0]["sizes"] == {"大碗": 9, "小碗": 3}
    assert [r["order"] for r in result["remakes"]] == ["004", "005"]
    assert [r["amount"] for r in result["refunds"]] == [5500, 14000, 22500]
    row = result["shifts"][0]
    assert [c["difference_minor"] for c in row["counts"]] == [-12000, 10000]
    assert row["counts"][1]["approval"]["actor"] == "owner"
    assert row["counts"][1]["approval"]["reason"] == "覆點後溢收"
    assert row["withdrawn_minor"] == 66000
    assert row["transfers"][1] == {
        "number": "007",
        "suffix": "1007",
        "amount": 25500,
        "refund": 5500,
        "pending": 0,
        "checked": True,
    }
    assert archive.download(database, cashier.token, cashier.id) == before
    assert len(fulfillment(database, kitchen.token)["shifts"][0]["orders"]) == 9
    assert all(
        "bank_suffix" not in o for o in fulfillment(database, kitchen.token)["shifts"][0]["orders"]
    )
    with pytest.raises(DomainError, match="OWNER_REQUIRED"):
        daily(database, kitchen.token)
    next_shift = Shift(database, cashier.token, cashier.device, uid())
    next_shift.open(uid(), {50000: 10})
    assert daily(database, cashier.token)["totals"] == result["totals"]
    assert daily(database, cashier.token, shift_id=next_shift.id)["totals"]["revenue"] == 0


@pytest.mark.anyio
async def test_daily_owner_scope_and_versioned_menu(database, erp):
    app = create_app(database, "https://pos.test")
    async with client(app) as c:
        url = "/api/reports/daily"
        assert (await c.get(url)).status_code == 401

        await post(c, "login", username="worker", password=WORKER)
        assert (await c.get(url)).status_code == 403
        await post(c, "login", username="owner", password=OWNER)
        assert (await c.get(url + "?business_date=2000-01-01")).json()["shifts"] == []
        assert (await c.get(url + "?business_date=2025-02-30")).status_code == 422
        assert (await c.get(url + "?shift_id=" + uid())).status_code == 400
        sid = uid()
        await post(c, "menu", **erp.doc)
        await post(c, "shifts/open", command_id=uid(), shift_id=sid, counts={})
        sku = (await state(c))["menu"][0]
        old_name = sku["category_name"]
        for price in (65, 75):
            line = {k: sku[k] for k in ("sku_id", "catalog_version_id")}
            await post(
                c,
                "payments",
                command_id=uid(),
                order_id=uid(),
                shift_id=sid,
                lines=[line],
                method="cash",
                expected_minor=price * 100,
                tendered_minor=10000,
            )
            if price == 65:
                data = erp.doc["data"]
                product = data["products"][0]
                product["version_id"] = uid()
                product["variants"][0]["price"] = "75"
                product["variants"][0]["ingredients"][0].update(minimum="7", maximum="9")
                for category in data["categories"]:
                    if category["id"] == sku["category_id"]:
                        category["name"] = "新分類"
                await post(
                    c, "menu", **dict(erp.doc, batch_id=uid(), version=2, content_hash=digest(data))
                )
                sku = (await state(c))["menu"][0]
        data = (await c.get(url)).json()
        assert data["totals"]["revenue"] == 14000
        assert [(g["name"], g["amount"]) for g in data["categories"] if g["quantity"]] == [
            (old_name, 6500),
            ("新分類", 7500),
        ]
        rows = (await state(c))["orders"]
        assert "6–8" in rows[0]["lines"][0]["recipe"]["ingredients"][0]
        assert "7–9" in rows[1]["lines"][0]["recipe"]["ingredients"][0]


@pytest.mark.anyio
async def test_concurrent_refund_and_completion_replay(database, erp):
    """Two stations submit the same revision. Only one mutation may win."""
    import asyncio

    app = create_app(database, "https://pos.test")
    async with client(app) as c, client(app) as k:
        await post(c, "login", username="owner", password=OWNER)
        await post(k, "login", username="worker", password=WORKER)
        await post(c, "menu", **erp.doc)
        sid, oid = uid(), uid()
        await post(c, "shifts/open", command_id=uid(), shift_id=sid, counts={})
        m = (await state(c))["menu"][0]
        await post(
            c,
            "payments",
            command_id=uid(),
            shift_id=sid,
            order_id=oid,
            method="cash",
            lines=[{key: m[key] for key in ("sku_id", "catalog_version_id")}],
            expected_minor=6500,
            tendered_minor=6500,
        )
        order = (await state(c))["orders"][0]
        base = {"order_id": oid, "shift_id": sid, "revision": order["revision"]}
        refund = dict(
            base,
            command_id=uid(),
            item_ids=[order["lines"][0]["id"]],
            amount_minor=6500,
            reason="同時取消測試",
            password=OWNER,
        )
        complete = dict(base, command_id=uid(), action="complete")
        a, b = await asyncio.gather(
            c.post("/api/refunds/approve", json=refund), k.post("/api/progress", json=complete)
        )
        assert sorted([a.status_code, b.status_code]) == [200, 409]
        if a.status_code == 409:
            refund["revision"] = (await state(c))["orders"][0]["revision"]
        approved = await post(c, "refunds/approve", **refund)
        assert await post(c, "refunds/approve", **refund) == approved
        delivery = {
            "shift_id": sid,
            "order_id": oid,
            "refund_id": approved["refund_id"],
            "command_id": uid(),
        }
        for _ in range(2):
            await post(c, "refunds/deliver", **delivery)
        data = (await c.get("/api/reports/daily")).json()
        assert len(data["refunds"]) == 1
        assert data["totals"]["refund"] == 6500
        assert data["totals"]["quantity"] == data["totals"]["revenue"] == 0
        assert (await state(k))["orders"][0]["status"] == "cancelled"
        await post(c, "shifts/count", command_id=uid(), shift_id=sid, counts={}, pending=0)
        count = (await state(c))["balance"]["count"]
        await post(
            c,
            "shifts/close",
            command_id=uid(),
            shift_id=sid,
            counts={},
            pending=0,
            count_id=count["count_id"],
        )
        await post(c, "menu/clear", cursor=(await state(c))["cursor"], pending=0, password=OWNER)
        archived = (await c.get("/api/reports/daily")).json()
        assert archived["categories"] == data["categories"] and archived["categories"]
        assert archived["totals"] == data["totals"]

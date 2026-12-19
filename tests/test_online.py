import asyncio
import json
import sqlite3
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import httpx
import pytest
from conftest import OWNER, WORKER
from test_exchange import check_adapter, check_layout
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

from pos_v2 import auth
from pos_v2.api import create_app
from pos_v2.catalog import apply_menu, historical_item
from pos_v2.contracts import DomainError, canonical
from pos_v2.db import connection, uid
from pos_v2.shifts import Shift

ORIGIN = "https://pos.test"
pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend():
    return "asyncio"


def client(app, origin=ORIGIN, ip="127.0.0.1"):
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, client=(ip, 12345)),
        base_url=origin,
        headers={"Origin": ORIGIN},
    )


async def post(api, url, expected=200, **body):
    result = await api.post("/api/" + url, json=body)
    assert result.status_code == expected, result.text
    return result.json()


async def state(api):
    result = await api.get("/api/state")
    assert result.status_code == 200, result.text
    return result.json()


@pytest.fixture
async def shop(database, erp):
    app = create_app(database, ORIGIN)
    async with client(app) as c, client(app) as k:
        await post(c, "login", username="owner", password=OWNER)
        await post(k, "login", username="worker", password=WORKER)
        receipt = await post(c, "menu", **erp.doc)
        erp.service.menu_receipt(erp.admin, {"receipt": receipt})
        sid = uid()
        opened = await post(c, "shifts/open", command_id=uid(), shift_id=sid, counts={"10000": 1})
        menu = (await state(c))["menu"]
        lines = [{key: m[key] for key in ("sku_id", "catalog_version_id")} for m in menu]
        pay = {
            "command_id": uid(),
            "shift_id": sid,
            "order_id": uid(),
            "method": "cash",
            "expected_minor": 15000,
            "lines": lines,
            "tendered_minor": 20000,
        }
        from pos_v2.realtime import terminal

        token = c.cookies[auth.COOKIE]
        with connection(database) as db:
            shift = Shift(database, token, terminal(db, auth.current(db, token)), sid)
        assert opened["shift_id"] == sid
        yield SimpleNamespace(c=c, k=k, sid=sid, shift=shift, pay=pay, app=app)


def order(shop, revision):
    return {
        "command_id": uid(),
        "shift_id": shop.sid,
        "order_id": shop.pay["order_id"],
        "revision": revision,
    }


@pytest.mark.parametrize("flags", [[], ["--proxy-headers", "--forwarded-allow-ips=127.0.0.1"]])
async def test_proxy_and_unauthenticated(database, monkeypatch, flags):
    from pos_v2.__main__ import main

    monkeypatch.setattr("sys.argv", ["pos_v2", "serve", str(database), "--origin", ORIGIN, *flags])
    with patch("uvicorn.run") as startup:
        main()
    args = startup.call_args
    assert args.kwargs["proxy_headers"] and args.kwargs["forwarded_allow_ips"] == "127.0.0.1"
    assert args.kwargs["host"] == "127.0.0.1"
    app = ProxyHeadersMiddleware(args.args[0], trusted_hosts=args.kwargs["forwarded_allow_ips"])
    for ip, expected in (("127.0.0.1", 200), ("192.168.1.30", 403)):
        async with client(app, "http://pos.test", ip) as api:
            result = await api.get("/api/health", headers={"X-Forwarded-Proto": "https"})
            assert result.status_code == expected
    async with client(app) as api:
        for name in ("state", "events", "fulfillment"):
            assert (await api.get("/api/" + name)).status_code == 401


class Feed:
    """Exercise real streaming ASGI responses, including cancellation and reconnect."""

    def __init__(self, shop, api, last=None):
        self.queue = asyncio.Queue()
        self.app = shop.app
        self.headers = [
            (b"host", b"pos.test"),
            (b"cookie", f"{auth.COOKIE}={api.cookies[auth.COOKIE]}".encode()),
        ]
        if last:
            self.headers.append((b"last-event-id", last.encode()))

    async def __aenter__(self):
        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "GET",
            "scheme": "https",
            "path": "/api/events",
            "query_string": b"",
            "headers": self.headers,
            "client": ("127.0.0.1", 1),
        }

        async def receive():
            await asyncio.Event().wait()

        async def send(msg):
            if msg["type"] == "http.response.start":
                assert msg["status"] == 200
                assert dict(msg["headers"])[b"content-type"].startswith(b"text/event-stream")
            elif msg.get("body"):
                await self.queue.put(msg["body"].decode())

        self.task = asyncio.create_task(self.app(scope, receive, send))
        return self

    async def next(self):
        msg = await asyncio.wait_for(self.queue.get(), 4)
        if "expired" in msg:
            return "expired"
        return msg.split("data: ")[1].strip()

    async def __aexit__(self, *args):
        self.task.cancel()
        await asyncio.gather(self.task, return_exceptions=True)


async def test_clear_menu_guards(shop, database):
    c, k = shop.c, shop.k
    before = await state(c)
    body = {"password": OWNER, "cursor": before["cursor"], "pending": 0}
    assert "menu_version" not in await state(k)
    assert (await post(k, "menu/clear", 403, **body))["error"] == "OWNER_REQUIRED"
    assert (await post(c, "menu/clear", 400, **body))["error"] == "SHIFT_EXISTS"
    assert (await state(c))["menu"] == before["menu"]
    shop.shift.count(uid(), {10000: 1}, pending=0)
    shop.shift.close(uid(), {}, pending=0)
    body["cursor"] = (await state(c))["cursor"]
    for fields, code, status in [
        ({"password": "wrong"}, "OWNER_CONFIRMATION_FAILED", 403),
        ({"pending": None}, "SYNC_UNKNOWN", 400),
        ({"pending": 1}, "SYNC_PENDING", 400),
        ({"pending": False}, "INVALID_INPUT", 422),
        ({"cursor": before["cursor"]}, "MENU_RESET_STALE", 400),
    ]:
        assert (await post(c, "menu/clear", status, **(body | fields)))["error"] == code
    with connection(database, write=True) as db:
        db.execute("INSERT INTO quarantined VALUES (?,?)", (uid(), "待查"))
    assert (await post(c, "menu/clear", 400, **body))["error"] == "SYNC_PENDING"
    assert (await state(c))["menu"] == before["menu"]
    with connection(database) as db:
        assert not db.execute("SELECT 1 FROM cleared_menu_imports").fetchone()


async def visibility(api, items, hidden=True):
    return {
        "menu_token": (await state(api))["menu_token"],
        "sku_ids": items,
        "hidden": hidden,
        "password": OWNER,
    }


async def test_visibility_owner_atomic_and_audited(shop, database):
    c, k = shop.c, shop.k
    before = await state(c)
    ids = [m["sku_id"] for m in before["menu"]]
    request = await visibility(c, ids)
    path = "menu/visibility"
    await post(k, path, 403, **request)
    await post(c, path, 403, **dict(request, password="wrong"))
    for selection, status in [([], 422), (ids * 2, 400), (ids + [uid()], 400)]:
        await post(c, path, status, **dict(request, sku_ids=selection))
    assert await state(c) == before
    async with Feed(shop, k) as feed:
        assert await feed.next() == before["cursor"]
        assert await post(c, path, **request) == {"changed": 2}
        assert await feed.next() == (await state(c))["cursor"]
    assert not (await state(c))["menu"]
    kitchen = await state(k)
    assert not kitchen["menu"] and "removed_menu" not in kitchen and "menu_token" not in kitchen
    assert (await post(c, path, 400, **request))["error"] == "MENU_SELECTION_STALE"
    await post(c, path, **await visibility(c, ids, False))
    assert (await state(c))["menu"] == before["menu"]
    await post(c, path, 400, **request)
    with connection(database) as db:
        changes = db.execute("SELECT * FROM menu_changes ORDER BY seq").fetchall()
        assert [r["hidden"] for r in changes] == [1, 0]
        for row in changes:
            assert row["actor_id"] == before["actor"]["id"] and row["changed_at"]
            assert [m["sku_id"] for m in json.loads(row["items"])] == ids
            assert OWNER not in str(tuple(row))


async def test_erp_category_changes_across_imports(shop, erp):
    from datetime import UTC, datetime, timedelta

    service, admin = erp.service, erp.admin
    original = erp.product["category_id"]
    extra = {"id": uid(), "name": "季節限定", "active": True}

    async def publish(categories):
        service.save_menu_reference(
            admin,
            {
                "type": "categories",
                "categories": categories,
                "revision": service.menu_reference(admin)["category_revision"],
            },
        )
        receipt = await post(shop.c, "menu", **service.export_menu(admin))
        service.menu_receipt(admin, {"receipt": receipt})

    categories = [extra, *service.menu_reference(admin)["categories"]]
    categories[1]["name"] = "招牌麵線"
    # While the next price is scheduled, the category list still changes immediately.
    service.save_menu(
        admin, dict(erp.product, effective_at=(datetime.now(UTC) + timedelta(days=1)).isoformat())
    )
    await publish(categories)
    for api in (shop.c, shop.k):
        menu = (await state(api))["menu"]
        assert len(menu) == 2
        assert all(
            (m["category_id"], m["category_name"], m["category_order"]) == (original, "招牌麵線", 1)
            for m in menu
        )
    assert (await state(shop.c))["menu"][0]["catalog_version_id"] == erp.product["version_id"]

    service.save_menu(
        admin,
        {
            "name": "限定麵線",
            "category_id": extra["id"],
            "status": "published",
            "sauce_policy": "allow_pending",
            "no_ingredients": True,
            "no_sauces": True,
            "variants": [{"name": "單份", "price": "80", "status": "published"}],
        },
    )
    categories[1]["active"] = False
    await publish(categories)
    for api in (shop.c, shop.k):
        menu = (await state(api))["menu"]
        assert [(m["category_id"], m["category_name"], m["category_order"]) for m in menu] == [
            (extra["id"], "季節限定", 0)
        ]


async def test_visibility_follows_sku_across_import_and_restart(shop, database, erp):
    from copy import deepcopy

    c = shop.c
    small, large = [m["sku_id"] for m in (await state(c))["menu"]]
    shop.shift.availability(uid(), small, True)
    await post(c, "menu/visibility", **await visibility(c, [small]))
    old_restore = await visibility(c, [small], False)
    assert [m["sku_id"] for m in (await state(c))["menu"]] == [large]
    with pytest.raises(DomainError, match="SKU_UNAVAILABLE"):
        shop.shift.availability(uid(), small, False)
    product = deepcopy(erp.product)
    product.pop("effective_at")
    product["name"] = "改名麵線"
    product["variants"][0]["price"] = "70"
    extra = dict(product["variants"][0], name="特大", price="100")
    extra.pop("id")
    product["variants"].append(extra)
    erp.service.save_menu(erp.admin, product)
    doc = erp.service.export_menu(erp.admin)
    receipt = await post(c, "menu", **doc)
    assert erp.service.menu_receipt(erp.admin, {"receipt": receipt}) == receipt
    await post(c, "menu/visibility", 400, **old_restore)
    async with client(create_app(database, ORIGIN)) as restarted:
        await post(restarted, "login", username="owner", password=OWNER)
        fresh = await state(restarted)
        assert {m["size"] for m in fresh["menu"]} == {"大", "特大"}
        assert fresh["removed_menu"][0]["sku_id"] == small
        await post(restarted, "menu/visibility", **await visibility(restarted, [small], False))
        restored = next(m for m in (await state(restarted))["menu"] if m["sku_id"] == small)
        assert restored["name"] == "改名麵線" and restored["price_minor"] == 7000
        assert restored["sold_out"]


async def test_visibility_does_not_change_paid_orders(shop, erp):
    c, k = shop.c, shop.k
    ack = await post(c, "payments", **shop.pay)
    before = (await state(k))["orders"]
    await post(c, "menu/visibility", **await visibility(c, [shop.pay["lines"][0]["sku_id"]]))
    assert (await state(k))["orders"] == before
    assert await post(c, "payments", **shop.pay) == ack
    await post(k, "progress", action="complete", **order(shop, 2))
    await post(c, "handover", **order(shop, 4))
    shop.shift.count(uid(), {10000: 2, 5000: 1}, pending=0)
    shop.shift.close(uid(), {}, pending=0)
    pack = erp.package.inspect_package(shop.shift.export())
    assert erp.package.normalize_order(pack, pack["data"]["order_snapshots"][0])["gross"] == 15000


async def test_menu_clear_rollback(database, erp):
    async with client(create_app(database, ORIGIN)) as c:
        await post(c, "login", username="owner", password=OWNER)
        receipt = await post(c, "menu", **erp.doc)
        with connection(database, write=True) as db:
            db.execute("INSERT INTO availability VALUES (?,1,1)", (erp.variants[0]["id"],))
            db.execute("""CREATE TRIGGER fail_cleanup BEFORE DELETE ON availability
                         BEGIN SELECT RAISE(ABORT,'test rollback'); END""")
        before = await state(c)
        with pytest.raises(sqlite3.IntegrityError, match="test rollback"):
            await post(c, "menu/clear", password=OWNER, cursor=before["cursor"], pending=0)
        assert await state(c) == before
        assert await post(c, "menu", **erp.doc) == receipt
        with connection(database) as db:
            assert not db.execute("SELECT 1 FROM cleared_menu_imports").fetchone()


async def test_demo_to_erp_after_closed_sale(database, erp):
    # Simulate the installed ledger before the new server adds its archive table.
    demo = json.loads(
        (Path(__file__).resolve().parents[1] / "docs/phase-2/demo-menu.json").read_bytes()
    )
    with connection(database, write=True) as db:
        token = auth.login(db, "owner", OWNER, None)
    receipt = apply_menu(database, token, canonical(demo))
    apply_menu(database, token, canonical(dict(demo, version=5, batch_id=uid())))
    shift = Shift(database, token, uid(), uid())
    shift.open(uid(), {})
    item = demo["data"]["products"][0]
    sku, order = item["variants"][0]["id"], uid()
    shift.pay_cash(uid(), order, [sku], 6500)
    shift.complete(uid(), order)
    shift.handover(uid(), order)
    shift.availability(uid(), sku, True)
    shift.count(uid(), {5000: 1, 1000: 1, 500: 1}, pending=0)
    shift.close(uid(), {}, pending=0)

    app = create_app(database, ORIGIN)
    async with client(app) as c, client(app) as k:
        await post(c, "login", username="owner", password=OWNER)
        await post(k, "login", username="worker", password=WORKER)
        assert (await post(c, "menu", 400, **erp.doc))["error"] == "MENU_SOURCE_CHANGED"
        await post(c, "menu/visibility", **await visibility(c, [sku]))
        old = await state(c)
        assert old["menu_version"] == 5
        report = (await c.get("/api/reports")).json()
        history = (await records(k))["shifts"]
        url = f"/api/shifts/{shift.id}/export"
        original = (await c.get(url)).content
        erp.package.inspect_package(original)
        body = {"password": OWNER, "cursor": old["cursor"], "pending": 0}
        async with Feed(SimpleNamespace(app=app), k) as feed:
            assert await feed.next() == old["cursor"]
            assert await post(c, "menu/clear", **body) == {"cleared": True}
            empty = await state(c)
            assert empty["menu"] == [] and empty["menu_version"] is None
            assert await feed.next() == empty["cursor"]
            new = await post(c, "menu", **erp.doc)
            assert erp.service.menu_receipt(erp.admin, {"receipt": new}) == new
            latest = await state(c)
            assert await feed.next() == latest["cursor"]
        assert latest["menu_version"] == erp.doc["version"] == 1
        assert (await post(c, "menu/clear", 400, **body))["error"] == "MENU_RESET_STALE"
        assert (await state(c))["menu"] == latest["menu"]
        assert (await c.get("/api/reports")).json() == report
        assert (await c.get(url)).content == original
        assert (await records(k))["shifts"] == history
    with connection(database) as db:
        rows = db.execute("SELECT * FROM cleared_menu_imports ORDER BY version").fetchall()
        assert [r["version"] for r in rows] == [1, 5]
        assert json.loads(rows[0]["document"]) == demo
        assert json.loads(rows[0]["receipt"]) == receipt
        assert rows[0]["cleared_by"] == old["actor"]["id"]
        assert not db.execute("SELECT 1 FROM availability").fetchone()
        assert not db.execute("SELECT 1 FROM hidden_skus").fetchone()
        assert db.execute("SELECT count(*) FROM menu_changes").fetchone()[0] == 1
        with pytest.raises(DomainError, match="MENU_CHANGED"):
            historical_item(db, sku, item["version_id"])


async def records(api, day=None):
    result = await api.get("/api/fulfillment", params={"business_date": day} if day else {})
    assert result.status_code == 200, result.text
    return result.json()


async def test_fulfillment_by_business_day_and_shift(shop):
    c, k = shop.c, shop.k
    day = (await state(c))["today"]
    assert (await k.get("/api/fulfillment?business_date=2026-02-30")).status_code == 422
    await post(c, "payments", **shop.pay)
    await post(k, "progress", action="complete", **order(shop, 2))
    await post(c, "handover", **order(shop, 4))
    shop.shift.count(uid(), {10000: 2, 5000: 1}, pending=0)
    shop.shift.close(uid(), {}, pending=0)
    closed = (await records(k))["shifts"][0]
    assert closed["closed"] and closed["id"] == shop.sid
    assert closed["totals"] == {
        "cash": 15000,
        "bank": 0,
        "revenue": 15000,
        "refund": 0,
        "pending": 0,
    }
    first = closed["orders"][0]
    assert first["status"] == "handed" and len(first["handovers"]) == 1
    assert all(not i["completions"][0]["cashier"] for i in first["lines"])
    sid = uid()
    await post(c, "shifts/open", command_id=uid(), shift_id=sid, counts={})
    bank = dict(
        shop.pay,
        shift_id=sid,
        command_id=uid(),
        order_id=uid(),
        method="bank",
        bank_observed=True,
        bank_suffix="01234",
    )
    del bank["tendered_minor"]
    await post(c, "payments", **bank)
    data = await records(k)
    assert data["business_date"] == day
    assert data["cursor"] == (await state(k))["cursor"]
    previous, active = data["shifts"]
    assert previous == closed and previous["number"] == 1
    assert active["number"] == 2 and not active["closed"] and active["id"] == sid
    assert active["totals"] == {
        "cash": 0,
        "bank": 15000,
        "revenue": 15000,
        "refund": 0,
        "pending": 0,
    }
    (second,) = active["orders"]
    assert second["number"] == first["number"] == "001" and second["id"] != first["id"]
    assert second["needs_check"] and second["received_minor"] == 15000
    assert sum(i["due_minor"] for i in second["lines"]) == 15000
    assert "bank_suffix" not in second and "refund_id" not in second
    assert (await records(c, day))["shifts"][1]["orders"][0]["bank_suffix"] == "01234"
    with patch("pos_v2.realtime.today", return_value="2099-12-31"):
        assert (await records(k))["shifts"] == []
        assert (await records(k, day)) == data


async def test_live_sale_progress_reconnect(shop):
    c, k = shop.c, shop.k
    async with Feed(shop, k) as feed:
        before = await feed.next()
        await post(c, "payments", **shop.pay)
        first = await feed.next()
        assert first != before and (await state(k))["cursor"] == first
    kitchen = await state(k)
    assert not any(
        field in canonical(kitchen) for field in (b"minor", b"payment", b"bank_suffix", b"password")
    )
    async with Feed(shop, c) as feed:
        assert await feed.next() == first
        for step, rev, status in [
            ("accept", 2, "accepted"),
            ("start", 3, "started"),
            ("complete", 5, "ready"),
        ]:
            await post(k, "progress", action=step, **order(shop, rev))
            cursor = await feed.next()
            live = await state(c)
            assert live["cursor"] == cursor and live["orders"][0]["status"] == status
        await post(c, "handover", **order(shop, 7))
    await post(c, "payments", **dict(shop.pay, command_id=uid(), order_id=uid()))
    async with Feed(shop, k, first) as feed:
        latest = await feed.next()
        restored = await state(k)
        assert restored["cursor"] == latest != first
        assert [o["status"] for o in restored["orders"]] == ["handed", "queued"]
        await k.post("/api/logout")
        assert await feed.next() == "expired"


async def test_cashier_without_kitchen_and_idempotency(shop, erp):
    c, k = shop.c, shop.k
    await k.post("/api/logout")
    pay = await post(c, "payments", **shop.pay)
    assert await post(c, "payments", **shop.pay) == pay
    await post(c, "payments", 409, **dict(shop.pay, command_id=uid()))
    await post(c, "progress", action="complete", **order(shop, 2))
    await post(c, "handover", **order(shop, 4))
    shop.shift.count(uid(), {10000: 2, 5000: 1}, pending=0)
    shop.shift.close(uid(), {}, pending=0)
    pack = erp.package.inspect_package(shop.shift.export())
    assert erp.package.normalize_order(pack, pack["data"]["order_snapshots"][0])["gross"] == 15000


async def test_bank_partial_refund_reconciliation(shop, erp, legacy, tmp_path, monkeypatch):
    c, k = shop.c, shop.k
    bank = dict(shop.pay, method="bank", bank_suffix="00123")
    bank.pop("tendered_minor")
    await post(c, "payments", 400, **bank)
    bank["bank_observed"] = True
    await post(k, "payments", 403, **bank)
    await post(c, "payments", **bank)
    await post(k, "progress", action="complete", **order(shop, 2))
    await post(c, "handover", **order(shop, 4))
    row = (await state(c))["orders"][0]
    assert row["needs_check"] and row["bank_suffix"] == "00123"
    with pytest.raises(DomainError, match="BANK_PENDING"):
        shop.shift.count(uid(), {}, pending=0)
    check = {
        "shift_id": shop.sid,
        "order_id": row["id"],
        "amount_minor": 15000,
        "bank_suffix": "00123",
    }
    await post(c, "payments/check", 400, **dict(check, amount_minor=6500))
    await post(c, "payments/check", 400, **dict(check, bank_suffix="00567"))
    await post(c, "payments/check", **check)
    assert not (await state(c))["orders"][0]["needs_check"]
    q = {
        "order_id": row["id"],
        "revision": row["revision"],
        "shift_id": shop.sid,
        "item_ids": [row["lines"][0]["id"]],
    }
    assert (await post(c, "refunds/quote", **q))["refund_minor"] == 6500
    approve = dict(q, command_id=uid(), reason="少一份", amount_minor=6500)
    await post(c, "refunds/approve", 422, **approve)
    await post(c, "refunds/approve", 403, password="incorrect", **approve)
    await post(k, "refunds/approve", 403, password=OWNER, **approve)
    await post(c, "refunds/approve", 400, password=OWNER, **dict(approve, amount_minor=8500))
    approved = await post(c, "refunds/approve", password=OWNER, **approve)
    assert await post(c, "refunds/approve", password=OWNER, **approve) == approved
    with pytest.raises(DomainError, match="REFUND_PENDING"):
        shop.shift.count(uid(), {}, pending=0)
    delivery = {
        "command_id": uid(),
        "shift_id": shop.sid,
        "order_id": row["id"],
        "refund_id": approved["refund_id"],
    }
    delivered = await post(c, "refunds/deliver", **delivery)
    assert await post(c, "refunds/deliver", **delivery) == delivered
    await post(c, "refunds/deliver", 400, **dict(delivery, command_id=uid()))
    shop.shift.count(uid(), {1000: 3, 500: 1}, pending=0)
    assert shop.shift.close(uid(), {}, pending=0)["expected_minor"] == 3500
    (daily,) = (await c.get("/api/reports")).json()
    totals = (await records(k))["shifts"][0]["totals"]
    assert not totals["pending"]
    for key in ("cash", "bank", "refund", "revenue"):
        assert totals[key] == daily[key]
    assert (daily["revenue"], daily["cash"], daily["bank"], daily["refund"]) == (
        8500,
        -6500,
        15000,
        6500,
    )
    raw = shop.shift.export()
    pack = erp.package.inspect_package(raw)
    checked = check_layout(raw, legacy, monkeypatch)
    preview = check_adapter(raw, checked, legacy.adapter, tmp_path, legacy)
    assert preview["totals"] == {
        "cash_delta_minor": -6500,
        "bank_delta_minor": 15000,
        "revenue_delta_minor": 8500,
        "refund_payable_delta_minor": 0,
    }
    assert pack["data"]["order_snapshots"][0]["refund_delivered_minor"] == 6500


async def test_sold_out_customization_and_remake(shop):
    c, k = shop.c, shop.k
    sku = shop.pay["lines"][0]["sku_id"]
    sold = {"shift_id": shop.sid, "sku_id": sku, "unavailable": True}
    await post(k, "availability", command_id=uid(), **sold)
    assert (await state(c))["menu"][0]["sold_out"]
    await post(c, "payments", 400, **shop.pay)
    await post(c, "availability", command_id=uid(), **dict(sold, unavailable=False))
    addon = {
        "name": "加麵",
        "addon_id": uid(),
        "version_id": uid(),
        "active": True,
        "unit_price_minor": 1000,
    }
    await post(k, "addons", 403, **addon)
    await post(c, "addons", **addon)
    sauce = (await state(c))["menu"][0]["sauces"][0]["id"]
    line = shop.pay["lines"][0]
    line.update(
        note="分開裝",
        sauces={sauce: "none"},
        addons=[{"addon_id": addon["addon_id"], "version_id": addon["version_id"], "count": 1}],
    )
    await post(c, "payments", 400, **shop.pay)
    shop.pay["expected_minor"] = 16000
    await post(c, "payments", **shop.pay)
    row = (await state(k))["orders"][0]
    assert (
        row["lines"][0]["sauces"][0] == {"name": "測試辣醬", "level": "none"}
        and row["lines"][0]["note"] == "分開裝"
    )
    await post(k, "progress", action="complete", item_id=row["lines"][0]["id"], **order(shop, 2))
    await post(c, "handover", 400, **order(shop, 3))
    await post(k, "progress", 409, action="complete", **order(shop, 2))
    await post(k, "progress", action="complete", **order(shop, 3))
    await post(k, "handover", 403, **order(shop, 4))
    first, other = row["lines"]
    await post(c, "remake", reason="餐點打翻", item_ids=[first["id"]], **order(shop, 4))
    ticket = (await state(k))["orders"][0]
    assert ticket["remake_reason"] == "餐點打翻" and ticket["status"] == "queued"
    assert ticket["lines"] == [dict(first, remake=True)]
    await post(k, "progress", 400, action="complete", item_id=other["id"], **order(shop, 5))
    await post(k, "progress", action="accept", **order(shop, 5))
    assert (await state(k))["orders"][0]["status"] == "accepted"
    await post(k, "progress", action="complete", **order(shop, 6))
    assert (await state(c))["orders"][0]["status"] == "ready"
    assert [i["id"] for i in (await state(k))["orders"][0]["lines"]] == [first["id"]]


async def test_blind_count_over_http_and_stale_approval(shop):
    c, k = shop.c, shop.k
    request = {"shift_id": shop.sid, "command_id": uid(), "counts": {}}
    assert "balance" not in await state(c)
    await post(k, "shifts/count", 403, **request, pending=0)
    await post(c, "shifts/count", 422, **request)
    await post(c, "shifts/count", 400, **request, pending=None)
    first = await post(c, "shifts/count", **request, pending=0)
    assert (await state(c))["balance"]["difference_minor"] == -10000
    assert "balance" not in await state(k)
    approval = {
        "shift_id": shop.sid,
        "command_id": uid(),
        "reason": "查核後仍短少",
        "password": OWNER,
        "count_id": first["count_id"],
    }
    request["command_id"] = uid()
    second = await post(c, "shifts/recount", **request, pending=0)
    assert second["previous_count_id"] == first["count_id"]
    assert (await post(c, "shifts/approve", 400, **approval))["error"] == "COUNT_CHANGED"
    await post(c, "shifts/approve", **dict(approval, count_id=second["count_id"]))
    closing = dict(
        request, command_id=uid(), count_id=second["count_id"], pending=0, exception=True
    )
    await post(c, "shifts/close", 403, **closing)
    result = await post(c, "shifts/close", **closing, password=OWNER)
    assert result["status"] == "exception" and result["difference_minor"] == -10000
    assert await post(c, "shifts/close", **closing, password=OWNER) == result


async def test_full_cancel_before_handover(shop, erp, legacy, tmp_path, monkeypatch):
    c, k = shop.c, shop.k
    await post(c, "payments", **shop.pay)
    row = (await state(c))["orders"][0]
    refund = await post(
        c,
        "refunds/approve",
        **order(shop, 2),
        password=OWNER,
        amount_minor=15000,
        reason="全單取消",
        item_ids=[i["id"] for i in row["lines"]],
    )
    kitchen = (await state(k))["orders"][0]
    pending = (await records(k))["shifts"][0]
    assert pending["totals"] == {
        "cash": 15000,
        "bank": 0,
        "revenue": 0,
        "refund": 0,
        "pending": 15000,
    }
    assert "reason" not in pending["orders"][0]["refunds"][0]
    assert (await records(c))["shifts"][0]["orders"][0]["refunds"][0]["reason"] == "全單取消"
    assert kitchen["status"] == "cancelled" and all(i["cancelled"] for i in kitchen["lines"])
    await post(k, "progress", 400, action="complete", **order(shop, 3))
    await post(
        c,
        "refunds/deliver",
        command_id=uid(),
        order_id=row["id"],
        shift_id=shop.sid,
        refund_id=refund["refund_id"],
    )
    shop.shift.count(uid(), {10000: 1}, pending=0)
    shop.shift.close(uid(), {}, pending=0)
    raw = shop.shift.export()
    pack = erp.package.inspect_package(raw)
    snapshot = pack["data"]["order_snapshots"][0]
    final = (await records(k))["shifts"][0]
    assert final["totals"] == {"cash": 0, "bank": 0, "revenue": 0, "refund": 15000, "pending": 0}
    assert final["orders"][0]["refunds"][0]["delivered_at"]
    assert snapshot["state"] == "cancelled" and snapshot["handover_state"] == "unready"
    assert snapshot["received_minor"] == snapshot["refund_delivered_minor"] == 15000
    checked = check_layout(raw, legacy, monkeypatch)
    preview = check_adapter(raw, checked, legacy.adapter, tmp_path, legacy)
    assert not any(preview["totals"].values())


async def test_drink_separation_and_remake_after_handover(shop, erp):
    from copy import deepcopy

    c, k = shop.c, shop.k
    menu = deepcopy(erp.product)
    menu.pop("effective_at")
    menu["variants"][1]["route"] = "cashier_drink"
    erp.service.save_menu(erp.admin, menu)
    await post(c, "menu", **erp.service.export_menu(erp.admin))
    await post(c, "payments", 400, **shop.pay)
    for spec, m in zip(shop.pay["lines"], (await state(c))["menu"], strict=True):
        spec["catalog_version_id"] = m["catalog_version_id"]
    await post(c, "payments", **shop.pay)
    assert len((await state(k))["orders"][0]["lines"]) == 1
    await post(k, "progress", action="complete", **order(shop, 2))
    await post(k, "progress", 400, action="complete", **order(shop, 3))
    await post(c, "handover", 400, **order(shop, 3))
    await post(c, "progress", action="complete", **order(shop, 3))
    await post(c, "handover", **order(shop, 4))
    ids = [i["id"] for i in (await state(c))["orders"][0]["lines"]]
    await post(c, "remake", item_ids=ids, reason="漏做", **order(shop, 5))
    await post(c, "progress", action="complete", **order(shop, 6))
    with pytest.raises(DomainError, match="待交餐"):
        shop.shift.count(uid(), {}, pending=0)
    await post(c, "handover", **order(shop, 9))
    record = (await records(k))["shifts"][0]["orders"][0]
    assert len(record["handovers"]) == 2 and record["remakes"][0]["reason"] == "漏做"
    assert len(record["lines"]) == 2 and all(len(i["completions"]) == 2 for i in record["lines"])
    assert (await state(c))["orders"][0]["status"] == "handed"

    # Remaking only a drink must never send the food back to the kitchen.
    await post(c, "remake", item_ids=ids[1:], reason="其他", detail="杯蓋破損", **order(shop, 10))
    assert not (await state(k))["orders"]
    await post(k, "progress", 400, action="complete", **order(shop, 11))
    await post(c, "progress", action="complete", **order(shop, 11))
    await post(c, "handover", **order(shop, 13))
    record = (await records(k))["shifts"][0]["orders"][0]
    assert [r["item_ids"] for r in record["remakes"]] == [ids, ids[1:]]
    assert record["remakes"][1]["reason"] == "其他 · 杯蓋破損"
    assert [len(i["completions"]) for i in record["lines"]] == [2, 3]


async def test_remake_selection_replay_and_erp(shop, erp):
    c, k = shop.c, shop.k
    # Three servings of the same SKU. Only servings 1 and 3 need replacements.
    line = shop.pay["lines"][0]
    await post(
        c,
        "payments",
        **dict(
            shop.pay, lines=[dict(line, note=n) for n in ("甲", "乙", "丙")], expected_minor=19500
        ),
    )
    await post(k, "progress", action="complete", **order(shop, 2))
    await post(c, "handover", **order(shop, 5))
    before = (await state(c))["orders"][0]
    first, second, third = [i["id"] for i in before["lines"]]
    request = dict(order(shop, 6), reason="製作錯誤", detail="誤加烏醋", item_ids=[first, third])
    await post(k, "remake", 403, **request)
    await post(c, "remake", 422, reason="漏做", **order(shop, 6))
    await post(c, "remake", 422, **dict(request, reason="未知"))
    await post(c, "remake", 400, **dict(request, reason="其他", detail="  "))
    await post(c, "remake", 409, **dict(request, revision=5))
    for items, code in [([], 422), ([first, first], 400), ([first, uid()], 400)]:
        await post(c, "remake", code, **dict(request, item_ids=items))
    assert (await state(c))["orders"][0] == before
    ack = await post(c, "remake", **request)
    assert ack == await post(c, "remake", **request)
    assert (await post(c, "remake", 409, **dict(request, item_ids=[second])))[
        "error"
    ] == "IDEMPOTENCY_CONFLICT"
    kitchen = (await state(k))["orders"][0]
    assert [(i["position"], i["note"]) for i in kitchen["lines"]] == [(1, "甲"), (3, "丙")]
    assert kitchen["remake_reason"] == "製作錯誤 · 誤加烏醋"
    await post(c, "remake", 400, item_ids=[second], reason="漏做", **order(shop, 7))
    await post(k, "progress", action="complete", item_id=first, **order(shop, 7))
    await post(c, "handover", 400, **order(shop, 8))
    with pytest.raises(DomainError, match="待交餐"):
        shop.shift.count(uid(), {}, pending=0)
    await post(k, "progress", action="complete", item_id=third, **order(shop, 8))
    await post(c, "handover", **order(shop, 10))
    shop.shift.count(uid(), {10000: 2, 5000: 1, 1000: 4, 500: 1}, pending=0)
    await post(c, "remake", 400, item_ids=[first], reason="漏做", **order(shop, 11))
    shop.shift.close(uid(), {}, pending=0)
    for api in (c, k):
        (shift,) = (await records(api))["shifts"]
        assert shift["totals"]["cash"] == shift["totals"]["revenue"] == 19500
        (record,) = shift["orders"]
        (remake,) = record["remakes"]
        assert remake["item_ids"] == [first, third] and remake["completed_at"]
        assert remake["reason"] == ack["reason"]
        assert [len(i["completions"]) for i in record["lines"]] == [2, 1, 2]
    pack = erp.package.inspect_package(shop.shift.export())
    (snapshot,) = pack["data"]["order_snapshots"]
    assert erp.package.normalize_order(pack, snapshot)["gross"] == 19500


async def test_remake_rejects_refunding_and_cancelled_items(shop):
    c = shop.c
    await post(c, "payments", **shop.pay)
    await post(c, "progress", action="complete", **order(shop, 2))
    first, second = [i["id"] for i in (await state(c))["orders"][0]["lines"]]
    refund = await post(
        c,
        "refunds/approve",
        **order(shop, 4),
        password=OWNER,
        reason="取消",
        amount_minor=6500,
        item_ids=[first],
    )

    async def remake(items, status):
        revision = (await state(c))["orders"][0]["revision"]
        return await post(
            c, "remake", status, **order(shop, revision), item_ids=items, reason="漏做"
        )

    assert (await remake([second], 400))["error"] == "ORDER_UNAVAILABLE"
    await post(
        c,
        "refunds/deliver",
        command_id=uid(),
        order_id=shop.pay["order_id"],
        shift_id=shop.sid,
        refund_id=refund["refund_id"],
    )
    assert (await remake([first, second], 400))["error"] == "REMAKE_ITEMS_INVALID"
    assert (await remake([second], 200))["item_ids"] == [second]


@pytest.mark.parametrize("code", ["SOLD_OUT", "MENU_CHANGED", "REMOVED"])
async def test_offline_conflict_approval_preserves_original(shop, erp, code):
    from copy import deepcopy

    from pos_v2.contracts import digest
    from pos_v2.db import now

    c = shop.c
    body = dict(shop.pay, captured_at=now().replace("+00:00", "Z"))
    if code == "SOLD_OUT":
        await post(
            shop.k,
            "availability",
            command_id=uid(),
            shift_id=shop.sid,
            sku_id=body["lines"][0]["sku_id"],
            unavailable=True,
        )
    elif code == "REMOVED":
        await post(c, "menu/visibility", **await visibility(c, [body["lines"][0]["sku_id"]]))
        code = "MENU_CHANGED"
    else:
        doc = deepcopy(erp.doc)
        product = doc["data"]["products"][0]
        product["version_id"] = uid()
        product["variants"][0]["price"] = "75"
        doc.update(version=2, batch_id=uid(), content_hash=digest(doc["data"]))
        await post(c, "menu", **doc)
    assert (await post(c, "payments", 400, **body))["error"] == code
    review = {"original": body, "reason": "已核對原單與現金", "password": OWNER}
    await post(shop.k, "payments/review", 403, **review)
    await post(c, "payments/review", 403, **dict(review, password="wrong"))
    await post(c, "payments/review", 400, **dict(review, original=dict(body, expected_minor=100)))
    bad = deepcopy(review)
    bad["original"]["lines"][0]["catalog_version_id"] = uid()
    await post(c, "payments/review", 400, **bad)
    assert not (await state(c))["orders"]
    ack = await post(c, "payments/review", **review)
    assert await post(c, "payments", **body) == ack == await post(c, "payments/review", **review)
    modified = dict(body, tendered_minor=30000)
    assert (await post(c, "payments", 409, **modified))["error"] == "IDEMPOTENCY_CONFLICT"
    await post(c, "payments/review", 409, **dict(review, original=modified))
    assert len((await state(c))["orders"]) == 1
    await post(c, "progress", action="complete", **order(shop, 2))
    await post(c, "handover", **order(shop, 4))
    shop.shift.count(uid(), {10000: 2, 5000: 1}, pending=0)
    shop.shift.close(uid(), {}, pending=0)
    pack = erp.package.inspect_package(shop.shift.export())
    assert erp.package.normalize_order(pack, pack["data"]["order_snapshots"][0])["gross"] == 15000
    sales = [
        e
        for e in pack["data"]["events"]
        if e["event_type"] in ("order_placed", "payment_confirmed")
    ]
    assert len(sales) == 2
    for e in sales:
        assert e["authorized_by_id"] == e["actor_id"] and e["correction_reason"] == review["reason"]
        assert e["occurred_at"] == body["captured_at"]


async def test_archive_owner_only_stable_batch_and_signed_receipt(shop, database, legacy, tmp_path):
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    from pos_v2.db import connection
    from pos_v2.exchange import validate_package

    c = shop.c
    url = f"/api/shifts/{shop.sid}/export"
    assert (await c.get(url)).status_code == 400
    assert (await c.get("/api/reports")).json() == []
    await post(c, "payments", **shop.pay)
    await post(c, "progress", action="complete", **order(shop, 2))
    await post(c, "handover", **order(shop, 4))
    shop.shift.count(uid(), {10000: 2, 5000: 1}, pending=0)
    shop.shift.close(uid(), {}, pending=0)
    assert (await shop.k.get(url)).status_code == 403
    assert (await shop.k.get("/api/reports")).status_code == 403
    await post(shop.k, "receipts", 403)
    first, second = await asyncio.gather(c.get(url), c.get(url))
    assert first.status_code == second.status_code == 200
    assert first.headers["content-type"] == "application/zip" and first.content == second.content
    assert first.headers["cache-control"] == "no-store"
    await post(c, "shifts/open", command_id=uid(), shift_id=uid(), counts={})
    assert (await c.get(url)).content == first.content
    assert (await state(c))["last_closed_id"] == shop.sid
    (summary,) = (await c.get("/api/reports")).json()
    assert summary["sales"] == 1 and summary["cash"] == summary["revenue"] == 15000
    assert summary["bank"] == summary["refund"] == 0 and summary["financial_state"] is None
    package = validate_package(first.content)
    m = package["manifest"]
    key = Ed25519PrivateKey.generate()
    adapter = legacy.adapter(tmp_path / "receipt-adapter.db", key)
    items = [
        {
            "sku_id": i["sku_id"],
            "version_id": i["catalog_version_id"],
            "operating_quantities": i["operating_quantities"],
        }
        for i in package["data"]["order_snapshots"][0]["items"]
    ]
    adapter.configure_test_source(
        {"id": m["store_id"], "source_instance_id": m["source_instance_id"], "environment": "test"},
        {"items": items, "addons": []},
        cutover_date="2020-01-01",
    )
    raw = first.content
    receipt = adapter.commit(raw, adapter.preview(raw)["fingerprint"])
    identity = adapter.identity()
    assert (await post(c, "receipts", 400, **receipt))["error"] == "ERP_KEY_NOT_CONFIGURED"
    trust = (key.public_key(), identity["key_id"], identity["instance_id"])
    async with client(create_app(database, ORIGIN, erp_trust=trust)) as restarted:
        await post(restarted, "login", username="owner", password=OWNER)
        assert (await restarted.get(url)).content == raw
        bad = dict(receipt, committed_at="2025-01-01T00:00:00Z")
        assert (await post(restarted, "receipts", 400, **bad))[
            "error"
        ] == "RECEIPT_SIGNATURE_INVALID"
        await post(restarted, "receipts", 400, **dict(receipt, export_batch_id=uid()))
        for _ in range(2):
            assert (await post(restarted, "receipts", **receipt))["source_received"]
        assert (await restarted.get("/api/reports")).json()[0]["financial_state"] == "posted"
        with connection(database) as db:
            assert db.execute("SELECT count(*) FROM signed_receipts").fetchone()[0] == 1


async def test_browser_assets_and_timestamp(shop):
    sw = await shop.c.get("/sw.js")
    assert sw.status_code == 200 and sw.headers["cache-control"] == "no-store"
    assert "__BUILD__" not in sw.text
    assert (await shop.c.get("/api/state")).headers["cache-control"] == "no-store"
    await post(shop.c, "payments", 400, **shop.pay, captured_at="2026-02-31T12:45:10Z")
    assert not (await state(shop.c))["orders"]

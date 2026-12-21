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
async def shop(database, erp, request):
    app = create_app(database, ORIGIN)
    async with client(app) as c, client(app) as k:
        await post(c, "login", username="owner", password=OWNER)
        await post(k, "login", username="worker", password=WORKER)
        receipt = await post(c, "menu", **erp.doc)
        erp.service.menu_receipt(erp.admin, {"receipt": receipt})
        sid = uid()
        if getattr(request, "param", None) == "yesterday":
            from datetime import date, timedelta

            day = (date.fromisoformat((await state(c))["today"]) - timedelta(days=1)).isoformat()
            with patch("pos_v2.shifts.now", return_value=day + "T15:59:00+00:00"):
                opened = await post(
                    c, "shifts/open", command_id=uid(), shift_id=sid, counts={"10000": 1}
                )
        else:
            opened = await post(
                c, "shifts/open", command_id=uid(), shift_id=sid, counts={"10000": 1}
            )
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
    await post(
        c,
        "progress",
        action="kitchen_fallback",
        password=OWNER,
        reason="平板沒電",
        **order(shop, 2),
    )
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
    assert (await post(c, "handover", 400, **order(shop, 4)))["error"] == "BANK_PENDING"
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
    await post(c, "handover", **order(shop, 4))
    row = (await state(c))["orders"][0]
    assert not row["needs_check"]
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
    bank_check = shop.shift.reconcile_bank(uid(), 15000)
    assert (
        shop.shift.close(uid(), {}, pending=0, bank_check_id=bank_check["check_id"])[
            "expected_minor"
        ]
        == 3500
    )
    (daily,) = (await c.get("/api/reports")).json()
    totals = (await records(k))["shifts"][0]["totals"]
    assert not totals["pending"]
    for key in ("cash", "bank", "refund", "revenue"):
        assert totals[key] == daily[key]
    assert daily["opening_minor"] == 10000
    assert daily["expected_minor"] == daily["actual_minor"] == daily["withdrawn_minor"] == 3500
    assert not daily["difference_reason"] and daily["retained"] == []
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
    assert (await state(c))["orders"][0]["kitchen_ready_seq"] is None
    await post(c, "handover", 400, **order(shop, 3))
    await post(k, "progress", 409, action="complete", **order(shop, 2))
    await post(k, "progress", action="complete", **order(shop, 3))
    await post(k, "handover", 403, **order(shop, 4))
    first, other = row["lines"]
    await post(c, "remake", 422, reason="餐點打翻", item_ids=[first["id"]], **order(shop, 4))
    await post(c, "remake", reason="漏做", item_ids=[first["id"]], **order(shop, 4))
    ticket = (await state(k))["orders"][0]
    assert ticket["remake_reason"] == "漏做" and ticket["status"] == "queued"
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
    seq = (await state(c))["orders"][0]["kitchen_ready_seq"]
    assert seq
    assert (await state(k))["orders"][0]["status"] == "kitchen_ready"
    await post(c, "progress", action="complete_drinks", **order(shop, 3))
    assert (await state(c))["orders"][0]["kitchen_ready_seq"] == seq
    await post(c, "handover", **order(shop, 4))
    ids = [i["id"] for i in (await state(c))["orders"][0]["lines"]]
    await post(c, "remake", item_ids=ids, reason="漏做", **order(shop, 5))
    await post(c, "progress", 400, action="complete", **order(shop, 6))
    await post(k, "progress", 403, action="complete_drinks", **order(shop, 6))
    await post(k, "progress", 403, action="kitchen_fallback", **order(shop, 6))
    await post(c, "progress", action="complete_drinks", **order(shop, 6))
    mixed = (await state(c))["orders"][0]
    assert [i["status"] for i in mixed["lines"]] == ["queued", "completed"]
    assert (await state(k))["orders"][0]["status"] == "queued"
    assert mixed["kitchen_ready_seq"] is None and not mixed["remake"].get("completed_at")
    await post(c, "handover", 400, **order(shop, 7))
    await post(k, "progress", action="complete", **order(shop, 7))
    assert (await state(c))["orders"][0]["kitchen_ready_seq"] > seq
    with pytest.raises(DomainError, match="待出餐"):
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
    await post(c, "progress", action="complete_drinks", **order(shop, 11))
    await post(c, "handover", **order(shop, 13))
    record = (await records(k))["shifts"][0]["orders"][0]
    assert [r["item_ids"] for r in record["remakes"]] == [ids, ids[1:]]
    assert record["remakes"][1]["reason"] == "其他 · 杯蓋破損"
    assert [len(i["completions"]) for i in record["lines"]] == [2, 3]
    assert record["original_handed_at"] == record["handovers"][0]
    assert [t["round"] for t in record["lines"][1]["completions"]] == [0, 1, 2]
    report = (await c.get("/api/reports/daily")).json()
    assert [r["round"] for r in report["remakes"]] == [1, 2]
    assert report["totals"]["quantity"] == 2
    assert [r["handed_at"] for r in record["remakes"]] == record["handovers"][1:]
    assert all(r["at"] <= r["completed_at"] <= r["handed_at"] for r in record["remakes"])
    await post(c, "remake", item_ids=ids, reason="漏做", **order(shop, 14))
    await post(
        c,
        "progress",
        action="kitchen_fallback",
        password=OWNER,
        reason="平板沒電",
        **order(shop, 15),
    )
    mixed = (await state(c))["orders"][0]
    assert [i["status"] for i in mixed["lines"]] == ["completed", "queued"]
    assert mixed["kitchen_ready_seq"] is None
    await post(c, "handover", 400, **order(shop, 16))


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
    with pytest.raises(DomainError, match="待出餐"):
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
    (completed,) = [
        e["payload"] for e in pack["data"]["events"] if e["event_type"] == "remedy_completed"
    ]
    assert set(completed) == {"order_id", "remedy_id", "consumption_ids", "checked"}
    assert completed["consumption_ids"] == [] and completed["checked"] is True
    assert all(i["preparation_state"] == "queued" for i in snapshot["items"])
    assert snapshot["handover_state"] == "handed_over"
    assert erp.package.normalize_order(pack, snapshot)["gross"] == 19500


async def test_remake_rejects_refunding_and_cancelled_items(shop):
    c = shop.c
    await post(c, "payments", **shop.pay)
    await post(
        c,
        "progress",
        action="kitchen_fallback",
        password=OWNER,
        reason="平板沒電",
        **order(shop, 2),
    )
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
    await post(
        c,
        "progress",
        action="kitchen_fallback",
        password=OWNER,
        reason="平板沒電",
        **order(shop, 2),
    )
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
    await post(
        c,
        "progress",
        action="kitchen_fallback",
        password=OWNER,
        reason="平板沒電",
        **order(shop, 2),
    )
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
    from pos_v2.test_erp.erp_adapter import ERPAdapter

    adapter = ERPAdapter(tmp_path / "receipt-adapter.db", key)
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
        from pos_v2.exchange import sign_receipt

        older = sign_receipt(dict(receipt, committed_at="2020-01-01T00:00:00Z"), key)
        assert (await post(restarted, "receipts", 400, **older))["error"] == "RECEIPT_OUTDATED"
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


@pytest.mark.parametrize("level", ["normal", "none", "less", "extra"])
async def test_fixed_sauce_levels_roundtrip(shop, erp, level):
    from copy import deepcopy

    from pos_v2.ledger import contracts

    for kind in ("command", "event"):
        assert level in contracts().schemas[kind]["$defs"]["sauce"]["properties"]["level"]["enum"]
    product = deepcopy(erp.product)
    product.pop("effective_at")
    product["variants"][0]["sauces"][0].update(allow_omit=False, allow_extra=False)
    erp.service.save_menu(erp.admin, product)
    c, k = shop.c, shop.k
    receipt = await post(c, "menu", **erp.service.export_menu(erp.admin))
    erp.service.menu_receipt(erp.admin, {"receipt": receipt})
    p = (await state(c))["menu"][0]
    sauce = p["sauces"][0]
    assert not sauce["allow_omit"] and not sauce["allow_extra"]
    line = dict(
        shop.pay["lines"][0],
        catalog_version_id=p["catalog_version_id"],
        sauces={sauce["id"]: level},
    )
    pay = dict(shop.pay, lines=[line], expected_minor=6500)
    await post(c, "payments", 422, **dict(pay, lines=[dict(line, sauces={sauce["id"]: "invalid"})]))
    await post(c, "payments", 400, **dict(pay, lines=[dict(line, sauces={uid(): level})]))
    await post(c, "payments", **pay)
    kitchen = (await state(k))["orders"][0]
    assert kitchen["lines"][0]["sauces"] == (
        [] if level == "normal" else [{"name": sauce["name"], "level": level}]
    )
    await post(k, "progress", action="complete", **order(shop, 2))
    await post(c, "handover", **order(shop, 3))
    shop.shift.count(uid(), {10000: 1, 5000: 1, 1000: 1, 500: 1}, pending=0)
    shop.shift.close(uid(), {10000: 1}, pending=0)
    pack = erp.package.inspect_package(shop.shift.export())
    snap = pack["data"]["order_snapshots"][0]
    assert snap["items"][0]["sauces"][0]["level"] == level
    assert snap["items"][0]["preparation_state"] == "queued"
    assert snap["handover_state"] == "handed_over"
    assert erp.package.normalize_order(pack, snap)["gross"] == 6500


async def test_addon_version_totals_visibility_and_inventory_review(shop, erp):
    c, k = shop.c, shop.k
    choices = []
    for name, price, n in [("加大腸", 2500, 2), ("加蚵仔", 3000, 1), ("加純羹湯", 3000, 1)]:
        a = {
            "name": name,
            "unit_price_minor": price,
            "addon_id": uid(),
            "version_id": uid(),
            "active": True,
        }
        await post(c, "addons", **a)
        choices.append({"addon_id": a["addon_id"], "version_id": a["version_id"], "count": n})
    await post(c, "addons", **dict(a, active=False, version_id=uid()))
    own = await state(c)
    assert len(own["addons"]) == 2 and own["inactive_addons"][0]["name"] == "加純羹湯"
    assert not {"addons", "inactive_addons"}.intersection(await state(k))
    pay = dict(shop.pay, lines=[dict(shop.pay["lines"][0], addons=choices)], expected_minor=17500)
    await post(c, "payments", 400, **pay)
    choices[-1]["version_id"] = uid()
    await post(c, "addons", **dict(a, version_id=choices[-1]["version_id"]))
    await post(c, "payments", 400, **dict(pay, expected_minor=6500))
    await post(c, "payments", **pay)
    await post(c, "addons", **dict(a, unit_price_minor=3500, version_id=uid()))
    assert (await state(k))["orders"][0]["lines"][0]["addons"][0] == {"name": "加大腸", "count": 2}
    await post(k, "progress", action="complete", **order(shop, 2))
    await post(c, "handover", **order(shop, 3))
    shop.shift.count(uid(), {10000: 2, 5000: 1, 1000: 2, 500: 1}, pending=0)
    shop.shift.close(uid(), {}, pending=0)
    pack = erp.package.inspect_package(shop.shift.export())
    snap = pack["data"]["order_snapshots"][0]
    assert snap["due_minor"] == snap["items"][0]["due_minor"] == 17500
    assert snap["items"][0]["addons"][-1]["unit_price_minor"] == 3000
    with pytest.raises(ValueError, match="加料"):
        erp.package.normalize_order(pack, snap)


@pytest.mark.parametrize("amount,delta", [(8, -1000), (10, 1000)])
async def test_report_approved_cash_breakdown(shop, amount, delta):
    shop.shift.count(uid(), {1000: amount, 500: 2}, pending=0)
    shop.shift.approve(uid(), "重新核對抽屜", OWNER)
    shop.shift.close(uid(), {1000: 4, 500: 1}, pending=0, exception=True, password=OWNER)
    (report,) = (await shop.c.get("/api/reports")).json()
    assert report["opening_minor"] == report["expected_minor"] == 10000
    assert report["difference_minor"] == delta and report["difference_reason"] == "重新核對抽屜"
    assert report["retained_minor"] == 4500
    assert report["withdrawn_minor"] == report["actual_minor"] - 4500 == 5500 + delta
    assert [r["count"] for r in report["denominations"]] == [2, amount]
    assert [r["count"] for r in report["retained"]] == [1, 4]


async def test_legacy_remake_reason_replays_without_enabling_new_requests(shop, monkeypatch):
    from pos_v2 import transfers

    c, k = shop.c, shop.k
    await post(c, "payments", **shop.pay)
    await post(k, "progress", action="complete", **order(shop, 2))
    first = (await state(c))["orders"][0]["lines"][0]["id"]
    await post(c, "remake", reason="漏做", item_ids=[first], **order(shop, 4))
    original = transfers.read_events

    def historical(*args):
        rows = original(*args)
        for e in rows:
            if e["event_type"] == "remedy_created":
                e["payload"]["reason"] = "餐點打翻"
        return rows

    monkeypatch.setattr(transfers, "read_events", historical)
    assert (await state(k))["orders"][0]["remake_reason"] == "餐點打翻"
    record = (await records(c))["shifts"][0]["orders"][0]
    assert record["remakes"][0]["reason"] == "餐點打翻"


@pytest.mark.parametrize(
    ("cash", "bank"), [(100, 100), (50, 150), (150, 100), (100, 200), (100, 150)]
)
async def test_bank_closing_independent_balances_and_erp(shop, erp, cash, bank):
    import base64
    import csv
    import io

    from pos_v2.exchange import validate_package

    # Two separate bank deposits, drawer contains only the opening float.
    for line, amount in zip(shop.pay["lines"], (6500, 8500), strict=True):
        oid = uid()
        shop.shift.pay(uid(), oid, [line["sku_id"]], bank_suffix="00123")
        shop.shift.check_bank(oid, "00123", amount)
        shop.shift.complete(uid(), oid)
        shop.shift.handover(uid(), oid)
    c, k = shop.c, shop.k
    assert "bank_reconciliation" not in await state(k)
    before = (await state(c))["bank_reconciliation"]
    assert before["transfer_count"] == 2 and before["expected_minor"] == 15000
    assert before["actual_minor"] is None
    bank_cmd = {"command_id": uid(), "shift_id": shop.sid, "actual_minor": bank * 100}
    await post(c, "shifts/bank", 400, **bank_cmd)
    count = shop.shift.count(uid(), {1000: cash // 10}, pending=0)
    close = {
        "command_id": uid(),
        "shift_id": shop.sid,
        "count_id": count["count_id"],
        "counts": {},
        "pending": 0,
    }
    assert (await post(c, "shifts/close", 400, **close))["error"] == "BANK_CHECK_REQUIRED"
    await post(k, "shifts/bank", 403, **bank_cmd)
    if bank != 150:
        await post(c, "shifts/bank", 400, **bank_cmd)
        bank_cmd.update(reason="銀行明細已核對")
        await post(c, "shifts/bank", 403, **bank_cmd, password="wrong")
        bank_cmd["password"] = OWNER
    result = await post(c, "shifts/bank", **bank_cmd)
    assert await post(c, "shifts/bank", **bank_cmd) == result
    assert result["difference_minor"] == (bank - 150) * 100
    assert result["expected_minor"] == 15000
    assert (await post(c, "shifts/close", 400, **close))["error"] == "BANK_CHECK_CHANGED"
    close["bank_check_id"] = result["check_id"]
    if cash != 100 or bank != 150:
        assert (await post(c, "shifts/close", 400, **close))["error"] == "CLOSURE_STATUS_MISMATCH"
        close.update(exception=True, password=OWNER)
    if cash != 100:
        assert (await post(c, "shifts/close", 400, **close))["error"] == "APPROVAL_REQUIRED"
        shop.shift.approve(uid(), "現金已覆核", OWNER)
    closing = await post(c, "shifts/close", **close)
    assert closing["bank_reconciliation"] == result
    assert closing["difference_minor"] == (cash - 100) * 100
    reasons = {x["kind"]: x["reason"] for x in closing["exceptions"]}
    assert reasons == {
        **({"cash_difference": "現金已覆核"} if cash != 100 else {}),
        **({"bank_difference": "銀行明細已核對"} if bank != 150 else {}),
    }
    assert closing["status"] == ("exception" if reasons else "normal")
    (report,) = (await c.get("/api/reports")).json()
    assert report["bank_reconciliation"] == result
    assert report["cash"] == 0 and report["bank"] == report["revenue"] == 15000
    raw = shop.shift.export()
    package = validate_package(raw)
    events = package["data"]["events"]
    assert [e["payload"]["bank_reconciliation"] for e in events[-2:]] == [result, result]
    assert [e["event_type"] for e in events[-2:]] == ["shift_closed", "closing_recorded"]
    assert sum(e["event_type"] == "bank_reconciled" for e in events) == 1
    rows = list(
        csv.DictReader(io.StringIO(package["files"]["cash_and_closings.csv"].decode("utf-8-sig")))
    )
    assert rows[0]["bank_actual_yuan"] == f"{bank}.00"
    assert rows[0]["bank_difference_yuan"] == f"{bank - 150}.00"
    assert rows[0]["difference_yuan"] == f"{cash - 100}.00"
    assert rows[0]["bank_difference_reason"] == reasons.get("bank_difference", "")
    assert (
        json.loads(package["files"]["reconciliation.json"])["closings"][0]["bank_reconciliation"]
        == result
    )
    inspected = erp.package.inspect_package(raw)
    assert inspected["closings"][0]["bank_reconciliation"] == result
    if reasons:
        with pytest.raises(ValueError, match="正常關帳"):
            erp.package.normalize_order(inspected, inspected["data"]["order_snapshots"][0])
    else:
        assert (
            sum(
                erp.package.normalize_order(inspected, o)["gross"]
                for o in inspected["data"]["order_snapshots"]
            )
            == 15000
        )
    content = base64.b64encode(raw).decode()

    def send(**body):
        return erp.service.import_pos_package(erp.admin, {"content": content, **body})

    send(action="register", confirmed=True, environment="test", reason="測試來源")
    preview = send()
    assert preview["closings"] == inspected["closings"]
    saved = send(action="commit", confirmed=True, token=preview["token"])
    assert saved["closings"] == erp.service.pos_import_status(erp.admin)["batches"][0]["closings"]
    if reasons:
        assert preview["exception_verified"] and saved["exception_verified"]
        assert all(
            row["state"] == "posted" and row["payment_state"] == "已登錄" for row in saved["rows"]
        )
        assert all(row["inventory_state"] == "pending" for row in saved["rows"])
        docs = erp.service.documents()
        assert sum(d["result"]["revenue"] for d in docs) == 15000
        assert sum(d["result"]["cash_effects"].get("bank", 0) for d in docs) == 15000
        assert not any(d["result"]["cash_effects"].get("cash") for d in docs)


async def test_bank_revision_cannot_use_stale_approval(shop):
    shop.shift.count(uid(), {10000: 1}, pending=0)
    first = shop.shift.reconcile_bank(uid(), 5000, reason="無轉帳但有額外入帳", password=OWNER)
    with pytest.raises(DomainError, match="BANK_CHECK_CHANGED"):
        shop.shift.reconcile_bank(uid(), 0)
    with pytest.raises(DomainError, match="OWNER_CONFIRMATION_FAILED"):
        shop.shift.reconcile_bank(uid(), 0, previous_id=first["check_id"])
    second = shop.shift.reconcile_bank(uid(), 0, previous_id=first["check_id"], password=OWNER)
    with pytest.raises(DomainError, match="BANK_CHECK_CHANGED"):
        shop.shift.close(uid(), {}, pending=0, bank_check_id=first["check_id"])
    assert (
        shop.shift.close(uid(), {}, pending=0, bank_check_id=second["check_id"])["status"]
        == "normal"
    )


async def test_fallback_requires_owner_reason_and_preserves_audit(shop, database):
    c = shop.c
    await post(c, "payments", **shop.pay)
    ref = dict(order(shop, 2), action="kitchen_fallback")
    await post(c, "progress", 403, **ref, reason="平板沒電")
    await post(c, "progress", 403, **ref, reason="平板沒電", password="wrong")
    await post(c, "progress", 400, **ref, reason="  ", password=OWNER)
    assert (await state(c))["orders"][0]["revision"] == 2
    for _ in range(2):
        await post(c, "progress", **ref, reason="平板沒電", password=OWNER)
    with connection(database) as db:
        rows = db.execute(
            "SELECT body_json FROM events WHERE event_type='item_completed'"
        ).fetchall()
        assert len(rows) == 2
        for r in rows:
            event = json.loads(r[0])
            assert event["authorized_by_id"] == event["actor_id"]
            assert event["correction_reason"] == "平板沒電"
            assert OWNER not in r[0]


async def test_ingredients_and_paid_scope_roundtrip(shop, erp):
    c = shop.c
    small = (await state(c))["menu"][0]
    ing = small["ingredients"][0]
    a = {
        "addon_id": uid(),
        "version_id": uid(),
        "name": "加大腸",
        "unit_price_minor": 2500,
        "active": True,
        "sku_ids": [small["sku_id"]],
    }
    await post(c, "addons", **a)
    assert (await state(c))["addons"][0]["sku_ids"] == a["sku_ids"]
    opt = {"addon_id": a["addon_id"], "version_id": a["version_id"], "count": 1}
    line = dict(shop.pay["lines"][0], ingredients={ing["id"]: "less"}, addons=[opt])

    async def one(spec, price, expected):
        return await post(
            c, "payments", expected, **dict(shop.pay, lines=[spec], expected_minor=price)
        )

    await one(dict(shop.pay["lines"][1], addons=[opt]), 11000, 400)
    await one(dict(line, ingredients={uid(): "none"}), 9000, 400)
    await one(dict(line, addons=[opt, opt]), 11500, 400)
    await one(line, 9000, 200)
    await one(line, 9000, 200)
    view = (await state(shop.k))["orders"][0]["lines"][0]
    assert view["ingredients"] == [
        {"ingredient_id": ing["id"], "name": ing["name"], "level": "less"}
    ]
    await post(shop.k, "progress", action="complete", **order(shop, 2))
    await post(c, "handover", **order(shop, 3))
    shop.shift.count(uid(), {10000: 1, 5000: 1, 1000: 4}, pending=0)
    shop.shift.close(uid(), {}, pending=0)
    raw = shop.shift.export()
    pack = erp.package.inspect_package(raw)
    snap = pack["data"]["order_snapshots"][0]
    assert snap["items"][0]["ingredient_changes"] == view["ingredients"]
    from peiding.pos_usage import advanced, validate_order

    assert advanced(snap, [])
    validate_order(snap)

    # Preview the actual ZIP in ERP, past schema validation and into recipe lookup.
    import base64

    actor, service = erp.admin, erp.service
    material = service.save_master(
        actor,
        {
            "kind": "item",
            "name": "測試原料",
            "active": True,
            "data": {"category": "FOOD", "unit": "克", "daily_count": True},
        },
    )
    service.save_version(
        actor,
        small["sku_id"],
        {
            "effective_date": snap["business_date"],
            "data": {"price": 65, "recipe": [{"item_id": material["id"], "quantity": 10}]},
        },
    )
    with service.db.read() as db:
        master = service._master(db, small["sku_id"], "product")
    service.save_master(actor, dict(master, active=True), small["sku_id"])
    service.document(
        actor,
        {
            "kind": "opening",
            "source_key": "test-opening",
            "business_date": snap["business_date"],
            "payload": {
                "lines": [{"item_id": material["id"], "quantity": 100, "total_cost": 1000}]
            },
            "post": True,
        },
    )
    content = base64.b64encode(raw).decode()
    service.import_pos_package(
        actor,
        {
            "content": content,
            "action": "register",
            "environment": "test",
            "confirmed": True,
            "reason": "合成測試",
        },
    )
    preview = service.import_pos_package(actor, {"content": content})
    row = preview["rows"][0]
    assert row["state"] == "ready", row["message"]
    missing = row["inventory"]["missing_mappings"]
    assert {m["kind"] for m in missing} == {"addon", "ingredient"}, row["message"]
    for mapping in missing:
        service.pos_usage_mapping(
            actor,
            {
                **mapping,
                "source": preview["source"],
                "item_id": material["id"],
                "quantity": 5 if mapping["kind"] == "addon" else 2,
                "reason": "測試增減量",
                "confirmed": True,
            },
        )
    preview = service.import_pos_package(actor, {"content": content})
    assert not preview["rows"][0]["inventory"]["missing_mappings"]
    from peiding.rules import SCALE

    for _ in range(2):
        service.import_pos_package(
            actor,
            {
                "content": content,
                "action": "commit",
                "token": preview["token"],
                "confirmed": True,
            },
        )
        item = next(r for r in service.inventory() if r["id"] == material["id"])
        assert item["book"] == (100 - (10 - 2 + 5)) * SCALE, preview["rows"][0]["message"]


@pytest.mark.parametrize("name", ["大腸", "蚵仔", "純羹湯", "肉羹", "花枝羹"])
def test_main_ingredients_cannot_be_free_extras(name):
    from pos_v2.orders import customize, ingredient_options

    ingredient = uid()
    product = {
        "route": "kitchen",
        "catalog_version_id": uid(),
        "ingredients": [{"id": ingredient, "name": name}],
    }
    assert not ingredient_options(product)[0]["free_extra"]
    spec = {
        "catalog_version_id": product["catalog_version_id"],
        "ingredients": {ingredient: "extra"},
    }
    with pytest.raises(DomainError, match="INGREDIENT_PAID"):
        customize(None, uid(), {}, product, spec)


async def test_erp_renamed_and_new_ingredients_require_consent(shop, erp):
    """Import real unextended v1 batches, including the reviewer's rename."""
    c, service, admin = shop.c, erp.service, erp.admin
    iid = erp.variants[0]["ingredients"][0]["id"]

    async def reimport():
        doc = service.export_menu(admin)
        assert doc["format"] == "peiding-menu.v1"
        assert "allow_extra" not in doc["data"]["products"][0]["variants"][0]["ingredients"][0]
        receipt = await post(c, "menu", **doc)
        assert service.menu_receipt(admin, {"receipt": receipt}) == receipt
        return (await state(c))["menu"][0]

    async def rename(name):
        refs = service.menu_reference(admin)["components"]
        row = next(i for i in refs if i["id"] == iid)
        service.save_menu_reference(admin, dict(row, name=name))
        return await reimport()

    async def reject(product, ingredient):
        line = dict(
            shop.pay["lines"][0],
            catalog_version_id=product["catalog_version_id"],
            ingredients={ingredient["id"]: "extra"},
        )
        body = dict(shop.pay, expected_minor=6500, lines=[line])
        assert not ingredient["free_extra"]
        assert (await post(c, "payments", 400, **body))["error"] == "INGREDIENT_PAID"
        assert not (await state(c))["orders"]

    for name in ("大腸", "滷大腸", "鮮蚵"):
        product = await rename(name)
        main = product["ingredients"][0]
        assert main["id"] == iid and main["name"] == name
        await reject(product, main)

    # Even a previously approved component cannot grant consent to a new name or another ID.
    old = await rename("蔥花")
    request = {
        "menu_token": (await state(c))["menu_token"],
        "password": OWNER,
        "allowed": [old["ingredients"][0]["extra_key"]],
    }
    await post(c, "menu/ingredient-policy", **request)
    assert (await state(c))["menu"][0]["ingredients"][0]["free_extra"]
    menu = service.menus(admin)["products"][0]
    menu.pop("effective_at")
    for name in ("花枝", "蝦仁", "蔥花"):
        ref = service.save_menu_reference(admin, {"kind": "ingredient", "name": name, "unit": "克"})
        menu["variants"][0]["ingredients"].append({"id": ref["data"]["id"], "quantity": "1"})
    service.save_menu(admin, menu)
    product = await reimport()
    assert product["ingredients"][0]["free_extra"]
    for ingredient in product["ingredients"][1:]:
        await reject(product, ingredient)
    renamed = await rename("滷大腸")
    await reject(renamed, renamed["ingredients"][0])
    await post(
        c, "menu/ingredient-policy", 400, **dict(request, menu_token=(await state(c))["menu_token"])
    )


async def test_ingredient_policy_permissions_revoke_and_retry(shop, database):
    from pos_v2.db import now

    c, k = shop.c, shop.k
    endpoint = "menu/ingredient-policy"
    before = await state(c)
    ingredient = before["menu"][0]["ingredients"][0]
    key = ingredient["extra_key"]
    request = {"allowed": [key], "menu_token": before["menu_token"], "password": OWNER}
    async with client(shop.app) as anonymous:
        await post(anonymous, endpoint, 401, **request)
    await post(k, endpoint, 403, **request)
    await post(c, endpoint, 403, **dict(request, password="wrong"))
    for invalid in ([key, key], [key, "0" * 64]):
        await post(c, endpoint, 400, **dict(request, allowed=invalid))
    assert await state(c) == before
    async with Feed(shop, k) as feed:
        assert await feed.next() == before["cursor"]
        await post(c, endpoint, **request)
        updated = await state(c)
        assert await feed.next() == updated["cursor"] != before["cursor"]
    assert all(p["ingredients"][0]["free_extra"] for p in updated["menu"])
    assert "ingredients" not in (await state(k))["menu"][0]
    assert (await post(c, endpoint, 400, **dict(request, allowed=[])))[
        "error"
    ] == "MENU_SELECTION_STALE"
    body = dict(
        shop.pay,
        lines=[dict(line, ingredients={ingredient["id"]: "extra"}) for line in shop.pay["lines"]],
    )
    ack = await post(c, "payments", **body)
    assert ack["movement"]["amount_minor"] == 15000
    await post(c, endpoint, menu_token=updated["menu_token"], allowed=[], password=OWNER)
    assert await post(c, "payments", **body) == ack
    pending = dict(body, order_id=uid(), command_id=uid(), captured_at=now().replace("+00:00", "Z"))
    assert (await post(c, "payments", 400, **pending))["error"] == "INGREDIENT_PAID"
    review = {"original": pending, "password": OWNER, "reason": "離線待核對"}
    # This payment was captured AFTER revocation. Earlier grants must not authorize it.
    assert (await post(c, "payments/review", 400, **review))["error"] == "INGREDIENT_PAID"
    saved = (await state(k))["orders"]
    assert len(saved) == 1 and saved[0]["lines"][0]["ingredients"][0]["level"] == "extra"
    with connection(database) as db:
        audit = db.execute("SELECT * FROM ingredient_policies ORDER BY seq").fetchall()
        assert len(audit) == 2 and audit[0]["actor_id"] == updated["actor"]["id"]
        assert json.loads(audit[0]["allowed"])[key]["id"] == ingredient["id"]
        assert json.loads(audit[1]["allowed"]) == {}


async def test_legacy_ingredient_policy_migration_restart_and_menu_clear(database, erp):
    # Existing TEST ledger already contains an ordinary pre-policy peiding-menu.v1 document.
    with connection(database, write=True) as db:
        token = auth.login(db, "owner", OWNER, None)
        db.execute("DROP TABLE ingredient_policies")
    old = apply_menu(database, token, canonical(erp.doc))
    async with client(create_app(database, ORIGIN)) as c:
        await post(c, "login", username="owner", password=OWNER)
        assert await post(c, "menu", **erp.doc) == old
        s = await state(c)
        ingredient = s["menu"][0]["ingredients"][0]
        assert not ingredient["free_extra"]
        await post(
            c,
            "menu/ingredient-policy",
            password=OWNER,
            menu_token=s["menu_token"],
            allowed=[ingredient["extra_key"]],
        )
    async with client(create_app(database, ORIGIN)) as c:
        await post(c, "login", username="owner", password=OWNER)
        s = await state(c)
        assert s["menu"][0]["ingredients"][0]["free_extra"]
        await post(c, "menu/clear", password=OWNER, pending=0, cursor=s["cursor"])
        await post(c, "menu", **erp.doc)
        assert not (await state(c))["menu"][0]["ingredients"][0]["free_extra"]


def test_free_extra_consent_binds_unit_and_never_trusts_menu_flags():
    from pos_v2.orders import ingredient_options

    row = {"id": uid(), "name": "蔥花", "unit": "克", "allow_extra": True, "free_extra": True}
    product = {"route": "kitchen", "ingredients": [row]}
    blocked = ingredient_options(product)[0]
    assert not blocked["free_extra"]
    grants = {blocked["extra_key"]}
    assert ingredient_options(product, grants)[0]["free_extra"]
    row["unit"] = "份"
    assert not ingredient_options(product, grants)[0]["free_extra"]


async def _rename_ingredient(c, erp, iid, name):
    ref = next(i for i in erp.service.menu_reference(erp.admin)["components"] if i["id"] == iid)
    erp.service.save_menu_reference(erp.admin, dict(ref, name=name))
    doc = erp.service.export_menu(erp.admin)
    receipt = await post(c, "menu", **doc)
    assert erp.service.menu_receipt(erp.admin, {"receipt": receipt}) == receipt
    return (await state(c))["menu"][0]


async def _grant(c, *keys):
    return await post(
        c,
        "menu/ingredient-policy",
        menu_token=(await state(c))["menu_token"],
        allowed=list(keys),
        password=OWNER,
    )


@pytest.mark.parametrize("change", ["revoke", "rename", "rename_back", "remove_readd"])
async def test_offline_ingredient_review_through_close(shop, erp, database, change):
    from copy import deepcopy

    from pos_v2.db import now

    c = shop.c
    iid = erp.variants[0]["ingredients"][0]["id"]
    original = await _rename_ingredient(c, erp, iid, "蔥花")
    ingredient = original["ingredients"][0]
    key = ingredient["extra_key"]
    await _grant(c, key)
    line = dict(
        shop.pay["lines"][0],
        catalog_version_id=original["catalog_version_id"],
        ingredients={iid: "extra"},
    )
    body = dict(
        shop.pay,
        lines=[line],
        expected_minor=6500,
        tendered_minor=6500,
        captured_at=now().replace("+00:00", "Z"),
    )
    policy_version = (await state(c))["ingredient_policy_version"]
    if change != "remove_readd":  # Also exercise a genuine unversioned legacy body.
        body["ingredient_policy_version"] = policy_version
    if change == "revoke":
        await _grant(c)
    elif change == "remove_readd":
        product = erp.service.menus(erp.admin)["products"][0]
        old_variants = deepcopy(product["variants"])
        product.pop("effective_at")
        for v in product["variants"]:
            v["ingredients"] = []
        updated = erp.service.save_menu(erp.admin, dict(product, no_ingredients=True))
        await post(c, "menu", **erp.service.export_menu(erp.admin))
        updated.pop("effective_at")
        erp.service.save_menu(erp.admin, dict(updated, variants=old_variants, no_ingredients=False))
        await post(c, "menu", **erp.service.export_menu(erp.admin))
    else:
        fresh = await _rename_ingredient(c, erp, iid, "青蔥")
        if change == "rename":
            await _grant(c, fresh["ingredients"][0]["extra_key"])
            stale = (await state(c))["menu_token"]
            await post(
                c, "menu/ingredient-policy", 400, menu_token=stale, allowed=[key], password=OWNER
            )
        else:
            await _rename_ingredient(c, erp, iid, "蔥花")

    current = (await state(c))["menu"][0]
    if change != "rename":
        assert current["ingredients"][0]["extra_key"] == key
        assert not current["ingredients"][0]["free_extra"]
        new_line = dict(line, catalog_version_id=current["catalog_version_id"])
        assert (await post(c, "payments", 400, **dict(body, lines=[new_line])))[
            "error"
        ] == "INGREDIENT_PAID"
    error = "INGREDIENT_PAID" if change == "revoke" else "MENU_CHANGED"
    assert (await post(c, "payments", 400, **body))["error"] == error
    review = {"original": body, "reason": "已核對離線收款", "password": OWNER}
    await post(shop.k, "payments/review", 403, **review)
    await post(c, "payments/review", 403, **dict(review, password="wrong"))
    await post(c, "payments/review", 400, **dict(review, reason=" "))
    assert not (await state(c))["orders"]
    ack = await post(c, "payments/review", **review)
    assert await post(c, "payments", **body) == ack == await post(c, "payments/review", **review)
    assert (await state(c))["menu"][0] == current
    await post(shop.k, "progress", action="complete", **order(shop, 2))
    await post(c, "handover", **order(shop, 3))
    shop.shift.count(uid(), {10000: 1, 5000: 1, 1000: 1, 500: 1}, pending=0)
    shop.shift.close(uid(), {}, pending=0)
    pack = erp.package.inspect_package(shop.shift.export())
    (snapshot,) = pack["data"]["order_snapshots"]
    assert erp.package.normalize_order(pack, snapshot)["gross"] == 6500
    assert snapshot["items"][0]["ingredient_changes"] == [
        {"ingredient_id": iid, "name": "蔥花", "level": "extra"}
    ]
    sales = [
        e
        for e in pack["data"]["events"]
        if e["event_type"] in ("order_placed", "payment_confirmed")
    ]
    assert len(sales) == 2
    for event in sales:
        assert event["authorized_by_id"] == event["actor_id"]
        assert event["correction_reason"] == review["reason"]
        assert event["occurred_at"] == body["captured_at"]
    with connection(database) as db:
        audit = db.execute("SELECT * FROM ingredient_policies ORDER BY seq").fetchall()
        proof = db.execute("SELECT * FROM ingredient_payment_policies").fetchall()
        assert len(proof) == 1 and proof[0]["policy_seq"] == policy_version
        assert proof[0]["inferred"] == (change == "remove_readd")
        assert [r["origin"] for r in audit] == {
            "revoke": ["owner", "owner"],
            "rename": ["owner", "menu_sync", "owner"],
            "rename_back": ["owner", "menu_sync"],
            "remove_readd": ["owner", "menu_sync"],
        }[change]
        assert key in json.loads(audit[0]["allowed"]) and json.loads(audit[1]["allowed"]) == {}


async def test_never_authorized_extra_cannot_be_reviewed(shop, erp):
    c = shop.c
    iid = erp.variants[0]["ingredients"][0]["id"]
    await _grant(c, (await state(c))["menu"][0]["ingredients"][0]["extra_key"])
    p = await _rename_ingredient(c, erp, iid, "大腸")
    line = dict(
        shop.pay["lines"][0], catalog_version_id=p["catalog_version_id"], ingredients={iid: "extra"}
    )
    body = dict(shop.pay, lines=[line], expected_minor=6500)
    assert (await post(c, "payments", 400, **body))["error"] == "INGREDIENT_PAID"
    denied = await post(c, "payments/review", 400, original=body, password=OWNER, reason="核對原價")
    assert denied["error"] == "INGREDIENT_PAID"
    assert not (await state(c))["orders"]


async def test_review_matches_exact_ingredient_policy_and_capture_window(shop, database):
    from pos_v2.db import now

    c = shop.c
    ingredient = (await state(c))["menu"][0]["ingredients"][0]
    key = ingredient["extra_key"]
    await _grant(c, key)
    old = (await state(c))["ingredient_policy_version"]
    line = dict(shop.pay["lines"][0], ingredients={ingredient["id"]: "extra"})
    original = dict(
        shop.pay,
        lines=[line],
        expected_minor=6500,
        ingredient_policy_version=old,
        captured_at=now().replace("+00:00", "Z"),
    )
    await _grant(c)
    gap = now().replace("+00:00", "Z")
    await _grant(c, key)
    new = (await state(c))["ingredient_policy_version"]
    assert new > old
    await _grant(c)
    legacy_gap = dict(original, captured_at=gap)
    del legacy_gap["ingredient_policy_version"]
    for wrong in (
        dict(original, ingredient_policy_version=new),
        dict(original, ingredient_policy_version=9999999),
        dict(original, captured_at=gap),
        legacy_gap,
        dict(original, captured_at=None),
        dict(original, captured_at="2000-01-01T00:00:00Z"),
        dict(original, captured_at="2099-12-31T23:00:00Z"),
    ):
        denied = await post(
            c, "payments/review", 400, original=wrong, password=OWNER, reason="核對"
        )
        assert denied["error"] == "INGREDIENT_PAID"
    assert not (await state(c))["orders"]
    with connection(database) as db:
        assert not db.execute("SELECT 1 FROM ingredient_payment_policies").fetchone()
    ack = await post(c, "payments/review", original=original, password=OWNER, reason="原收款時有效")
    assert await post(c, "payments", **original) == ack
    for version in (new, None):
        changed = dict(original, ingredient_policy_version=version)
        assert (await post(c, "payments", 409, **changed))["error"] == "IDEMPOTENCY_CONFLICT"
    assert len((await state(c))["orders"]) == 1


async def test_ingredient_review_cannot_mix_menu_versions(shop, erp):
    from copy import deepcopy

    from pos_v2.db import now

    c = shop.c
    row = (await state(c))["menu"][0]
    ingredient = row["ingredients"][0]
    await _grant(c, ingredient["extra_key"])
    version = (await state(c))["ingredient_policy_version"]
    captured = now().replace("+00:00", "Z")
    product = deepcopy(erp.product)
    product.pop("effective_at")
    product["variants"][0]["price"] = "75"
    erp.service.save_menu(erp.admin, product)
    await post(c, "menu", **erp.service.export_menu(erp.admin))
    updated = (await state(c))["menu"][0]
    assert updated["ingredients"][0]["free_extra"]
    assert updated["catalog_version_id"] != row["catalog_version_id"]
    for sku, at in ((updated, captured), (row, now().replace("+00:00", "Z"))):
        line = dict(
            shop.pay["lines"][0],
            catalog_version_id=sku["catalog_version_id"],
            ingredients={ingredient["id"]: "extra"},
        )
        wrong = dict(
            shop.pay,
            lines=[line],
            expected_minor=sku["price_minor"],
            ingredient_policy_version=version,
            captured_at=at,
        )
        denied = await post(
            c, "payments/review", 400, original=wrong, password=OWNER, reason="查價"
        )
        assert denied["error"] == "MENU_CHANGED"
    assert not (await state(c))["orders"]


@pytest.mark.parametrize("sleep_across_both", [False, True])
async def test_scheduled_ingredient_cutovers_never_revive_old_grants(
    shop, erp, database, sleep_across_both
):
    from copy import deepcopy
    from datetime import UTC, datetime, timedelta

    from pos_v2.contracts import digest

    c = shop.c
    initial = (await state(c))["menu"][0]["ingredients"][0]
    await _grant(c, initial["extra_key"])
    current = await state(c)
    starts = datetime.now(UTC) + timedelta(days=1)
    for n, name in enumerate(("預約新名", initial["name"]), 2):
        doc = deepcopy(erp.doc)
        data = doc["data"]
        product = data["products"][0]
        effective = starts + timedelta(days=n - 2)
        product.update(version_id=uid(), revision=n, effective_at=effective.isoformat())
        for v in product["variants"]:
            for i in v["ingredients"]:
                i["name"] = name
        next(i for i in data["components"] if i["id"] == initial["id"])["name"] = name
        doc.update(version=n, batch_id=uid(), content_hash=digest(data))
        await post(c, "menu", **doc)
        # Scheduled versions must not revoke current permission at import.
        assert (await state(c))["menu"] == current["menu"]
    with connection(database) as db:
        assert db.execute("SELECT count(*) FROM ingredient_policies").fetchone()[0] == 1
    if not sleep_across_both:
        with patch("pos_v2.realtime.now", return_value=starts.isoformat(timespec="microseconds")):
            active = (await state(c))["menu"][0]["ingredients"][0]
            assert active["name"] == "預約新名" and not active["free_extra"]
    with patch("pos_v2.realtime.now", return_value=(starts + timedelta(days=2)).isoformat()):
        restored = await state(c)
        assert restored["menu"][0]["ingredients"][0] == initial
        assert restored["ingredient_policy_version"] > current["ingredient_policy_version"]
    with connection(database) as db:
        rows = db.execute("SELECT * FROM ingredient_policies WHERE origin='menu_sync'").fetchall()
        assert len(rows) == 1
        assert rows[0]["changed_at"] == starts.isoformat(timespec="microseconds")
        assert not db.execute("SELECT 1 FROM menu_cutovers").fetchone()


async def test_ingredient_upgrade_prunes_gap_in_older_menu_history(shop, erp, database):
    # Recreate the previous schema, with consent silently retained through a rename and return.
    c = shop.c
    ingredient = (await state(c))["menu"][0]["ingredients"][0]
    await _grant(c, ingredient["extra_key"])
    await _rename_ingredient(c, erp, ingredient["id"], "新名稱")
    await _rename_ingredient(c, erp, ingredient["id"], ingredient["name"])
    with connection(database, write=True) as db:
        db.execute("DROP TABLE ingredient_payment_policies")
        db.execute("DROP TABLE menu_cutovers")
        db.execute("DELETE FROM ingredient_policies WHERE origin='menu_sync'")
        db.execute("ALTER TABLE ingredient_policies DROP COLUMN origin")
    async with client(create_app(database, ORIGIN)) as restarted:
        await post(restarted, "login", username="owner", password=OWNER)
        assert (await state(restarted))["menu"][0]["ingredients"][0] == ingredient
    with connection(database) as db:
        assert [
            r[0] for r in db.execute("SELECT origin FROM ingredient_policies ORDER BY seq")
        ] == ["owner", "menu_sync"]
        assert not db.execute("PRAGMA foreign_key_check").fetchall()


async def _two_ingredients(shop, erp):
    c = shop.c
    await _rename_ingredient(c, erp, erp.variants[0]["ingredients"][0]["id"], "蔥花")
    product = erp.service.menus(erp.admin)["products"][0]
    product.pop("effective_at")
    ref = erp.service.save_menu_reference(
        erp.admin, {"kind": "ingredient", "name": "香菜", "unit": "克"}
    )
    product["variants"][0]["ingredients"].append({"id": ref["data"]["id"], "quantity": "1"})
    erp.service.save_menu(erp.admin, product)
    await post(c, "menu", **erp.service.export_menu(erp.admin))
    m = (await state(c))["menu"][0]
    a, b = m["ingredients"]
    assert [a["name"], b["name"]] == ["蔥花", "香菜"]
    return m, a, b


async def _reprice(shop, erp, *, recipe_change=False, price="75"):
    product = erp.service.menus(erp.admin)["products"][0]
    product.pop("effective_at")
    variant = product["variants"][0]
    variant["price"] = price
    if recipe_change:
        variant["ingredients"][0]["maximum"] = "9"
    erp.service.save_menu(erp.admin, product)
    receipt = await post(shop.c, "menu", **erp.service.export_menu(erp.admin))
    assert erp.service.menu_receipt(erp.admin, {"receipt": receipt}) == receipt
    return (await state(shop.c))["menu"]


@pytest.mark.parametrize(
    "mode",
    [
        "add",
        "remove",
        "review",
        "price",
        "price_add",
        "price_revoke",
        "price_legacy",
        "price_return",
    ],
)
async def test_offline_extra_policy_and_price_to_erp(shop, erp, database, mode):
    from pos_v2.db import now

    c = shop.c
    menu, a, b = await _two_ingredients(shop, erp)
    keys = [a["extra_key"], b["extra_key"]]
    await _grant(c, *(keys if mode == "remove" else keys[:1]))
    seen = (await state(c))["ingredient_policy_version"]
    if mode in ("remove", "add", "review", "price_add"):
        await _grant(c, *(keys[:1] if mode == "remove" else keys))
    price = mode.startswith("price")
    if price:
        await _reprice(shop, erp)
    if mode == "price_return":
        await _reprice(shop, erp, price="65")
    actual = (await state(c))["ingredient_policy_version"]
    line = dict(
        shop.pay["lines"][0],
        catalog_version_id=menu["catalog_version_id"],
        ingredients={a["id"]: "extra"},
    )
    body = dict(
        shop.pay,
        lines=[line],
        expected_minor=6500,
        tendered_minor=6500,
        captured_at=now().replace("+00:00", "Z"),
    )
    if mode != "price_legacy":
        body["ingredient_policy_version"] = seen
    if mode in ("review", "price_revoke"):
        await _grant(c)
    if price or mode == "review":
        error = "MENU_CHANGED" if price else "INGREDIENT_PAID"
        assert (await post(c, "payments", 400, **body))["error"] == error
        approval = {"original": body, "reason": "核對原單", "password": OWNER}
        if price:
            assert (await post(c, "payments/review", 400, **approval))["error"] == "MENU_CHANGED"
            approval["confirm_original_price"] = True
        ack = await post(c, "payments/review", **approval)
    else:
        ack = await post(c, "payments", **body)
    assert await post(c, "payments", **body) == ack
    assert (await post(c, "payments", 409, **dict(body, ingredient_policy_version=seen + 1)))[
        "error"
    ] == "IDEMPOTENCY_CONFLICT"
    await post(shop.k, "progress", action="complete", **order(shop, 2))
    await post(c, "handover", **order(shop, 3))
    shop.shift.count(uid(), {10000: 1, 5000: 1, 1000: 1, 500: 1}, pending=0)
    shop.shift.close(uid(), {}, pending=0)
    pack = erp.package.inspect_package(shop.shift.export())
    assert pack["manifest"]["closure_status"] == "normal"
    (snapshot,) = pack["data"]["order_snapshots"]
    assert erp.package.normalize_order(pack, snapshot)["gross"] == 6500
    (item,) = snapshot["items"]
    assert item["catalog_version_id"] == menu["catalog_version_id"]
    assert item["ingredient_changes"] == [
        {"ingredient_id": a["id"], "name": "蔥花", "level": "extra"}
    ]
    with connection(database) as db:
        (audit,) = db.execute("SELECT * FROM ingredient_payment_policies")
        assert audit["policy_seq"] == actual
        assert audit["client_policy_seq"] == body.get("ingredient_policy_version")
        assert audit["price_reviewed"] == price


async def test_policy_snapshot_intersection_and_revocation_gap(shop, erp, database):
    from pos_v2.db import now

    c = shop.c
    m, a, b = await _two_ingredients(shop, erp)
    await _grant(c, a["extra_key"])
    first = (await state(c))["ingredient_policy_version"]
    await _grant(c, b["extra_key"])
    gap = now().replace("+00:00", "Z")
    await _grant(c, a["extra_key"], b["extra_key"])
    current = (await state(c))["ingredient_policy_version"]
    line = dict(
        shop.pay["lines"][0],
        catalog_version_id=m["catalog_version_id"],
        ingredients={a["id"]: "extra"},
    )
    both = dict(line, ingredients={a["id"]: "extra", b["id"]: "extra"})
    body = dict(
        shop.pay,
        lines=[line],
        expected_minor=6500,
        captured_at=now().replace("+00:00", "Z"),
        ingredient_policy_version=first,
    )
    legacy_gap = dict(body, captured_at=gap)
    del legacy_gap["ingredient_policy_version"]
    for wrong in [
        dict(body, lines=[both]),  # tablet only allowed the first
        dict(body, ingredient_policy_version=current - 1),  # tablet only allowed the second
        dict(body, ingredient_policy_version=0),
        dict(body, ingredient_policy_version=9999999),
        dict(body, captured_at=gap),
        legacy_gap,
    ]:
        assert (await post(c, "payments", 400, **wrong))["error"] == "INGREDIENT_PAID"
        assert (
            await post(
                c,
                "payments/review",
                400,
                original=wrong,
                password=OWNER,
                reason="核對",
                confirm_original_price=True,
            )
        )["error"] == "INGREDIENT_PAID"
    with connection(database) as db:
        assert not db.execute("SELECT 1 FROM ingredient_payment_policies").fetchone()
    assert not (await state(c))["orders"]
    valid = dict(body, lines=[both], ingredient_policy_version=current)
    ack = await post(c, "payments", **valid)
    assert ack["movement"]["amount_minor"] == 6500


@pytest.mark.parametrize(
    "change",
    [
        "recipe",
        "recipe_return",
        "mixed",
        "future",
        "amount",
        "revoked",
        "owner",
        "same_sibling",
        "two_sizes",
        "multi_price",
    ],
)
async def test_review_price_scope(shop, erp, database, change):
    from pos_v2.db import now

    c = shop.c
    a = (await state(c))["menu"][0]["ingredients"][0]
    await _grant(c, a["extra_key"])
    version = (await state(c))["ingredient_policy_version"]
    old = [dict(row, ingredients={a["id"]: "extra"}) for row in shop.pay["lines"]]
    earlier = now().replace("+00:00", "Z")
    new = await _reprice(shop, erp, recipe_change=change in ("recipe", "recipe_return"))
    if change == "recipe_return":
        product = erp.service.menus(erp.admin)["products"][0]
        product.pop("effective_at")
        product["variants"][0]["ingredients"][0]["maximum"] = "8"
        product["variants"][0]["price"] = "80"
        erp.service.save_menu(erp.admin, product)
        await post(c, "menu", **erp.service.export_menu(erp.admin))
    if change == "revoked":
        await _grant(c)
    if change == "multi_price":
        await _reprice(shop, erp, price="80")
    at = now().replace("+00:00", "Z")
    lines = old[:1]
    amount = 6500
    if change == "mixed":
        lines = [old[0], dict(old[1], catalog_version_id=new[1]["catalog_version_id"])]
        amount = 15000
    elif change == "future":
        lines = [dict(old[0], catalog_version_id=new[0]["catalog_version_id"])]
        amount = 7500
        at = earlier
    elif change == "amount":
        amount = 6400
    elif change == "same_sibling":
        lines = old[1:]
        amount = 8500
    elif change == "two_sizes":
        lines = old
        amount = 15000
    body = dict(
        shop.pay,
        lines=lines,
        expected_minor=amount,
        captured_at=at,
        ingredient_policy_version=version,
    )
    approval = {
        "original": body,
        "password": OWNER,
        "reason": "核對舊價",
        "confirm_original_price": True,
    }
    if change == "owner":
        await post(c, "payments/review", 403, **dict(approval, password="wrong"))
        await post(shop.k, "payments/review", 403, **approval)
        await post(c, "payments/review", 400, **dict(approval, reason=" "))
    elif change in ("same_sibling", "two_sizes", "multi_price"):
        ack = await post(c, "payments/review", **approval)
        assert ack["movement"]["amount_minor"] == amount
        assert await post(c, "payments", **body) == ack
        return
    else:
        error = await post(c, "payments/review", 400, **approval)
        assert error["error"] == ("INGREDIENT_PAID" if change == "revoked" else "MENU_CHANGED")
    assert not (await state(c))["orders"]
    with connection(database) as db:
        assert not db.execute("SELECT 1 FROM ingredient_payment_policies").fetchone()


async def test_policy_audit_upgrade_retains_inferred_and_explicit(shop, database):
    from pos_v2.db import prepare_ingredient_policies

    c = shop.c
    a = (await state(c))["menu"][0]["ingredients"][0]
    await _grant(c, a["extra_key"])
    seq = (await state(c))["ingredient_policy_version"]
    line = dict(shop.pay["lines"][0], ingredients={a["id"]: "extra"})
    for version in (seq, None):
        await post(
            c,
            "payments",
            **dict(
                shop.pay,
                lines=[line],
                expected_minor=6500,
                order_id=uid(),
                command_id=uid(),
                ingredient_policy_version=version,
            ),
        )
    with connection(database, write=True) as db:
        db.execute("ALTER TABLE ingredient_payment_policies DROP COLUMN client_policy_seq")
        db.execute("ALTER TABLE ingredient_payment_policies DROP COLUMN price_reviewed")
        for _ in range(2):
            prepare_ingredient_policies(db)
            rows = db.execute(
                "SELECT policy_seq,inferred,client_policy_seq,price_reviewed FROM ingredient_payment_policies ORDER BY inferred"
            )
            assert list(map(tuple, rows)) == [(seq, 0, seq, 0), (seq, 1, None, 0)]
            assert not db.execute("PRAGMA foreign_key_check").fetchall()


async def test_review_scheduled_price_uses_only_effective_versions(shop, erp):
    from copy import deepcopy
    from datetime import UTC, datetime, timedelta

    from pos_v2.contracts import digest

    c = shop.c
    a = (await state(c))["menu"][0]["ingredients"][0]
    await _grant(c, a["extra_key"])
    version = (await state(c))["ingredient_policy_version"]
    tomorrow = datetime.now(UTC) + timedelta(days=1)
    doc = deepcopy(erp.doc)
    product = doc["data"]["products"][0]
    product.update(version_id=uid(), revision=2, effective_at=tomorrow.isoformat())
    product["variants"][0]["price"] = "75"
    doc.update(version=2, batch_id=uid(), content_hash=digest(doc["data"]))
    await post(c, "menu", **doc)
    line = dict(shop.pay["lines"][0], ingredients={a["id"]: "extra"})
    approval = {"reason": "核對預約調價", "password": OWNER, "confirm_original_price": True}
    body = dict(
        shop.pay,
        lines=[line],
        expected_minor=6500,
        ingredient_policy_version=version,
        captured_at=tomorrow.isoformat().replace("+00:00", "Z"),
    )
    future = dict(
        body,
        lines=[dict(line, catalog_version_id=product["version_id"])],
        expected_minor=7500,
        captured_at=(tomorrow - timedelta(seconds=1)).isoformat().replace("+00:00", "Z"),
    )
    with patch("pos_v2.shifts.now", return_value=(tomorrow + timedelta(seconds=1)).isoformat()):
        assert (await post(c, "payments/review", 400, original=future, **approval))[
            "error"
        ] == "MENU_CHANGED"
        assert (await post(c, "payments", 400, **body))["error"] == "MENU_CHANGED"
        ack = await post(c, "payments/review", original=body, **approval)
        assert ack["movement"]["amount_minor"] == 6500


async def test_price_review_without_ingredient_extra_unchanged(shop, erp):
    from pos_v2.db import now

    await _reprice(shop, erp)
    body = dict(shop.pay, captured_at=now().replace("+00:00", "Z"))
    assert (await post(shop.c, "payments", 400, **body))["error"] == "MENU_CHANGED"
    ack = await post(shop.c, "payments/review", original=body, reason="核對舊價", password=OWNER)
    assert ack["movement"]["amount_minor"] == 15000


@pytest.mark.parametrize("exception", [False, True])
async def test_opening_handoff_is_owner_only_and_uses_actual_count(shop, exception):
    c = shop.c
    assert "opening" not in await state(c)
    actual = {5000: 1, 1000: 4 if exception else 5}
    shop.shift.count(uid(), actual, pending=0)
    if exception:
        shop.shift.approve(uid(), "前班實盤短少", OWNER)
    shop.shift.close(
        uid(),
        {5000: 1, 1000: 2},
        pending=0,
        exception=exception,
        password=OWNER if exception else None,
    )
    assert "opening" not in await state(shop.k)
    closed = await state(c)
    hint = closed["opening"]
    assert hint["previous_day"] == closed["today"]
    assert {row["denomination_minor"]: row["count"] for row in hint["retained"]} == {
        5000: 1,
        1000: 2,
    }
    # Drawer was adjusted to $80. Only count what the new cashier confirmed.
    body = {
        "command_id": uid(),
        "shift_id": uid(),
        "counts": {"5000": 1, "1000": 3},
        "opening_token": hint["token"],
    }
    await post(shop.k, "shifts/open", 403, **body)
    ack = await post(c, "shifts/open", **body)
    assert ack["count"]["total_minor"] == 8000
    assert await post(c, "shifts/open", **body) == ack
    await post(c, "shifts/open", 409, **dict(body, opening_token="0" * 64))
    assert "opening" not in await state(c)
    report = (await c.get("/api/reports/daily")).json()
    assert "opening_minor" not in report["shifts"][0]
    assert report["shifts"][1]["retained_minor"] == 7000
    await post(
        c,
        "shifts/count",
        shift_id=body["shift_id"],
        command_id=uid(),
        counts=body["counts"],
        pending=0,
    )
    counted = await state(c)
    assert counted["balance"]["difference_minor"] == 0
    await post(
        c,
        "shifts/close",
        shift_id=body["shift_id"],
        command_id=uid(),
        counts={},
        pending=0,
        count_id=counted["balance"]["count"]["count_id"],
    )
    latest = (await state(c))["opening"]
    assert latest["retained"] == [] and latest["token"] != hint["token"]
    stale = await post(c, "shifts/open", 400, **dict(body, command_id=uid(), shift_id=uid()))
    assert stale["error"] == "OPENING_CHANGED"
    assert not (await state(c))["shift_id"]


async def test_midnight_handoff_and_order_export(database, erp):
    from pos_v2.realtime import terminal

    before = "2030-12-31T15:59:59.000000+00:00"
    midnight = "2030-12-31T16:00:00.000000+00:00"
    async with client(create_app(database, ORIGIN)) as c:
        await post(c, "login", username="owner", password=OWNER)
        await post(c, "menu", **erp.doc)
        with (
            patch("pos_v2.realtime.now", return_value=before),
            patch("pos_v2.shifts.now", return_value=before),
        ):
            first = await state(c)
            assert first["today"] == "2030-12-31" and first["opening"]["previous_day"] is None
            assert first["opening"]["retained"] == []
            sid = uid()
            await post(
                c,
                "shifts/open",
                shift_id=sid,
                command_id=uid(),
                opening_token=first["opening"]["token"],
                counts={"10000": 1},
            )
        token = c.cookies[auth.COOKIE]
        with connection(database) as db:
            shift = Shift(database, token, terminal(db, auth.current(db, token)), sid)
        with (
            patch("pos_v2.realtime.now", return_value=midnight),
            patch("pos_v2.shifts.now", return_value=midnight),
        ):
            overnight = await state(c)
            assert overnight["today"] == "2031-01-01" and overnight["shift_day"] == "2030-12-31"
            oid = uid()
            shift.pay_cash(uid(), oid, [first["menu"][0]["sku_id"]], 6500)
            shift.complete(uid(), oid)
            shift.handover(uid(), oid)
            assert not (await records(c, "2031-01-01"))["shifts"]
            old_day = await records(c, overnight["shift_day"])
            assert old_day["shifts"][0]["orders"][0]["id"] == oid
            shift.count(uid(), {10000: 1, 5000: 1, 1000: 1, 500: 1}, pending=0)
            shift.close(uid(), {10000: 1}, pending=0)
            package = erp.package.inspect_package(shift.export())
            (sale,) = package["data"]["order_snapshots"]
            assert erp.package.normalize_order(package, sale)["gross"] == 6500
            assert sale["business_date"] == "2030-12-31"
            payment = next(
                e for e in package["data"]["events"] if e["event_type"] == "payment_confirmed"
            )
            assert payment["cash_business_date"] == "2030-12-31"
            assert payment["occurred_at"] == midnight
            hint = (await state(c))["opening"]
            assert hint["previous_day"] == "2030-12-31"
            await post(
                c,
                "shifts/open",
                shift_id=uid(),
                command_id=uid(),
                opening_token=hint["token"],
                counts={"10000": 1},
            )
            assert (await state(c))["shift_day"] == "2031-01-01"
            for day, total in [("2030-12-31", 6500), ("2031-01-01", 0)]:
                report = (await c.get("/api/reports/daily", params={"business_date": day})).json()
                assert report["totals"]["revenue"] == total and len(report["shifts"]) == 1


async def test_midnight_rejects_stale_opening_dialog(database):
    async with client(create_app(database, ORIGIN)) as c:
        await post(c, "login", username="owner", password=OWNER)
        with patch("pos_v2.realtime.now", return_value="2030-01-31T15:59:59+00:00"):
            preview = (await state(c))["opening"]
        with patch("pos_v2.shifts.now", return_value="2030-01-31T16:00:00+00:00"):
            error = await post(
                c,
                "shifts/open",
                400,
                command_id=uid(),
                shift_id=uid(),
                counts={},
                opening_token=preview["token"],
            )
        assert error["error"] == "OPENING_CHANGED"
        assert not (await state(c))["shift_id"]


async def _closed_sale(shop, bank=False):
    pay = shop.pay.copy()
    if bank:
        pay.pop("tendered_minor")
        pay.update(method="bank", bank_observed=True, bank_suffix="00123")
    await post(shop.c, "payments", **pay)
    if bank:
        shop.shift.check_bank(pay["order_id"], "00123", 15000)
    await post(shop.k, "progress", action="complete", **order(shop, 2))
    await post(shop.c, "handover", **order(shop, 4))
    sale = (await state(shop.c))["orders"][0]
    shop.shift.count(uid(), {10000: 1} if bank else {10000: 2, 5000: 1}, pending=0)
    check = shop.shift.reconcile_bank(uid(), 15000)["check_id"] if bank else None
    shop.shift.close(uid(), {10000: 1}, pending=0, bank_check_id=check)
    return sale


def _next_shift(shop):
    shift = Shift(shop.shift.path, shop.shift.token, shop.shift.device, uid())
    shift.open(uid(), {10000: 1})
    return shift


@pytest.mark.parametrize("shop", ["yesterday"], indirect=True)
@pytest.mark.parametrize("bank", [False, True])
async def test_cross_shift_refund_history_and_erp(shop, erp, bank):
    import base64
    import csv
    import io
    from zipfile import ZipFile

    from pos_v2.archive import download

    c, k = shop.c, shop.k
    first = shop.shift
    initial = await state(c)
    today = initial["today"]
    # The cashier opened yesterday, kept selling after midnight and closed today.
    sale = await _closed_sale(shop, bank)
    original = download(first.path, first.token, first.id)
    pack = erp.package.inspect_package(original)
    original_event = next(e for e in pack["data"]["events"] if e["event_type"] == "order_placed")
    assert erp.package.normalize_order(pack, pack["data"]["order_snapshots"][0])["gross"] == 15000
    day = original_event["business_date"]
    assert day == initial["shift_day"] < today
    shift = _next_shift(shop)
    quote = {
        "shift_id": shift.id,
        "original_shift_id": first.id,
        "order_id": sale["id"],
        "revision": sale["revision"],
        "item_ids": [sale["lines"][0]["id"]],
    }
    await post(k, "refunds/quote", 403, **quote)
    for wrong in [None, shift.id, uid()]:
        await post(c, "refunds/quote", 400, **dict(quote, original_shift_id=wrong))
    assert (await post(c, "refunds/quote", **quote))["refund_minor"] == 6500
    approval = dict(quote, amount_minor=6500, command_id=uid(), reason="前班多收", password=OWNER)
    await post(k, "refunds/approve", 403, **approval)
    await post(c, "refunds/approve", 403, **dict(approval, password="wrong"))
    await post(c, "refunds/approve", 400, **dict(approval, amount_minor=8500))
    await post(c, "refunds/approve", 400, **dict(approval, reason=" "))
    results = await asyncio.gather(
        *(
            c.post("/api/refunds/approve", json=body)
            for body in [approval, dict(approval, command_id=uid())]
        )
    )
    assert sorted(r.status_code for r in results) == [200, 409]
    ok = next(r.json() for r in results if r.status_code == 200)
    winner = next(json.loads(r.request.content) for r in results if r.status_code == 200)
    assert await post(c, "refunds/approve", **winner) == ok
    await post(c, "refunds/approve", 409, **dict(winner, original_shift_id=uid()))
    current = await state(c)
    assert not current["orders"] and current["pending_cross"][0]["refund_id"] == ok["refund_id"]
    assert "pending_cross" not in await state(k)
    assert current["bank_reconciliation"]["expected_minor"] == 0
    with pytest.raises(DomainError, match="REFUND_PENDING"):
        shift.count(uid(), {}, pending=0)
    (old,) = (await records(k, day))["shifts"]
    (new,) = (await records(k, today))["shifts"]
    assert old["totals"]["revenue"] == 15000 and not new["orders"]
    assert new["totals"] == {"cash": 0, "bank": 0, "pending": 6500, "refund": 0, "revenue": -6500}
    assert "reason" not in old["orders"][0]["later_refunds"][0]
    assert "refund_id" not in new["cross_refunds"][0] and "reason" not in new["cross_refunds"][0]
    delivery = {
        "command_id": uid(),
        "shift_id": shift.id,
        "order_id": sale["id"],
        "refund_id": ok["refund_id"],
    }
    await post(k, "refunds/deliver", 403, **delivery)
    await post(c, "refunds/deliver", 400, **dict(delivery, refund_id=uid()))
    delivered = await post(c, "refunds/deliver", **delivery)
    assert await post(c, "refunds/deliver", **delivery) == delivered
    await post(c, "refunds/deliver", 400, **dict(delivery, command_id=uid()))
    assert not (await state(c)).get("pending_cross")
    (old,) = (await records(c, day))["shifts"]
    (new,) = (await records(c, today))["shifts"]
    row = old["orders"][0]
    assert row["later_refunds"][0]["delivered_at"] and row["refunded_minor"] == 0
    assert row["refund_revision"] == sale["revision"] + 2
    assert new["totals"] == {
        "cash": -6500,
        "bank": 0,
        "pending": 0,
        "refund": 6500,
        "revenue": -6500,
    }
    await post(c, "refunds/quote", 400, **dict(quote, revision=row["refund_revision"]))
    shift.count(uid(), {1000: 3, 500: 1}, pending=0)
    with pytest.raises(DomainError, match="COUNT_LOCKED"):
        shift.quote_refund(
            sale["id"], row["refund_revision"], [sale["lines"][1]["id"]], original_shift_id=first.id
        )
    assert shift.close(uid(), {}, pending=0)["expected_minor"] == 3500
    daily = (await c.get("/api/reports/daily", params={"business_date": day})).json()
    t = daily["totals"]
    assert not daily["refunds"] and t["product_amount"] == t["revenue"] == 15000
    assert t["sales"] == t["valid"] == 1 and t["cancelled_items"] == 0 and t["quantity"] == 2
    assert t["bank"] == (15000 if bank else 0)
    # A second refund is posted in a third shift before the middle one is exported.
    later = _next_shift(shop)
    second = dict(
        approval,
        shift_id=later.id,
        command_id=uid(),
        item_ids=[sale["lines"][1]["id"]],
        amount_minor=8500,
        revision=row["refund_revision"],
    )
    approved = await post(c, "refunds/approve", **second)
    assert approved["calculation"]["delivered_refunds_minor"] == 6500
    later.deliver_refund(uid(), sale["id"], approved["refund_id"])
    later.count(uid(), {1000: 1, 500: 1}, pending=0)
    assert later.close(uid(), {}, pending=0)["expected_minor"] == 1500
    assert download(first.path, first.token, first.id) == original
    assert erp.package.inspect_package(first.export())["data"] == pack["data"]
    raw2, raw3 = shift.export(), later.export()
    for raw, net, rev in [(raw2, 8500, 7), (raw3, 0, 9)]:
        data = erp.package.inspect_package(raw)["data"]
        (snap,) = data["order_snapshots"]
        assert snap["business_date"] == day and snap["due_minor"] == net
        assert snap["revision"] == rev and snap["refund_delivered_minor"] == 15000 - net
        assert not any(e["event_type"] == "order_placed" for e in data["events"])
        approved, paid = [e for e in data["events"] if e["event_type"].startswith("refund_")]
        assert approved["entity_revision"] == rev - 1 and paid["entity_revision"] == rev
        assert (
            approved["original_event_id"] == paid["original_event_id"] == original_event["event_id"]
        )
        assert approved["business_date"] == paid["cash_business_date"] == today
        with ZipFile(io.BytesIO(raw)) as z:
            assert "本檔含跨班退款" in z.read("README.txt").decode()
            (movement,) = csv.DictReader(
                io.StringIO(z.read("payments_refunds.csv").decode("utf-8-sig"))
            )
            assert movement["original_sale_business_date"] == day
            assert movement["cash_business_date"] == today
    third = (await c.get("/api/reports/daily", params={"business_date": today})).json()
    t = third["totals"]
    assert (
        t["sales"] == 0
        and t["bank"] == 0
        and t["product_amount"] - t["cross_refund"] == t["cash"] == t["revenue"] == -15000
    )
    assert [(r["original_day"], r["original_number"], r["shift"]) for r in third["refunds"]] == [
        (day, 1, 1),
        (day, 1, 2),
    ]
    # Real ERP in a temporary database. Its advanced path reconciles the cumulative
    # snapshot against prior batches, while this batch contributes only its new deltas.
    for idx, raw in enumerate([original, raw2, raw3, raw3]):
        content = base64.b64encode(raw).decode()

        def send(content=content, **body):
            return erp.service.import_pos_package(erp.admin, {"content": content, **body})

        if not idx:
            send(action="register", confirmed=True, environment="test", reason="測試來源")
        result = send(action="commit", confirmed=True, token=send()["token"])
        if idx:
            assert result["rows"][0]["payment_state"] == "已登錄", result["rows"][0]["message"]
    with erp.service.db.read() as db:
        payouts = db.execute(
            "SELECT d.business_date, e.amount FROM cash_entries e JOIN documents d ON d.id=e.document_id WHERE e.purpose='refund' ORDER BY e.amount DESC"
        ).fetchall()
        assert [tuple(r) for r in payouts] == [(today, -6500), (today, -8500)]


async def test_cross_refund_same_number_and_second_approval(shop, erp):
    c = shop.c
    first = await _closed_sale(shop)
    shift = _next_shift(shop)
    # Both orders have pickup number 001. Only the selected earlier sale is adjusted.
    new_id = uid()
    await post(
        c, "payments", **dict(shop.pay, shift_id=shift.id, order_id=new_id, command_id=uid())
    )
    shift.complete(uid(), new_id)
    shift.handover(uid(), new_id)
    original_id = first["id"]
    keys = [i["id"] for i in first["lines"]]
    approval = {
        "order_id": original_id,
        "shift_id": shift.id,
        "original_shift_id": shop.sid,
        "password": OWNER,
        "reason": "同號不同班",
        "revision": first["revision"],
        "command_id": uid(),
        "item_ids": [keys[0]],
        "amount_minor": 6500,
    }
    await post(c, "refunds/approve", 400, **dict(approval, item_ids=[keys[0]] * 2))
    await post(c, "refunds/approve", 400, **dict(approval, order_id=new_id))
    result = await post(c, "refunds/approve", **approval)
    shift.deliver_refund(uid(), original_id, result["refund_id"])
    second = dict(
        approval,
        item_ids=[keys[1]],
        command_id=uid(),
        revision=first["revision"] + 2,
        amount_minor=8500,
    )
    approved = await post(c, "refunds/approve", **second)
    with pytest.raises(DomainError, match="REFUND_UNAVAILABLE"):
        shift.deliver_refund(uid(), original_id, result["refund_id"])
    assert (await state(c))["pending_cross"][0]["amount_minor"] == 8500
    shift.deliver_refund(uid(), original_id, approved["refund_id"])
    (sale,) = (await state(c))["orders"]
    assert sale["id"] == new_id and sale["number"] == first["number"] and not sale["refunded_minor"]
    shift.count(uid(), {10000: 1}, pending=0)
    assert shift.close(uid(), {}, pending=0)["expected_minor"] == 10000
    report = (await c.get("/api/reports/daily", params={"shift_id": shift.id})).json()
    assert report["totals"]["revenue"] == report["totals"]["cash"] == 0
    assert report["totals"]["cross_refund"] == 15000 and len(report["refunds"]) == 2
    package = erp.package.inspect_package(shift.export())
    snaps = {o["order_id"]: o for o in package["data"]["order_snapshots"]}
    assert len(snaps) == 2 and snaps[original_id]["due_minor"] == 0
    assert erp.package.normalize_order(package, snaps[new_id])["gross"] == 15000


async def test_erp_remake_exception_and_signed_receipt(shop, erp, database):
    import base64

    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    from peiding.rules import SCALE

    from pos_v2.archive import download

    c, k = shop.c, shop.k
    line = shop.pay["lines"][0]
    await post(c, "payments", **dict(shop.pay, lines=[line, line], expected_minor=13000))
    await post(k, "progress", action="complete", **order(shop, 2))
    await post(c, "handover", **order(shop, 4))
    items = [i["id"] for i in (await state(c))["orders"][0]["lines"]]
    await post(c, "remake", item_ids=items, reason="漏做", **order(shop, 5))
    await post(k, "progress", action="complete", **order(shop, 6))
    await post(c, "handover", **order(shop, 9))
    shift = shop.shift
    shift.count(uid(), {10000: 2, 5000: 1}, pending=0)
    shift.approve(uid(), "測試多收二十", OWNER)
    shift.close(uid(), {}, pending=0, exception=True, password=OWNER)
    raw = download(database, shift.token, shift.id)
    pack = erp.package.inspect_package(raw)
    day = pack["data"]["order_snapshots"][0]["business_date"]
    actor, service = erp.admin, erp.service
    material = service.save_master(
        actor,
        {
            "kind": "item",
            "name": "隔離原料",
            "active": True,
            "data": {"category": "FOOD", "unit": "克", "daily_count": True},
        },
    )
    sku = line["sku_id"]
    service.save_version(
        actor,
        sku,
        {
            "effective_date": day,
            "data": {"price": 65, "recipe": [{"item_id": material["id"], "quantity": 10}]},
        },
    )
    with service.db.read() as db:
        product = service._master(db, sku, "product")
    service.save_master(actor, dict(product, active=True), sku)
    service.document(
        actor,
        {
            "kind": "opening",
            "source_key": "test-opening",
            "business_date": day,
            "payload": {
                "lines": [{"item_id": material["id"], "quantity": 100, "total_cost": 1000}]
            },
            "post": True,
        },
    )

    def send(**kwargs):
        return service.import_pos_package(
            actor, dict(content=base64.b64encode(raw).decode(), **kwargs)
        )

    send(action="register", environment="test", confirmed=True, reason="隔離測試")
    preview = send()
    ref = {key: preview[key] for key in ("source", "batch")}
    assert preview["exception_verified"]
    with pytest.raises(ValueError):
        service.pos_receipt(actor, ref, setup=True)
    assert [x["item"] for x in preview["remakes"]] == items
    choices = {x["key"]: x["item"] == items[0] for x in preview["remakes"]}
    preview = send(remake_choices=choices)
    saved = send(action="commit", confirmed=True, token=preview["token"], remake_choices=choices)
    assert saved["rows"][0]["inventory_state"] == "posted"
    assert saved["rows"][0]["payment_state"] == "已登錄"
    assert next(i for i in service.inventory() if i["id"] == material["id"])["book"] == 70 * SCALE
    assert sum(d["result"].get("revenue", 0) for d in service.documents()) == 13000
    public = service.pos_receipt(actor, ref, setup=True)
    receipt = service.pos_receipt(actor, ref)
    assert receipt["created_count"] == len(pack["data"]["events"])
    assert receipt["pending_count"] == 0
    trust = (
        Ed25519PublicKey.from_public_bytes(base64.b64decode(public["public_key_base64"])),
        public["key_id"],
        public["instance_id"],
    )
    async with client(create_app(database, ORIGIN, erp_trust=trust)) as restarted:
        await post(restarted, "login", username="owner", password=OWNER)
        await post(restarted, "receipts", 400, **dict(receipt, financial_state="pending"))
        for _ in range(2):
            result = await post(restarted, "receipts", **receipt)
            assert result["financial_state"] == result["inventory_state"] == "posted"
        report = (await restarted.get("/api/reports")).json()[0]
        assert report["financial_state"] == report["inventory_state"] == "posted"


async def order_request(c, ids):
    return {"menu_token": (await state(c))["menu_token"], "sku_ids": ids, "password": OWNER}


async def test_menu_order_permissions_concurrency_and_sale(shop, database):
    c, k = shop.c, shop.k
    initial = await state(c)
    ids = [m["sku_id"] for m in initial["menu"]]
    request = await order_request(c, ids[::-1])
    path = "menu/order"
    await post(k, path, 403, **request)
    await post(c, path, 403, **dict(request, password="wrong"))
    for bad, status in [([], 422), (ids[:1], 400), (ids[:1] * 2, 400), ([uid(), ids[1]], 400)]:
        await post(c, path, status, **dict(request, sku_ids=bad))
    assert await state(c) == initial
    async with Feed(shop, k) as feed:
        assert await feed.next() == initial["cursor"]
        await post(c, path, **request)
        assert await feed.next() == (await state(c))["cursor"]
    assert [m["sku_id"] for m in (await state(k))["menu"]] == ids[::-1]
    assert (await post(c, path, 400, **request))["error"] == "MENU_SELECTION_STALE"
    assert (await state(c))["menu"] == initial["menu"][::-1]
    with connection(database) as db:
        row = db.execute("SELECT * FROM menu_orders").fetchone()
        assert row["actor_id"] == initial["actor"]["id"] and row["changed_at"]
        assert OWNER not in row["layout"]
    await post(c, "payments", **shop.pay)
    await post(c, path, **await order_request(c, None))
    assert (await state(c))["menu"] == initial["menu"]


async def test_menu_order_erp_new_versions_hidden_restart_and_reset(shop, erp, database):
    from copy import deepcopy

    c = shop.c
    small, large = [m["sku_id"] for m in (await state(c))["menu"]]
    shop.shift.availability(uid(), large, True)
    await post(c, "menu/order", **await order_request(c, [large, small]))
    await post(c, "menu/visibility", **await visibility(c, [large]))
    await post(c, "menu/order", 400, **await order_request(c, [large, small]))
    await post(c, "menu/order", **await order_request(c, [small]))
    stale = await order_request(c, None)
    product = deepcopy(erp.product)
    product.pop("effective_at")
    product["name"] = "新名稱"
    product["variants"][0].update(name="小份", price="70")
    extra = dict(product["variants"][0], name="特大", price="100")
    extra.pop("id")
    product["variants"].insert(0, extra)
    erp.service.save_menu(erp.admin, product)
    doc = erp.service.export_menu(erp.admin)
    receipt = await post(c, "menu", **doc)
    assert erp.service.menu_receipt(erp.admin, {"receipt": receipt}) == receipt
    assert (await post(c, "menu/order", 400, **stale))["error"] == "MENU_SELECTION_STALE"
    async with client(create_app(database, ORIGIN)) as restarted:
        await post(restarted, "login", username="owner", password=OWNER)
        await post(restarted, "menu/visibility", **await visibility(restarted, [large], False))
        items = (await state(restarted))["menu"]
        assert [m["size"] for m in items] == ["大", "小份", "特大"]
        assert items[0]["sold_out"] and items[1]["price_minor"] == 7000
        assert all(m["name"] == "新名稱" for m in items)
        await post(restarted, "menu/order", **await order_request(restarted, None))
        assert [m["size"] for m in (await state(restarted))["menu"]] == ["特大", "小份", "大"]


async def test_menu_order_tree_and_successive_imports(shop, erp):
    from copy import deepcopy

    from pos_v2.contracts import digest

    doc = deepcopy(erp.doc)
    data = doc["data"]
    products, categories = data["products"], data["categories"]
    c = shop.c

    async def publish():
        doc.update(
            batch_id=uid(),
            version=doc["version"] + 1,
            content_hash=digest(data),
        )
        await post(c, "menu", **doc)

    def add(category):
        p = deepcopy(original)
        p.update(id=uid(), version_id=uid(), category_id=category)
        p["variants"] = [dict(p["variants"][0], id=uid())]
        products.insert(0, p)
        return p["variants"][0]["id"]

    async def ids():
        return [m["sku_id"] for m in (await state(c))["menu"]]

    original = products[0]
    a, b = await ids()
    second = uid()
    categories.append({"id": second, "name": "同名", "active": True})
    x = add(original["category_id"])
    y = add(second)
    await publish()
    for split in ([a, x, b, y], [a, b, y, x]):
        error = await post(c, "menu/order", 400, **await order_request(c, split))
        assert error["error"] == "MENU_ORDER_INVALID"
    await post(c, "menu/order", **await order_request(c, [y, x, b, a]))
    third = uid()
    categories.insert(0, {"id": third, "name": "同名", "active": True})
    z = add(third)
    new = add(original["category_id"])
    await publish()
    assert await ids() == [y, x, b, a, new, z]
    later = add(original["category_id"])
    categories.reverse()
    original["variants"].reverse()
    await publish()
    assert await ids() == [y, x, b, a, new, later, z]
    original.update(category_id=third, version_id=uid())
    await publish()
    assert await ids() == [y, x, new, later, z, b, a]


async def test_menu_order_old_database_and_clear(database, erp):
    with connection(database, write=True) as db:
        db.execute("DROP TABLE menu_orders")
    async with client(create_app(database, ORIGIN)) as c:
        await post(c, "login", username="owner", password=OWNER)
        await post(c, "menu", **erp.doc)
        initial = await state(c)
        ids = [m["sku_id"] for m in initial["menu"]]
        await post(c, "menu/order", **await order_request(c, ids[::-1]))
        await post(c, "menu/clear", cursor=(await state(c))["cursor"], pending=0, password=OWNER)
        await post(c, "menu", **erp.doc)
        assert (await state(c))["menu"] == initial["menu"]


async def test_menu_order_scheduled_variant_and_stale_editor(shop, erp, database):
    from copy import deepcopy
    from datetime import UTC, datetime, timedelta

    from pos_v2.contracts import digest

    c = shop.c
    ids = [m["sku_id"] for m in (await state(c))["menu"]][::-1]
    await post(c, "menu/order", **await order_request(c, ids))
    doc = deepcopy(erp.doc)
    product = doc["data"]["products"][0]
    at = (datetime.now(UTC) + timedelta(days=1)).isoformat(timespec="microseconds")
    product.update(effective_at=at, version_id=uid(), revision=2)
    new = dict(product["variants"][0], id=uid(), name="預約新品")
    product["variants"].insert(0, new)
    doc.update(batch_id=uid(), version=doc["version"] + 1, content_hash=digest(doc["data"]))
    await post(c, "menu", **doc)
    assert [m["sku_id"] for m in (await state(c))["menu"]] == ids
    stale = await order_request(c, None)
    with patch("pos_v2.realtime.now", return_value=at), patch("pos_v2.routes.now", return_value=at):
        assert [m["sku_id"] for m in (await state(c))["menu"]] == [*ids, new["id"]]
        assert (await post(c, "menu/order", 400, **stale))["error"] == "MENU_SELECTION_STALE"
    with connection(database) as db:
        rows = db.execute("SELECT changed_at,layout FROM menu_orders ORDER BY seq").fetchall()
        assert len(rows) == 2 and rows[-1]["changed_at"] == at
        assert new["id"] in rows[-1]["layout"]


def transfer(shop, **fields):
    body = dict(shop.pay, method="bank", **fields)
    del body["tendered_minor"]
    return body


@pytest.mark.parametrize("ready_first", [True, False])
async def test_pending_bank_before_or_after_completion(shop, database, erp, ready_first):
    c, k = shop.c, shop.k
    request = transfer(shop, bank_pending=True)
    oid = request["order_id"]
    ack = await post(c, "payments", **request)
    assert ack == {
        "order_id": oid,
        "shift_id": shop.sid,
        "payment_state": "pending_bank",
        "command_id": request["command_id"],
        "payment_method": "bank",
        "due_minor": 15000,
    }
    assert await post(c, "payments", **request) == ack
    await post(c, "payments", 409, **transfer(shop, bank_observed=True, bank_suffix="01234"))
    (row,) = (await state(c))["orders"]
    assert row["needs_check"] and row["received_minor"] == 0 and row["revision"] == 1
    assert (await state(k))["orders"][0]["needs_check"]
    assert (await state(c))["bank_reconciliation"]["transfer_count"] == 0
    data = (await c.get("/api/reports/daily")).json()
    assert data["shifts"][0]["transfers"][0]["amount"] == 15000
    assert not data["shifts"][0]["transfers"][0]["checked"]
    check = {
        "shift_id": shop.sid,
        "order_id": oid,
        "customer_suffix": "01234",
        "bank_suffix": "01234",
        "amount_minor": 15000,
    }
    if ready_first:
        await post(k, "progress", action="complete", **order(shop, 1))
        assert (await post(c, "handover", 400, **order(shop, 3)))["error"] == "BANK_PENDING"
    for changes in [
        {"bank_suffix": "54321"},
        {"amount_minor": 15800},
        {"customer_suffix": None},
    ]:
        assert (await post(c, "payments/check", 400, **(check | changes)))[
            "error"
        ] == "BANK_MISMATCH"
    await post(k, "payments/check", 403, **check)
    denied = {
        "shift_id": shop.sid,
        "order_id": oid,
        "revision": 3 if ready_first else 1,
        "item_ids": [row["lines"][0]["id"]],
    }
    assert (await post(c, "refunds/quote", 400, **denied))["error"] == "BANK_PENDING"
    with pytest.raises(DomainError, match="BANK_PENDING"):
        shop.shift.count(uid(), {}, pending=0)
    with connection(database) as db:
        assert not db.execute(
            "SELECT 1 FROM events WHERE event_type='payment_confirmed'"
        ).fetchone()
        assert not db.execute("SELECT 1 FROM bank_checks").fetchone()
    async with Feed(shop, k) as feed:
        await feed.next()
        results = await asyncio.gather(*(post(c, "payments/check", **check) for _ in range(2)))
        assert results == [{"checked": True}] * 2
        assert await feed.next() == (await state(k))["cursor"]
    assert await post(c, "payments", **request) == ack
    await post(
        c, "payments/check", 400, **dict(check, bank_suffix="54321", customer_suffix="54321")
    )
    assert not (await state(k))["orders"][0]["needs_check"]
    assert (await state(c))["orders"][0]["bank_suffix"] == "01234"
    if not ready_first:
        await post(k, "progress", action="complete", **order(shop, 2))
    await post(c, "handover", **order(shop, 4))
    shop.shift.count(uid(), {10000: 1}, pending=0)
    with pytest.raises(DomainError, match="BANK_CHECK_REQUIRED"):
        shop.shift.close(uid(), {}, pending=0)
    bank = shop.shift.reconcile_bank(uid(), 15000)
    shop.shift.close(uid(), {}, pending=0, bank_check_id=bank["check_id"])
    pack = erp.package.inspect_package(shop.shift.export())
    events = pack["data"]["events"]
    assert [e["event_type"] for e in events].count("payment_confirmed") == 1
    assert sum(e["effects"]["bank_delta_minor"] for e in events) == 15000
    assert sum(e["effects"]["revenue_delta_minor"] for e in events) == 15000
    sale = next(e["payload"]["order"] for e in events if e["event_type"] == "order_placed")
    assert sale["received_minor"] == 0 and sale["payment_state"] == "pending_bank"
    snap = pack["data"]["order_snapshots"][0]
    assert snap["payment_state"] == "confirmed" and snap["received_minor"] == 15000
    assert erp.package.normalize_order(pack, snap)["gross"] == 15000


async def test_bank_immediate_check(shop):
    c = shop.c
    body = transfer(
        shop,
        bank_observed=True,
        customer_suffix="01234",
        bank_suffix="01234",
        bank_received_minor=15000,
    )
    for changes in [
        {"customer_suffix": "12345"},
        {"bank_received_minor": 15800},
        {"bank_pending": True},
        {"bank_observed": False},
        {"bank_received_minor": None},
    ]:
        await post(c, "payments", 400, **(body | changes))
    assert not (await state(c))["orders"]
    payment = await post(c, "payments", **body)
    assert payment["payment_state"] == "confirmed"
    assert await post(c, "payments", **body) == payment
    assert not (await state(c))["orders"][0]["needs_check"]
    await post(shop.k, "progress", action="complete", **order(shop, 2))
    await post(c, "handover", **order(shop, 4))


async def test_drawer_exchange_and_erp(shop, database, erp):
    c = shop.c
    # Start a separate shift with a $5990 float.
    shop.shift.count(uid(), {10000: 1}, pending=0)
    shop.shift.close(uid(), {}, pending=0)
    sid = uid()
    drawer = {"100000": 5, "10000": 9, "5000": 1, "1000": 4}
    await post(c, "shifts/open", command_id=uid(), shift_id=sid, counts=drawer)
    ref = {"shift_id": sid, "pending": 0}

    def command():
        return dict(ref, command_id=uid())

    body = dict(command(), count_id=uid(), outgoing={"100000": 1}, incoming={"10000": 10})
    path = "shifts/exchange"
    assert (await post(c, path, 400, **body))["error"] == "COUNT_REQUIRED"
    first = await post(c, "shifts/count", counts=dict(drawer, **{"10000": 8}), **command())
    second = await post(c, "shifts/recount", counts=drawer, **command())
    body["count_id"] = second["count_id"]
    await post(shop.k, path, 403, **body)
    for changes, code in [
        ({"count_id": first["count_id"]}, "COUNT_CHANGED"),
        ({"pending": None}, "SYNC_UNKNOWN"),
        ({"pending": 1}, "SYNC_PENDING"),
        ({"incoming": {"10000": 9}}, "EXCHANGE_INVALID"),
        ({"incoming": {"100000": 1}}, "EXCHANGE_INVALID"),
        ({"outgoing": {"100000": 6}, "incoming": {"10000": 60}}, "EXCHANGE_UNAVAILABLE"),
        ({"incoming": {"10000": -1}}, "COUNT_INVALID"),
    ]:
        assert (await post(c, path, 400, **(body | changes)))["error"] == code
    initial = await state(c)
    assert initial["balance"]["exchanges"] == []
    result = await post(c, path, **body)
    assert await post(c, path, **body) == result
    await post(c, path, 409, **dict(body, incoming={"50000": 2}))
    assert (await post(c, path, 400, **dict(body, command_id=uid())))["error"] == "EXCHANGE_CHANGED"
    fresh = await state(c)
    assert initial["cursor"] != fresh["cursor"]
    assert initial["balance"]["count"] == fresh["balance"]["count"] == second
    assert fresh["balance"]["difference_minor"] == 0
    assert len(fresh["balance"]["exchanges"]) == 1 and "balance" not in await state(shop.k)
    assert (await post(c, "shifts/recount", 400, counts=drawer, **command()))[
        "error"
    ] == "RECOUNT_LIMIT"
    close = dict(command(), count_id=second["count_id"], counts={"100000": 4, "10000": 10})
    assert (await post(c, "shifts/close", 400, **close))["error"] == "EXCHANGE_CHANGED"
    close.update(exchange_id=result["exchange_id"])
    for excessive in [{"100000": 5}, {"10000": 20}]:
        assert (await post(c, "shifts/close", 400, **dict(close, counts=excessive)))[
            "error"
        ] == "RETENTION_INVALID"
    closed = await post(c, "shifts/close", **close)
    assert closed["actual_minor"] == 599000 and closed["retained_minor"] == 500000
    assert closed["withdrawn_minor"] == 99000 and closed["difference_minor"] == 0
    assert (await state(c))["opening"]["retained"] == [
        {"denomination_minor": 10000, "count": 10},
        {"denomination_minor": 100000, "count": 4},
    ]
    report = (await c.get("/api/reports/daily")).json()
    shift = next(s for s in report["shifts"] if s["id"] == sid)
    assert len(shift["counts"]) == 2 and shift["exchanges"] == [result]
    assert (
        shift["available"] == result["after"] and shift["denominations"] == second["denominations"]
    )
    ledger = Shift(database, shop.shift.token, shop.shift.device, sid)
    pack = erp.package.inspect_package(ledger.export())
    assert pack["data"]["closing_snapshots"][0]["count"] == second


async def test_exchanges_keep_difference_and_recount_resets_drawer(shop):
    c, shift = shop.c, shop.shift
    first = shift.count(uid(), {10000: 2}, pending=0)
    shift.approve(uid(), "多一張百元", OWNER)
    ref = {"shift_id": shop.sid, "count_id": first["count_id"], "pending": 0}
    one = await post(
        c, "shifts/exchange", command_id=uid(), outgoing={"10000": 1}, incoming={"5000": 2}, **ref
    )
    two = await post(
        c,
        "shifts/exchange",
        command_id=uid(),
        previous_id=one["exchange_id"],
        outgoing={"5000": 1},
        incoming={"1000": 5},
        **ref,
    )
    balance = (await state(c))["balance"]
    assert balance["difference_minor"] == 10000 and balance["approved"]
    assert balance["exchange_id"] == two["exchange_id"] and balance["available"] == two["after"]
    assert balance["count"] == first
    second = shift.recount(uid(), {5000: 2}, pending=0)
    fresh = (await state(c))["balance"]
    assert fresh["difference_minor"] == 0 and fresh["exchange_id"] is None
    assert fresh["available"] == second["denominations"]
    assert fresh["exchanges"] == [one, two]
    with pytest.raises(DomainError, match="COUNT_CHANGED"):
        shift.close(
            uid(), {}, pending=0, count_id=first["count_id"], exchange_id=two["exchange_id"]
        )
    shift.close(uid(), {5000: 2}, pending=0, count_id=second["count_id"])
    report = (await c.get("/api/reports/daily")).json()["shifts"][0]
    assert report["available"] == second["denominations"] and report["exchanges"] == [one, two]
    assert report["revenue"] == report["bank"] == report["cash"] == 0


@pytest.mark.parametrize("action", ["cash", "cancel"])
@pytest.mark.parametrize("ready_first", [True, False])
async def test_transfer_resolution_end_to_end(shop, database, erp, action, ready_first):
    import base64

    c, k = shop.c, shop.k
    request = transfer(shop, bank_pending=True)
    oid = request["order_id"]
    ack = await post(c, "payments", **request)
    rev = 1
    if ready_first:
        await post(k, "progress", action="complete", **order(shop, rev))
        rev = 3
    # An intervening paid order must keep its pickup number and its own ledger sequence.
    other = dict(shop.pay, command_id=uid(), order_id=uid())
    await post(c, "payments", **other)
    ref = dict(order(shop, 2), order_id=other["order_id"])
    await post(k, "progress", action="complete", **ref)
    await post(c, "handover", **dict(ref, revision=4, command_id=uid()))
    async with client(create_app(database, ORIGIN)) as reopened:
        await post(reopened, "login", username="owner", password=OWNER)
        rows = (await state(reopened))["orders"]
        assert [row["number"] for row in rows] == ["001", "002"]
        assert rows[0]["can_resolve"] and not rows[1]["can_resolve"]
    route = "payments/resolve"
    resolution = dict(order(shop, rev), action=action, reason="確認未入帳", password=OWNER)
    if action == "cash":
        resolution["tendered_minor"] = 20000
    await post(k, route, 403, **resolution)
    await post(c, route, 403, **dict(resolution, password="incorrect"))
    await post(c, route, 400, **dict(resolution, reason="  "))
    await post(c, route, 409, **dict(resolution, revision=rev + 1))
    await post(c, route, 400, **dict(resolution, tendered_minor=14900))
    assert (await state(c))["orders"][0]["needs_check"]
    result = await post(c, route, **resolution)
    assert await post(c, route, **resolution) == result
    await post(c, route, 409, **dict(resolution, reason="不同原因"))
    await post(c, route, 409, **dict(resolution, command_id=uid(), revision=rev + 1))
    await post(c, "payments", 409, **dict(shop.pay, command_id=uid()))
    assert await post(c, "payments", **request) == ack
    row = (await state(c))["orders"][0]
    assert not row["needs_check"] and not row["can_resolve"]
    assert row["resolution"]["action"] == action
    assert row["resolution"]["actor_id"] == (await state(c))["actor"]["id"]
    assert row["resolution"]["reason"] == "確認未入帳"
    assert "resolution" not in (await state(k))["orders"][0]
    await post(
        c,
        "payments/check",
        409 if action == "cancel" else 400,
        order_id=oid,
        shift_id=shop.sid,
        customer_suffix="01234",
        bank_suffix="01234",
        amount_minor=15000,
    )
    if action == "cash":
        assert result["change_minor"] == 5000 and row["method"] == "cash"
        if not ready_first:
            await post(k, "progress", action="complete", **order(shop, 2))
        await post(c, "handover", **order(shop, 4))
    else:
        assert row["status"] == "cancelled" and row["received_minor"] == 0
        await post(k, "progress", 400, action="complete", **order(shop, rev + 1))
        await post(c, "handover", 400, **order(shop, rev + 1))
    n = 2 if action == "cash" else 1
    shift = shop.shift
    shift.count(uid(), {10000: 1, 5000: n * 3}, pending=0)
    shift.close(uid(), {}, pending=0)
    report = (await c.get("/api/reports/daily")).json()
    totals = report["totals"]
    assert totals["bank"] == totals["refund"] == totals["pending"] == 0
    assert totals["cash"] == totals["revenue"] == totals["received"] == n * 15000
    assert totals["quantity"] == n * 2 and totals["sales"] == n
    assert report["shifts"][0]["transfers"] == []
    assert report["shifts"][0]["resolutions"][0]["action"] == action
    assert (await c.get("/api/fulfillment")).json()["shifts"][0]["orders"][-1]["resolution"][
        "action"
    ] == action
    raw = shift.export()
    pack = erp.package.inspect_package(raw)
    events = pack["data"]["events"]
    assert [e["event_seq"] for e in events] == list(range(1, len(events) + 1))
    assert len(pack["data"]["order_snapshots"]) == n
    assert sum(e["event_type"] == "payment_confirmed" for e in events) == n
    assert sum(e["effects"]["cash_delta_minor"] for e in events) == n * 15000
    assert not any(
        e["effects"]["bank_delta_minor"] or e["event_type"].startswith("refund") for e in events
    )
    assert (oid in {e["entity_id"] for e in events}) == (action == "cash")
    for snap in pack["data"]["order_snapshots"]:
        assert snap["payment_method"] == "cash"
        assert erp.package.normalize_order(pack, snap)["gross"] == 15000

    def send(**kw):
        return erp.service.import_pos_package(
            erp.admin, dict(content=base64.b64encode(raw).decode(), **kw)
        )

    send(action="register", environment="test", confirmed=True, reason="隔離測試")
    preview = send()
    committed = send(action="commit", confirmed=True, token=preview["token"])
    assert len(committed["rows"]) == n
    assert all(r["payment_state"] == "已登錄" for r in committed["rows"])
    with connection(database) as db:
        assert not db.execute("SELECT 1 FROM bank_checks").fetchone()
        for request_json, entry_json in db.execute("SELECT request,entries FROM transfer_tickets"):
            assert OWNER not in request_json + entry_json


async def test_void_only_can_close_and_reopen(shop, erp):
    c = shop.c
    await post(c, "payments", **transfer(shop, bank_pending=True))
    await post(
        c,
        "payments/resolve",
        action="cancel",
        reason="顧客已離開",
        password=OWNER,
        **order(shop, 1),
    )
    shop.shift.count(uid(), {10000: 1}, pending=0)
    shop.shift.close(uid(), {}, pending=0)
    data = erp.package.inspect_package(shop.shift.export())["data"]
    assert not data["order_snapshots"]
    assert [e["event_type"] for e in data["events"]] == [
        "shift_opened",
        "cash_counted",
        "shift_closed",
        "closing_recorded",
    ]
    await post(c, "shifts/open", command_id=uid(), shift_id=uid(), counts={})
    assert not (await state(c))["orders"]


async def test_transfer_resolution_races_with_confirmation(shop, database):
    c = shop.c
    await post(c, "payments", **transfer(shop, bank_pending=True))
    results = await asyncio.gather(
        c.post(
            "/api/payments/resolve",
            json=dict(order(shop, 1), action="cancel", reason="放棄", password=OWNER),
        ),
        c.post(
            "/api/payments/resolve",
            json=dict(
                order(shop, 1), action="cash", reason="收現", password=OWNER, tendered_minor=15000
            ),
        ),
        c.post(
            "/api/payments/check",
            json={
                "shift_id": shop.sid,
                "order_id": shop.pay["order_id"],
                "customer_suffix": "00123",
                "bank_suffix": "00123",
                "amount_minor": 15000,
            },
        ),
    )
    assert sum(r.status_code == 200 for r in results) == 1
    row = (await state(c))["orders"][0]
    assert not row["needs_check"]
    with connection(database) as db:
        count = db.execute(
            "SELECT count(*) FROM events WHERE event_type='payment_confirmed'"
        ).fetchone()[0]
        assert count == int(row["status"] != "cancelled")
        assert db.execute("SELECT count(*) FROM bank_checks").fetchone()[0] == int(
            results[2].status_code == 200
        )


async def test_kitchen_presence_and_reconnect(shop):
    c, k = shop.c, shop.k
    beat = "kitchen/heartbeat"
    await post(c, beat, 403)
    async with client(shop.app) as other:
        await post(other, beat, 401)
        await post(other, "login", username="worker", password=WORKER)
        await post(c, "payments", **shop.pay)
        body = dict(
            order(shop, 2), password=OWNER, action="kitchen_fallback", reason="廚房平板沒電"
        )
        assert (await state(c))["kitchen_status"] == "unknown"
        with patch("pos_v2.realtime.monotonic", return_value=500) as clock:
            await post(k, beat)
            assert (await state(c))["kitchen_status"] == "online"
            assert (await post(c, "progress", 409, **body))["error"] == "KITCHEN_ONLINE"
            clock.return_value = 511
            assert (await state(c))["kitchen_status"] == "online"
            clock.return_value = 512
            assert (await state(c))["kitchen_status"] == "offline"
            await post(other, beat)
            await k.post("/api/logout")
            await post(c, "progress", 409, **body)
            assert (await state(c))["orders"][0]["revision"] == 2
            await other.post("/api/logout")
            assert (await state(c))["kitchen_status"] == "offline"
            await post(c, "progress", **body)
            await post(k, "login", username="worker", password=WORKER)
            await post(k, beat)
            assert (await state(k))["orders"][0]["status"] == "ready"
            await post(c, "progress", **body)
            assert (await state(c))["orders"][0]["revision"] == 4


async def test_transfer_preserves_ingredient_grant_and_rolls_back_failed_settlement(
    shop, erp, database
):
    from pos_v2 import ledger
    from pos_v2.db import now

    c = shop.c
    menu, a, _ = await _two_ingredients(shop, erp)
    await _grant(c, a["extra_key"])
    seen = (await state(c))["ingredient_policy_version"]
    line = dict(
        shop.pay["lines"][0],
        catalog_version_id=menu["catalog_version_id"],
        ingredients={a["id"]: "extra"},
    )
    request = dict(
        transfer(shop, bank_pending=True),
        lines=[line],
        expected_minor=6500,
        ingredient_policy_version=seen,
        captured_at=now().replace("+00:00", "Z"),
    )
    await post(c, "payments", **request)
    await _grant(c)
    body = dict(
        order(shop, 1), action="cash", tendered_minor=6500, password=OWNER, reason="現場付款"
    )
    # Simulate a failed write after the original sale was appended but before cash was posted.
    with patch("pos_v2.shifts.append", side_effect=DomainError("TEST_ROLLBACK")):
        result = await post(c, "payments/resolve", 400, **body)
        assert result["error"] == "TEST_ROLLBACK"
    with connection(database) as db:
        assert [e["event_type"] for e in ledger.read_events(db)] == ["shift_opened"]
        assert not db.execute("SELECT 1 FROM ingredient_payment_policies").fetchone()
    assert (await state(c))["orders"][0]["can_resolve"]
    await post(c, "payments/resolve", **body)
    with connection(database) as db:
        row = db.execute("SELECT * FROM ingredient_payment_policies").fetchone()
        assert row["command_id"] == request["command_id"]
        assert row["policy_seq"] == row["client_policy_seq"] == seen
        assert [e["event_type"] for e in ledger.read_events(db)] == [
            "shift_opened",
            "order_placed",
            "payment_confirmed",
        ]


@pytest.mark.parametrize("legacy", [True, False])
async def test_bank_resolution_rejects_existing_receipts(shop, legacy):
    c = shop.c
    body = transfer(shop, bank_observed=True, bank_suffix="00001")
    if not legacy:
        body.update(customer_suffix="00001", bank_received_minor=15000)
    await post(c, "payments", **body)
    for action in ["cash", "cancel"]:
        assert (
            await post(
                c,
                "payments/resolve",
                409,
                **order(shop, 2),
                action=action,
                password=OWNER,
                reason="已收不可重收",
                tendered_minor=15000 if action == "cash" else None,
            )
        )["error"] == "BANK_ALREADY_RESOLVED"
    current = await state(c)
    assert current["orders"][0]["needs_check"] is legacy
    assert current["bank_reconciliation"]["expected_minor"] == 15000

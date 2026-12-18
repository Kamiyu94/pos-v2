import asyncio
from types import SimpleNamespace
from unittest.mock import patch

import httpx
import pytest
from conftest import OWNER, WORKER
from test_exchange import check_adapter, check_layout
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

from pos_v2 import auth
from pos_v2.api import create_app
from pos_v2.contracts import DomainError, canonical
from pos_v2.db import uid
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
        from pos_v2.db import connection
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
        for name in ("state", "events"):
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
    await post(c, "remake", reason="打翻", **order(shop, 4))
    assert (await state(k))["orders"][0]["remake_reason"] == "打翻"
    await post(k, "progress", action="complete", **order(shop, 5))
    assert (await state(c))["orders"][0]["status"] == "ready"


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
    await post(c, "remake", reason="重做", **order(shop, 5))
    await post(c, "progress", action="complete", **order(shop, 6))
    with pytest.raises(DomainError, match="待交餐"):
        shop.shift.count(uid(), {}, pending=0)
    await post(c, "handover", **order(shop, 9))
    assert (await state(c))["orders"][0]["status"] == "handed"


@pytest.mark.parametrize("code", ["SOLD_OUT", "MENU_CHANGED"])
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

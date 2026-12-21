"""Offline and deployment acceptance via HTTPS, real Chromium, ephemeral POS + ERP."""

import json
import re
import tempfile
from functools import partial
from pathlib import Path
from threading import Event

import pytest
from browser_smoke import button, enter_password, main
from conftest import synthetic_erp

from pos_v2.db import uid

upgrade = Event()
PASSWORD = "test-owner-password"


def deployment(app):
    # Simulate a second static build, without writing to the checkout.
    async def server(scope, receive, send):
        async def changed(msg):
            if msg["type"] == "http.response.body" and msg.get("body"):
                msg["body"] = re.sub(rb"'[0-9a-f]{20}'", b"'01234567890123456789'", msg["body"])
            await send(msg)

        await app(
            scope, receive, changed if scope.get("path") == "/sw.js" and upgrade.is_set() else send
        )

    return server


def scenario(browser, url, folder, run=None):
    with tempfile.TemporaryDirectory() as temp, pytest.MonkeyPatch.context() as mp:
        erp = synthetic_erp(Path(temp), mp)
        ctx = browser.new_context(
            ignore_https_errors=True, has_touch=True, viewport={"width": 1100, "height": 800}
        )
        page = ctx.new_page()
        page.set_default_timeout(12500)
        errors = []
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        try:
            (run or shifts)(page, url, folder, erp)
            assert not errors, errors
        except Exception:
            print("errors", errors, page.locator("body").inner_text()[:1000])
            raise
        finally:
            ctx.close()


def ingredient_workflow(p, url, folder, erp, *, combinations=False):
    """A real offline cashier and a separate HTTP client simulating changes on the host."""
    ctx = p.context
    iid = erp.variants[0]["ingredients"][0]["id"]

    def click(label):
        button(p, label).click()

    def host(path, **body):
        r = ctx.request.post(url + "/api/" + path, headers={"Origin": url}, data=body)
        assert r.ok, r.text()
        return r.json()

    def state():
        return ctx.request.get(url + "/api/state").json()

    def rows():
        return p.evaluate("async()=> (await import('/outbox.js?v=3')).rows()")

    def upload():
        receipt = host("menu", **erp.service.export_menu(erp.admin))
        erp.service.menu_receipt(erp.admin, {"receipt": receipt})

    def rename(name):
        refs = erp.service.menu_reference(erp.admin)["components"]
        ref = next(i for i in refs if i["id"] == iid)
        erp.service.save_menu_reference(erp.admin, dict(ref, name=name))
        upload()

    def grant(allowed):
        current = state()
        key = current["menu"][0]["ingredients"][0]["extra_key"]
        host(
            "menu/ingredient-policy",
            menu_token=current["menu_token"],
            allowed=[key] if allowed else [],
            password=PASSWORD,
        )

    p.goto(url)
    enter_password(p, PASSWORD)
    click("登入")
    button(p, "輸入開班現金").wait_for()
    rename("蔥花")
    if combinations:
        product = erp.service.menus(erp.admin)["products"][0]
        product.pop("effective_at")
        ref = erp.service.save_menu_reference(
            erp.admin, {"kind": "ingredient", "name": "香菜", "unit": "克"}
        )
        product["variants"][0]["ingredients"].append({"id": ref["data"]["id"], "quantity": "1"})
        erp.service.save_menu(erp.admin, product)
        upload()
    # Tablet clock runs two minutes fast. Reconnect after an offline reload.
    p.add_init_script("const realTime = Date.now; Date.now = () => realTime() + 120000")
    cases = ("unrelated", "tabs", "price") if combinations else ("INGREDIENT_PAID", "MENU_CHANGED")
    for error in cases:
        grant(True)
        p.reload()
        click("輸入開班現金")
        click("確認送出")
        small = p.locator(".product").filter(has_text="$65")
        small.wait_for()
        version = state()["ingredient_policy_version"]
        shift_day = state()["shift_day"]
        p.evaluate("navigator.serviceWorker.ready")
        if error == "tabs":
            other = ctx.new_page()
            other.goto(url + "/style.css")
            other.evaluate("async()=>{ window.queue = await import('/outbox.js?v=3') }")
        ctx.set_offline(True)
        p.locator("#sync").filter(has_text="僅收現金").wait_for()
        p.reload()
        p.locator("#sync").filter(has_text="僅收現金").wait_for()
        p.locator("#overnight").filter(has_text=shift_day).wait_for()
        small.click()
        click("客製")
        p.locator("#fields label").filter(has_text="蔥花").locator("select").select_option("extra")
        click("儲存")
        click("收款")
        if combinations:
            current = state()
            host(
                "menu/ingredient-policy",
                menu_token=current["menu_token"],
                allowed=[i["extra_key"] for i in current["menu"][0]["ingredients"]],
                password=PASSWORD,
            )
            assert state()["ingredient_policy_version"] > version
            if error == "tabs":
                # Between opening and confirming payment a second tab writes a newer snapshot.
                other.evaluate("s => window.queue.remember(s)", state())
                other.close()
            if error == "price":
                product = erp.service.menus(erp.admin)["products"][0]
                product.pop("effective_at")
                product["variants"][0]["price"] = "75"
                erp.service.save_menu(erp.admin, product)
                upload()
                assert state()["menu"][0]["price_minor"] == 7500
        click("確認收款")
        p.get_by_text("本次點餐 · 0 份", exact=True).wait_for()
        (pending,) = rows()
        body = pending["body"]
        assert body["lines"][0]["ingredients"] == {iid: "extra"}
        assert body["ingredient_policy_version"] == version > 0
        assert p.evaluate(
            "t => Math.abs(Date.now() - Date.parse(t) - 120000) < 10000", body["captured_at"]
        )
        if error == "INGREDIENT_PAID":
            grant(False)
        elif error == "MENU_CHANGED":
            rename("青蔥")
            grant(True)
        ctx.set_offline(False)
        automatic = error in ("unrelated", "tabs")
        if not automatic:
            p.locator("#sync").filter(has_text="待人工處理").wait_for()
            click("關帳")
            click("檢視未同步訂單")
            (held,) = rows()
            assert held["body"] == body and held["error"] == (
                "MENU_CHANGED" if error == "price" else error
            )
            assert not state()["orders"]
            if error == "INGREDIENT_PAID":
                p.get_by_text("配料目前不允許免費加量", exact=False).wait_for()
            p.locator("article").filter(has_text="蔥花加量").wait_for()
            p.get_by_text(f"收款時設定第 {version} 版", exact=False).wait_for()
            button(p, "店主核對原價").wait_for()
            p.screenshot(path=folder / (error.lower() + ".png"), full_page=True)
            click("店主核對原價")
            if error == "price":
                option = p.get_by_role("checkbox", name=re.compile(r"若收款前僅有調價.*\$65"))
                assert not option.is_checked()
                p.locator("[name=reason]").fill("核對實際收款")
                enter_password(p, PASSWORD)
                click("核准補登")
                p.locator("#form > .error").filter(has_text="請核對原價並勾選確認").wait_for()
                assert rows()[0]["body"] == body and not state()["orders"]
                p.locator("#back").click()
                click("店主核對原價")
                option.check()
                p.screenshot(path=folder / "price-confirm.png", full_page=True)
            p.locator("[name=reason]").fill("已核對原單及現金")
            enter_password(p, PASSWORD)
            click("核准補登")
        p.wait_for_function("document.querySelector('#sync').hidden")
        p.locator("dialog").wait_for(state="hidden")
        assert not rows()
        (sale,) = state()["orders"]
        assert (
            sale["id"] == body["order_id"] and sale["lines"][0]["ingredients"][0]["name"] == "蔥花"
        )
        click("出餐進度")
        p.locator(".emergency summary").first.click()
        click("廚房離線代完成")
        p.locator("[name=reason]").fill("測試平板離線")
        enter_password(p, PASSWORD)
        p.locator("[name=kitchen_confirmed]").check()
        click("確認代完成")
        click("確認出餐")
        click("關帳")
        click("開始盤點")
        for unit in (50, 10, 5):
            p.locator(f'[name="{unit}"]').fill("1")
        click("確認送出")
        click("正常關帳")
        click("確認關帳")
        button(p, "輸入開班現金").wait_for()
        with p.expect_download() as d:
            click("匯出本班 ERP 關帳檔（ZIP）")
        pack = erp.package.inspect_package(d.value.path().read_bytes())
        (order,) = pack["data"]["order_snapshots"]
        assert pack["manifest"]["closure_status"] == "normal"
        assert erp.package.normalize_order(pack, order)["gross"] == 6500
        assert order["items"][0]["ingredient_changes"][0]["name"] == "蔥花"
        assert order["items"][0]["catalog_version_id"] == body["lines"][0]["catalog_version_id"]
        print(
            "PASS offline",
            error,
            "automatic" if automatic else "owner review",
            "-> outbox empty -> normal close + ERP $65",
        )
    if combinations:
        return

    # No policy edit between disappearance and return of an identical key.
    rename("滷大腸")
    rename("青蔥")
    assert not state()["menu"][0]["ingredients"][0]["free_extra"]
    grant(True)
    product = erp.service.menus(erp.admin)["products"][0]
    product.pop("effective_at")
    variants = product["variants"]
    product["variants"] = [dict(v, ingredients=[]) for v in variants]
    removed = erp.service.save_menu(erp.admin, dict(product, no_ingredients=True))
    upload()
    removed.pop("effective_at")
    erp.service.save_menu(erp.admin, dict(removed, no_ingredients=False, variants=variants))
    upload()
    assert not state()["menu"][0]["ingredients"][0]["free_extra"]
    print("PASS rename back and remove/re-add do not restore consent")

    # Simulate an invalid older offline client. Leave the rejected command in this temporary DB.
    rename("大腸")
    p.reload()
    click("輸入開班現金")
    click("確認送出")
    small.wait_for()
    ctx.set_offline(True)
    p.locator("#sync").filter(has_text="僅收現金").wait_for()
    small.click()
    click("收款")
    click("確認收款")
    p.get_by_text("本次點餐 · 0 份", exact=True).wait_for()
    (invalid,) = rows()
    invalid["body"]["lines"][0]["ingredients"] = {iid: "extra"}
    p.evaluate(
        """row=>new Promise((resolve,reject)=>{
        const open=indexedDB.open('peiding-pos-v2')
        open.onsuccess=()=>{
            const db=open.result, tx=db.transaction('outbox','readwrite')
            tx.objectStore('outbox').put(row)
            tx.oncomplete=()=>{db.close();resolve()}
            tx.onabort=reject
        }
        open.onerror=reject
    })""",
        invalid,
    )
    ctx.set_offline(False)
    p.locator("#sync").filter(has_text="待人工處理").wait_for()
    click("同步清單")
    assert rows()[0]["error"] == "INGREDIENT_PAID"
    click("店主核對原價")
    p.locator("[name=reason]").fill("測試未授權配料")
    enter_password(p, PASSWORD)
    with p.expect_response(url + "/api/payments/review") as response:
        click("核准補登")
    assert response.value.status == 400 and response.value.json()["error"] == "INGREDIENT_PAID"
    assert rows()[0]["body"] == invalid["body"] and not state()["orders"]
    print("PASS never-approved main ingredient rejected in outbox and on owner review")


def shifts(p, url, folder, erp):
    ctx = p.context

    def click(label):
        button(p, label).click()

    def fill(name, value):
        p.locator(f'[name="{name}"]').fill(str(value))

    def shot(file):
        p.screenshot(path=folder / (file + ".png"), full_page=True)

    def ready():
        p.locator(".product").first.wait_for()

    def opening():
        click("輸入開班現金")
        fill(1000, 1)
        click("確認送出")
        ready()

    def cash(amount=65):
        p.locator(".product").filter(has_text=f"${amount}").first.click()
        click("收款")
        if not p.evaluate("navigator.onLine"):
            assert p.locator("option[value=bank]").evaluate("option=>option.disabled")
        click("確認收款")
        p.get_by_text("本次點餐 · 0 份", exact=True).wait_for()

    def handover(n):
        p.wait_for_function("document.querySelector('#sync').hidden")
        click("出餐進度")
        for _ in range(n):
            p.locator(".emergency summary").first.click()
            click("廚房離線代完成")
            fill("reason", "平板沒電")
            enter_password(p, PASSWORD)
            p.locator("[name=kitchen_confirmed]").check()
            click("確認代完成")
            click("確認出餐")
        click("關帳")
        click("開始盤點")

    def count(units):
        for unit, n in units.items():
            fill(unit, n)
        click("確認送出")

    def close(num, amounts, exception=False):
        if exception:
            click("例外關帳")
            enter_password(p, PASSWORD)
            click("確認例外關帳")
        else:
            click("正常關帳")
            click("確認關帳")
        button(p, "輸入開班現金").wait_for()
        if num == 1:
            shot("export")
        with p.expect_download() as d:
            click("匯出本班 ERP 關帳檔（ZIP）")
        raw = d.value.path().read_bytes()
        pack = erp.package.inspect_package(raw)
        m = pack["manifest"]
        assert m["coverage"]["complete"] and not m["coverage"]["unresolved_ids"]
        assert m["closure_status"] == ("exception" if exception else "normal")
        data = pack["data"]
        close = data["closing_snapshots"][0]
        assert close["difference_minor"] == (-75000 if exception else 0)
        if exception:
            assert close["exceptions"][0]["reason"] == "已核對現金短少"
            with pytest.raises(ValueError, match="正常關帳"):
                erp.package.normalize_order(pack, data["order_snapshots"][0])
        else:
            assert [
                erp.package.normalize_order(pack, o)["gross"] for o in data["order_snapshots"]
            ] == amounts
        print(
            "PASS shift",
            num,
            m["closure_status"],
            "difference_minor",
            close["difference_minor"],
            "ERP inspect + normalization policy",
        )
        return data

    def rows():
        return p.evaluate("async()=> (await import('/outbox.js?v=3')).rows()")

    def offline():
        ctx.set_offline(True)
        p.locator("#sync").get_by_text("僅收現金", exact=False).wait_for()

    def invalidate_storage():
        p.evaluate("""() => {
            window.savedIDB = window.indexedDB
            Object.defineProperty(window,'indexedDB',{value:undefined,configurable:true})
        }""")

    def restore_storage():
        p.evaluate("""() => {
            Object.defineProperty(window,'indexedDB',{value:window.savedIDB,configurable:true})
            delete window.savedIDB
        }""")

    p.goto(url)
    enter_password(p, PASSWORD)
    click("登入")
    click("菜單")
    click("匯入 ERP 菜單")
    demo = Path(__file__).resolve().parents[1] / "docs/phase-2/demo-menu.json"
    p.locator("input[type=file]").set_input_files(demo)
    with p.expect_download():
        click("套用菜單")
    assert not button(p, "清除測試菜單").is_visible()
    p.get_by_text("進階設定", exact=True).click()
    click("清除測試菜單")
    enter_password(p, PASSWORD, leave_visible=True)
    click("返回")
    click("清除測試菜單")
    enter_password(p, "incorrect")
    click("確認清除")
    p.get_by_text("店主密碼不正確", exact=True).wait_for()
    invalidate_storage()
    enter_password(p, PASSWORD)
    click("確認清除")
    p.locator("#form .error").get_by_text("無法讀取本機訂單", exact=False).wait_for()
    restore_storage()
    enter_password(p, PASSWORD, leave_visible=True)
    click("確認清除")
    p.get_by_text("尚未匯入商品", exact=True).wait_for()
    assert not button(p, "清除測試菜單").count()
    print("PASS demo menu reset: cancel, wrong password, unavailable IndexedDB, owner confirmation")
    click("匯入 ERP 菜單")
    p.locator("input[type=file]").set_input_files(
        {
            "name": "menu.json",
            "mimeType": "application/json",
            "buffer": json.dumps(erp.doc).encode(),
        }
    )
    shot("menu")
    with p.expect_download() as d:
        click("套用菜單")
    receipt = json.loads(d.value.path().read_bytes())
    erp.service.menu_receipt(erp.admin, {"receipt": receipt})
    p.wait_for_function("!!navigator.serviceWorker.controller")
    print("PASS real ERP export_menu -> file upload -> menu_receipt; SW active")
    click("點餐")
    opening()
    click("菜單")
    p.get_by_text("進階設定", exact=True).click()
    assert button(p, "清除測試菜單").is_disabled()
    click("點餐")
    p.locator(".product").filter(has_text="$65").click()
    p.get_by_text("本次點餐 · 1 份", exact=True).wait_for()
    p.reload()
    p.get_by_text("本次點餐 · 1 份", exact=True).wait_for()
    # Both tabs share the draft. The stale confirmation cannot pay for a changed cart.
    click("收款")
    other = ctx.new_page()
    other.goto(url)
    button(other, "再一份").click()
    other.get_by_text("本次點餐 · 2 份", exact=True).wait_for()
    click("確認收款")
    p.locator("#form .error").get_by_text("其他分頁", exact=False).wait_for()
    click("返回")
    assert not rows() and not ctx.request.get(url + "/api/state").json()["orders"]
    button(other, "移除").click()
    p.get_by_text("本次點餐 · 1 份", exact=True).wait_for()
    print("PASS stale confirmation from a second tab rejected without payment")
    click("收款")
    button(other, "菜單").click()
    button(other, "管理菜單").click()
    other.locator(".menu-option").filter(has_text="$65").click()
    button(other, "移除選取項目").click()
    enter_password(other, PASSWORD)
    button(other, "確認移除").click()
    button(other, "已移除（1）").wait_for()
    click("確認收款")
    p.locator("#form .error").get_by_text("草稿含已移除", exact=False).wait_for()
    click("返回")
    assert not rows() and not ctx.request.get(url + "/api/state").json()["orders"]
    button(other, "已移除（1）").click()
    button(other, "全選").click()
    button(other, "恢復選取項目").click()
    enter_password(other, PASSWORD)
    button(other, "確認恢復").click()
    p.locator(".product").filter(has_text="$65").wait_for()
    other.close()
    print("PASS removal during confirmation blocks payment and preserves the draft")
    click("關帳")
    click("返回點餐")
    click("清空")
    p.locator("#yes").click()
    p.get_by_text("本次點餐 · 0 份", exact=True).wait_for()
    cash()
    handover(1)
    # Lose access after opening the dialog. Never send a guessed count.
    requests = []
    p.on("request", lambda r: requests.append(r.url))
    invalidate_storage()
    click("確認送出")
    p.locator("#form .error").get_by_text("狀態未知", exact=False).wait_for()
    assert url + "/api/shifts/count" not in requests
    restore_storage()
    click("返回")
    p.reload()
    click("關帳")
    click("開始盤點")
    count({1000: 1, 50: 1, 10: 1, 5: 1})
    click("正常關帳")
    invalidate_storage()
    click("確認關帳")
    p.locator("#form .error").get_by_text("狀態未知", exact=False).wait_for()
    assert url + "/api/shifts/close" not in requests
    restore_storage()
    click("返回")
    p.reload()
    click("關帳")
    print(
        "PASS draft reload + cancellation; unavailable IndexedDB blocked count and close at submit"
    )
    close(1, [6500])
    opening()
    p.evaluate("""() => {
      window.offlineTones = 0
      const create = AudioContext.prototype.createOscillator
      AudioContext.prototype.createOscillator = function() { offlineTones++; return create.call(this) }
    }""")
    offline()
    cash()
    cash(85)
    assert p.evaluate("offlineTones") == 0
    first = rows()
    assert len(first) == 2
    assert [r["snapshot"][0]["base_minor"] for r in first] == [6500, 8500]
    for r in first:
        assert r["snapshot"][0]["catalog_version_id"] == r["body"]["lines"][0]["catalog_version_id"]
    p.reload()
    ready()
    assert rows() == first
    assert p.evaluate("fetch('/api/state').then(()=>false,()=>true)")
    click("關帳")
    click("檢視未同步訂單")
    assert p.locator("article").count() == 2
    shot("offline")
    sent = []

    def record(r):
        if r.url == url + "/api/payments":
            sent.append(r.post_data_json)

    p.on("request", record)
    ctx.set_offline(False)
    p.wait_for_function("document.querySelector('#sync').hidden")
    assert not rows() and sent == [r["body"] for r in first]
    assert [o["id"] for o in ctx.request.get(url + "/api/state").json()["orders"]] == [
        r["body"]["order_id"] for r in first
    ]
    print("PASS two offline payments -> offline reload -> exact ordered replay and acknowledgments")
    handover(2)
    count({1000: 1})
    p.get_by_text("現金短少 $150", exact=True).wait_for()
    shot("blind-count")
    click("重新覆點（限一次）")
    count({1000: 1, 100: 1, 50: 1})
    button(p, "正常關帳").wait_for()
    p.get_by_text("帳實相符 $0", exact=True).wait_for()
    shot("recount")
    data = close(2, [6500, 8500])
    counts = [e["payload"] for e in data["events"] if e["event_type"] == "cash_counted"]
    assert len(counts) == 2 and counts[1]["previous_count_id"] == counts[0]["count_id"]
    opening()
    cash()
    handover(1)
    count({100: 3, 10: 1, 5: 1})
    click("查核並核准差額")
    fill("reason", "已核對現金短少")
    enter_password(p, PASSWORD, leave_visible=True)
    click("核准差額")
    button(p, "例外關帳").wait_for()
    shot("exception")
    close(3, [6500], True)
    click("報表")
    p.locator(".summary").nth(2).wait_for()
    assert p.locator(".summary").count() == 3
    summary = p.locator(".shift-report").first
    assert "現金短少 $750" in summary.inner_text()
    summary.locator(":scope > summary").click()
    assert "差額核准原因　已核對現金短少" in summary.inner_text()
    assert "總應取出金額 $315" in summary.inner_text()
    assert summary.locator("tbody tr").first.locator("td").all_inner_texts() == [
        "3",
        "0",
        "3",
        "$300",
    ]
    assert "店主" in summary.inner_text()
    shot("reports")
    summary.locator(":scope > summary").click()
    assert not summary.locator("table").is_visible()
    click("點餐")
    opening()
    click("報表")
    p.locator("#report-shift").select_option(index=2)
    p.locator(".report-numbers").filter(has_text="營業淨額 $150").wait_for()
    assert p.locator(".shift-report").count() == 1
    p.locator(".shift-report > summary").click()
    assert "初點" in p.locator(".shift-report").inner_text()
    assert "覆點" in p.locator(".shift-report").inner_text()
    click("昨天")
    p.get_by_text("所選營業日沒有班次").wait_for()
    click("今天")
    p.locator(".report-numbers").filter(has_text="營業中").wait_for()
    p.locator("#report-day").fill("2000-01-01")
    p.get_by_text("所選營業日沒有班次").wait_for()
    click("今天")
    p.locator(".shift-report").nth(3).wait_for()
    click("點餐")
    print("PASS daily report, day and shift filtering, audit trail + shift 4 opened")
    offline()
    cash()
    row = rows()[0]
    body = row["body"]
    stock = {
        "shift_id": body["shift_id"],
        "command_id": uid(),
        "sku_id": body["lines"][0]["sku_id"],
        "unavailable": True,
    }
    assert ctx.request.post(url + "/api/availability", headers={"Origin": url}, data=stock).ok
    ctx.set_offline(False)
    p.locator("#sync").get_by_text("待人工處理", exact=False).wait_for()
    click("關帳")
    click("檢視未同步訂單")
    assert rows()[0]["error"] == "SOLD_OUT"
    assert p.evaluate("""async()=> {
      const q=await import('/outbox.js?v=3')
      const state=await (await fetch('/api/state')).json()
      try { await q.guardCount(state,()=>{throw Error('sent')}) }
      catch(e){return e.message.includes('1 筆未同步')}
    }""")
    shot("review")
    upgrade.set()
    p.evaluate("async()=>{const r=await navigator.serviceWorker.ready;await r.update()}")
    p.get_by_text("有新版可用，請重新載入", exact=True).wait_for()
    click("重新載入")
    p.locator("#update small").get_by_text("請先處理", exact=False).wait_for()
    assert rows()[0]["body"] == body
    shot("update-blocked")
    click("店主核對原價")
    fill("reason", "已確認供餐及款項")
    enter_password(p, PASSWORD)
    click("核准補登")
    p.wait_for_function("document.querySelector('#sync').hidden")
    p.locator("dialog").wait_for(state="hidden")
    assert not rows()
    shot("update")
    with p.expect_navigation():
        click("重新載入")
    ready()
    keys = p.evaluate(
        """async()=>Promise.all((await caches.keys()).map(async n=>[n,(await (await caches.open(n)).keys()).map(r=>r.url)]))"""
    )
    assert len(keys) == 1 and keys[0][0].endswith("01234567890123456789")
    assert len(keys[0][1]) == 8 and all("/api/" not in path for path in keys[0][1])
    print(
        "PASS SOLD_OUT held -> owner review; update guarded, switched and pruned old shell; zero API cache entries"
    )
    # A real Phase 2 request was committed, but its reply was lost before upgrade.
    state = ctx.request.get(url + "/api/state").json()
    sku = next(m for m in state["menu"] if m["price_minor"] == 8500)
    legacy = dict(
        body,
        command_id=uid(),
        order_id=uid(),
        tendered_minor=10000,
        expected_minor=8500,
        lines=[
            dict(
                body["lines"][0], sku_id=sku["sku_id"], catalog_version_id=sku["catalog_version_id"]
            )
        ],
    )
    del legacy["captured_at"]
    assert ctx.request.post(url + "/api/payments", headers={"Origin": url}, data=legacy).ok
    p.evaluate(
        "([id,cmd])=>localStorage.setItem('pos.pending.'+id,JSON.stringify(cmd))",
        [state["actor"]["id"], legacy],
    )

    def wrong_ack(route):
        reply = route.fetch()
        assert route.request.post_data_json == legacy
        route.fulfill(json=dict(reply.json(), order_id=uid()))

    p.route("**/api/payments", wrong_ack, times=1)
    p.reload()
    p.locator("#sync").get_by_text("待人工處理", exact=False).wait_for()
    (migrated,) = rows()
    assert migrated["error"] == "ACK_MISMATCH" and migrated["body"] == legacy
    assert p.evaluate("localStorage.length") == 0
    click("同步清單")
    click("重送原單")
    p.wait_for_function("document.querySelector('#sync').hidden")
    assert not rows()
    assert len(ctx.request.get(url + "/api/state").json()["orders"]) == 2
    print("PASS Phase 2 migration, mismatched acknowledgment retained, exact retry reconciled once")
    click("回到點餐")
    # Two more real commands with injected deterministic rejection responses.
    offline()
    cash(85)
    cash(85)
    before = rows()

    def reject(route):
        code = (
            "MENU_CHANGED"
            if route.request.post_data_json == before[0]["body"]
            else "IDEMPOTENCY_CONFLICT"
        )
        route.fulfill(status=409, json={"error": code})

    p.route("**/api/payments", reject)
    ctx.set_offline(False)
    p.locator("#sync").get_by_text("2 筆待人工處理", exact=False).wait_for()
    p.reload()
    click("同步清單")
    assert [r["error"] for r in rows()] == ["MENU_CHANGED", "IDEMPOTENCY_CONFLICT"]
    assert [r["body"] for r in rows()] == [r["body"] for r in before]
    button(p, "店主核對原價").wait_for()
    assert p.get_by_role("button", name="店主核對原價").count() == 1
    shot("conflict")
    print(
        "PASS injected MENU_CHANGED + IDEMPOTENCY_CONFLICT persisted across reload; no auto replacement"
    )


def signed_receipt_scenario():
    import base64

    from pos_v2 import archive, auth
    from pos_v2.__main__ import server_options
    from pos_v2.catalog import apply_menu
    from pos_v2.contracts import canonical
    from pos_v2.db import connection
    from pos_v2.shifts import Shift

    def setup(path, url):
        with connection(path, write=True) as db:
            archive.prepare(db)
            token = auth.login(db, "owner", PASSWORD, None)
        apply_menu(path, token, canonical(erp.doc))
        shift = Shift(path, token, uid(), uid())
        shift.open(uid(), {10000: 1})
        oid = uid()
        shift.pay_cash(uid(), oid, [erp.variants[0]["id"]], 10000)
        shift.complete(uid(), oid)
        shift.handover(uid(), oid)
        shift.count(uid(), {10000: 2}, pending=0)
        shift.approve(uid(), "額外現金", PASSWORD)
        shift.close(uid(), {}, pending=0, exception=True, password=PASSWORD)
        content = base64.b64encode(archive.download(path, token, shift.id)).decode()

        def send(**data):
            return erp.service.import_pos_package(erp.admin, dict(content=content, **data))

        send(action="register", confirmed=True, environment="test", reason="隔離測試")
        saved = send(action="commit", token=send()["token"], confirmed=True)
        ref = {k: saved[k] for k in ("source", "batch")}
        public = erp.service.pos_receipt(erp.admin, ref, setup=True)
        trust = path.parent / "erp-trust.json"
        trust.write_bytes(canonical(public))
        receipt.update(erp.service.pos_receipt(erp.admin, ref))
        return server_options(path, url, trust)["app"]

    def upload(browser, url, folder):
        with browser.new_context(
            ignore_https_errors=True, has_touch=True, viewport={"width": 1100, "height": 800}
        ) as ctx:
            p = ctx.new_page()
            p.set_default_timeout(10000)
            p.goto(url)
            enter_password(p, PASSWORD)
            button(p, "登入").click()
            button(p, "報表").click()
            button(p, "匯入 ERP 簽章回條").click()
            p.locator("input[name=file]").set_input_files(
                {
                    "name": "receipt.json",
                    "mimeType": "application/json",
                    "buffer": canonical(receipt),
                }
            )
            button(p, "驗證回條").click()
            p.locator(".shift-report > summary").click()
            status = p.get_by_text("ERP 帳務 已入帳 · 庫存 待核對")
            status.wait_for()
            status.scroll_into_view_if_needed()
            p.screenshot(path=folder / "pos-receipt.png")
            print(
                "PASS real TEST ERP receipt, station trust file, posted finance and pending inventory"
            )

    with tempfile.TemporaryDirectory() as temp, pytest.MonkeyPatch.context() as mp:
        receipt = {}
        erp = synthetic_erp(Path(temp), mp)
        main(upload, factory=setup)


if __name__ == "__main__":
    signed_receipt_scenario()
    main(partial(scenario, run=ingredient_workflow))
    main(partial(scenario, run=partial(ingredient_workflow, combinations=True)))
    main(scenario, deployment)

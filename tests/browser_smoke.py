"""Optional, separate HTTPS smoke test. Run from pos-v2 with Playwright and Chromium installed."""

import os
import socket
import subprocess
import tempfile
import threading
from pathlib import Path

import uvicorn
from playwright.sync_api import sync_playwright

from pos_v2.api import create_app
from pos_v2.contracts import canonical, digest
from pos_v2.db import initialize, now, uid


def menu():
    categories = {name: uid() for name in ("麵線", "羹湯", "小菜", "飲品", "限定 <新品>", "未上架")}
    sauce = {"id": uid(), "name": "辣醬", "unit": "酌量"}
    data = {
        "components": [dict(sauce, kind="sauce", active=True)],
        "categories": [
            {"id": key, "name": name, "active": True} for name, key in categories.items()
        ],
        "products": [],
    }
    for category, name, size, price in [
        ("麵線", "大腸麵線", "小碗", "65"),
        ("麵線", "大腸麵線", "大碗", "85"),
        ("麵線", "蚵仔麵線", "小碗", "75"),
        ("麵線", "綜合麵線", "大碗", "95"),
        ("麵線", "清麵線", "小碗", "45"),
        ("小菜", "燙青菜", "一份", "40"),
        ("飲品", "紅茶", "單杯", "20"),
        ("羹湯", "肉羹湯", "小碗", "55"),
        ("限定 <新品>", "限定紅茶", "單杯", "25"),
    ]:
        sku = uid()
        data["products"].append(
            {
                "name": name,
                "category_id": categories[category],
                "id": sku,
                "status": "published",
                "effective_at": now(),
                "version_id": uid(),
                "revision": 1,
                "pending": [],
                "sauce_policy": "allow_pending",
                "no_ingredients": True,
                "no_sauces": False,
                "variants": [
                    {
                        "id": sku,
                        "name": size,
                        "price": price,
                        "status": "published",
                        "ingredients": [],
                        "sauces": [
                            dict(
                                sauce,
                                quantity=None,
                                confirmed=False,
                                allow_omit=True,
                                allow_extra=True,
                            )
                        ],
                        "route": "cashier_drink" if category == "飲品" else "kitchen",
                    }
                ],
            }
        )
    data["products"][0]["variants"].extend(data["products"].pop(1)["variants"])
    return canonical(
        {
            "format": "peiding-menu.v1",
            "version": 1,
            "batch_id": uid(),
            "exported_at": now(),
            "source_instance_id": uid(),
            "currency": "TWD",
            "content_hash": digest(data),
            "data": data,
        }
    )


def button(page, name):
    return page.get_by_role("button", name=name, exact=True).first


def enter_password(page, value, *, leave_visible=False):
    field = page.locator('input[name="password"]')
    field.wait_for()
    assert field.get_attribute("type") == "password"
    assert field.get_attribute("maxlength") == "256"
    assert field.evaluate("el => !el.value")
    field.fill(value)
    show = button(page, "顯示密碼")
    assert show.get_attribute("type") == "button"
    assert show.get_attribute("aria-pressed") == "false"
    box = show.bounding_box()
    assert box["width"] >= 48 and box["height"] >= 48
    show.tap()
    hide = button(page, "隱藏密碼")
    assert hide.get_attribute("aria-pressed") == "true"
    assert field.get_attribute("type") == "text"
    assert field.evaluate("el => document.activeElement === el && el.value.length > 0")
    if not leave_visible:
        hide.tap()
        assert show.get_attribute("aria-pressed") == "false"
        assert field.get_attribute("type") == "password"


def remake_scenario(c, k, folder):
    button(k, "返回進行中").click()
    button(c, "點餐").click()
    c.locator(".product").first.click()
    button(c, "客製").click()
    c.locator("#fields select").select_option("none")
    c.locator("[name=note]").fill("外帶")
    button(c, "儲存").click()
    c.locator(".product").first.click()
    c.locator(".product").nth(1).click()
    c.get_by_text("本次點餐 · 3 份", exact=True).wait_for()
    button(c, "收款").click()
    button(c, "確認收款").click()
    button(k, "接單").click()
    button(k, "開始製作").click()
    button(k, "全部完成").click()
    button(c, "可交餐 1").click()
    button(c, "確認交餐").click()
    button(c, "出餐記錄").click()
    assert "營業淨額 $345" in c.locator(".record-summary").inner_text()
    button(c, "補做").tap()
    assert not c.locator(".remake-options input:checked").count()
    button(c, "返回").tap()
    button(c, "補做").tap()
    c.get_by_text("漏做", exact=True).tap()
    button(c, "確認補做").tap()
    c.get_by_text("請勾選要補做的餐點", exact=True).wait_for()
    items = c.locator("input[name=items]")
    assert items.count() == 3
    items.nth(0).check()
    items.nth(2).check()
    c.get_by_text("其他", exact=True).tap()
    assert c.locator("input[name=detail]").evaluate("el => el.required && !el.checkValidity()")
    button(c, "返回").click()
    button(c, "補做").tap()
    assert not c.locator(".remake-options input:checked").count()
    items.nth(0).check()
    items.nth(2).check()
    c.get_by_text("製作錯誤", exact=True).tap()
    c.locator("input[name=detail]").fill("誤加辣醬，請照原單重做")
    c.locator("dialog h2").click()
    c.screenshot(path=folder / "remake-selection.png")
    button(c, "確認補做").tap()
    button(k, "接單").wait_for()
    assert k.locator(".ticket .line").count() == 2
    assert "辣醬不加 · 外帶" in k.locator(".ticket").inner_text()
    assert "製作錯誤 · 誤加辣醬" in k.locator(".ticket").inner_text()
    assert k.locator(".remake-tag").count() == 2
    assert "2. 大腸麵線" not in k.locator(".ticket").inner_text()
    k.screenshot(path=folder / "remake-kitchen.png", full_page=True)
    button(k, "接單").tap()
    button(k, "開始製作").tap()
    button(k, "完成").tap()
    k.locator('.ticket [data-action="finish"]').nth(1).wait_for(state="hidden")
    assert not button(c, "確認交餐").count()
    button(k, "全部完成").tap()
    button(c, "確認交餐").tap()
    button(c, "確認交餐").wait_for(state="hidden")
    button(k, "出餐記錄").tap()
    for page in (c, k):
        page.locator("#record-kind").select_option("remake")
        page.locator(".remake-entry").filter(has_text="補做完成").wait_for()
        assert page.locator(".record").count() == 1
        entry = page.locator(".remake-entry").inner_text()
        assert "1. 大腸麵線" in entry and "3. 大腸麵線" in entry and "2. 大腸麵線" not in entry
        assert "製作錯誤 · 誤加辣醬" in entry and "辣醬不加 · 外帶" in entry
        assert "營業淨額 $345" in page.locator(".record-summary").inner_text()
    k.locator("#notice").wait_for(state="hidden")
    k.screenshot(path=folder / "remake-history.png", full_page=True)
    print(
        "PASS selective remake, original customization, kitchen routing, both histories and totals"
    )


def scenario(browser, url, folder):
    errors = []

    def login(role):
        ctx = browser.new_context(
            ignore_https_errors=True, has_touch=True, viewport={"width": 1100, "height": 800}
        )
        page = ctx.new_page()
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        page.set_default_timeout(6500)
        page.goto(url)
        page.locator("[name=username]").select_option(role)
        if role == "owner":
            enter_password(page, "incorrect", leave_visible=True)
            page.locator("[name=password]").press("Enter")
            page.get_by_text("密碼不正確，請重新輸入").wait_for()
            assert button(page, "登入").is_enabled()
        enter_password(page, "test-" + role + "-password", leave_visible=role == "worker")
        button(page, "登入").click()
        page.get_by_text("即時連線", exact=False).wait_for()
        return page

    def headings(page):
        return page.locator(".menu-group summary span")

    def toggle(page, name):
        page.locator(".menu-group summary").get_by_text(name, exact=True).tap()

    labels = ["麵線", "羹湯", "小菜", "飲品", "限定 <新品>"]

    def check_all_open(page):
        headings(page).first.wait_for()
        assert headings(page).all_text_contents() == labels
        assert page.locator(".menu-group[open]").count() == len(labels)

    def check_categories():
        check_all_open(c)
        assert c.locator(".dish:visible").count() == 8
        assert c.locator(".dish").first.locator(".product").count() == 2
        assert c.locator(".product:visible").count() == 9
        assert button(c, "肉羹湯 小碗 $55").is_visible()
        assert button(c, "限定紅茶 單杯 $25").is_visible()
        for name in labels[1:]:
            toggle(c, name)
        assert c.locator(".product:visible").count() == 5
        button(c, "大腸麵線 小碗 $65").tap()
        c.get_by_text("本次點餐 · 1 份", exact=True).wait_for()
        toggle(c, "麵線")
        assert c.locator(".product:visible").count() == 0
        toggle(c, "飲品")
        assert c.locator(".product:visible").count() == 1
        button(c, "紅茶 單杯 $20").tap()
        c.get_by_text("本次點餐 · 2 份", exact=True).wait_for()
        assert button(c, "紅茶 單杯 $20").is_visible()
        c.context.set_offline(True)
        c.locator("#sync").get_by_text("僅收現金", exact=False).wait_for()
        assert button(c, "紅茶 單杯 $20").is_visible()
        toggle(c, "飲品")
        toggle(c, "小菜")
        assert c.locator(".product:visible").count() == 1
        button(c, "燙青菜 一份 $40").tap()
        c.get_by_text("本次點餐 · 3 份", exact=True).wait_for()
        assert c.locator(".cart .price").inner_text() == "$125"
        c.context.set_offline(False)
        c.locator("#sync").wait_for(state="hidden")
        assert button(c, "燙青菜 一份 $40").is_visible()
        assert c.locator(".menu-group[open]").count() == 1
        button(c, "菜單").tap()
        check_all_open(c)
        button(c, "點餐").tap()
        check_all_open(c)
        assert c.locator(".cart .price").inner_text() == "$125"
        button(c, "清空").tap()
        c.locator("#yes").click()
        c.get_by_text("本次點餐 · 0 份", exact=True).wait_for()
        print("PASS all categories open on entry, independent folds, offline cart and re-entry")

    def manage_menu():
        button(k, "售完管理").tap()
        small = k.get_by_text("大腸麵線 · 小碗", exact=True)
        check_all_open(k)
        small.wait_for()
        assert not button(k, "管理菜單").count()
        check_all_open(c)
        toggle(c, "麵線")
        button(c, "管理菜單").tap()
        check_all_open(c)
        toggle(c, "羹湯")
        button(c, "全選").tap()
        assert c.locator(".menu-option input:checked").count() == 9
        button(c, "取消選取").tap()
        assert button(c, "移除選取項目").is_disabled()
        for category, label in [("麵線", "大腸麵線 · 小碗"), ("小菜", "燙青菜 · 一份")]:
            c.get_by_text(label, exact=True).tap()
            toggle(c, category)
        toggle(c, "麵線")
        assert c.locator(".menu-option input:checked").count() == 2
        c.get_by_text("已選取 2 項").wait_for()
        c.locator("#notice").wait_for(state="hidden")
        c.screenshot(path=folder / "menu-selection.png")
        button(c, "移除選取項目").tap()
        assert c.locator(".menu-review p").count() == 2
        c.screenshot(path=folder / "menu-confirm.png")
        button(c, "返回").tap()
        button(c, "移除選取項目").tap()
        enter_password(c, "incorrect")
        button(c, "確認移除").tap()
        c.get_by_text("店主密碼不正確").wait_for()
        enter_password(c, "test-owner-password", leave_visible=True)
        button(c, "確認移除").tap()
        small.wait_for(state="hidden")
        k.get_by_text("大腸麵線 · 大碗", exact=True).wait_for()
        button(c, "已移除（2）").tap()
        assert c.locator(".menu-group[open]").count() == 2
        button(c, "全選").tap()
        button(c, "恢復選取項目").tap()
        enter_password(c, "test-owner-password")
        button(c, "確認恢復").tap()
        small.wait_for()
        button(c, "完成").tap()
        check_all_open(c)
        button(k, "出餐看板").tap()
        print("PASS touch selection, bulk hide/restore, kitchen sync, password and cancel")

    c = login("owner")
    k = login("worker")
    try:
        button(c, "菜單").click()
        button(c, "匯入 ERP 菜單").click()
        c.locator("input[type=file]").set_input_files(
            {"name": "demo.json", "mimeType": "application/json", "buffer": menu()}
        )
        with c.expect_download():
            button(c, "套用菜單").click()
        manage_menu()
        button(c, "點餐").click()
        button(c, "輸入開班現金").click()
        c.locator('[name="100"]').fill("1")
        button(c, "確認送出").click()
        check_categories()
        c.locator(".product").first.click()
        button(c, "客製").click()
        c.locator("#fields select").select_option("none")
        c.locator("[name=note]").fill("外帶")
        button(c, "儲存").click()
        c.screenshot(path=folder / "cashier.png")

        # Drop a real committed response. The host still has exactly one payment.
        def lose_response(route):
            response = route.fetch()
            assert response.status == 200
            route.abort()

        c.route("**/api/payments", lose_response, times=1)
        button(c, "收款").click()
        button(c, "確認收款").click()
        button(k, "接單").click()
        c.get_by_text("本次點餐 · 0 份", exact=True).wait_for()
        assert c.evaluate("localStorage.length") == 0
        button(k, "開始製作").click()
        button(k, "全部完成").wait_for()
        k.screenshot(path=folder / "kitchen.png")
        button(k, "全部完成").click()
        button(c, "可交餐 1").click()
        button(c, "確認交餐").click()
        button(c, "點餐").click()
        k.context.set_offline(True)
        c.locator(".product").first.click()
        button(c, "收款").click()
        c.locator("select[name=method]").select_option("bank")
        c.locator("input[name=suffix]").fill("01234")
        c.locator("input[name=observed]").check()
        button(c, "確認收款").click()
        button(c, "出餐進度").click()
        button(c, "代完成全部").click()
        button(c, "確認交餐").click()
        button(c, "核對轉帳").click()
        c.locator("input[name=suffix]").fill("01234")
        c.locator("input[name=amount]").fill("65")
        button(c, "確認相符").click()
        k.context.set_offline(False)
        # No navigation or reload: SSE reconnect or fallback polling must catch up.
        button(k, "出餐記錄").click()
        k.get_by_text("#002", exact=True).wait_for()
        button(c, "出餐記錄").click()
        c.get_by_text("#002", exact=True).wait_for()
        for page in (c, k):
            assert page.locator(".record").count() == 2
            assert "營業淨額 $130" in page.locator(".record-summary").inner_text()
            assert "代完成" in page.locator(".record").first.inner_text()
            assert ("01234" in page.locator("#record-list").inner_text()) == (page is c)
            page.locator("#record-query").fill("外帶")
            assert page.locator(".record").count() == 1
            page.locator("#record-query").fill("")
        assert not k.locator(".record button").count()
        k.context.set_offline(True)
        k.get_by_text("目前離線，顯示上次查詢結果", exact=False).wait_for()
        k.context.set_offline(False)
        k.get_by_text("目前離線，顯示上次查詢結果", exact=False).wait_for(state="hidden")
        assert c.locator(".record [data-action=refund]").count() == 2
        button(c, "返回進行中").click()
        button(c, "出餐記錄").click()
        c.locator(".record-summary").wait_for()
        button(c, "關帳").click()
        button(c, "開始盤點").click()
        button(c, "確認送出").click()
        button(c, "重新覆點（限一次）").click()
        for amount in ("100", "50", "10", "5"):
            c.locator(f'[name="{amount}"]').fill("1")
        button(c, "確認送出").click()
        button(c, "正常關帳").click()
        button(c, "確認關帳").click()
        button(c, "輸入開班現金").wait_for()
        button(c, "出餐進度").click()
        button(c, "出餐記錄").click()
        c.locator(".record-summary").wait_for()
        assert not c.locator(".record button").count()
        button(c, "返回進行中").click()
        # Automatic retry after a request never reaches the host, followed by a cash refund.
        button(c, "輸入開班現金").click()
        button(c, "確認送出").click()
        c.locator(".product").first.click()
        c.route("**/api/payments", lambda route: route.abort(), times=1)
        button(c, "收款").click()
        button(c, "確認收款").click()
        c.wait_for_function(
            "document.querySelector('#sync').hidden && !document.querySelector('dialog').open",
            timeout=15000,
        )
        button(c, "出餐進度").click()
        button(c, "出餐記錄").click()
        button(c, "取消／退款").click()
        c.locator("#form input[type=checkbox]").check()
        button(c, "退款試算").click()
        c.locator("[name=reason]").fill("測試取消")
        enter_password(c, "test-owner-password")
        button(c, "店主核准").click()
        for page in (c, k):
            page.locator(".record-summary").filter(has_text="待退現 $65").wait_for()
            assert "現金淨收 $130" in page.locator(".record-summary").inner_text()
        button(c, "確認退現 $65").click()
        button(c, "已交付現金").click()
        for page in (c, k):
            page.get_by_text("已取消", exact=True).first.wait_for()
            assert page.locator(".record").count() == 3
            page.locator(".record-summary").filter(has_text="已退現 $65").wait_for()
            assert "現金淨收 $65" in page.locator(".record-summary").inner_text()
            assert "營業淨額 $130" in page.locator(".record-summary").inner_text()
        c.locator("dialog").wait_for(state="hidden")
        k.locator("#notice").wait_for(state="hidden")
        c.screenshot(path=folder / "records.png", full_page=True)
        k.screenshot(path=folder / "kitchen-records.png", full_page=True)
        c.locator("#record-shift").select_option(index=1)
        assert c.locator(".record").count() == 2
        assert not c.locator(".record button").count()
        c.locator("#record-shift").select_option(index=2)
        assert "營業淨額 $0" in c.locator(".record-summary").inner_text()
        c.locator("#record-kind").select_option("handed")
        c.get_by_text("沒有符合條件的訂單", exact=True).wait_for()
        c.locator("#record-day").fill("2000-01-01")
        c.get_by_text("所選日期或班次沒有訂單").wait_for()
        button(c, "今天").click()
        c.locator(".record").nth(2).wait_for()
        print("PASS records by day, shift, search, refunds, roles and live updates")
        remake_scenario(c, k, folder)
        assert not errors, errors
        print(
            "PASS: two HTTPS sessions, cashier, kitchen, SSE, offline fallback, bank, recount and close"
        )
    except Exception:
        print("browser errors", errors)
        for page in (c, k):
            print(page.locator("body").inner_text()[:800])
        raise
    finally:
        c.context.close()
        k.context.close()


def main(run=scenario, wrap=lambda app: app):
    with tempfile.TemporaryDirectory() as tmp, socket.socket() as sock:
        path = Path(tmp)
        db = path / "smoke.sqlite"
        initialize(db, "TEST", "test-owner-password", "test-worker-password")
        subprocess.run(
            [
                "openssl",
                "req",
                "-x509",
                "-newkey",
                "rsa:2048",
                "-nodes",
                "-days",
                "1",
                "-subj",
                "/CN=localhost",
                "-keyout",
                "key.pem",
                "-out",
                "cert.pem",
            ],
            cwd=path,
            check=True,
            stderr=subprocess.DEVNULL,
        )
        sock.bind(("127.0.0.1", 0))
        url = f"https://127.0.0.1:{sock.getsockname()[1]}"
        config = uvicorn.Config(
            wrap(create_app(db, url)),
            ssl_keyfile=str(path / "key.pem"),
            ssl_certfile=str(path / "cert.pem"),
            log_level="error",
            timeout_graceful_shutdown=3,
        )
        server = uvicorn.Server(config)
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            with sync_playwright() as pw:
                browser = pw.chromium.launch(
                    executable_path=os.getenv("CHROMIUM_BIN"),
                    headless=True,
                    args=["--ignore-certificate-errors"],
                )
                try:
                    run(browser, url, Path(os.getenv("SMOKE_SCREENSHOTS", tmp)))
                finally:
                    browser.close()
        finally:
            server.should_exit = True
            thread.join(6)


if __name__ == "__main__":
    main()

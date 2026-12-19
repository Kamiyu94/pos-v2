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
    category = uid()
    sauce = {"id": uid(), "name": "辣醬", "unit": "酌量"}
    data = {
        "components": [dict(sauce, kind="sauce", active=True)],
        "categories": [{"id": category, "name": "測試", "active": True}],
        "products": [],
    }
    for name, size, price in [
        ("大腸麵線", "小碗", "65"),
        ("大腸麵線", "大碗", "85"),
        ("蚵仔麵線", "小碗", "75"),
        ("綜合麵線", "大碗", "95"),
        ("清麵線", "小碗", "45"),
        ("燙青菜", "一份", "40"),
    ]:
        sku = uid()
        data["products"].append(
            {
                "name": name,
                "category_id": category,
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
                        "route": "kitchen",
                    }
                ],
            }
        )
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
        button(c, "點餐").click()
        button(c, "輸入開班現金").click()
        c.locator('[name="100"]').fill("1")
        button(c, "確認送出").click()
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
        button(k, "查看已結束").click()
        k.get_by_text("#002", exact=True).wait_for()
        button(c, "查看已結束").click()
        c.get_by_text("#002", exact=True).wait_for()
        assert c.locator(".ticket").count() == 2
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
        button(c, "取消／退款").click()
        c.locator("#form input[type=checkbox]").check()
        button(c, "退款試算").click()
        c.locator("[name=reason]").fill("測試取消")
        enter_password(c, "test-owner-password")
        button(c, "店主核准").click()
        button(c, "確認退現 $65").click()
        button(c, "已交付現金").click()
        button(c, "查看已結束").click()
        c.get_by_text("已取消", exact=True).first.wait_for()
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

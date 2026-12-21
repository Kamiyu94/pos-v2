"""Optional, separate HTTPS smoke test. Run from pos-v2 with Playwright and Chromium installed."""

import os
import socket
import subprocess
import tempfile
import threading
from pathlib import Path
from unittest.mock import patch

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
                                allow_omit=False,
                                allow_extra=False,
                            )
                        ],
                        "route": "cashier_drink" if category == "飲品" else "kitchen",
                    }
                ],
            }
        )
    data["products"][0]["variants"].extend(data["products"].pop(1)["variants"])
    food = data["products"][0]
    food["no_ingredients"] = False
    for name in ("滷大腸", "蔥花"):
        ref = {"id": uid(), "name": name, "unit": "克"}
        data["components"].append(dict(ref, kind="ingredient", active=True))
        for variant in food["variants"]:
            variant["ingredients"].append(dict(ref, quantity="5"))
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
    c.locator("#fields select:not([name^=ingredient-])").select_option("none")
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
    button(c, "可出餐 1").click()
    button(c, "確認出餐").click()
    button(c, "出餐記錄").click()
    assert "營業淨額 $345" in c.locator(".record-summary").inner_text()
    button(c, "補做").tap()
    assert c.locator(".reasons label").all_text_contents() == ["漏做", "製作錯誤", "其他"]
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
    assert k.locator(".line .remake-tag").count() == 2
    assert "第 1 次補做" in k.locator(".ticket .remake-tag").first.inner_text()
    assert not k.locator(".recipe[open]").count()
    recipe = k.locator(".ticket .line").first.locator(".recipe")
    recipe.first.locator("summary").tap()
    assert "大腸 5 克" in recipe.first.inner_text()
    assert "辣醬不加 · 外帶" in k.locator(".ticket .note").first.inner_text()
    assert not recipe.last.locator("p").is_visible()
    recipe.last.locator("summary").tap()
    assert "辣醬" in recipe.last.inner_text()
    recipe.first.locator("summary").tap()
    assert not recipe.first.locator("p").is_visible()
    assert "2. 大腸麵線" not in k.locator(".ticket").inner_text()
    k.screenshot(path=folder / "remake-kitchen.png", full_page=True)
    button(k, "接單").tap()
    button(k, "開始製作").tap()
    button(k, "完成").tap()
    k.locator('.ticket [data-action="finish"]').nth(1).wait_for(state="hidden")
    assert not button(c, "確認出餐").count()
    button(k, "全部完成").tap()
    button(c, "確認出餐").tap()
    button(c, "確認出餐").wait_for(state="hidden")
    button(k, "出餐記錄").tap()
    for page in (c, k):
        page.locator("#record-kind").select_option("remake")
        page.locator(".remake-entry").filter(has_text="補做完成").wait_for()
        assert page.locator(".record").count() == 1
        entry = page.locator(".remake-entry").inner_text()
        assert all(x in entry for x in ("發起補做時間", "補做完成時間", "已完成", "補做後出餐時間"))
        assert "1. 大腸麵線" in entry and "3. 大腸麵線" in entry and "2. 大腸麵線" not in entry
        assert "製作錯誤 · 誤加辣醬" in entry and "辣醬不加 · 外帶" in entry
        assert "營業淨額 $345" in page.locator(".record-summary").inner_text()
    k.locator("#notice").wait_for(state="hidden")
    k.screenshot(path=folder / "remake-history.png", full_page=True)
    print(
        "PASS selective remake, original customization, kitchen routing, both histories and totals"
    )


def open_emergency(page):
    page.locator(".emergency summary").first.wait_for(timeout=22000)
    if not page.locator(".emergency[open]").count():
        page.locator(".emergency summary").first.click()


def field_scenario(c, k, folder):
    button(k, "返回進行中").click()
    button(c, "菜單").click()
    button(c, "免費加量設定").tap()
    choices = c.locator(".menu-review label")
    assert choices.count() == 2  # Both sizes share the same two ERP ingredients.
    assert not choices.filter(has_text="滷大腸").locator("input").is_checked()
    onion = choices.filter(has_text="蔥花").locator("input")
    assert not onion.is_checked()
    onion.check()
    c.screenshot(path=folder / "ingredient-policy.png")
    enter_password(c, "test-owner-password")
    button(c, "儲存設定").tap()
    c.locator("dialog").wait_for(state="hidden")
    button(c, "免費加量設定").tap()
    assert onion.is_checked()
    button(c, "返回").tap()
    print("PASS owner opt-in for scallions only, renamed main ingredient remains restricted")
    for name, price in (("加大腸", "25"), ("加蚵仔", "30"), ("加純羹湯", "30")):
        button(c, "＋ 新增加料").tap()
        c.locator("[name=preset]").select_option(name)
        assert c.locator("[name=name]").input_value() == name
        assert c.locator("[name=price]").input_value() == price
        if name == "加大腸":
            c.locator("[name=scope]").select_option("specific")
            c.locator("#addon-targets label").filter(has_text="大腸麵線 · 小碗").locator(
                "input"
            ).check()
        c.locator("[name=price]").fill(price)
        button(c, "儲存").tap()
        c.locator("dialog").wait_for(state="hidden")
    addon = c.locator(".addon").filter(has_text="加蚵仔")
    addon.get_by_role("button", name="編輯").tap()
    c.locator("[name=price]").fill("31")
    button(c, "儲存").tap()
    addon.filter(has_text="$31").wait_for()
    addon.get_by_role("button", name="編輯").tap()
    c.locator("[name=price]").fill("30")
    button(c, "儲存").tap()
    addon.filter(has_text="$30").wait_for()
    for verb in ("停用", "啟用"):
        addon.get_by_role("button", name=verb, exact=True).tap()
        button(c, "確認" + verb).tap()
        c.locator("dialog").wait_for(state="hidden")
    button(c, "點餐").tap()
    c.locator(".product").first.click()
    button(c, "客製").tap()
    main = c.locator("#fields label").filter(has_text="滷大腸").locator("select")
    assert main.locator("option").all_text_contents() == ["正常", "不加", "少量"]
    main.select_option("less")
    c.locator("#fields label").filter(has_text="蔥花").locator("select").select_option("extra")
    assert c.locator("#fields select:not([name^=ingredient-]) option").all_text_contents() == [
        "正常",
        "不加",
        "少量",
        "加量",
    ]
    c.locator("#fields select:not([name^=ingredient-])").select_option("less")
    c.locator(".addon-choice").filter(has_text="加大腸").locator("input[type=checkbox]").check()
    count = c.get_by_label("加大腸數量")
    assert count.input_value() == "1"
    count.fill("2")
    c.locator("dialog h2").click()
    c.screenshot(path=folder / "addons.png")
    button(c, "儲存").click()
    for enabled in (False, True):
        button(c, "菜單").tap()
        button(c, "免費加量設定").tap()
        onion.set_checked(enabled)
        enter_password(c, "test-owner-password")
        button(c, "儲存設定").tap()
        c.locator("dialog").wait_for(state="hidden")
        button(c, "點餐").tap()
        if not enabled:
            button(c, "收款").tap()
            c.locator("#notice").filter(has_text="免費加量設定已變更").wait_for()
            assert not c.locator("dialog[open]").count()
            assert "蔥花加量" in c.locator(".cartlist").inner_text()
    print("PASS revoked extra blocks payment and preserves the unpaid draft")
    button(c, "再一份").tap()
    c.locator(".cart .price").filter(has_text="$230").wait_for()
    copied = c.locator(".cartlist .line").nth(1)
    copied.get_by_role("button", name="客製").tap()
    assert c.get_by_label("加大腸數量").input_value() == "2"
    main.select_option("none")
    c.get_by_label("加大腸數量").fill("1")
    button(c, "儲存").tap()
    copied.filter(has_text="大腸不加").wait_for()
    assert "大腸少量" in c.locator(".cartlist .line").first.inner_text()
    assert c.locator(".cart .price").inner_text() == "$205"
    copied.get_by_role("button", name="移除").tap()
    button(c, "紅茶 單杯 $20").click()
    c.locator(".cartlist .line").last.get_by_role("button", name="客製").tap()
    c.locator("dialog h2").filter(has_text="紅茶").wait_for()
    assert not c.locator(".addon-choice").count()
    button(c, "返回").tap()
    button(c, "收款").click()
    cash = c.locator("[name=cash]")
    assert cash.input_value() == "135"
    cash.fill("95")
    change = c.locator("#change")
    assert change.inner_text() == "尚差 $40"
    assert change.evaluate("el=>getComputedStyle(el).color") == "rgb(173, 54, 36)"
    assert button(c, "確認收款").is_disabled()
    c.screenshot(path=folder / "short.png")
    cash.fill("135")
    button(c, "確認收款").click()
    button(c, "出餐進度").click()
    button(c, "飲品完成").wait_for()
    c.evaluate("""() => {
        window.readyAlerts = []
        window.tones = 0
        const el = document.querySelector('#notice')
        new MutationObserver(() => {
          if(el.textContent.includes('製作區已完成')) readyAlerts.push(el.textContent)
        }).observe(el,{childList:true})
        const create = AudioContext.prototype.createOscillator
        AudioContext.prototype.createOscillator = function() { window.tones++; return create.call(this) }
    }""")

    def finish_food(n):
        button(k, "接單").click()
        button(k, "開始製作").click()
        button(k, "全部完成").wait_for()
        text = k.locator(".ticket").inner_text()
        assert "大腸少量" in text and "蔥花加量" in text
        assert "辣醬少量" in text and "加大腸 × 2" in text
        if n == 2:
            c.context.set_offline(True)
            c.locator("#tools").filter(has_text="離線").wait_for()
        button(k, "全部完成").click()
        if n == 2:
            k.locator(".ticket .status").filter(has_text="可出餐").wait_for()
            c.context.set_offline(False)
        c.wait_for_function("n => readyAlerts.length === n", arg=n)
        assert c.evaluate("tones") == (2 if n == 1 else 8)
        assert ("尚有 1 份飲品待完成" if n == 1 else "可出餐") in c.evaluate("readyAlerts.at(-1)")

    button(c, "點餐").tap()
    c.locator(".product").first.wait_for()
    finish_food(1)
    assert c.locator(".product").first.is_visible()
    assert c.locator("#notice").is_visible()
    button(c, "出餐進度").tap()
    assert button(c, "飲品完成").is_visible() and not button(c, "確認出餐").count()
    assert c.locator(".ticket .status").inner_text() == "待製作飲品"
    c.screenshot(path=folder / "food-ready.png")
    c.evaluate("window.dispatchEvent(new Event('online'))")
    button(c, "飲品完成").tap()
    button(c, "確認出餐").wait_for()
    assert c.evaluate("readyAlerts.length") == 1
    button(c, "補做").tap()
    for item in c.locator("input[name=items]").all():
        item.check()
    c.get_by_text("漏做", exact=True).tap()
    button(c, "確認補做").tap()
    button(c, "飲品完成").tap()
    button(c, "飲品完成").wait_for(state="hidden")
    assert "飲品已完成，等待製作區" in c.locator("#notice").inner_text()
    assert not button(c, "確認出餐").count()
    revision = c.locator(".ticket").get_attribute("data-revision")
    k.locator(f'.ticket[data-revision="{revision}"]').wait_for()
    assert k.locator(".ticket .status").inner_text() == "待接單"
    finish_food(2)
    button(c, "確認出餐").tap()
    button(c, "出餐記錄").tap()
    entry = c.locator(".record").filter(has_text="加大腸").first.inner_text()
    assert "大腸少量" in entry and "蔥花加量" in entry
    assert "辣醬少量" in entry and "加大腸 × 2" in entry and "$135" in entry
    button(c, "點餐").tap()
    button(c, "紅茶 單杯 $20").tap()
    button(c, "收款").tap()
    button(c, "確認收款").tap()
    button(c, "出餐進度").tap()
    button(c, "飲品完成").wait_for()
    assert not button(c, "廚房離線代完成").count()
    button(c, "飲品完成").tap()
    button(c, "確認出餐").tap()
    button(c, "確認出餐").wait_for(state="hidden")
    assert c.evaluate("[readyAlerts.length,tones]") == [2, 12]
    # An already known price change should be caught before collecting cash.
    button(c, "點餐").tap()
    c.locator(".product").first.click()
    button(c, "客製").tap()
    c.get_by_label("加蚵仔數量").fill("1")
    button(c, "儲存").tap()
    button(c, "菜單").tap()
    addon.get_by_role("button", name="停用").tap()
    button(c, "確認停用").tap()
    button(c, "點餐").tap()
    button(c, "收款").tap()
    c.locator("#notice").filter(has_text="加料已變更").wait_for()
    assert not c.locator("dialog").is_visible()
    assert c.locator(".cart").filter(has_text="加蚵仔 × 1").is_visible()
    print(
        "PASS fixed sauces, paid addons, cash shortage, station isolation, sound and remake alerts"
    )


def offset_closing(c, folder):
    button(c, "移除").tap()
    c.locator(".product").first.click()
    button(c, "收款").click()
    c.locator("select[name=method]").select_option("bank")
    c.locator("[name=bank_mode]").select_option("now")
    c.locator("[name=customer_suffix]").fill("01234")
    c.locator("input[name=suffix]").fill("01234")
    c.locator("input[name=amount]").fill("65")
    c.locator("input[name=observed]").check()
    button(c, "確認收款").click()
    button(c, "出餐進度").click()
    c.get_by_text("轉帳已核對 · 01234").wait_for()
    assert not button(c, "核對轉帳").count()
    open_emergency(c)
    button(c, "廚房離線代完成").tap()
    c.locator("input[name=reason]").fill("平板斷線")
    enter_password(c, "test-owner-password")
    c.locator("[name=kitchen_confirmed]").check()
    button(c, "確認代完成").tap()
    button(c, "確認出餐").tap()
    button(c, "關帳").tap()
    button(c, "開始盤點").tap()
    c.locator('[name="100"]').fill("4")
    c.locator('[name="10"]').fill("2")
    button(c, "確認送出").click()
    c.get_by_text("現金溢收 $50", exact=True).wait_for()
    button(c, "查核並核准差額").tap()
    c.locator("[name=reason]").fill("抽屜多出五十元")
    enter_password(c, "test-owner-password")
    button(c, "核准差額").tap()
    c.get_by_text("現金差額已核准").wait_for()
    assert not button(c, "例外關帳").count()
    button(c, "輸入銀行實際入帳金額").tap()
    c.locator("[name=actual]").fill("15")
    c.get_by_text("銀行短少 $50", exact=True).wait_for()
    c.locator("[name=reason]").fill("銀行少入五十元")
    enter_password(c, "test-owner-password")
    button(c, "核准銀行差額").tap()
    button(c, "例外關帳").wait_for()
    assert not button(c, "正常關帳").count()
    c.screenshot(path=folder / "bank-approved.png", full_page=True)
    button(c, "例外關帳").tap()
    enter_password(c, "test-owner-password")
    button(c, "確認例外關帳").tap()
    button(c, "輸入開班現金").wait_for()
    button(c, "報表").tap()
    report = c.locator(".shift-report").first
    report.locator(":scope > summary").click()
    for text in (
        "例外關帳",
        "現金溢收 $50",
        "銀行短少 $50",
        "抽屜多出五十元",
        "銀行少入五十元",
        "銀行實際入帳 $15",
        "應入帳總額 $65",
    ):
        assert text in report.inner_text()
    report.locator(".breakdown summary").tap()
    assert "01234" in report.inner_text()
    assert "已核對" in report.inner_text()
    c.locator('[data-fold="extras"] summary').tap()
    assert "加大腸" in c.locator('[data-fold="extras"]').inner_text()
    c.locator('[data-fold^="group-"] summary').first.tap()
    assert c.locator(".daily-report").evaluate("el => el.scrollWidth <= el.clientWidth")
    c.screenshot(path=folder / "bank-report.png", full_page=True)
    print("PASS equal opposite discrepancies require both approvals and exception close")


def check_menu_layout(page, folder):
    for width, height in [(768, 1024), (800, 1200), (1024, 768), (390, 844)]:
        page.set_viewport_size({"width": width, "height": height})
        page.evaluate("""async () => {
            window.scrollTo(0, 0)
            await document.fonts.ready
            await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))
        }""")
        assert page.locator("header").count() == 1
        assert page.evaluate("!document.elementFromPoint(12, innerHeight - 12).closest('header')")
        buttons = page.locator(".product")
        assert buttons.count() > 1
        assert buttons.evaluate_all("""buttons => buttons.every(button => {
            const label = button.querySelector('span').getBoundingClientRect()
            const price = button.querySelector('strong').getBoundingClientRect()
            const bounds = button.getBoundingClientRect()
            const text = button.querySelector('span')
            return Math.abs(label.top - price.top) < 1 && label.right < price.left &&
                label.left >= bounds.left && price.right <= bounds.right &&
                text.scrollWidth <= text.clientWidth && bounds.height >= 48 &&
                button.scrollWidth <= button.clientWidth && button.scrollHeight <= button.clientHeight
        })"""), width
        prices = page.locator(".dish").filter(has_text="四喜麵線").locator(".product strong")
        assert prices.all_text_contents() == ["$100", "$110"]
        small, large = prices.evaluate_all("els => els.map(el => el.getBoundingClientRect().y)")
        page.screenshot(path=folder / f"menu-prices-{width}.png")
        assert abs(small - large) < 1, (width, small, large)
    print("PASS single-line size and price, including $100 and $110 on tablets and phone")


def transfer_and_exchange(browser, url, folder):
    import json

    errors = []

    def login(role):
        p = browser.new_page(
            ignore_https_errors=True, has_touch=True, viewport={"width": 800, "height": 1150}
        )
        p.on("pageerror", lambda err: errors.append(str(err)))
        p.set_default_timeout(8000)
        p.goto(url)
        p.locator("[name=username]").select_option(role)
        enter_password(p, "test-" + role + "-password")
        button(p, "登入").tap()
        p.get_by_text("即時連線", exact=False).wait_for()
        return p

    c, k = login("owner"), login("worker")
    doc = json.loads(menu())
    doc["data"]["products"][0]["variants"][0]["price"] = "155"
    doc["content_hash"] = digest(doc["data"])
    button(c, "菜單").tap()
    button(c, "匯入 ERP 菜單").tap()
    c.locator("input[type=file]").set_input_files(
        {"name": "test.json", "mimeType": "application/json", "buffer": canonical(doc)}
    )
    with c.expect_download():
        button(c, "套用菜單").tap()
    button(c, "點餐").tap()

    def count(hundreds):
        for n, qty in [(1000, 1), (500, 9), (100, hundreds), (50, 1), (10, 4)]:
            c.locator(f'[name="{n}"]').fill(str(qty))
        button(c, "確認送出").tap()

    button(c, "輸入開班現金").tap()
    count(4)
    for early in [True, False]:
        button(c, "點餐").tap()
        button(c, "大腸麵線 小碗 $155").tap()
        button(c, "收款").tap()
        c.locator("[name=method]").select_option("bank")
        assert not c.locator("[name=suffix]").count()
        button(c, "先送製作").tap()
        button(c, "出餐進度").tap()
        k.get_by_text("轉帳待核對", exact=True).wait_for()
        button(k, "接單").tap()
        button(k, "開始製作").tap()
        if early:
            button(c, "核對轉帳").tap()
        else:
            button(k, "全部完成").tap()
            button(c, "確認出餐").tap()
            button(c, "返回").tap()
            c.get_by_text("餐點已好 · 待核對", exact=True).wait_for()
            assert not button(c, "可出餐 1").count()
            c.screenshot(path=folder / "r1-blocked.png")
            button(c, "確認出餐").tap()
        c.locator("[name=customer_suffix]").fill("00123")
        c.locator("[name=suffix]").fill("00124")
        c.locator("[name=amount]").fill("155")
        c.locator("[name=observed]").check()
        button(c, "確認相符").tap()
        mismatch = c.locator("#form > .error").filter(has_text="轉帳金額或末碼不符")
        mismatch.wait_for()
        c.locator("[name=suffix]").fill("00123")
        c.locator("[name=amount]").fill("158")
        button(c, "確認相符").tap()
        mismatch.wait_for()
        c.screenshot(path=folder / "r1-mismatch.png")
        c.locator("[name=amount]").fill("155")
        button(c, "確認相符").tap()
        k.get_by_text("轉帳已核對", exact=True).wait_for()
        if early:
            k.screenshot(path=folder / "r1-kitchen.png")
            button(k, "全部完成").tap()
        button(c, "可出餐 1").wait_for()
        assert not button(c, "核對轉帳").count()
        button(c, "確認出餐").tap()
        c.get_by_text("沒有待處理的訂單").wait_for()
    print("PASS R1 deferred $155, check before/after ready, mismatch, handover guard, kitchen sync")
    button(c, "關帳").tap()
    button(c, "開始盤點").tap()
    count(3)
    button(c, "重新覆點（限一次）").tap()
    count(4)
    button(c, "等額換鈔").tap()
    assert button(c, "登記換鈔").is_disabled()
    c.locator('[name="out-1000"]').fill("1")
    c.locator('[name="in-100"]').fill("9")
    assert button(c, "登記換鈔").is_disabled()
    c.locator('[name="in-100"]').fill("10")
    c.locator('[name="exchanged"]').check()
    c.screenshot(path=folder / "r2-exchange.png")
    button(c, "登記換鈔").tap()
    c.get_by_text("店主等額換鈔", exact=False).wait_for()
    c.reload()
    button(c, "關帳").tap()
    c.get_by_text("店主等額換鈔", exact=False).wait_for()
    button(c, "輸入銀行實際入帳金額").tap()
    c.locator("[name=actual]").fill("310")
    button(c, "確認入帳相符").tap()
    button(c, "正常關帳").tap()
    assert c.locator('[name="1000"]').is_disabled()
    assert c.locator('[name="100"]').get_attribute("max") == "14"
    c.locator('[name="500"]').fill("10")
    button(c, "確認關帳").tap()
    assert c.locator("dialog").is_visible()
    c.locator('[name="500"]').fill("9")
    c.locator('[name="100"]').fill("5")
    assert "保留零用金 $5,000" in c.locator("#subtotal").inner_text()
    assert "總應取出金額 $990" in c.locator("#subtotal").inner_text()
    c.screenshot(path=folder / "r2-withdraw.png")
    button(c, "確認關帳").tap()
    button(c, "輸入開班現金").wait_for()
    button(c, "報表").tap()
    c.locator(".shift-report > summary").first.tap()
    c.get_by_text("店主等額換鈔", exact=False).wait_for()
    assert "換後數量" in c.locator(".withdrawals").inner_text()
    c.screenshot(path=folder / "r2-report.png", full_page=True)
    button(c, "點餐").tap()
    button(c, "輸入開班現金").tap()
    assert c.locator('[name="500"]').input_value() == "9"
    assert c.locator('[name="100"]').input_value() == "5"
    c.locator("#handoff-confirm").check()
    button(c, "確認送出").tap()
    for cancel in (False, True):
        button(c, "點餐").tap()
        button(c, "大腸麵線 小碗 $155").tap()
        button(c, "收款").tap()
        c.locator("[name=method]").select_option("bank")
        button(c, "先送製作").tap()
        button(c, "出餐進度").tap()
        k.get_by_text("轉帳待核對", exact=True).wait_for()
        c.get_by_text("廚房連線中", exact=True).wait_for()
        assert not c.locator(".emergency").count()
        if not cancel:
            c.screenshot(path=folder / "kitchen-online.png")
        button(k, "接單").tap()
        button(k, "開始製作").tap()
        c.locator(".ticket .status").filter(has_text="製作中").wait_for()
        c.get_by_text("未入帳處理", exact=True).tap()
        button(c, "取消未入帳訂單" if cancel else "改付現金").tap()
        if not cancel:
            c.locator("[name=cash]").fill("150")
            c.get_by_text("尚差 $5", exact=True).wait_for()
            c.locator("[name=cash]").fill("200")
            c.get_by_text("找零 $45", exact=True).wait_for()
        c.locator("[name=reason]").fill("轉帳失敗，顧客離開" if cancel else "轉帳失敗，當場收現")
        c.locator("[name=verified]").check()
        c.screenshot(path=folder / ("transfer-cancel.png" if cancel else "transfer-cash.png"))
        enter_password(c, "test-owner-password")
        button(c, "確認撤單" if cancel else "確認收現").tap()
        if not cancel:
            c.get_by_text("轉帳改付現金 · 已收款", exact=True).wait_for()
            button(k, "全部完成").tap()
            button(c, "確認出餐").tap()
        c.get_by_text("沒有待處理的訂單").wait_for()
        k.get_by_text("沒有待處理的訂單").wait_for()
    button(c, "出餐記錄").tap()
    c.get_by_text("未入帳撤單 · 未收款、未退款", exact=True).wait_for()
    c.screenshot(path=folder / "transfer-history.png")
    button(c, "關帳").tap()
    c.get_by_text("銀行轉帳 0 筆", exact=False).wait_for()
    button(c, "開始盤點").tap()
    for unit, qty in [(500, 9), (100, 6), (50, 1), (5, 1)]:
        c.locator(f'[name="{unit}"]').fill(str(qty))
    button(c, "確認送出").tap()
    button(c, "正常關帳").tap()
    button(c, "確認關帳").tap()
    button(c, "輸入開班現金").wait_for()
    button(c, "報表").tap()
    shift = c.locator(".shift-report").first
    shift.locator(":scope > summary").tap()
    assert "現金淨收 $155" in shift.inner_text() and "轉帳總額 $0" in shift.inner_text()
    assert "轉帳失敗，顧客離開" in shift.inner_text() and "轉帳失敗，當場收現" in shift.inner_text()
    print(
        "PASS bank exceptions: $155 cash, $45 change, cancellation, no bank/refund, live kitchen, audit and close"
    )
    assert not errors, errors
    c.close()
    k.close()
    print(
        "PASS R2 recount $5990, unequal rejected, exchange survives reload, $5000 retained, $990 removed, audit and handoff"
    )


def sort_menu(browser, url, folder):
    import json

    ctx = browser.new_context(
        ignore_https_errors=True, has_touch=True, viewport={"width": 1024, "height": 768}
    )
    c = ctx.new_page()
    c.set_default_timeout(8000)
    errors = []
    c.on("pageerror", lambda error: errors.append(str(error)))
    c.goto(url)
    enter_password(c, "test-owner-password")
    button(c, "登入").tap()
    button(c, "菜單").tap()
    doc = json.loads(menu())

    def upload():
        button(c, "匯入 ERP 菜單").tap()
        c.locator("input[type=file]").set_input_files(
            {"name": "demo.json", "mimeType": "application/json", "buffer": canonical(doc)}
        )
        with c.expect_download():
            button(c, "套用菜單").tap()
        c.locator("dialog").wait_for(state="hidden")

    def edit():
        button(c, "管理菜單").tap()
        button(c, "自訂排序").tap()

    def grip(i):
        box = c.locator(".sort-grip").nth(i).bounding_box()
        assert box["width"] >= 44 and box["height"] >= 44
        return {"x": box["x"] + box["width"] / 2, "y": box["y"] + box["height"] / 2}

    def drag():
        c.mouse.move(**grip(0))
        c.mouse.down()
        c.mouse.move(**grip(1), steps=8)
        c.mouse.up()

    upload()
    edit()
    names = c.locator(".sort-list b")
    assert not c.locator("#owner-password").evaluate("el => el === document.activeElement")
    button(c, "下移麵線").tap()
    assert names.first.inner_text() == "羹湯"
    button(c, "取消排序").tap()
    button(c, "自訂排序").tap()
    assert names.first.inner_text() == "麵線"
    session = ctx.new_cdp_session(c)
    for event, points in [("touchStart", [grip(0)]), ("touchMove", [grip(1)]), ("touchEnd", [])]:
        session.send("Input.dispatchTouchEvent", {"type": event, "touchPoints": points})
    assert names.all_text_contents()[:2] == ["羹湯", "麵線"]
    c.screenshot(path=folder / "sort-categories.png")
    button(c, "麵線的商品順序").tap()
    drag()
    assert names.all_text_contents()[:2] == ["蚵仔麵線", "大腸麵線"]
    c.screenshot(path=folder / "sort-products.png")
    button(c, "大腸麵線的規格順序").tap()
    drag()
    assert names.all_text_contents() == ["大碗", "小碗"]
    c.screenshot(path=folder / "sort-sizes.png")
    enter_password(c, "test-owner-password")
    button(c, "儲存排序").tap()
    button(c, "完成").tap()
    product = doc["data"]["products"][0]
    product.update(name="四喜麵線", version_id=uid(), revision=2)
    combo, soup = (
        next(p for p in doc["data"]["products"] if p["name"] == name)
        for name in ("綜合麵線", "肉羹湯")
    )
    combo.update(version_id=uid(), revision=2)
    combo["variants"][0].update(name="小碗", price="85")
    soup.update(name="純羹湯", version_id=uid(), revision=2)
    soup["variants"].insert(0, dict(soup["variants"][0], id=uid(), name="大碗", price="65"))
    for i in range(10):
        category = {"name": f"加購區 {i}", "id": uid(), "active": True}
        doc["data"]["categories"].append(category)
        drink = doc["data"]["products"][-1]
        doc["data"]["products"].append(
            dict(
                drink,
                id=uid(),
                category_id=category["id"],
                version_id=uid(),
                variants=[dict(drink["variants"][0], id=uid())],
            )
        )
    product["variants"][0]["price"] = "100"
    product["variants"][1]["price"] = "110"
    doc.update(version=2, batch_id=uid(), content_hash=digest(doc["data"]))
    upload()
    button(c, "點餐").tap()
    button(c, "輸入開班現金").tap()
    c.locator('[name="100"]').fill("1")
    button(c, "確認送出").tap()
    button(c, "四喜麵線 大碗 $110").wait_for()
    c.wait_for_function("!!navigator.serviceWorker.controller")
    ctx.set_offline(True)
    c.reload()
    c.locator("#sync").filter(has_text="僅收現金").wait_for()
    assert c.locator(".dish b").all_text_contents()[:3] == ["純羹湯", "蚵仔麵線", "四喜麵線"]
    assert c.locator(".dish").nth(2).locator(".product span").all_text_contents() == [
        "大碗",
        "小碗",
    ]
    ctx.set_offline(False)
    c.get_by_text("即時連線", exact=False).wait_for()
    button(c, "菜單").tap()
    edit()
    bounds = c.locator(".sort-list").bounding_box()
    c.mouse.move(**grip(0))
    c.mouse.down()
    c.mouse.move(grip(0)["x"], bounds["y"] + bounds["height"] - 2)
    c.wait_for_function("document.querySelector('.sort-list li:last-child.drop-after')")
    c.mouse.up()
    assert names.last.inner_text() == "羹湯"
    button(c, "取消排序").tap()
    button(c, "自訂排序").tap()
    button(c, "恢復預設排序").tap()
    button(c, "繼續編輯").tap()
    assert names.first.inner_text() == "羹湯"
    button(c, "恢復預設排序").tap()
    enter_password(c, "test-owner-password")
    button(c, "確認恢復預設").tap()
    button(c, "完成").tap()
    button(c, "點餐").tap()
    assert c.locator(".dish b").first.inner_text() == "四喜麵線"
    assert c.locator(".product span").first.inner_text() == "小碗"
    # Reproduce the shop's target layout without changing the default ERP order.
    button(c, "菜單").tap()
    edit()
    button(c, "麵線的商品順序").tap()
    for _ in range(3):
        button(c, "上移清麵線").tap()
    for _ in range(2):
        button(c, "下移四喜麵線").tap()
    button(c, "‹ 返回分類").tap()
    button(c, "羹湯的商品順序").tap()
    button(c, "純羹湯的規格順序").tap()
    button(c, "上移小碗").tap()
    enter_password(c, "test-owner-password")
    button(c, "儲存排序").tap()
    button(c, "完成").tap()
    button(c, "點餐").tap()
    assert c.locator(".dish b").all_text_contents()[:4] == [
        "清麵線",
        "蚵仔麵線",
        "綜合麵線",
        "四喜麵線",
    ]
    assert c.locator(".dish").evaluate_all(
        "cards => cards.slice(0,4).map(c => c.querySelector('.product strong').textContent)"
    ) == ["$45", "$75", "$85", "$100"]
    sizes = c.locator(".dish").filter(has_text="純羹湯").locator(".product span")
    assert sizes.all_text_contents() == ["小碗", "大碗"]
    print("PASS R3 custom order by small bowl price and soup sizes, small left, large right")
    check_menu_layout(c, folder)
    button(c, "四喜麵線 小碗 $100").tap()
    button(c, "四喜麵線 大碗 $110").tap()
    c.get_by_text("本次點餐 · 2 份", exact=True).wait_for()
    c.locator(".cart").get_by_text("$210", exact=True).wait_for()
    assert not errors, errors
    ctx.close()
    print("PASS menu touch/mouse sort, cancel, ERP reimport, offline reload and reset")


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
        c.locator("#fields select:not([name^=ingredient-])").select_option("none")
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
        button(c, "可出餐 1").click()
        button(c, "確認出餐").click()
        c.get_by_text("沒有待處理的訂單", exact=True).wait_for()
        day = c.context.request.get(url + "/api/state").json()["shift_day"]
        with patch("pos_v2.realtime.today", return_value="2099-12-31"):
            for page in (c, k):
                page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
                page.locator("#overnight").filter(has_text=day).wait_for()
                button(page, "出餐記錄").click()
                page.locator(".record").first.wait_for()
                assert page.locator("#record-day").input_value() == day
                button(page, "今天").click()
                page.get_by_text("所選日期或班次沒有訂單").wait_for()
                button(page, "本班營業日").click()
                page.locator(".record").first.wait_for()
                button(page, "返回進行中").click()
            button(c, "報表").click()
            c.locator("#report-day").wait_for()
            assert c.locator("#report-day").input_value() == day
            c.screenshot(path=folder / "overnight.png", full_page=True)
        for page in (c, k):
            page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
            page.locator("#overnight").wait_for(state="hidden")
        print(
            "PASS overnight active day in cashier and kitchen history, today toggle, daily report"
        )
        button(c, "點餐").click()
        k.context.set_offline(True)
        c.locator(".product").first.click()
        button(c, "收款").click()
        c.locator("select[name=method]").select_option("bank")
        button(c, "先送製作").click()
        button(c, "出餐進度").click()
        assert not button(c, "飲品完成").count()
        open_emergency(c)
        button(c, "廚房離線代完成").click()
        c.get_by_text("僅限廚房平板斷線", exact=False).wait_for()
        c.screenshot(path=folder / "fallback.png")
        button(c, "返回").click()
        assert not button(c, "確認出餐").count()
        open_emergency(c)
        button(c, "廚房離線代完成").click()
        k.context.set_offline(False)
        c.get_by_text("廚房連線中", exact=True).wait_for(timeout=16000)
        c.locator("dialog").wait_for(state="hidden")
        assert not button(c, "確認出餐").count() and not c.locator(".emergency").count()
        c.screenshot(path=folder / "kitchen-reconnected.png")
        print("PASS kitchen reconnect closes emergency dialog, no completion")
        k.context.set_offline(True)
        open_emergency(c)
        button(c, "廚房離線代完成").click()
        c.locator("input[name=reason]").fill("平板斷線")
        enter_password(c, "test-owner-password")
        c.locator("[name=kitchen_confirmed]").check()
        button(c, "確認代完成").click()
        button(c, "確認出餐").click()
        c.get_by_text("核對轉帳 · #002").wait_for()
        button(c, "返回").click()
        assert not c.locator(".ticket.handed").count()
        button(c, "核對轉帳").click()
        c.locator("[name=customer_suffix]").fill("01234")
        c.locator("input[name=suffix]").fill("01234")
        c.locator("input[name=amount]").fill("65")
        c.locator("input[name=observed]").check()
        button(c, "確認相符").click()
        button(c, "可出餐 1").wait_for()
        button(c, "確認出餐").click()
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
        c.locator('[name="100"]').fill("2")
        button(c, "確認送出").click()
        c.get_by_text("現金溢收 $35", exact=True).wait_for()
        assert not button(c, "例外關帳").count()
        button(c, "輸入銀行實際入帳金額").tap()
        c.locator("[name=actual]").fill("30")
        c.get_by_text("銀行短少 $35", exact=True).wait_for()
        c.locator("input[name=reason]").fill("核對後少入帳")
        enter_password(c, "test-owner-password")
        button(c, "核准銀行差額").tap()
        c.locator("dialog").wait_for(state="hidden")
        assert not button(c, "例外關帳").count()
        c.screenshot(path=folder / "bank-independent.png", full_page=True)
        button(c, "重新核對銀行入帳").click()
        c.locator("[name=actual]").fill("65")
        enter_password(c, "test-owner-password")
        button(c, "確認入帳相符").tap()
        c.locator("dialog").wait_for(state="hidden")
        c.get_by_role("main").get_by_text("銀行相符 $0", exact=True).wait_for()
        button(c, "重新覆點（限一次）").click()
        for amount in ("100", "50", "10", "5"):
            c.locator(f'[name="{amount}"]').fill("1")
        button(c, "確認送出").click()
        button(c, "正常關帳").click()
        c.locator('[name="100"]').fill("2")
        assert "不可超過實盤數量" in c.locator("#subtotal").inner_text()
        c.locator('[name="100"]').fill("1")
        assert c.locator('[data-withdraw="100"]').inner_text() == "0"
        assert c.locator('[data-withdraw="50"]').inner_text() == "1"
        assert c.locator('[data-subtotal="50"]').inner_text() == "小計 $50"
        assert "總應取出金額 $65" in c.locator("#subtotal").inner_text()
        c.screenshot(path=folder / "withdraw.png")
        button(c, "確認關帳").click()
        button(c, "輸入開班現金").wait_for()
        button(c, "出餐進度").click()
        button(c, "出餐記錄").click()
        c.locator(".record-summary").wait_for()
        assert not c.locator(".record button").count()
        button(c, "返回進行中").click()
        # Keep this fixture's second opening at zero after verifying the editable suggestion.
        button(c, "輸入開班現金").click()
        assert c.locator('[name="100"]').input_value() == "1"
        assert "與前班留存相符" in c.locator("#subtotal").inner_text()
        button(c, "確認送出").click()
        assert c.locator("dialog").is_visible()
        c.locator("#handoff-confirm").check()
        c.locator('[name="100"]').fill("0")
        assert not c.locator("#handoff-confirm").is_checked()
        c.locator('[name="50"]').fill("2")
        assert "面額已調整" in c.locator("#subtotal").inner_text()
        c.locator('[name="50"]').fill("0")
        assert "比前班少 $100" in c.locator("#subtotal").inner_text()
        c.locator("#handoff-confirm").check()
        button(c, "確認送出").click()
        # Automatic retry after a request never reaches the host, followed by a cash refund.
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
        assert c.locator(".record button").count() == 2
        assert c.locator(".record [data-action=refund-cross]").count() == 2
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
        field_scenario(c, k, folder)
        k.context.set_offline(True)
        offset_closing(c, folder)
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


def preferences(browser, url, folder):
    import io
    import wave

    ctx = browser.new_context(
        ignore_https_errors=True, has_touch=True, viewport={"width": 960, "height": 720}
    )
    page = ctx.new_page()
    errors = []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    page.set_default_timeout(7500)
    page.goto(url)

    def login(role, secret):
        page.locator("#login [name=username]").select_option(role)
        enter_password(page, secret)
        button(page, "登入").click()
        button(page, "設定").click()

    login("worker", "test-worker-password")
    assert not button(page, "更改密碼").count()
    assert not page.locator("[data-sound=payment]").count()
    page.locator("#back").click()
    button(page, "登出").click()
    login("owner", "test-owner-password")
    page.screenshot(path=folder / "sound-settings.png")
    page.evaluate("""() => {
      window.plays = []
      const start = AudioBufferSourceNode.prototype.start
      AudioBufferSourceNode.prototype.start = function(...args) {
        window.plays.push(this.buffer.length)
        return start.apply(this, args)
      }
    }""")
    for n, kind in enumerate(("notice", "payment"), 1):
        box = page.locator("[data-sound=" + kind + "]")
        box.locator("select").select_option("custom")
        picker = box.locator("input[type=file]")
        if n == 1:
            picker.set_input_files(
                {"name": "invalid.wav", "mimeType": "audio/wav", "buffer": b"not audio"}
            )
            box.locator(".preview").click()
            page.get_by_text("無法讀取音檔", exact=False).wait_for()
        data = io.BytesIO()
        with wave.open(data, "wb") as audio:
            audio.setparams((1, 2, 24000, 0, "NONE", "NONE"))
            audio.writeframes(b"\x00\x12\x00\xee" * (1200 * n))
        picker.set_input_files(
            {"name": "tone.wav", "mimeType": "audio/wav", "buffer": data.getvalue()}
        )
        box.locator("input[type=range]").fill(str(n * 20))
        box.locator(".preview").click()
        page.wait_for_function("n => plays.length === n", arg=n)
    assert page.evaluate("plays") == [2400, 4800]
    button(page, "儲存音效").click()
    page.locator("dialog").wait_for(state="hidden")
    page.reload()
    button(page, "設定").click()
    assert page.locator(".sound-box output").all_text_contents() == ["20%", "40%"]
    assert page.locator(".sound-box select").evaluate_all("els=>els.map(el=>el.value)") == [
        "custom",
        "custom",
    ]
    button(page, "更改密碼").click()
    page.screenshot(path=folder / "password-settings.png")
    for match in (False, True):
        assert page.locator("#fields input[type=password]").count() == 3
        assert page.locator("#fields input").evaluate_all("els=>els.every(el=>!el.value)")
        page.locator("#owner-password").fill("test-owner-password")
        page.locator("#new-secret").fill("test-changed-owner")
        page.locator("#repeat-secret").fill("test-changed-owner" if match else "different")
        button(page, "確認更改").click()
        if not match:
            page.get_by_text("兩次輸入的新密碼不同").wait_for()
    login("owner", "test-changed-owner")
    assert page.locator(".sound-box output").all_text_contents() == ["20%", "40%"]
    assert not errors, errors
    ctx.close()
    print(
        "PASS password confirmation, session revocation, role controls, local WAV preview and persistence"
    )


def peak(browser, url, folder):
    """Load through two signed-in browser sessions, watching the real SSE screens."""
    import json

    errors = []

    def post(page, route, **payload):
        r = page.request.post(url + "/api/" + route, data=payload, headers={"Origin": url})
        assert r.ok, (route, r.status, r.json().get("error"))
        return r.json()

    def session(role):
        page = browser.new_page(
            ignore_https_errors=True, has_touch=True, viewport={"width": 1024, "height": 768}
        )
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        page.set_default_timeout(12000)
        post(page, "login", username=role, password="test-" + role + "-password")
        page.goto(url)
        page.locator("#tools .live").wait_for()
        return page

    c, k = session("owner"), session("worker")
    sid = uid()

    def command():
        return {"shift_id": sid, "command_id": uid()}

    def snapshot():
        return c.request.get(url + "/api/state").json()

    try:
        post(c, "menu", **json.loads(menu()))
        post(c, "shifts/open", **command(), counts={"100000": 4, "10000": 1, "5000": 1, "1000": 3})
        addon = {"addon_id": uid(), "version_id": uid()}
        post(c, "addons", **addon, name="加大腸", unit_price_minor=2500, active=True)
        foods = snapshot()["menu"]
        bowl = next(m for m in foods if m["price_minor"] == 6500)
        tea = next(m for m in foods if m["route"] == "cashier_drink")

        def line(m, **changes):
            return {"sku_id": m["sku_id"], "catalog_version_id": m["catalog_version_id"], **changes}

        food, drink = line(bowl), line(tea)
        custom = line(bowl, sauces={bowl["sauces"][0]["id"]: "less"})
        extra = line(bowl, addons=[dict(addon, count=1)])
        batches = (
            [([food], 65)] * 5
            + [([food, drink], 85)] * 5
            + [([drink], 20)] * 2
            + [([food, custom], 130)] * 3
            + [([extra], 90)] * 2
            + [([extra, drink], 110), ([food], 65)]
        )
        button(c, "報表").tap()
        c.locator(".report-numbers").filter(has_text="營業中").wait_for()
        assert not button(k, "報表").count()
        for lines, due in batches:
            payload = dict(
                command(),
                order_id=uid(),
                lines=lines,
                expected_minor=due * 100,
                method="cash",
                tendered_minor=20000,
            )
            post(c, "payments", **payload)
            if len(lines) == 2:
                post(c, "payments", **payload)
        k.locator(".ticket").nth(16).wait_for()
        assert k.locator(".ticket").count() == 17
        c.locator(".metrics").filter(has_text="19 / 19 筆").wait_for()
        rows = snapshot()["orders"]
        assert [r["number"] for r in rows] == [f"{n:03}" for n in range(1, 20)]
        assert "辣醬少量" in k.locator(".ticket").nth(12).inner_text()
        k.screenshot(path=folder / "peak.png")
        for n, r in enumerate(rows, 1):
            oid = r["id"]
            rev = r["revision"]

            def ref(rev, oid=oid):
                return dict(command(), order_id=oid, revision=rev)

            if n >= 18:
                item = r["lines"][0]
                refund = post(
                    c,
                    "refunds/approve",
                    **ref(rev),
                    item_ids=[item["id"]],
                    amount_minor=item["due_minor"],
                    reason="測試取消",
                    password="test-owner-password",
                )
                post(c, "refunds/deliver", **command(), order_id=oid, refund_id=refund["refund_id"])
                rev += 2
                if n == 19:
                    continue
            steps = [(k, "complete", "kitchen"), (c, "complete_drinks", "cashier_drink")]
            if n % 2:
                steps.reverse()
            for page, action, route in steps:
                count = sum(i["route"] == route for i in r["lines"][1 if n == 18 else 0 :])
                if count:
                    post(page, "progress", **ref(rev), action=action)
                    rev += count
            post(c, "handover", **ref(rev))
        k.locator(".ticket").first.wait_for(state="hidden")
        original = snapshot()["orders"][0]
        post(
            c,
            "remake",
            **command(),
            order_id=original["id"],
            revision=original["revision"],
            item_ids=[original["lines"][0]["id"]],
            reason="漏做",
        )
        k.locator(".ticket").filter(has_text="第 1 次補做").wait_for()
        button(k, "接單").tap()
        button(k, "開始製作").tap()
        button(k, "全部完成").tap()
        c.locator('[data-fold="remakes"]').filter(has_text="免費補做 1 次").wait_for()
        button(c, "可出餐 1").tap()
        button(c, "確認出餐").tap()
        button(c, "確認出餐").wait_for(state="hidden")
        button(c, "報表").tap()
        c.locator(".metrics").filter(has_text="18 / 19 筆").wait_for()
        daily = c.request.get(url + "/api/reports/daily").json()
        t = daily["totals"]
        assert t["valid"] == 18 and t["sales"] == 19 and t["cancelled_items"] == 2
        assert t["quantity"] == 26 and t["remade_items"] == 1
        assert t["addon_amount"] == 5000 and t["refund"] == 15500
        assert t["received"] == sum(due * 100 for _, due in batches)
        assert t["revenue"] == t["cash"] == t["received"] - 15500 == t["product_amount"] + 5000
        for key in ("refunds", "remakes", "extras"):
            c.locator(f'[data-fold="{key}"] summary').tap()
        c.screenshot(path=folder / "live-report.png", full_page=True)
        button(c, "關帳").tap()
        button(c, "開始盤點").tap()
        for value, count in [(500, 5), (100, 16), (50, 21), (10, 41), (5, 20)]:
            c.locator(f'[name="{value}"]').fill(str(count))
        button(c, "確認送出").tap()
        c.get_by_text("現金溢收 $100", exact=True).wait_for()
        button(c, "查核並核准差額").tap()
        c.locator("input[name=reason]").fill("合成盤點")
        enter_password(c, "test-owner-password")
        button(c, "核准差額").tap()
        button(c, "例外關帳").tap()
        for value, count in [(500, 4), (100, 15), (50, 20), (10, 40), (5, 20)]:
            c.locator(f'[name="{value}"]').fill(str(count))
            assert (
                c.locator(f'[data-subtotal="{value}"]').inner_text()
                == f"小計 ${value if value != 5 else 0}"
            )
        assert "取出 4 張／枚 · 總應取出金額 $660" in c.locator("#subtotal").inner_text()
        c.locator("dialog h2").click()
        c.screenshot(path=folder / "withdraw-660.png", full_page=True)
        enter_password(c, "test-owner-password")
        button(c, "確認例外關帳").tap()
        button(c, "輸入開班現金").wait_for()
        print("PASS denomination subtotals, 4 pieces / $660 withdrawn and exception close")
        button(c, "輸入開班現金").click()
        for unit, count in [(500, 4), (100, 15), (50, 20), (10, 40), (5, 20)]:
            assert c.locator(f'[name="{unit}"]').input_value() == str(count)
        assert "開班合計 $5,000" in c.locator("#subtotal").inner_text()
        c.screenshot(path=folder / "handoff.png", full_page=True)
        c.locator("#handoff-confirm").check()
        button(c, "確認送出").click()
        c.locator(".product").first.wait_for()
        assert "opening" not in c.context.request.get(url + "/api/state").json()
        print("PASS exception close carries $5,000 into next shift, hidden after opening")
        cross_shift_scenario(c, k, folder)
        assert not errors, errors
        print(
            "PASS 19 orders, 1 remake, retries, mixed stations, partial & full refund, live owner report"
        )
    finally:
        c.context.close()
        k.context.close()


def cross_shift_scenario(c, k, folder):
    button(c, "出餐進度").tap()
    for page in (c, k):
        button(page, "出餐記錄").tap()
        page.locator("#record-query").fill("016")
        page.locator(".record").filter(has_text="加大腸").wait_for()
    assert not k.locator(".record button").count()
    c.context.set_offline(True)
    c.get_by_text("目前離線，顯示上次查詢結果", exact=False).wait_for()
    assert not button(c, "跨班退款").count()
    c.context.set_offline(False)
    button(c, "跨班退款").tap()
    assert "加大腸" in c.locator("dialog").inner_text()
    c.locator('input[name="items"]').check()
    button(c, "退款試算").tap()
    c.get_by_text("核准退現 $90", exact=True).wait_for()
    assert "第 1 班 #016" in c.locator("dialog").inner_text()
    c.locator("input[name=reason]").fill("前班多收一份")
    c.screenshot(path=folder / "cross-approve.png")
    enter_password(c, "test-owner-password")
    button(c, "店主核准").tap()
    c.locator(".cross-pending").wait_for()
    k.locator(".record").filter(has_text="跨班退款 $90").wait_for()
    assert "前班多收一份" not in k.locator("main").inner_text()
    assert not k.locator("[data-action=deliver-cross]").count()
    c.reload()
    button(c, "關帳").tap()
    c.locator(".cross-pending").wait_for()
    assert not button(c, "開始盤點").count()
    assert "加大腸" in c.locator(".cross-pending").inner_text()
    c.screenshot(path=folder / "cross-pending.png")
    button(c, "確認退現 $90").tap()
    button(c, "已交付現金").tap()
    button(c, "開始盤點").wait_for()
    button(c, "出餐進度").tap()
    button(c, "出餐記錄").tap()
    c.locator("#record-query").fill("016")
    c.locator(".record").filter(has_text="原班金額不變").wait_for()
    assert not button(c, "跨班退款").count()
    c.locator("#record-shift").select_option(index=2)
    assert "營業淨額 −$90" in c.locator(".record-summary").inner_text()
    button(c, "報表").tap()
    c.locator("#report-shift").select_option(index=2)
    c.locator(".report-numbers").filter(has_text="跨班退款 $90").wait_for()
    assert "商品與營收合計不符" not in c.locator("main").inner_text()
    c.locator('[data-fold="refunds"] summary').tap()
    c.locator(".count-audit").filter(has_text="第 1 班 #016").wait_for()
    c.evaluate("window.scrollTo(0,0)")
    c.screenshot(path=folder / "cross-report.png", full_page=True)
    button(c, "關帳").tap()
    button(c, "開始盤點").tap()
    for value, count in [(1000, 4), (100, 9), (10, 1)]:
        c.locator(f'[name="{value}"]').fill(str(count))
    button(c, "確認送出").tap()
    button(c, "正常關帳").tap()
    button(c, "確認關帳").tap()
    button(c, "輸入開班現金").wait_for()
    print("PASS cross-shift refund $90 including addon, reconnect, pending guard, $4910 close")


def main(run=scenario, wrap=lambda app: app, *, factory=create_app):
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
            wrap(factory(db, url)),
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
    main(transfer_and_exchange)
    main(sort_menu)
    main(peak)
    main(preferences)
    main()

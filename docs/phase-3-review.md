# Phase 3 審查交付 · 沛鼎 POS v2 0.3.0

基準為 `2221296`。本次停在 Phase 3，限隔離 TEST 驗證。未接觸正式 ERP、真實門市資料或 Windows 維運設定。

## 驗收摘要

| 項目 | 實測結果 | 完整輸出 |
| --- | --- | --- |
| Python 與 ERP 契約 | 47 項全數通過，警告視為錯誤，無跳過 | [逐項 pytest 紀錄](phase-3/pytest.txt) |
| HTTPS 瀏覽器 | 雙視窗收銀／廚房回歸、離線與連續班次兩支程式均成功退出 | [瀏覽器紀錄](phase-3/browser.txt) |
| 來源與格式 | 13 份契約及 9 份唯讀參考 SHA-256 一致，Ruff 與 5 份 JS 語法通過 | [檢查紀錄](phase-3/checks.txt) |

瀏覽器驗收另計，未併入 47 項。實測環境為 macOS、Python 3.14.6、SQLite 3.53.3、Playwright 無頭 Chromium、1100 × 800 視窗。只在本機隨機埠使用暫存自簽憑證。測試程序關閉後停止伺服器並釋放暫存資料。

## 從同一台收銀端跑完三班

[瀏覽器整合程式](../tests/browser_phase3.py) 在暫存目錄以合成 ERP 主檔呼叫 `export_menu()`，由「菜單 → 匯入 ERP 菜單」選檔套用 `peiding-menu.v1`，取得實際下載的 `peiding-menu-receipt.v1` JSON，交回原 ERP `menu_receipt()`。三班共用同一個 POS 資料庫與瀏覽器設定檔。每班開班現金 1,000 元。

| 班次 | 實際操作與金額（元） | ERP 原始程式的結果 |
| --- | --- | --- |
| 1 | 恢復並取消 65 元草稿，另收現金 65，實點 1,065，正常關帳 | `inspect_package` 通過，`normalize_order` 為 6,500 分 |
| 2 | 斷網收現金 65、85，斷網重載，復線自動補傳。初點 1,000，差額 −150。覆點 1,150，差額 0，正常關帳 | 封包通過，兩筆依序為 6,500、8,500 分。兩次 `cash_counted` 保留，覆點指向初點 |
| 3 | 收現金 65，實點 315，短少 750。店主填寫原因、輸入密碼核准，再以密碼確認例外關帳 | 封包通過，狀態 `exception`，差額 −75,000 分。原 ERP 按規則拒絕以 `normalize_order` 當正常交易入帳 |
| 4 | 前三班合計 4 筆、淨收 280。成功再開班，接著測試待查與更新 | 第 4 班沒有關帳，無第 4 份 ZIP |

每次透過「匯出本班 ERP 關帳檔（ZIP）」取得 `peiding-pos-erp/1.0` 實檔，檢查 `coverage.complete=true`、`unresolved_ids=[]`。既有 Round-Trip 測試持續覆蓋 8 檔、純整數、事件、金額、規格與菜單版本、雜湊、CSV、舊 POS 驗證器、TEST 轉接器預覽與提交。資料交換與正常入帳分開驗證，未替例外關帳改寫狀態。

## 離線、人工核對與斷線恢復

- 收銀端先將草稿存入 IndexedDB。一班共用一份購物車，可在「關帳」查看明細、取消或回到點餐。不同分頁共用草稿版本，舊確認視窗不能支付已被改動的草稿。
- 確認收款時用同一筆 IndexedDB 交易加入 `outbox` 並移除草稿，交易完成才清空畫面。保存原命令、班次、訂單編號、收款時間、品項、規格、版本、基價、加料、應收及實收。Phase 2 的 `pos.pending.*` 先移轉成功才移除舊值，保留原請求內容。
- Web Locks 序列化同來源的收銀寫入，傳送鎖獨立。連線恢復、狀態更新和 4.5 秒備援輪詢會喚起補傳。依本機流水號重送，暫時連線錯誤保留原單。主機用 `command_id` 和原請求雜湊判別重送。回覆須符合訂單、收款狀態、班次、款項方向、金額及找零或轉帳末碼才消帳。
- 「同步清單」列出單號、時間、金額和處理原因。`MENU_CHANGED`、`SOLD_OUT` 需先核對供餐與款項，可輸入店主密碼及原因，按原版本補登。主機由已生效的歷史菜單與加料重新計價，記錄核准人、原因與原時間。`IDEMPOTENCY_CONFLICT` 或回覆不符只提供原單下載和原樣重送。若持續衝突，保留資料交由維護人員核對，關帳仍受阻擋，沒有強制刪單入口。
- 初點、覆點、關帳送出前在鎖內再次檢查草稿、舊版待核對紀錄與 IndexedDB `count()`。含待查在內的非零值直接阻擋，無法讀取也阻擋。只有實測為零才送 `pending=0`。主機仍檢查隔離紀錄、出餐、退款和銀行核對。廚房連線狀態不參與關帳。
- 測試包含主機已提交但回覆遺失、命令送出前中斷、錯誤回覆單號、兩個分頁競爭、盤點及關帳表單開啟後拔除 IndexedDB 存取。售完使用真實 API，瀏覽器對改價和編號衝突注入指定錯誤碼以檢查隔離與重載。另以 pytest 對真實 API 改版菜單、變更同編號請求內容，核對密碼、價格、事件、重送及 ERP 匯出。

## 更新與資料交換

`/sw.js` 使用靜態檔案內容指紋。白名單限定同來源 8 個外殼網址，所有 `/api/*` 直接走網路，服務回應設定 `no-store`。瀏覽器啟動及每分鐘、復線或回到前景檢查更新。出現「有新版可用，請重新載入」後，先完成表單、草稿與待傳單，再按一次重新載入。新 worker 接手後清除舊版外殼，保留 IndexedDB。測試在記憶體切換 worker 指紋，實際檢查 waiting、阻擋、接手、重載、快取內容與離線 API 失敗。

| 店主 API | 功能 |
| --- | --- |
| `POST /api/menu` | 匯入菜單原始 JSON，回傳可下載的套用回執 |
| `POST /api/payments` | 接受原命令和選填的 UTC `captured_at`，相容舊命令 |
| `POST /api/payments/review` | 以 `original`、`password`、`reason` 核准補登，沿用原交易識別 |
| `GET /api/shifts/{shift_id}/export` | 僅已關帳可下載。首次保存原 ZIP、批號及 SHA-256。並發、重啟、跨班再下載保持一致 |
| `GET /api/reports` | 已關帳班次的銷售筆數、營收、現金淨收、轉帳、退現、差額、回條狀態。介面按營業日加總 |
| `POST /api/receipts` | 匯入簽章回條，核對 Ed25519、公鑰與 ERP 識別、來源、批次、manifest、事件集合、筆數及序號，重複匯入去重 |

使用「報表 → 匯入 ERP 簽章回條」前，啟動 `serve` 時可附加 `--erp-trust /path/to/test-public.json`。檔案提供 `public_key_base64`（32 位元組 Ed25519 原始公鑰的 Base64）、`key_id` 與 `instance_id`，取自可信任的隔離 TEST 轉接器。未設定時拒收，簽章回條驗證與菜單套用回執互相獨立。測試用臨時金鑰及舊轉接器實際產生回條，透過 API 驗證正常、竄改、批次不符、無公鑰及重複匯入。

## 截圖

| 操作 | 畫面 |
| --- | --- |
| 基本操作 | [菜單上傳](phase-3/menu.png) · [收銀](phase-3/cashier.png) · [廚房](phase-3/kitchen.png) |
| 網路與核對 | [離線兩筆](phase-3/offline.png) · [售完待查](phase-3/review.png) · [改價與編號衝突](phase-3/conflict.png) |
| 盤點 | [初點差額](phase-3/blind-count.png) · [覆點平帳](phase-3/recount.png) · [例外核准後](phase-3/exception.png) |
| 關帳後 | [下載入口](phase-3/export.png) · [三班日報](phase-3/reports.png) |
| 安全更新 | [待查阻擋](phase-3/update-blocked.png) · [同步完成可更新](phase-3/update.png) |

## 檔案與複驗

- `pos_v2/static/` 新增 `outbox.js`、`sw.js`、`updates.js`，調整 `app.js`、`views.js`、`index.html`、`style.css`。
- `pos_v2/` 新增 `archive.py`，調整 `__main__.py`、`api.py`、`auth.py`、`catalog.py`、`orders.py`、`realtime.py`、`routes.py`、`shifts.py`。沿用 Phase 2 TEST schema 版本 3，在啟動時增加匯出及回條表，保留原事件。
- `tests/` 新增 `browser_phase3.py`，調整 `browser_smoke.py`、`conftest.py`、`test_online.py`。版本、操作與證據見 `pyproject.toml`、`README.md`、`docs/phase-3-review.md`、`docs/phase-3/`。

先按 [README](../README.md) 安裝測試依賴與 Chromium。保留上層 ERP 與舊 POS 相對路徑，從本 repo 根目錄執行。測試在暫存目錄載入原始模組並停寫 bytecode。

```sh
.venv/bin/python -B -m pytest -vv -W error --tb=short
.venv/bin/ruff check
.venv/bin/ruff format --check pos_v2 tests
for file in pos_v2/static/*.js; do node --check "$file" || exit 1; done
shasum -a 256 -c tests/reference.sha256
shasum -a 256 -c tests/upstream.sha256
export SMOKE_SCREENSHOTS="$(mktemp -d)"
PYTHONPATH=. .venv/bin/python -B tests/browser_smoke.py
PYTHONPATH=. .venv/bin/python -B tests/browser_phase3.py
```

## 使用界線

本版依門市配置使用一台固定收銀平板與一台廚房平板。IndexedDB 和分頁鎖限相同 HTTPS 來源及同一瀏覽器設定檔。主機無法從其他裝置讀取斷線平板的未傳筆數。班中不要更換收銀設定檔、用無痕模式、清除網站資料或從另一台裝置關帳。使用支援 IndexedDB、Web Locks 和 Service Worker 的瀏覽器。

需先連線登入及開班，離線重載限原分頁、登入未到期、未盤點且外殼已快取。離線只收現金，請口頭通知廚房，復線後核對補傳和出餐。新登入、轉帳、盤點、關帳及匯出需要主機連線。尚未實測 Android 實機、Wi-Fi 硬體故障、瀏覽器儲存空間遭系統清除、Windows 或 Caddy 部署。Phase 4 尚未開始。

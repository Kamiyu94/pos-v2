# Phase 2 審查交付

本版為隔離 TEST，已完成兩項 Reviewer 修正和收銀、廚房線上流程。完整測試使用 macOS、Python 3.14.6 與 SQLite 3.53.3。執行及操作說明見 [README](../README.md)。

## 驗收證據

`.venv/bin/python -B -m pytest -q -W error` 共 **43 項通過，0 失敗，0 略過**，耗時 36.68 秒。另有一項獨立的 [HTTPS 雙瀏覽器測試](../tests/browser_smoke.py) 通過。

| 測試檔 | 項數 | 重點 |
| --- | ---: | --- |
| [test_ledger.py](../tests/test_ledger.py) | 12 | 新增 UNIQUE 索引檢查及撞號回滾，保留原帳本與併發保護 |
| [test_roundtrip.py](../tests/test_roundtrip.py) | 9 | ERP 真實模組與合成資料庫、初點有差額後覆點正常、覆點撤銷前次核准效力 |
| [test_exchange.py](../tests/test_exchange.py) | 9 | 原契約、八檔位元組、TEST 轉接器、回條及未知同步狀態 |
| [test_auth.py](../tests/test_auth.py) | 4 | 登入、密碼、Cookie、撤銷與敏感操作 |
| [test_online.py](../tests/test_online.py) | 9 | Caddy 標頭兩種啟動方式、SSE 斷線補拉、離線代出餐、部分及全額退款、轉帳、售完與補做、覆點、飲品分工 |

### Reviewer 修正

修正提交為 `bb307b4`，當時 34 項回歸全部通過，再開始 Phase 2。

- 同一實體依已提交事件與本次命令已產生事件的最大版本遞增。SQLite 對 `(entity_id, entity_revision)` 設唯一索引，另攔截 REPLACE。雙品項案例的下單、付款、兩品項完成與出餐依序為 1 至 5。開班、初點、覆點、結班與關帳亦為 1 至 5。
- 初點不可改寫。覆點追加 `cash_counted`，其 `previous_count_id` 連回初點。相同命令重送取回原結果，第二個覆點命令回傳 `RECOUNT_LIMIT`。核准及關帳均綁定最新盤點 ID，差額相同也要重新核准。
- 合成原單 150 元，初點 100 元，覆點 150 元後正常關帳。原 ERP 的 `inspect_package()`、`normalize_order()` 及舊 POS TEST 轉接器均通過。保留短少 750 元的例外關帳測試。

### 雙端驗證

兩個獨立 Chromium 工作階段使用本機暫存 HTTPS。從登入、匯入菜單、開班開始，測試醬料、備註、接單、製作、可出餐通知、收銀代完成、銀行核對、覆點、關帳、再開班及退款。廚房斷線期間由收銀端完成第二筆，恢復連線後不手動重整就能看到該單。測試另模擬兩種收款中斷。

- 主機已提交但瀏覽器沒收到回應，收銀端以原訂單核對，未重複收款。
- 請求未送達主機，收銀端保留原命令與訂單 ID，使用者確認後重送。訂單只記一次，後續可全額取消並確認退現。

![合成資料收銀畫面](phase-2/cashier.png)
![合成資料廚房畫面](phase-2/kitchen.png)

## 主要檔案與介面

| 路徑 | 本次變動 |
| --- | --- |
| `pos_v2/schema.sql`、`db.py` | 版本唯一索引、轉帳核對紀錄、加料版本、售完狀態及成交當下醬料名稱。新 TEST DB 版本 3 |
| `pos_v2/shifts.py` | 原子命令、現金及轉帳、初點與覆點、差額核准、關帳前檢查及 ERP 快照 |
| `pos_v2/orders.py` | 依事件還原訂單、客製、製作狀態、補做、部分或全額取消、核准及退現 |
| `pos_v2/api.py`、`routes.py`、`__main__.py` | HTTPS 主機與同源限制、角色權限、型別檢查、API、靜態頁面及本機反代 |
| `pos_v2/realtime.py` | 由同一交易讀取狀態與游標，過濾廚房不可見欄位，SSE 每次連入先發當前游標 |
| `pos_v2/static/` | index.html、app.js、views.js、style.css、bowl.svg。中文操作、提示音、SSE 重連、輪詢及核對收款結果 |
| `tests/conftest.py`、`tests/test_*.py`、`tests/browser_smoke.py` | 暫存 ERP、HTTP 與畫面測試。舊 POS 和 ERP 原始檔均唯讀 |
| `docs/phase-2/` | 兩張測試截圖與可供新 TEST 庫匯入的 demo-menu.json |

所有路徑以 `/api` 為前綴。登入、登出、身分與帳號介面見 README。實際請求範例在 [test_online.py](../tests/test_online.py)。

| 方式與路徑 | 權限與用途 |
| --- | --- |
| GET /state、/events | 已登入。SSE 僅傳游標，收到變更後以 /state 重取權限範圍內的完整本班資料 |
| POST /menu、/addons | 店主匯入原 ERP JSON 並取得回執，或維護有版本的付費加料 |
| POST /availability | 雙端設定售完或恢復供應，主機於收款時再次檢查 |
| POST /payments、/payments/check | 店主收款與轉帳逐筆核對。轉帳要先確認已入帳並提供 4 或 5 碼，保留前導零 |
| POST /progress | 接單、製作、逐項或全部完成。廚房不能完成收銀飲品。店主可代完成 |
| POST /handover、/remake | 店主出餐或補做。補做保留原帳，須再次完成及出餐 |
| POST /refunds/quote、/refunds/approve、/refunds/deliver | 店主試算、輸入密碼核准並保留應退款、實際交付後確認退現。原轉帳單也採現金退款 |
| POST /shifts/open、/shifts/count、/shifts/recount、/shifts/approve、/shifts/close | 店主開班、初點、覆點、差額核准與關帳。未核對銀行、未出餐、待退現、未知同步、非零待傳或隔離紀錄均阻擋 |

## 限制與後續審查界線

- 只使用全新 TEST 資料庫。舊版資料庫未遷移，未寫入真實 ERP 或門市資料。原系統契約、驗證器和上層參考檔 SHA-256 核對通過。
- Uvicorn 固定綁定 127.0.0.1 並僅信任該 IP 的代理標頭。測試用 Uvicorn 的 ProxyHeadersMiddleware 驗證本機與非本機來源，瀏覽器則直接經測試 TLS。沒有在 Windows、實體 Caddy 或 Android 平板上驗收。提示音使用 Web Audio，須在裝置允許音訊後試音，未測店內實際音量。
- 每個角色對應一個邏輯工作站，無歷史瀏覽器登記或心跳門檻。伺服器每 400 毫秒檢查游標，瀏覽器另每 4.5 秒補拉。未進行整日壓力測試。
- 目前為連線收款。localStorage 只保留待核對的單次線上收款請求，未接 IndexedDB 離線收款佇列。盤點 API 使用明確的 pending 回報，缺漏、未知或非零不能關帳。購物車還在分頁記憶體，未提供跨分頁草稿管理。
- 加料以 POS 本地版本計價，保留原 ERP 對含加料、退款、異常關帳等訂單的人工核對要求。銀行入帳由人員觀察及核對，沒有連接銀行。完整報表、回條永久保存、Windows 維運、SW 更新及離線驗收仍屬後續階段。

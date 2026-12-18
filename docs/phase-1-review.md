# Phase 1 審查說明

**驗證結果為 31 項通過、0 項失敗、0 項略過。** 執行 `.venv/bin/python -B -m pytest -q -W error` 耗時 22.25 秒。重跑命令與參考目錄見 [README](../README.md)。這次驗證僅使用合成資料。

## 建議先看兩個案例

[test_erp_roundtrip](../tests/test_roundtrip.py) 直接使用上層的 `peiding.service.ERP`、`peiding.menu` 和 `peiding.pos_package`，透過 ERP 自身的 migration 建立暫存資料庫。測試由 ERP 建立原料、醬料及三個規格，執行 `export_menu()`，再由 POS 驗證並保存菜單，將回執送回 `menu_receipt()`。ERP 顯示同步完成後才使用該規格點餐。POS 以 1,000 元開班，收取 100 元，找零 35 元，廚房確認完成，再由店主交餐。

| 關帳情境 | 正常 | 例外 |
| --- | --- | --- |
| 帳面、實點、差額（元） | 1,065、1,065、0 | 1,065、315、−750 |
| 操作 | 實點後指定留存 | 實點後填理由，店主密碼核准差額，另以密碼確認例外關帳 |
| manifest.closure_status 和 closure_refs 狀態 | normal | exception |
| 上層 ERP inspect_package | 通過 | 通過 |
| 上層 ERP normalize_order | 通過，金額 6,500 分及來源規格、版本一致 | 依 ERP 規則拒絕正常單轉換 |
| 舊 POS TEST ERP 轉接器 | 預覽、提交、Ed25519 驗簽通過 | 預覽、提交、Ed25519 驗簽通過 |

例外單保留原始面額、實點、差額、理由與核准者。現金事件合計仍為 +6,500 分，沒有另記一筆自動調帳。上層 ERP 的訂單轉換與隔離 TEST 轉接器的驗簽是兩項獨立驗證。驗簽通過不代表正式 ERP 入帳。

## 程式與檔案清單

| 路徑 | 責任 |
| --- | --- |
| `pos_v2/__init__.py`、`__main__.py`、`api.py`、`auth.py` | 啟動、TEST 初始化、FastAPI、PBKDF2-SHA256、伺服器端 session、店主二次確認 |
| `pos_v2/db.py`、`schema.sql`、`ledger.py` | 資料庫識別、WAL、同步 FULL、BEGIN IMMEDIATE、命令重送、連續事件序號、不可改寫或刪除事件 |
| `pos_v2/catalog.py` | peiding-menu.v1 內容雜湊、來源及版本檢查、規格及製作用量、套用回執 |
| `pos_v2/shifts.py` | TEST 現金單與關帳閉環。從 DB 重建原單快照並保存關帳當下的收銀同步狀態 |
| `pos_v2/exporter.py` | 沿用原 build_package 欄位與序列化，改由新帳本提供序號範圍。禁止截斷同一命令、缺少關帳快照或同步狀態不明的關帳匯出 |
| `pos_v2/contracts.py`、`exchange.py` | 舊版原檔，處理嚴格 JSON、schema、封包與回條驗證 |
| `pos_v2/test_erp/` | 隔離測試用 erp_adapter.py、posting.py、domain.py、pricing.py 及套件入口。只調整匯入位置，服務沒有載入此套件 |
| `docs/pos/v1.3/contracts/` | csv-layouts、openapi 和 command、data、event、manifest、promotion、receipt、response 七份 schema，逐位元組保存 |
| `pos_v2/command-1.1.schema.json`、`event-1.1.schema.json` | 執行時與原版相同，這兩份定義優先。event-1.1 的 $id 仍是 urn:peiding:pos:event:1.0 |
| `tests/conftest.py`、`tests/fixtures/` | 隔離目錄、原模組載入、四份舊 POS 合成範例 |
| `tests/reference.sha256`、`tests/upstream.sha256` | 本版保留檔及外部參考檔指紋。在 repo 根目錄執行 `shasum -a 256 -c tests/reference.sha256` 與 `shasum -a 256 -c tests/upstream.sha256` 可複核 |
| `pyproject.toml`、`requirements-dev.lock`、`.gitignore`、`.gitattributes` | 執行與驗收依賴、靜態檢查、資料檔排除及契約換行保護 |

## 測試索引

| 測試檔 | 項數 | 範圍 |
| --- | ---: | --- |
| [test_auth.py](../tests/test_auth.py) | 4 | 未登入、跨來源、Cookie 屬性、密碼雜湊、錯誤回應遮蔽、速率限制、登出、到期、改密碼及五種店主確認 |
| [test_ledger.py](../tests/test_ledger.py) | 11 | 異種 DB、交易回滾、重送衝突、6 執行緒競爭、事件與命令禁止 UPDATE／DELETE／REPLACE、拒絕非法金額及來源 |
| [test_exchange.py](../tests/test_exchange.py) | 9 | 原檔比對、所有 schema、收現及銀行轉帳後退款樣本、四種 CSV 欄位／BOM／筆數、篡改、序號中斷、缺少同步證據、TEST ERP 原版與移植版 |
| [test_roundtrip.py](../tests/test_roundtrip.py) | 7 | 兩個關帳閉環、菜單與回執、拒絕錯誤來源與過期版本、精度、空價、同商品不同 SKU、相鄰班次序號 |

以原版 `exchange.validate_package()` 直接驗證新版 ZIP。指定相同建立時間與批次 ID，將舊版 `exporter.build_package()` 和新版解開後的 8 個檔案逐位元組比對，另檢查 ZIP_STORED。ZIP 外層時間戳記不納入內容比較。SHA-256 核對、pip check、Ruff check 與 format --check 均通過。Ruff 排除沿用的舊契約、交換驗證器及 TEST 轉接器。

## 審查界線與待辦

- `variant.id` 直接作為 sku_id，`product.version_id` 作為 catalog_version_id。價格字串 65 和 65.00 均轉成 6,500 分，null 保留未定價且禁止販售。ERP 可輸出 65.25，POS 能保存 6,525 分，但原 POS 明細 base_minor 要求整百倍數，因此收款前拒絕該規格。未確認的酌量醬料保留未知。
- 收銀同步筆數由測試呼叫者明確提供。未知、非零或主機有隔離紀錄都會阻擋盤點與關帳。廚房沒有現金權限或同步回報義務。尚未接 Android IndexedDB、斷線重送、SSE 或實機。
- 本次只實作閉環需要的內部現金操作。銀行與退款是契約資料測試，尚未提供日常操作介面。原 ERP 會排除退款、改單、贈品、加料等需核對耗用的單據。沒有將異常訂單改標正常。
- 尚無正式 ERP 寫入、回條永久入帳流程、前端、Windows 服務、備份、Caddy 實機部署。不同班次的測試只驗證序號及快照，完整三班情境留待後續階段。本次完成後暫停等待 Reviewer。

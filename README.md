# 沛鼎麵線 POS v2

**[門市手冊與下載](https://kamiyu94.github.io/pos-v2/)** · [Emily 操作指南與實機測試手冊](https://kamiyu94.github.io/pos-v2/emily-pos-test-guide.html) · [維護人員安裝手冊](https://kamiyu94.github.io/pos-v2/pos-v2-install-guide.html)

**安裝與更新檔下載**：由維護人員透過私密 Google Drive 資料夾分享給指定人員，Emily 不需登入 GitHub。

- **首次安裝**請依安裝手冊備妥 Windows 維運工具、Caddy、可信的發行公鑰 `pos-test.pub`、已簽署的 `pos-test-版本號.zip` 與測試菜單。
- **從 0.4.1 升到 0.4.2** 只需下載 `pos-test-0.4.2.zip` 原檔，依下方步驟更新。原有 ERP 菜單會直接依分類顯示，不用重新匯入或替換 Windows 維運工具。
- **從 0.4.0 升到 0.4.1** 請先由維護人員依[升級步驟](docs/windows-test.md)備份並替換 Windows 維運工具中的 `runtime.py`，再使用桌面「更新 POS」選取簽署檔。已安裝的門市不用重跑初始化。
- **日後僅更新 POS 應用程式時**，從 Kris 分享的資料夾下載新版 `pos-test-版本號.zip` 原檔。不可使用 GitHub 原始碼 ZIP、審查 ZIP 或重新壓縮的檔案。
- 完成同步與關帳後，在 Windows 桌面按「沛鼎測試 - 更新 POS」並選取該 ZIP。成功後在兩台平板依提示重新載入。

## 測試環境

僅供隔離 TEST 驗證。請勿連接門市資料庫或用於實際收款。

**Windows TEST 安裝請從 [Phase 4 審查文件與實機清單](docs/phase-4-review.md) 及 [維護人員操作手冊](docs/windows-test.md) 開始。** 唯一的維運入口是 `windows/manage.py`。`Desktop.ps1` 只需由維護人員執行一次，建立四個中文捷徑。更新包僅含應用程式、契約及簽章，審查用原始碼 ZIP 不能直接拿來更新。

本版提供收銀、廚房兩套操作畫面，支援斷線現金收款、同步核對、關帳下載與每日報表。主機不會啟動 ERP。請先閱讀 [Phase 3 審查說明及測試報告](docs/phase-3-review.md)，線上操作基線見 [Phase 2](docs/phase-2-review.md)。

使用固定 HTTPS 網址及一台收銀平板的同一個一般瀏覽器設定檔。先連線登入、開班並完成外殼快取。離線期間只收現金，請口頭通知廚房。請保留原分頁，不要清除網站資料或改用其他裝置關帳。

**審查使用全新 TEST 資料庫（user_version 3）。** Phase 1 的舊版資料庫會被拒絕開啟。既有事件可能有重複版本號，本版沒有回寫歷史事件或自動轉檔。保留原資料庫，用另一個新路徑測試。

## 重跑驗收

使用 Python 3.12 以上、具備 JSON 與 STRICT 功能的 SQLite。驗收環境為 macOS、Python 3.14.6、SQLite 3.53.3。從這個目錄直接執行。

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements-dev.lock
.venv/bin/python -B -m pytest -q -W error
.venv/bin/ruff check
.venv/bin/ruff format --check pos_v2 tests windows
```

完整測試需要兩份唯讀參考來源，缺少時會失敗。審查壓縮檔不含這兩個外部專案。

- `../peiding/` 為現有 ERP 套件，包含其 `migrations/`。測試直接載入這份程式。
- `../output/pos-delivery-094-r2-winfix2-20261218/repo/source/` 為舊 POS。可用 pytest 的 `--legacy-source /path/to/source` 指定相同版本位置。

測試在 pytest 暫存目錄建立全新 ERP、TEST 轉接器和 POS 資料庫。匯入外部模組前會切換至暫存目錄並停寫 bytecode。原 POS 與 ERP 不在新版服務的執行依賴中。詳細檔案、驗證結果和限制見 [Phase 1 審查說明](docs/phase-1-review.md)。

## 本機 HTTPS 與操作入口

Windows 維運入口會同時啟動 Caddy 及收銀主機。共用的 [Caddyfile](windows/Caddyfile) 預設只綁定回環位址，維運程式會帶入安裝時指定的區網位址。主機只接受來自 `127.0.0.1` 的轉送標頭。

如需在開發機單獨測試後端，可另用下列命令與既有本機反代。開發命令不管理桌面服務，請勿同時啟動，也不要指向桌面安裝使用的帳本。

```sh
test_dir="$(mktemp -d)"
.venv/bin/python -m pos_v2 init-test "$test_dir/pos.sqlite3"
.venv/bin/python -m pos_v2 serve "$test_dir/pos.sqlite3" --origin https://127.0.0.1 --proxy-headers --forwarded-allow-ips=127.0.0.1
```

| 方法與路徑 | 用途 |
| --- | --- |
| GET /api/health | 檢查 TEST 資料庫識別與版本 |
| POST /api/login | 傳入 username、password，以 owner 或 worker 登入 |
| GET /api/me | 查詢登入身分 |
| POST /api/logout | 撤銷目前 session |
| GET /api/fulfillment | 收銀和廚房查看出餐記錄。可指定 `business_date=YYYY-MM-DD`，預設為台灣今天 |
| POST /api/remake | 店主傳入當班訂單、版本、命令 ID、所選 item_ids、原因 reason 及選填 detail。舊版未指定品項的請求會被拒絕，請重新載入新版介面 |
| POST /api/menu/visibility | 店主以密碼、menu_token 與 sku_ids 確認整批移除（hidden=true）或恢復（hidden=false） |
| POST /api/menu/clear | 僅限 TEST 店主。以目前的 cursor、待同步筆數 pending 和店主密碼確認，歸檔舊菜單與回執，清除售完標記後可更換菜單來源 |
| POST /api/accounts/{username}/password | 店主輸入 owner_password 與 new_password，成功後撤銷目標帳號所有 session |

寫入要求相同 HTTPS Origin。帳號密碼至少 8 字元，店主與出餐密碼分開設定。Cookie 使用 Secure、HttpOnly、SameSite=Strict，固定 12 小時到期。資料庫只保存 token 雜湊。登入、帳號操作、移除或恢復品項、清除測試菜單、退款核准、離線補登、差額核准與關帳共用每程序每分鐘 20 次的限制。店主密碼在敏感操作的同一交易內核對，沒有可重用的通行票證。

## 手動試用

1. 在兩個獨立瀏覽器設定檔中開啟同一 HTTPS 網址。一端以店主登入，另一端以廚房登入。使用同瀏覽器分頁會共用 session。
2. 店主從「菜單」匯入 [六項合成菜單](docs/phase-2/demo-menu.json)，再到「點餐」輸入開班現金。此檔只供空白測試庫使用，請勿把它的回執帶入真實 ERP。
3. 點選餐點，使用「客製」調整醬料、加料或備註。以現金收款或核實銀行入帳後確認。兩端可按「試音」確認瀏覽器音效。
4. 廚房接單、開始製作、完成。收銀端收到「可交餐」後確認交餐。若廚房平板離線，先確認餐點確實完成，再從收銀端「出餐進度」按「代完成全部」及「確認交餐」。
5. 轉帳需再逐筆核對。盤點前，店主可從「出餐進度」或「出餐記錄」為當班訂單選取退款品項、試算及核准。實際交付現金後才按「確認退現」。
6. 「關帳」會提示待處理項目。初點送出後才會顯示帳面金額。可明確覆點一次。有差額時須以店主密碼核准原因，再另行確認例外關帳。
7. 店主可在「同步清單」核對未同步單。關帳後按「匯出本班 ERP 關帳檔（ZIP）」。從「報表」可重下載歷史班次及匯入已設定公鑰的 TEST ERP 簽章回條。
8. 看見「有新版可用，請重新載入」時先完成草稿和待傳單，再按「重新載入」。

### 查出餐記錄和對帳

收銀從「出餐進度」（有餐點待交時顯示「可交餐」），廚房從「出餐看板」，點「出餐記錄」。預設列出今天全部班次，關帳後仍可查詢。跨午夜的班次請選開班當天。不同班可能有相同取餐號碼，核對時請一起看班次。

兩端都可看餐點、完成和交餐時間、補做、收款及退款金額。轉帳末碼與退款原因只供店主查看。上方合計依營業日和班次計算，搜尋和狀態篩選只影響下方清單。營業淨額扣掉已核准退款，現金淨收扣掉已交付的退款，不含開班零用金。對帳前請確認收銀平板已同步，離線待傳單尚未列入。

### 補做餐點

當班訂單可交餐或已交餐時，店主可在「出餐進度」或「出餐記錄」按「補做」。依原單序號、餐點規格與客製內容勾選一份或多份，選「漏做」、「製作錯誤」、「餐點打翻」或「其他」，再按「確認補做」。每批選一個原因，「其他」須補充說明。

例如同單兩碗麵線，只有第 1 碗誤加烏醋，就勾第 1 碗並選「製作錯誤」。廚房只會收到要補做的廚房餐點，保留原本的醬料、加料與備註。飲品仍由收銀製作。補做不另收費，完成後要再確認交餐。

兩端可在「出餐記錄」選「有補做」，查看每次補做的品項、原因、說明與時間。若有不同原因，請依實際情況補充說明。待退現、已取消的品項或已盤點的班次不能補做。

### 點餐分類

在 ERP 新增商品時，上架前選好「商品分類」，大小碗等規格共用同一個分類。新增、改名、調整順序或停用分類後，請重新從 ERP 匯出菜單並在 POS 匯入。POS 依 ERP 的名稱及順序顯示有可販售規格的啟用分類，無須再設定一次。

每次進入「點餐」、「菜單與售完」或「管理菜單」，所有分類都會自動展開。點一下分類標題即可收合或再展開，加點或同步時會保留目前的展開狀態。點餐頁顯示商品數，點選規格與價格即可加一份。「菜單與售完」及「管理菜單」顯示規格數。收合後仍保留已點餐點和已勾選規格，「全選」也會選取收合中的規格。

### 移除或恢復菜單品項

店主進入「菜單 → 管理菜單」，勾選一個或多個規格，按「移除選取項目」，核對清單後輸入一次店主密碼。要重新販售，從「已移除」勾選後按「恢復選取項目」。暫時缺貨請用「設為售完」。

同一 ERP 來源再次匯入時，移除狀態跟著相同的規格 ID 保留。恢復時使用最新生效的售價，售完標記仍會保留。已收款訂單照常出餐，若離線單遇到品項已移除，請到「同步清單」核對。

### 從範例換成自己的 ERP 菜單

先備妥 ERP 匯出的 `peiding-menu.v1` JSON。使用原收銀平板完成同步、處理草稿與待查單並關帳。店主在「菜單 → 進階設定」按「清除測試菜單」，輸入店主密碼並按「確認清除」，再按「匯入 ERP 菜單」選取新檔。新來源可以從第 1 版開始。若新檔無法匯入，可重新選取原範例檔。**同一來源更新菜單只需直接匯入較新的版本。**

清除會保留舊菜單、回執、付費加料、歷史訂單和關帳紀錄。換菜單後仍是 TEST 帳本，請勿將測試回執或關帳檔匯入正式 ERP。

## 瀏覽器驗收

需要 OpenSSL、Playwright 和 Chromium。從 repo 根目錄執行，測試會自行建立暫存憑證及資料庫，啟動本機隨機埠，結束後停止。使用的是直接 HTTPS，不會安裝系統 CA。

```sh
.venv/bin/python -m pip install playwright
.venv/bin/python -m playwright install chromium
PYTHONPATH=. .venv/bin/python -B tests/browser_smoke.py
PYTHONPATH=. .venv/bin/python -B tests/browser_phase3.py
```

如已有相容的 Chromium，可透過 `CHROMIUM_BIN` 指定執行檔。可將 `SMOKE_SCREENSHOTS` 設為既有的暫存目錄保留截圖。

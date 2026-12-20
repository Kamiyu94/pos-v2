# Phase 4 審查交付 · 沛鼎 POS v2 0.4.0

基準 `f7bec32`。限隔離 TEST 使用。**macOS 自動化驗證已完成，Windows、Windows PowerShell 5.1、兩台 Android 平板均待實機驗收。** 正式 ERP、門市帳本、舊 POS 安裝、系統憑證與防火牆均未變更。

[維護手冊與 Emily 的四個入口](windows-test.md) 涵蓋安裝、簽署、固定區網位址、根憑證、備份與隔離還原。審查 ZIP 是原始碼及證據，不能交給桌面「更新 POS」使用。可安裝的應用 ZIP 由維護人員在發行端用自己的 TEST 金鑰建立。

## 驗證結果

| 驗證範圍 | 結果 | 證據 |
| --- | --- | --- |
| pytest | 67/67 通過，原有 47 項加 20 項維運測試，警告視為錯誤 | [逐項結果](phase-4/pytest.txt) |
| SQLite | 已提交但仍在 WAL 的事件完整還原，未提交變更未帶入。拒絕異常識別、錯誤雜湊、資料損壞和既有目的地 | [測試程式](../tests/test_operations.py) |
| 簽署更新與復原 | 拒絕錯誤公鑰、竄改、額外檔案、相同版本。注入備份、試開、還原、健康、切換及復原啟動故障，原帳本可用，同一包可重試 | [測試程式](../tests/test_operations.py) |
| macOS 真實 Caddy 2.11.9 與 Uvicorn | 啟停、佔用埠、HTTPS 登入、CA 驗證、直連 HTTP 被拒、熱備份、SSE 關閉、失敗退回原版及重新更新均通過 | [執行紀錄](phase-4/caddy.txt) · [整合程式](../tests/caddy_smoke.py) |
| PowerShell 靜態 | 唯一 `Desktop.ps1` 通過 BOM、版本、禁用語法、路徑比較與四個捷徑檢查。另用 Tree-sitter 解析無語法錯誤節點 | [解析紀錄](phase-4/powershell.txt) · [靜態程式](../tests/parse_desktop.py) |
| Chromium | 雙端收銀／廚房、ERP 三班與第 4 班、離線重載、待查、SW 更新回歸通過 | [瀏覽器紀錄](phase-4/browser.txt) |
| 程式與契約 | Ruff、5 份 JS 語法、13 份契約及 9 份唯讀外部來源 SHA-256 通過 | [檢查紀錄](phase-4/checks.txt) |

以上各個獨立演練沒有重複算入 pytest。macOS arm64 測試只使用暫存資料庫、短期測試金鑰與合成資料。兩套 Chromium 流程沿用直接 HTTPS 測試站，真實 Caddy 測試另以 Python 客戶端信任暫存 CA，使用 `127.0.0.1` 的隨機 HTTPS 埠和 8765 後端。未測 Windows 預設 443、實際 Wi-Fi 或 Android CA。

## 審查重點與檔案清單

- [Desktop.ps1](../windows/Desktop.ps1) 只建立四個中文捷徑。以 `Join-Path` 構造路徑、`[System.IO.Path]::GetFullPath()` 正規化後比較。捷徑直接呼叫同一個 `pythonw.exe` 與 [manage.py](../windows/manage.py)，以中文顯示進度和結果。更新需選取簽署 ZIP。平時無需啟動 PowerShell。
- [runtime.py](../windows/runtime.py) 管理本機程序與健康檢查。動作互斥、運轉中、要求停止分別使用既有安裝設定檔尾端之外的三個 OS 位元組範圍，完全不寫資料。Windows 使用 [msvcrt.locking](https://docs.python.org/3/library/msvcrt.html#msvcrt.locking)，macOS 演練使用 `fcntl`。沒有永久鎖檔、PID 檔或 WMI。由 Windows [Job Object](https://learn.microsoft.com/en-us/windows/win32/procthread/job-objects) 管理本身與 Caddy 子程序的生命週期。這兩項 Windows 行為尚待驗證。
- [Caddyfile](../windows/Caddyfile) 只代理至 `http://127.0.0.1:8765`。`pos_v2/__main__.py` 共用 CLI 和受管主機設定，`routes.py` 與 `realtime.py` 在關閉時結束 SSE。監督程序先要求 Uvicorn 結束服務、等候交易，再關閉自己建立的 Caddy 子程序。遇到其他程式佔埠不會按名稱或 PID 強制終止。逾時會顯示未完成。
- [snapshots.py](../windows/snapshots.py) 使用 SQLite Online Backup API。讀取交易包含已提交的 WAL，封存時轉為單檔，完成 `integrity_check`、外鍵檢查及 SHA-256 回讀比對，驗證完成才公布整份備份。隔離還原先驗證，再透過 SQLite 還原到全新目錄、恢復 WAL，重查完整性。
- [release.py](../windows/release.py) 共用建包與驗證邏輯。只放行應用程式、靜態資源、契約及簽章清單。驗證 Ed25519、版號、檔名、總大小及單檔 SHA-256，拒絕巢狀穿越、大小寫衝突及額外內容。安裝後維運工具只在 `windows` 一處，應用版本及更新 ZIP 皆無此目錄。見 [Windows 依賴](../windows/requirements.txt)。
- 其餘交付包括 `windows/__init__.py`、`.gitattributes`、`.gitignore`、`pyproject.toml`、`README.md`、本文件、操作手冊、上述測試及 `docs/phase-4/` 下的執行紀錄。

## 更新中斷時如何保留原版

1. 檢查 TEST 身分、已關帳、無主機隔離紀錄。驗簽後將新程式放在獨立版本目錄，不修改原程式。維持原服務，建立 `before` 熱備份，在另行還原的暫存資料庫上試開新版。試開包含匯入與初始化，真正 HTTP 健康檢查在第 3 步。
2. 停止原服務後再次檢查營業狀態，避免試跑期間有人開班。重新建立 `cutover` 最終備份，從它還原新版專用帳本，以納入停機前最後已提交的資料。
3. 啟動候選服務，版本指標未切換前只開放健康檢查，其他請求回傳 503。確認 HTTPS、TEST 及版本識別後，最後一步才用同目錄暫存檔和 `os.replace` 切換 `current.txt`，同時選取新程式與其帳本。
4. 若切換前失敗，指標仍指向原版。停機後的試跑錯誤會嘗試自動重啟原版。若電源中斷或網路、磁碟、外部埠佔用持續異常，排除後使用「啟動 POS」重試。未完成目錄和暫存檔不參與選版。再次更新會產生新目錄，不會把上次失敗當作永久禁令。

成功切換後可能已有新交易，不能手動切回歷史帳本。此版本不提供任意降版。自動快照與過往版本都保留在本機，需由維護人員監控磁碟、保護備份和管理離機副本。電源中斷、檔案系統損壞與 Windows 防毒攔截尚未做實機驗證。

## Reviewer 重跑

依 [README](../README.md) 建立測試環境，保留上層唯讀 ERP 與舊 POS 來源，於 repo 根目錄執行。後三支整合程式需要本機回環埠，Caddy 演練另需 8765 空閒。`CADDY_BIN` 應指向已核對來源與 SHA-256 的本機 Caddy。Tree-sitter 為額外靜態工具，沒有加入門市依賴。

```sh
.venv/bin/python -B -m pytest -vv -W error --tb=short
.venv/bin/ruff check
.venv/bin/ruff format --check pos_v2 tests windows
shasum -a 256 -c tests/reference.sha256
shasum -a 256 -c tests/upstream.sha256
.venv/bin/python -m pip install tree-sitter==0.27.0 tree-sitter-powershell==0.26.4
.venv/bin/python -B tests/parse_desktop.py
PYTHONPATH=. .venv/bin/python -B tests/caddy_smoke.py "$CADDY_BIN"
PYTHONPATH=. .venv/bin/python -B tests/browser_smoke.py
PYTHONPATH=. .venv/bin/python -B tests/browser_phase3.py
```

## 尚待實機驗收

以下皆未勾選。記錄作業系統、PowerShell、Python、Caddy、Android、瀏覽器版本、測試時間及失敗證據。各平台均用隔離 TEST 帳本與測試網路。

### Windows 10 與 Windows 11 各跑一次

- [ ] 確認 Windows PowerShell 為 Desktop 5.1，用內建解析器執行下列靜態檢查，錯誤清單須為空。再執行捷徑建立，確認中文、空白路徑、重複安裝捷徑及同名其他目標保護。
- [ ] 全新安裝與重開機後測試四個桌面入口，操作員看見中文進度及結果，不出現命令列。按兩次啟動、同時按兩個入口與重複停止，不得形成第二個服務。
- [ ] 在 NTFS 驗證三個區域鎖、操作程序意外退出、監督程序異常終止與 Job Object 子程序回收。保留一個無關的同名程序，確認不會誤殺。另佔用 443 或 8765，釋放後按一次啟動即可恢復。
- [ ] 實測防火牆、固定私有 IP、TCP 443、內部 CA 持續有效。其他裝置不能直連 8765，HTTP 不可登入，SSE 開啟中仍能安全關閉。
- [ ] 邊收款邊備份，驗證已提交交易、銀行核對、退款、菜單、登入及匯出批次。跨日自動備份、還原至新目錄、SHA-256 竄改、空間不足及拒絕寫入均要測試。
- [ ] 測試正確簽章更新、錯誤公鑰、舊版、毀損 ZIP、班中更新、試開期間另開班、健康檢查失敗、防毒軟體暫鎖指標及切換前中斷。確認原帳本可用，故障排除後一鍵啟動並可再次更新。
- [ ] 在可拋棄測試環境演練斷電重開。按切換前後核對實際選版、事件序號、實收、關帳及 ERP 匯出；不得自行回寫或平帳。

```powershell
$PSVersionTable.PSVersion
$PSVersionTable.PSEdition
$tokens = $null
$parseErrors = $null
$file = [System.IO.Path]::GetFullPath((Join-Path $PWD.Path 'windows\Desktop.ps1'))
[void][System.Management.Automation.Language.Parser]::ParseFile($file, [ref]$tokens, [ref]$parseErrors)
$parseErrors
```

### 同一區網的兩台 Android 實機

- [ ] 核對並信任同一張 TEST 根憑證，兩台均以固定網址連線，無憑證警告，收銀與廚房分別登入。確認 HTTPS 安全環境、IndexedDB、Web Locks、Service Worker 可用。
- [ ] 確認收款通知、廚房接單與完成、收銀出餐、取消、補做、提示音、螢幕休眠與喚醒補拉。廚房斷線時可代完成，不阻擋關帳。
- [ ] 收銀斷 Wi-Fi 連收兩筆現金，原分頁離線重載，重連後查核原編號、僅入帳一次與待查處理。未同步或無法讀取本機佇列時不得關帳。
- [ ] 依 Phase 3 連續三班及第 4 班流程重測，核對 ERP 菜單回執、ZIP 下載、例外標記與簽章回條。
- [ ] 兩台平板保留原分頁，主機更新後確認新版提示、待傳時阻擋、同步後一鍵重載、舊外殼清理、API 無快取，無需清除瀏覽器資料。

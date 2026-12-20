# Windows 測試門市安裝與操作

只使用隔離的 TEST 筆電、測試帳號與合成交易。Windows 10／11 與 Android 實機驗收尚未完成。請勿替換舊 POS 或連線正式 ERP。

## Emily 的四個桌面入口

| 桌面捷徑 | 操作 |
| --- | --- |
| 沛鼎測試 - 啟動 POS | 按一次，等到顯示「啟動成功」，兩台平板開啟畫面所列網址。已在運作時會重新檢查連線。 |
| 沛鼎測試 - 安全關閉 POS | 先確認兩台平板已停止操作、收銀沒有待傳單。按一次，等到顯示「本機 POS 已安全關閉」再關機。關閉主機不會替你關帳。 |
| 沛鼎測試 - 備份 POS | 營業中也能按。等待「備份完成」及備份位置。主機只能備份已收到的交易。 |
| 沛鼎測試 - 更新 POS | 先同步、出餐、核對並關帳，停止兩台平板操作。按更新，選取維護人員交付的更新 ZIP，等待結果。成功後在平板按「重新載入」。 |

若提示正在處理，等原視窗完成。更新失敗而顯示原版已重新啟動，可繼續使用原版。若網路或磁碟仍異常，排除後按「啟動 POS」。仍無法連線時請聯絡維護人員。請保留原平板與資料，勿重收款、清除瀏覽器資料或拆開備份檔。

## 維護人員一次性準備

### 1. 在發行端建立應用程式 ZIP

從原始碼根目錄使用已裝好依賴的 Python。以下在隔離的發行機操作，將範例路徑改成已存在且存取受限的目錄。第一次才執行 `keygen`，後續使用同一把受密碼保護的發行金鑰。

```powershell
python -B -m windows.release keygen 'D:\ReleaseKeys\pos-test.pem' 'D:\ReleaseKeys\pos-test.pub'
python -B -m windows.release build 'D:\ReleaseKeys\pos-test.pem' 'D:\ReleaseOutput\pos-test-0.4.4.zip'
```

發行私鑰與密碼留在發行端，另行安全保管。首次安裝傳送公鑰與已簽署 ZIP，透過可信管道核對公鑰檔的 SHA-256。往後從已審查、`pyproject.toml` 版號更高的來源執行 `build`，只交付該次 ZIP。公鑰為 32 位元組 Ed25519 公鑰的 64 字元十六進位文字，與 ERP 回條公鑰分開。遺失發行金鑰須由維護人員重新部署信任設定，不能接受未簽署檔案。

### 已安裝 0.4.2 或 0.4.3 的門市更新至 0.4.4

兩台平板連線並完成同步，先處理待查單、出餐與關帳。停止操作後在原 Windows 主機按「沛鼎測試 - 備份 POS」，確認成功再按「沛鼎測試 - 更新 POS」，選取原始簽署 ZIP。確認筆電顯示成功後，兩台平板按「重新載入」。原有帳本、菜單、公鑰與維運工具繼續沿用。

確認前班報表、原菜單及歷史記錄均可查看。店主在「菜單 → 免費加量設定」勾選可免費加量的配料，兩台平板分別開啟「設定」試聽音效。配料與少量醬料的耗用須使用支援這些調整的隔離測試 ERP。請勿清除平板資料或將測試檔匯入正式 ERP。

### 已安裝 0.4.0 的門市更新至 0.4.4

1. 先完成平板同步、待查單、出餐及關帳，停止兩台平板操作。按桌面「沛鼎測試 - 備份 POS」，確認備份完成，再按「沛鼎測試 - 安全關閉 POS」。
2. 維護人員將本版維運工具解壓到另一個暫存目錄。保留原安裝目錄下的 `windows/runtime.py` 備份到安裝目錄外，只替換這一個檔案。請勿覆蓋設定、憑證、帳本或版本目錄。一般簽署 ZIP 只更新應用程式，無法替換 Windows 維運工具。
3. 按「沛鼎測試 - 啟動 POS」確認原版可啟動。若有問題，先安全關閉並還原剛才備份的 `runtime.py`。若正常，按「沛鼎測試 - 更新 POS」，選取未解壓的 `pos-test-0.4.4.zip` 原檔。請勿重跑 setup。
4. 成功後兩台平板按「重新載入」。確認登入畫面有密碼眼睛按鈕、可查「出餐記錄」。保留舊帳本與備份，勿清除 Chrome 資料。

### 2. 準備隔離 Windows 主機

- 建議使用乾淨的本機 NTFS 目錄，例如 `C:\PeiDingTest`，避免雲端同步、共用磁碟與舊版安裝目錄。限制到測試操作員與維護人員。從審查原始碼只部署一次 `windows` 目錄，勿把整個來源樹或更新檔解開到主機。
- 準備 64 位元 Python 3.12 以上並包含 Tcl/Tk、venv 和 SQLite，另備 [Caddy 官方發行檔](https://github.com/caddyserver/caddy/releases/tag/v2.11.9)。比對適用 Windows 架構的官方 SHA-256 後將可執行檔放在 `bin\caddy.exe`。本次驗證用的是 macOS arm64 版本。
- 使用固定的門市 Wi-Fi 私有 IPv4 位址，以下假設為 `192.168.50.10`。只讓測試區網兩台平板經私人網路防火牆存取 Caddy 的 TCP 443。勿把 8765 開放到區網，勿設公網轉送。若改變網址、埠或瀏覽器設定檔，將無法讀取原來源的離線佇列。

在安裝根目錄開啟 Windows PowerShell 5.1。範例假設所列 Python 版本已安裝。請逐步執行，遇錯即停。捷徑安裝使用現有的腳本執行政策。

```powershell
py -3.14 -m venv .venv
$python = [System.IO.Path]::GetFullPath((Join-Path $PWD.Path '.venv\Scripts\python.exe'))
& $python -m pip install -r .\windows\requirements.txt
& $python -I -B -c "import tkinter, sqlite3, win32api, win32job, uvicorn, cryptography"
& $python -I -B .\windows\manage.py setup 192.168.50.10 'D:\Transfer\pos-test-0.4.4.zip' 'D:\Transfer\pos-test.pub'
.\windows\Desktop.ps1
```

`setup` 只為新安裝建立 TEST 帳本，依提示設定不同的店主與廚房密碼。已安裝時勿重複初始化。服務不會自動建立遺失的帳本。若測試簽章回條，在安裝根目錄另放 [Phase 3 說明](phase-3-review.md) 所述的 `erp-trust.json`。日常更新只替換應用版本，不升級 Python、相依套件、Caddy、管理程式或信任設定。這些元件有變化時需另行審查與維護。

### 3. 設定本機 HTTPS

以同一個 Windows 帳號按「啟動 POS」。[Caddyfile](../windows/Caddyfile) 讀取管理程式傳入的 `POS_HOST` 及 `POS_PORT`，預設為 127.0.0.1 和 443。使用 `tls internal`、停用管理 API、HTTP 自動轉址、設定保存及自動安裝信任。金鑰資料存放在安裝根目錄的 `tls`，啟動不需修改 Caddyfile。參考 [Caddy 全域選項](https://caddyserver.com/docs/caddyfile/options) 與 [本機 HTTPS](https://caddyserver.com/docs/automatic-https#local-https)。

由維護人員在可信環境取得 `tls\pki\authorities\local\root.crt`，核對指紋後只將此公開根憑證安裝到兩台專用測試平板。保護 `tls` 內所有私鑰，勿傳送整個資料夾。根憑證會擴大裝置信任範圍，測試結束後移除不再需要的信任。平板開啟 `https://192.168.50.10`，確認無警告且網址與主機顯示相同。切勿略過憑證錯誤。若 Android 管理政策或瀏覽器拒絕使用者 CA，須先完成實機信任設定。

Caddy 依[反代預設規則](https://caddyserver.com/docs/caddyfile/directives/reverse_proxy#defaults) 保留 Host 並處理 `X-Forwarded-Proto`、`X-Forwarded-Host` 和 `X-Forwarded-For`。內部連線是 `http://127.0.0.1:8765`。託管主機與 `pos_v2 serve --proxy-headers --forwarded-allow-ips=127.0.0.1` 共用 Uvicorn 設定。啟動檢查使用本機 CA 來驗證 HTTPS 網址、`GET /api/health`、TEST 身分及執行中的版本。

### 4. 備份與隔離還原

- `current.txt` 唯一指定現用版本目錄名稱。`versions` 儲存應用程式，`data` 依相同名稱保存對應帳本，`settings.json` 存放固定連線設定與更新公鑰。不要編輯版本指標或搬移使用中的資料庫。
- `backups` 內每次產生獨立資料夾。`initial` 是安裝時，`daily` 是每次服務啟動及跨日，`manual` 是按鈕觸發，`before` 和 `cutover` 是更新前與停止接單後。每份包含 `ledger.sqlite3` 及 `ledger.sha256`。自動備份失敗寫入 `service.log` 並於五分鐘後重試。請定期確認有成功備份及足夠空間。舊帳本與歷史備份保留，沒有自動刪除。
- 本機快照不涵蓋平板未傳訂單、憑證或程式。它包含測試帳號雜湊、工作階段及交易，應依帳本同等權限保管。另存到受控離機位置時僅搬移完成的整對檔案。SHA-256 用來偵測意外損壞，不能防止有權改寫兩檔的人同時竄改。
- 維護人員可使用以下命令隔離還原。目標資料夾必須尚不存在，舊資料與現用指標不受影響。核對帳本來源、筆數、事件序號、待核對款項及 ERP 批次後再決定復原措施。禁止直接把歷史快照蓋回現用帳本，以免遺失新交易。

```powershell
& $python -I -B .\windows\manage.py status
& $python -I -B .\windows\manage.py restore 'D:\BackupPair\ledger.sqlite3' 'C:\PeiDingRestoreTest'
```

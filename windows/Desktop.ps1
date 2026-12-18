#requires -Version 5.1
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
$tools = [System.IO.Path]::GetFullPath($PSScriptRoot)
$homeDir = [System.IO.Path]::GetFullPath((Split-Path -Parent $tools))
$venv = Join-Path -Path $homeDir -ChildPath '.venv'
$scripts = Join-Path -Path $venv -ChildPath 'Scripts'
$python = [System.IO.Path]::GetFullPath((Join-Path -Path $scripts -ChildPath 'pythonw.exe'))
$manager = [System.IO.Path]::GetFullPath((Join-Path -Path $tools -ChildPath 'manage.py'))
$desktop = [System.IO.Path]::GetFullPath([Environment]::GetFolderPath('DesktopDirectory'))
foreach ($file in @($python, $manager)) {
    if (-not [System.IO.File]::Exists($file)) { throw "安裝缺少檔案 $file" }
}
$shell = New-Object -ComObject WScript.Shell
$entries = [ordered]@{
    '啟動 POS' = 'start'
    '安全關閉 POS' = 'stop'
    '備份 POS' = 'backup'
    '更新 POS' = 'update'
}
foreach ($label in $entries.Keys) {
    $path = [System.IO.Path]::GetFullPath((Join-Path -Path $desktop -ChildPath ('沛鼎測試 - ' + $label + '.lnk')))
    $link = $shell.CreateShortcut($path)
    if ([System.IO.File]::Exists($path)) {
        if (([System.IO.Path]::GetFullPath($link.TargetPath)) -ne $python) {
            throw "已有其他程式使用 $label 的捷徑名稱，請先請維護人員核對。"
        }
    }
    $link.TargetPath = $python
    $link.WorkingDirectory = $homeDir
    $link.Arguments = '-I -B "{0}" desktop {1}' -f $manager, $entries[$label]
    $link.Description = $label
    $link.Save()
    Write-Host "桌面已加入「$label」。"
}

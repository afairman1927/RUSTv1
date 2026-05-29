$targetPid = (Get-WmiObject Win32_Process | Where-Object {$_.CommandLine -like "*backtest_driver*"} | Select-Object -First 1).ProcessId
if ($targetPid) {
    Wait-Process -Id $targetPid -ErrorAction SilentlyContinue
}
$files = (Get-ChildItem "C:\Users\afair\THE PUB\RUSTv1\athena_protocol\brain\backtest_results\grid_search" -Filter "*.json").Count
Add-Type -AssemblyName System.Windows.Forms
$notify = New-Object System.Windows.Forms.NotifyIcon
$notify.Icon = [System.Drawing.SystemIcons]::Information
$notify.Visible = $true
$notify.ShowBalloonTip(10000, "Athena Grid Search DONE", "$files parameter combos tested. Open CHECK_PROGRESS.bat to review.", [System.Windows.Forms.ToolTipIcon]::Info)
Start-Sleep 12
$notify.Dispose()

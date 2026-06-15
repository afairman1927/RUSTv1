# ====================================================================
#  Athena IBKR Gateway nightly restart
#  Runs daily at 23:45 ET. Falls inside the 17:00-20:00 dark window
#  (Curb closed, GTH not yet open) so it never interrupts trading.
#
#  Steps:
#    1. Read creds from RUSTv2/.env.gateway
#    2. Kill any running ibgateway.exe / java.exe owned by it
#    3. Re-launch ibgateway.exe
#    4. Wait for the login dialog, fill username + password, click Login
#    5. Verify the API port is listening (4001 live / 4002 paper)
#    6. Telegram alert on any failure
# ====================================================================

$ErrorActionPreference = "Stop"
$ProjectRoot = "C:\Users\afair\THE PUB\RUSTv1\athena_protocol\RUSTv2"
$EnvFile     = "$ProjectRoot\.env.gateway"
$LogFile     = "$ProjectRoot\School\gateway_restart.log"

# ---- helpers --------------------------------------------------------
function Write-Log($msg) {
    $ts = Get-Date -Format "yyyy-MM-dd HH:mm:ss"
    "$ts  $msg" | Out-File -FilePath $LogFile -Append -Encoding utf8
    Write-Host "$ts  $msg"
}

function Send-Telegram($text) {
    if (-not $script:TG_BOT_TOKEN -or -not $script:TG_CHAT_ID) { return }
    try {
        $url = "https://api.telegram.org/bot$($script:TG_BOT_TOKEN)/sendMessage"
        Invoke-RestMethod -Uri $url -Method Post -Body @{
            chat_id = $script:TG_CHAT_ID
            text    = $text
        } -TimeoutSec 8 | Out-Null
    } catch {
        Write-Log "Telegram send failed: $_"
    }
}

function Parse-EnvFile($path) {
    $vars = @{}
    if (-not (Test-Path $path)) { return $vars }
    Get-Content $path | ForEach-Object {
        $line = $_.Trim()
        if (-not $line -or $line.StartsWith("#")) { return }
        $eq = $line.IndexOf("=")
        if ($eq -lt 1) { return }
        $k = $line.Substring(0, $eq).Trim()
        $v = $line.Substring($eq + 1).Trim()
        # Strip optional quotes
        if ($v.StartsWith('"') -and $v.EndsWith('"')) { $v = $v.Substring(1, $v.Length - 2) }
        $vars[$k] = $v
    }
    return $vars
}

# ---- 1. Read creds --------------------------------------------------
Write-Log "===== Gateway restart starting ====="

if (-not (Test-Path $EnvFile)) {
    Write-Log "FATAL: .env.gateway not found at $EnvFile - aborting."
    exit 1
}

$envVars = Parse-EnvFile $EnvFile
$IBKR_USERNAME     = $envVars["IBKR_USERNAME"]
$IBKR_PASSWORD     = $envVars["IBKR_PASSWORD"]
$IBKR_MODE         = if ($envVars["IBKR_MODE"]) { $envVars["IBKR_MODE"] } else { "paper" }
$IBKR_GATEWAY_EXE  = $envVars["IBKR_GATEWAY_EXE"]
$script:TG_BOT_TOKEN = $envVars["TG_BOT_TOKEN"]
$script:TG_CHAT_ID   = $envVars["TG_CHAT_ID"]

if (-not $IBKR_USERNAME -or $IBKR_USERNAME -eq "your_ibkr_username_here") {
    Write-Log "FATAL: IBKR_USERNAME not set in .env.gateway - aborting."
    Send-Telegram "[ATHENA] Gateway restart FAILED: IBKR_USERNAME not configured."
    exit 1
}
if (-not (Test-Path $IBKR_GATEWAY_EXE)) {
    Write-Log "FATAL: ibgateway.exe not found at $IBKR_GATEWAY_EXE - aborting."
    Send-Telegram "[ATHENA] Gateway restart FAILED: ibgateway.exe not found at $IBKR_GATEWAY_EXE"
    exit 1
}

$expectedPort = if ($IBKR_MODE -eq "live") { 4001 } else { 4002 }
Write-Log "Mode=$IBKR_MODE  ExpectedPort=$expectedPort  User=$IBKR_USERNAME"

# ---- 2. Kill existing gateway processes -----------------------------
Write-Log "Killing existing ibgateway processes..."
Get-Process -Name "ibgateway" -ErrorAction SilentlyContinue | ForEach-Object {
    Write-Log "  Stopping ibgateway pid $($_.Id)"
    Stop-Process -Id $_.Id -Force -ErrorAction SilentlyContinue
}
# IB Gateway is Java-backed; kill any orphan java.exe under our user that
# shows the gateway window class. Conservative match.
Get-CimInstance Win32_Process -Filter "Name = 'java.exe'" | Where-Object {
    $_.CommandLine -match 'ibgateway' -or $_.CommandLine -match 'jts.ini'
} | ForEach-Object {
    Write-Log "  Stopping gateway java pid $($_.ProcessId)"
    Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue
}
Start-Sleep -Seconds 5

# ---- 3. Launch fresh gateway ----------------------------------------
Write-Log "Launching $IBKR_GATEWAY_EXE"
Start-Process -FilePath $IBKR_GATEWAY_EXE
Start-Sleep -Seconds 15  # let the JVM spin up the login dialog

# ---- 4. UI automation: fill login form ------------------------------
# Uses SendKeys via .NET. Fragile but adequate for one daily run.
# Login dialog: focus already on username field on first open.
Add-Type -AssemblyName System.Windows.Forms
Write-Log "Sending credentials via SendKeys..."

# Try up to 3 times in case window wasn't focused yet
$loginSent = $false
for ($i = 1; $i -le 3; $i++) {
    try {
        Start-Sleep -Seconds 3
        # Bring gateway window to front
        $gw = Get-Process -Name "ibgateway" -ErrorAction SilentlyContinue | Select-Object -First 1
        if (-not $gw) {
            Write-Log "  Attempt $i : ibgateway process not visible yet"
            continue
        }
        # SendKeys cannot focus a window directly; use shell hack
        $shell = New-Object -ComObject WScript.Shell
        $shell.AppActivate($gw.Id) | Out-Null
        Start-Sleep -Seconds 1

        # Type username, tab to password, type password, Enter to submit
        [System.Windows.Forms.SendKeys]::SendWait($IBKR_USERNAME)
        Start-Sleep -Milliseconds 500
        [System.Windows.Forms.SendKeys]::SendWait("{TAB}")
        Start-Sleep -Milliseconds 500
        [System.Windows.Forms.SendKeys]::SendWait($IBKR_PASSWORD)
        Start-Sleep -Milliseconds 500
        [System.Windows.Forms.SendKeys]::SendWait("{ENTER}")
        $loginSent = $true
        Write-Log "  Attempt $i : credentials sent"
        break
    } catch {
        Write-Log "  Attempt $i failed: $_"
    }
}

if (-not $loginSent) {
    Write-Log "FATAL: could not send credentials after 3 attempts"
    Send-Telegram "[ATHENA] Gateway restart FAILED: could not send credentials to login dialog."
    exit 1
}

# ---- 5. Verify API port is listening --------------------------------
# IB Gateway takes ~30-90 seconds after login to expose the API socket.
Write-Log "Waiting for API port $expectedPort to come up..."
$portOpen = $false
for ($i = 1; $i -le 60; $i++) {
    Start-Sleep -Seconds 5
    $listening = Get-NetTCPConnection -LocalPort $expectedPort -State Listen -ErrorAction SilentlyContinue
    if ($listening) {
        $portOpen = $true
        Write-Log "  API port $expectedPort is LISTENING after $($i * 5) seconds"
        break
    }
}

if ($portOpen) {
    Write-Log "===== Gateway restart SUCCESS ====="
    Send-Telegram "[ATHENA] Gateway restarted OK. Port $expectedPort listening, mode=$IBKR_MODE."
    exit 0
} else {
    Write-Log "FATAL: port $expectedPort did not come up within 5 minutes"
    Send-Telegram "[ATHENA] Gateway restart FAILED: port $expectedPort not listening after 5 min. Manual login required."
    exit 1
}

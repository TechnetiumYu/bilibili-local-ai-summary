$ErrorActionPreference = 'Stop'
$listeners = Get-NetTCPConnection -LocalPort 8765 -State Listen -ErrorAction SilentlyContinue
if (-not $listeners) {
    Write-Host 'Bili local summary service is not running.'
    exit 0
}

foreach ($listener in $listeners) {
    $processId = $listener.OwningProcess
    $process = Get-CimInstance Win32_Process -Filter "ProcessId=$processId"
    if ($process.CommandLine -notmatch 'app[\\/]server\.py') {
        throw "Port 8765 belongs to another process; it was not stopped: $($process.CommandLine)"
    }
    Stop-Process -Id $processId
}
Write-Host 'Bili local summary service stopped.'

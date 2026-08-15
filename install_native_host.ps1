$ErrorActionPreference = 'Stop'
$extensionId = 'dbcgkkldbcoahmmnmflfpfjfglbeicgb'
$projectRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$sourcePath = Join-Path $projectRoot 'native_host\launcher.cs'
$configPath = Join-Path $projectRoot 'config.json'
if (-not (Test-Path -LiteralPath $configPath)) {
    throw 'config.json not found. Run setup_windows.ps1 first.'
}
$config = Get-Content -LiteralPath $configPath -Raw -Encoding UTF8 | ConvertFrom-Json
$workspaceRoot = [IO.Path]::GetFullPath([string]$config.storage_root)
$installDirectory = Join-Path $workspaceRoot 'native_host'
$executablePath = Join-Path $installDirectory 'bili_native_host.exe'
$manifestPath = Join-Path $installDirectory 'com.biliai.launcher.json'
$projectRootPath = Join-Path $installDirectory 'project_root.txt'
$pythonwPathFile = Join-Path $installDirectory 'pythonw_path.txt'
$workspaceRootFile = Join-Path $installDirectory 'workspace_root.txt'
$compiler = 'C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe'

New-Item -ItemType Directory -Path $installDirectory -Force | Out-Null
if (-not (Test-Path -LiteralPath $compiler)) {
    throw "C# compiler not found: $compiler"
}

& $compiler /nologo /target:exe /out:$executablePath $sourcePath
if ($LASTEXITCODE -ne 0) {
    throw 'Failed to compile the native launcher.'
}

$manifest = [ordered]@{
    name = 'com.biliai.launcher'
    description = 'Launch the local Bilibili analysis service'
    path = $executablePath
    type = 'stdio'
    allowed_origins = @("chrome-extension://$extensionId/")
}
[System.IO.File]::WriteAllText($projectRootPath, $projectRoot, (New-Object System.Text.UTF8Encoding($false)))
$runtimePythonPathFile = Join-Path $projectRoot 'runtime_python.txt'
$pythonw = if (Test-Path -LiteralPath $runtimePythonPathFile) {
    $runtimePython = (Get-Content -LiteralPath $runtimePythonPathFile -Raw -Encoding UTF8).Trim()
    Join-Path (Split-Path -Parent $runtimePython) 'pythonw.exe'
} else {
    (Get-Command pythonw -ErrorAction Stop).Source
}
if (-not (Test-Path -LiteralPath $pythonw)) {
    throw "pythonw.exe not found: $pythonw"
}
[System.IO.File]::WriteAllText($pythonwPathFile, $pythonw, (New-Object System.Text.UTF8Encoding($false)))
[System.IO.File]::WriteAllText($workspaceRootFile, $workspaceRoot, (New-Object System.Text.UTF8Encoding($false)))
$manifest | ConvertTo-Json -Depth 4 | Set-Content -LiteralPath $manifestPath -Encoding ASCII

$registryPath = 'HKCU:\Software\Microsoft\Edge\NativeMessagingHosts\com.biliai.launcher'
New-Item -Path $registryPath -Force | Out-Null
Set-Item -Path $registryPath -Value $manifestPath

Write-Host "Native launcher installed: $executablePath"
Write-Host "Stable extension ID: $extensionId"
Write-Host 'Load or reload the unpacked extension on edge://extensions once.'

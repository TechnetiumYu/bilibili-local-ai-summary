$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location -LiteralPath $projectRoot
$env:PYTHONDONTWRITEBYTECODE = '1'

if (-not (Test-Path -LiteralPath 'config.json')) {
    Copy-Item -LiteralPath 'config.example.json' -Destination 'config.json'
    Write-Host 'Created config.json from config.example.json'
}

$config = Get-Content -LiteralPath 'config.json' -Raw -Encoding UTF8 | ConvertFrom-Json
$workspaceRoot = [IO.Path]::GetFullPath([string]$config.storage_root)
$env:HF_HOME = Join-Path $workspaceRoot 'cache\huggingface'
$env:TORCH_HOME = Join-Path $workspaceRoot 'cache\torch'

$pythonPathFile = Join-Path $projectRoot 'runtime_python.txt'
$pythonExecutable = if (Test-Path -LiteralPath $pythonPathFile) {
    (Get-Content -LiteralPath $pythonPathFile -Raw -Encoding UTF8).Trim()
} else {
    (Get-Command python -ErrorAction Stop).Source
}
& $pythonExecutable app/server.py

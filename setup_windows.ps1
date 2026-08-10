param(
    [string]$WorkspaceRoot = '',
    [switch]$SkipModels,
    [switch]$SkipDependencies,
    [switch]$SkipNativeHost
)

$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$utf8NoBom = New-Object System.Text.UTF8Encoding($false)
Set-Location -LiteralPath $projectRoot

$python = Get-Command python -ErrorAction SilentlyContinue
if (-not $python) {
    throw 'Python was not found. Install Miniconda, open Anaconda PowerShell Prompt, activate the biliai environment, and run this script again.'
}
$pythonVersion = & $python.Source -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')"
if ([version]$pythonVersion -lt [version]'3.12') {
    throw "Python 3.12 or newer is required; detected $pythonVersion."
}

$nvidia = Get-Command nvidia-smi.exe -ErrorAction SilentlyContinue
if (-not $nvidia) { throw 'NVIDIA driver not found. This local-model build requires an NVIDIA GPU.' }
$memoryText = & $nvidia.Source --query-gpu=memory.total --format=csv,noheader,nounits | Select-Object -First 1
$memoryMb = 0
[void][int]::TryParse(($memoryText -replace '[^0-9]', ''), [ref]$memoryMb)
if ($memoryMb -lt 10000) { throw "At least 10 GB GPU memory is required; detected $memoryMb MB." }

if (-not $WorkspaceRoot) {
    $defaultWorkspace = if (Test-Path -LiteralPath 'D:\') { 'D:\BiliAIWorkspace' } else { Join-Path $env:LOCALAPPDATA 'BiliAIWorkspace' }
    $answer = Read-Host "Workspace for models, cache and reports [$defaultWorkspace]"
    $WorkspaceRoot = if ($answer) { $answer } else { $defaultWorkspace }
}
$WorkspaceRoot = [IO.Path]::GetFullPath($WorkspaceRoot)
$modelRoot = Join-Path $WorkspaceRoot 'models'
New-Item -ItemType Directory -Path $WorkspaceRoot,$modelRoot,(Join-Path $WorkspaceRoot 'cache') -Force | Out-Null

$drive = New-Object IO.DriveInfo([IO.Path]::GetPathRoot($WorkspaceRoot))
$freeGb = [math]::Round($drive.AvailableFreeSpace / 1GB, 1)
if ($freeGb -lt 20) { throw "At least 20 GB free disk space is required; detected $freeGb GB." }

Write-Host "Python: $($python.Source)"
Write-Host "GPU memory: $memoryMb MB"
Write-Host "Workspace: $WorkspaceRoot"
if (-not $SkipDependencies) {
    Write-Host 'Installing CUDA PyTorch...'
    & $python.Source -m pip install 'torch==2.11.0' --index-url 'https://download.pytorch.org/whl/cu128'
    if ($LASTEXITCODE -ne 0) { throw 'PyTorch installation failed.' }
    Write-Host 'Installing runtime dependencies...'
    & $python.Source -m pip install --requirement (Join-Path $projectRoot 'requirements.txt')
    if ($LASTEXITCODE -ne 0) { throw 'Runtime dependency installation failed.' }
    & $python.Source -m pip install --no-deps 'qwen-asr==0.0.6'
    if ($LASTEXITCODE -ne 0) { throw 'qwen-asr installation failed.' }
}

$config = Get-Content -LiteralPath (Join-Path $projectRoot 'config.example.json') -Raw -Encoding UTF8 | ConvertFrom-Json
$config.storage_root = $WorkspaceRoot
$config.asr.model_path = Join-Path $modelRoot 'Qwen3-ASR-1.7B'
$config.summary.model_path = Join-Path $modelRoot 'Qwen3-1.7B'
[IO.File]::WriteAllText((Join-Path $projectRoot 'config.json'), ($config | ConvertTo-Json -Depth 8), $utf8NoBom)
[IO.File]::WriteAllText((Join-Path $projectRoot 'runtime_python.txt'), $python.Source, $utf8NoBom)

if (-not $SkipModels) {
    $env:HF_HOME = Join-Path $WorkspaceRoot 'cache\huggingface'
    & $python.Source (Join-Path $projectRoot 'scripts\download_models.py') --model-root $modelRoot
    if ($LASTEXITCODE -ne 0) { throw 'Model download failed.' }
}

if (-not $SkipNativeHost) {
    & (Join-Path $projectRoot 'install_native_host.ps1')
    if ($LASTEXITCODE -ne 0) { throw 'Native launcher installation failed.' }
}
Write-Host ''
Write-Host 'Setup completed. Open edge://extensions, enable Developer mode, and load the extension folder from this repository.'

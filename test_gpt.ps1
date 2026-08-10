$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location -LiteralPath $projectRoot
$env:PYTHONDONTWRITEBYTECODE = '1'

if (-not $env:OPENAI_API_KEY) {
    $env:OPENAI_API_KEY = [Environment]::GetEnvironmentVariable('OPENAI_API_KEY', 'User')
}
if (-not $env:OPENAI_API_KEY) {
    throw 'OPENAI_API_KEY is not configured. Run configure_api_keys.ps1 first.'
}

python -c 'from app.server import CONFIG, call_openai_responses; print(call_openai_responses("Reply exactly: GPT connection successful", CONFIG["summary"]))'

$ErrorActionPreference = 'Stop'

function Set-HiddenUserEnvironmentVariable {
    param(
        [Parameter(Mandatory = $true)][string]$Name,
        [Parameter(Mandatory = $true)][string]$Prompt
    )
    $secure = Read-Host $Prompt -AsSecureString
    if ($secure.Length -eq 0) {
        Write-Host "$Name was not changed."
        return
    }
    $pointer = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
    try {
        $plain = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($pointer)
        [Environment]::SetEnvironmentVariable($Name, $plain, 'User')
    }
    finally {
        [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($pointer)
        $plain = $null
    }
    Write-Host "$Name was saved as a Windows user environment variable."
}

Set-HiddenUserEnvironmentVariable -Name 'OPENAI_API_KEY' -Prompt 'Enter OpenAI API Key (input is hidden)'
$configureDeepSeek = Read-Host 'Configure DeepSeek API Key now? Enter y to confirm'
if ($configureDeepSeek -eq 'y') {
    Set-HiddenUserEnvironmentVariable -Name 'DEEPSEEK_API_KEY' -Prompt 'Enter DeepSeek API Key (input is hidden)'
}
Write-Host 'Close and restart start.bat so the service can read the new variables.'

# Starts plant_helper using settings from .env (created on first run).
# Usage: powershell -File plant_helper\run.ps1   (from anywhere)
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$parent = Split-Path -Parent $here
$envFile = Join-Path $here ".env"
if (-not (Test-Path $envFile)) { New-Item -ItemType File $envFile | Out-Null }

function Get-Rand($n) { -join ((48..57) + (65..90) + (97..122) | Get-Random -Count $n | ForEach-Object { [char]$_ }) }

$text = Get-Content $envFile -Raw
if ($null -eq $text) { $text = "" }
if ($text.Length -gt 0 -and -not $text.EndsWith("`n")) { Add-Content $envFile ""; $text += "`n" }
if ($text -notmatch '(?m)^PLANT_SECRET\s*=') { Add-Content $envFile "PLANT_SECRET=$(Get-Rand 40)" }
if ($text -notmatch '(?m)^CONSOLE_ADMIN_PASSWORD\s*=') { Add-Content $envFile "CONSOLE_ADMIN_PASSWORD=$(Get-Rand 14)" }
if ($text -notmatch '(?m)^GEMINI_API_KEY\s*=') { Add-Content $envFile "GEMINI_API_KEY=" }

Get-Content $envFile | ForEach-Object {
    if ($_ -match '^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=(.*)$' -and $Matches[2].Trim() -ne "") {
        Set-Item -Path "Env:$($Matches[1])" -Value $Matches[2].Trim().Trim('"',"'")
    }
}
if ($env:GEMINI_API_KEY) { Write-Host "Voice: Gemini Live" } else { Write-Host "Voice: browser speech (set GEMINI_API_KEY in .env for Gemini)" }

Set-Location $parent
& (Join-Path $here ".venv\Scripts\python.exe") -m plant_helper.serve

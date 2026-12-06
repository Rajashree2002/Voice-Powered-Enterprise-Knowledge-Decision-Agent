# Deploy Manu to Google Cloud Run.   powershell -File deploy\cloudrun\deploy.ps1 -Project YOUR_PROJECT_ID [-Region asia-south1]
# Reads GEMINI_API_KEY, LIVE_MODEL, MANU_ACCESS_CODE, CONSOLE_ADMIN_PASSWORD, PLANT_SECRET and LIVE_PRICE_* from .env
# and passes them to Cloud Run as environment variables (they are never copied into the image).
# One instance, always kept warm: every visitor shares the same plant.db, and tickets survive idle time (they reset on a new deploy).
param([Parameter(Mandatory=$true)][string]$Project, [string]$Region = "asia-south1", [string]$Service = "manu")
$ErrorActionPreference = "Stop"
$gcloud = (Get-Command gcloud -ErrorAction SilentlyContinue).Source
if (-not $gcloud) { $gcloud = "$env:LOCALAPPDATA\Google\google-cloud-sdk\bin\gcloud.cmd" }
$root = Resolve-Path "$PSScriptRoot\..\.."
$build = Join-Path $env:TEMP "manu-cloudrun-build"
python "$PSScriptRoot\stage.py" $build
Copy-Item "$PSScriptRoot\Dockerfile" "$build\Dockerfile" -Force

$keys = "GEMINI_API_KEY","LIVE_MODEL","MANU_ACCESS_CODE","CONSOLE_ADMIN_PASSWORD","PLANT_SECRET","LIVE_PRICE_IN_PER_M","LIVE_PRICE_OUT_PER_M"
$envFile = Join-Path $env:TEMP "manu-cloudrun-env.yaml"
$lines = foreach ($l in Get-Content "$root\.env" -Encoding UTF8) {
  if ($l -match '^\s*([A-Z_]+)\s*=\s*(.*)$' -and $keys -contains $Matches[1] -and $Matches[2].Trim()) {
    $v = $Matches[2].Trim().Trim('"').Trim("'").Replace("'", "''"); "$($Matches[1]): '$v'"
  }
}
[IO.File]::WriteAllLines($envFile, $lines)
try {
  & $gcloud run deploy $Service --project $Project --region $Region --source $build `
    --env-vars-file $envFile --allow-unauthenticated --port 8080 --memory 1Gi --cpu 1 `
    --min-instances 1 --max-instances 1 --cpu-boost --concurrency 40 --timeout 3600 --quiet
} finally { Remove-Item $envFile -Force -ErrorAction SilentlyContinue }

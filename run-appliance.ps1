# Build and run the FactoriX Docker Compose appliance on http://127.0.0.1:8080
$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot

if (-not (Test-Path .env)) {
  Write-Error "Missing .env next to this script. Copy .env.example and configure secrets first."
  exit 1
}

$gitSha = "unknown"
try {
  $gitSha = (git rev-parse --short HEAD 2>$null).Trim()
} catch {
  $gitSha = "unknown"
}

Write-Host "Deploying FactoriX stack via Docker Compose (HEAD: $gitSha)..."
docker compose up -d --build
if ($LASTEXITCODE -ne 0) {
  Write-Host "ERROR: docker compose up -d --build failed with exit code $LASTEXITCODE" -ForegroundColor Red
  docker compose logs --tail=80 factorix
  exit $LASTEXITCODE
}

$expectedImageId = (docker image inspect factorix:latest --format "{{.Id}}" 2>$null).Trim()
$runningImageId = (docker inspect factorix-appliance --format "{{.Image}}" 2>$null).Trim()
if ($expectedImageId -and $runningImageId -and ($expectedImageId -ne $runningImageId)) {
  Write-Host "ERROR: Running container image ($runningImageId) does not match newly built factorix:latest ($expectedImageId)." -ForegroundColor Red
  docker compose logs --tail=80 factorix
  exit 1
}

Write-Host "Waiting for /health/live and /health/ready on http://127.0.0.1:8080 ..."
$maxAttempts = 60
$readyPayload = $null
for ($i = 1; $i -le $maxAttempts; $i++) {
  try {
    $live = Invoke-RestMethod -Uri http://127.0.0.1:8080/health/live -TimeoutSec 3
    if ($live.status -eq 'live') {
      $ready = Invoke-RestMethod -Uri http://127.0.0.1:8080/health/ready -TimeoutSec 3
      if ($ready.status -eq 'ready') {
        $readyPayload = $ready
        break
      }
    }
  } catch {
    # Keep waiting until timeout; never swallow readiness failures and exit 0.
  }
  Start-Sleep -Seconds 2
}

if ($null -eq $readyPayload) {
  Write-Host "ERROR: Appliance did not report /health/ready status='ready' within $($maxAttempts * 2)s." -ForegroundColor Red
  docker compose ps
  docker compose logs --tail=80 factorix
  exit 1
}

$auth = $null
try {
  $auth = Invoke-RestMethod -Uri http://127.0.0.1:8080/api/v1/auth/status -TimeoutSec 5
} catch {
  Write-Host "ERROR: /api/v1/auth/status probe failed after /health/ready succeeded: $_" -ForegroundColor Red
  docker compose logs --tail=80 factorix
  exit 1
}

$migrationRev = "unknown"
try {
  $migrationRev = (docker exec factorix-appliance sh -c "cd /opt/factorix/apps/center && python -m alembic current 2>/dev/null" | Select-Object -Last 1).Trim()
} catch {
  $migrationRev = "unknown"
}

Write-Host "Ready at http://127.0.0.1:8080"
Write-Host "Git SHA: $gitSha | Image: $runningImageId | Migration: $migrationRev"
Write-Host ("Ready: " + ($readyPayload | ConvertTo-Json -Compress))
Write-Host ("Auth:  " + ($auth | ConvertTo-Json -Compress))
exit 0

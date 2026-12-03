<#
.SYNOPSIS
  Full host backup for a FactoriX Docker Compose appliance: PostgreSQL, TDengine, the Edge spool payload,
  the appliance TLS identity, and a SHA256 manifest.
.DESCRIPTION
  Captures:
    1. PostgreSQL custom-format dump (`pg_dump -Fc`) — external `factorix-postgres`, or the embedded
       server inside `factorix-appliance` when no separate database container is running.
    2. TDengine `taosdump` of all user/tenant databases (`fx_t_*` and any non-system DB) from `factorix-tdengine`.
    3. Acquisition LKG config + a transaction-consistent copy of `spool.sqlite` (SQLite online backup) from
       `factorix-appliance` (`/data/acquisition`), so buffered samples survive losing the whole volume.
    4. The appliance TLS identity (`/data/tls`: certificate, key, fingerprint) — restoring it keeps the Edge
       pin that its Center already trusts.
    5. SHA256 manifest + retention pruning (keeps at least $KeepCount backups).
  NOTE: The TLS private key and `FACTORIX_DATA_KEY` must be stored offline/encrypted; never commit them with dumps.
#>
param(
  [string]$BackupRoot = "C:\FactoriX-Backups",
  [int]$KeepCount = 7,
  [string]$PgContainer = "factorix-postgres",
  [string]$TdContainer = "factorix-tdengine",
  [string]$AppContainer = "factorix-appliance",
  [string]$PgUser = "factorix",
  [string]$PgDb = "factorix"
)

$ErrorActionPreference = 'Stop'
$ts = (Get-Date).ToUniversalTime().ToString("yyyyMMddTHHmmssZ")
$destDir = Join-Path $BackupRoot "factorix-$ts"
New-Item -ItemType Directory -Path $destDir -Force | Out-Null

function Test-ContainerRunning([string]$name) {
  if (-not $name) { return $false }
  $state = docker inspect -f "{{.State.Running}}" $name 2>$null
  return ($LASTEXITCODE -eq 0 -and "$state".Trim() -eq "true")
}

Write-Host "[1/5] Dumping PostgreSQL ..."
$pgDumpFile = Join-Path $destDir "postgres-$PgDb.dump"
if (Test-ContainerRunning $PgContainer) {
  docker exec $PgContainer pg_dump -U $PgUser -d $PgDb -Fc -f "/tmp/factorix-pg-$ts.dump"
  if ($LASTEXITCODE -ne 0) { throw "pg_dump failed" }
  docker cp "${PgContainer}:/tmp/factorix-pg-$ts.dump" $pgDumpFile
  docker exec $PgContainer rm -f "/tmp/factorix-pg-$ts.dump"
} else {
  # Embedded PostgreSQL: no separate database container, so dump inside the appliance via local peer auth.
  if (-not (Test-ContainerRunning $AppContainer)) { throw "Neither $PgContainer nor $AppContainer is running" }
  $embeddedDb = (docker exec $AppContainer printenv POSTGRES_DB 2>$null)
  if (-not $embeddedDb) { $embeddedDb = $PgDb }
  if ($embeddedDb -notmatch '^[A-Za-z0-9_]+$') { throw "Unsafe database name from the appliance: $embeddedDb" }
  $pgScript = "set -e`n/usr/lib/postgresql/17/bin/pg_dump -U postgres -Fc -f /tmp/factorix-pg-$ts.dump $embeddedDb`n"
  $pgB64 = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($pgScript))
  docker exec $AppContainer sh -c "echo '$pgB64' | base64 -d > /tmp/factorix-pg.sh && su postgres -c 'sh /tmp/factorix-pg.sh' && rm -f /tmp/factorix-pg.sh"
  if ($LASTEXITCODE -ne 0) { throw "embedded pg_dump failed" }
  docker cp "${AppContainer}:/tmp/factorix-pg-$ts.dump" $pgDumpFile
  docker exec $AppContainer rm -f "/tmp/factorix-pg-$ts.dump"
}

Write-Host "[2/5] Dumping TDengine databases from $TdContainer ..."
$tdStaging = "/tmp/factorix-td-$ts"
$tdOutDir = Join-Path $destDir "tdengine"
New-Item -ItemType Directory -Path $tdOutDir -Force | Out-Null
$tdCmd = "mkdir -p $tdStaging && taosdump -o $tdStaging"
docker exec $TdContainer sh -c $tdCmd
if ($LASTEXITCODE -ne 0) { throw "taosdump failed" }
docker cp "${TdContainer}:${tdStaging}/." $tdOutDir
docker exec $TdContainer rm -rf $tdStaging

Write-Host "[3/5] Capturing Acquisition LKG config & spool payload from $AppContainer ..."
$acqDir = Join-Path $destDir "acquisition"
New-Item -ItemType Directory -Path $acqDir -Force | Out-Null
docker exec $AppContainer sh -c "ls -la /data/acquisition 2>/dev/null || true" | Out-File (Join-Path $acqDir "listing.txt") -Encoding utf8
$spoolPy = @'
import json, os, sqlite3
p = "/data/acquisition/spool.sqlite"
out = {"exists": os.path.exists(p)}
if out["exists"]:
    out["size_bytes"] = os.path.getsize(p)
    c = sqlite3.connect(p)
    out["counts"] = dict(c.execute("SELECT state, COUNT(*) FROM spool GROUP BY state").fetchall())
    c.close()
print(json.dumps(out))
'@
$spoolB64 = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($spoolPy))
docker exec $AppContainer python -c "import base64; exec(base64.b64decode('$spoolB64'))" | Out-File (Join-Path $acqDir "spool_status.json") -Encoding utf8

# Transaction-consistent copy of the spool (the status JSON above only counts rows).
$spoolTmp = "/tmp/factorix-spool-$ts.sqlite"
$spoolCopyPy = @"
import os, sqlite3
src = "/data/acquisition/spool.sqlite"
dst = "$spoolTmp"
if os.path.exists(src):
    s = sqlite3.connect(src)
    d = sqlite3.connect(dst)
    with d:
        s.backup(d)
    d.close()
    s.close()
"@
$spoolCopyB64 = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($spoolCopyPy))
docker exec $AppContainer python -c "import base64; exec(base64.b64decode('$spoolCopyB64'))"
if ($LASTEXITCODE -ne 0) { throw "spool.sqlite online backup failed" }
try {
  docker cp "${AppContainer}:${spoolTmp}" (Join-Path $acqDir "spool.sqlite") 2>$null
} finally {
  docker exec $AppContainer rm -f $spoolTmp
}

try {
  docker cp "${AppContainer}:/data/acquisition/lkg-config.json" (Join-Path $acqDir "lkg-config.json") 2>$null
  if ($LASTEXITCODE -ne 0) {
    docker cp "${AppContainer}:/data/acquisition/lkg_config.json" (Join-Path $acqDir "lkg_config.json") 2>$null
  }
} catch {
  # LKG file may not exist on fresh instances
}

Write-Host "[4/5] Capturing appliance TLS identity from $AppContainer ..."
$tlsDir = Join-Path $destDir "tls"
New-Item -ItemType Directory -Path $tlsDir -Force | Out-Null
docker cp "${AppContainer}:/data/tls/." $tlsDir
if ($LASTEXITCODE -ne 0) {
  # A fresh appliance that never enabled TLS has no identity yet; keep the folder documented.
  "no /data/tls in the appliance" | Set-Content -Path (Join-Path $tlsDir "MISSING.txt") -Encoding utf8
}

Write-Host "[5/5] Computing SHA256SUMS manifest & enforcing retention ($KeepCount backups) ..."
$manifestPath = Join-Path $destDir "SHA256SUMS.txt"
Get-ChildItem -Path $destDir -Recurse -File | Where-Object { $_.FullName -ne $manifestPath } | ForEach-Object {
  $h = Get-FileHash -Path $_.FullName -Algorithm SHA256
  $rel = $_.FullName.Substring($destDir.Length + 1).Replace('\', '/')
  "$($h.Hash.ToLowerInvariant())  $rel"
} | Set-Content -Path $manifestPath -Encoding utf8

$existing = Get-ChildItem -Path $BackupRoot -Directory -Filter "factorix-*" | Sort-Object Name -Descending
if ($existing.Count -gt $KeepCount) {
  $existing | Select-Object -Skip $KeepCount | Remove-Item -Recurse -Force
}

Write-Host "Backup complete: $destDir"
Write-Host "REMINDER: Keep FACTORIX_DATA_KEY and the backed-up TLS private key in your secure offline vault."

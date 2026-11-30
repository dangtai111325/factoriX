<#
.SYNOPSIS
  Full 4-component host backup for FactoriX Docker Compose appliance (PostgreSQL, TDengine, Acquisition LKG/spool metadata, SHA256 manifest).
.DESCRIPTION
  Captures:
    1. PostgreSQL custom-format dump (`pg_dump -Fc`) from `factorix-postgres`
    2. TDengine `taosdump` of all user/tenant databases (`fx_t_*` and any non-system DB) from `factorix-tdengine`
    3. Acquisition LKG config snapshot + spool.sqlite status metadata from `factorix-appliance` (`/data/acquisition`)
    4. SHA256 manifest + retention pruning (keeps at least $KeepCount backups)
  NOTE: Keep `FACTORIX_DATA_KEY` backed up separately in an offline secrets vault; never commit it alongside dumps.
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

Write-Host "[1/4] Dumping PostgreSQL from $PgContainer ..."
$pgDumpFile = Join-Path $destDir "postgres-$PgDb.dump"
docker exec $PgContainer pg_dump -U $PgUser -d $PgDb -Fc -f "/tmp/factorix-pg-$ts.dump"
if ($LASTEXITCODE -ne 0) { throw "pg_dump failed" }
docker cp "${PgContainer}:/tmp/factorix-pg-$ts.dump" $pgDumpFile
docker exec $PgContainer rm -f "/tmp/factorix-pg-$ts.dump"

Write-Host "[2/4] Dumping TDengine databases from $TdContainer ..."
$tdStaging = "/tmp/factorix-td-$ts"
$tdOutDir = Join-Path $destDir "tdengine"
New-Item -ItemType Directory -Path $tdOutDir -Force | Out-Null
$tdCmd = "mkdir -p $tdStaging && taosdump -o $tdStaging"
docker exec $TdContainer sh -c $tdCmd
if ($LASTEXITCODE -ne 0) { throw "taosdump failed" }
docker cp "${TdContainer}:${tdStaging}/." $tdOutDir
docker exec $TdContainer rm -rf $tdStaging

Write-Host "[3/4] Capturing Acquisition LKG config & spool status from $AppContainer ..."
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
print(json.dumps(out))
'@
$spoolB64 = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($spoolPy))
docker exec $AppContainer python -c "import base64; exec(base64.b64decode('$spoolB64'))" | Out-File (Join-Path $acqDir "spool_status.json") -Encoding utf8
try {
  docker cp "${AppContainer}:/data/acquisition/lkg-config.json" (Join-Path $acqDir "lkg-config.json") 2>$null
  if ($LASTEXITCODE -ne 0) {
    docker cp "${AppContainer}:/data/acquisition/lkg_config.json" (Join-Path $acqDir "lkg_config.json") 2>$null
  }
} catch {
  # LKG file may not exist on fresh instances
}

Write-Host "[4/4] Computing SHA256SUMS manifest & enforcing retention ($KeepCount backups) ..."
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
Write-Host "REMINDER: Verify FACTORIX_DATA_KEY is stored separately in your secure offline vault."

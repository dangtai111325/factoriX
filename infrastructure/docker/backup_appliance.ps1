<#
.SYNOPSIS
  Verify and publish a FactoriX component backup. This is not a coordinated recovery point.
.DESCRIPTION
  Supply a private, encrypted BackupRoot outside the worktree. Keep FACTORIX_DATA_KEY
  in its separate offline vault. The TLS directory contains the server private key.
  Use -PgContainer '' to explicitly select an embedded database.
  Retention only touches this installation's marked, complete snapshots.
#>
[CmdletBinding()]
param(
  [string]$BackupRoot = "C:\FactoriX-Backups",
  [ValidateRange(1,2147483647)][int]$KeepCount = 7,
  [string]$PgContainer = "factorix-postgres",
  [string]$TdContainer = "factorix-tdengine",
  [string]$AppContainer = "factorix-appliance",
  [string]$PgUser = "factorix",
  [ValidatePattern('^[a-zA-Z0-9_]+$')][string]$PgDb = "factorix"
)
$ErrorActionPreference = 'Stop'
# Check exit status for every native call, including PowerShell 5.1.
$PSNativeCommandUseErrorActionPreference = $false

function Invoke-BackupDocker([string[]]$Argv) {
    $result = & docker @Argv
    if ($LASTEXITCODE -ne 0) { throw "docker $($Argv[0]) failed (exit $LASTEXITCODE)" }
    return $result
}

function Get-BackupProject([string]$Container) {

    # Do not write container labels into the manifest.
    $format = '{{.State.Running}}|{{json .Config.Labels}}'
    $state = "$(Invoke-BackupDocker @('inspect','-f',$format,$Container))" -split '\|',2
    if ($state.Length -ne 2 -or $state[0] -ne 'true') { throw "Container unavailable: $Container" }
    $labels = $state[1] | ConvertFrom-Json
    $project = $labels.'com.docker.compose.project'
    if (-not $project) { throw "Missing Compose project on $Container" }
    return $project
}

function Assert-BackupFile([string]$Name) {
    $item = Get-Item -LiteralPath $Name -Force
    if ($item.PSIsContainer -or $item.Length -lt 1 -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        throw "Invalid backup file: $Name"
    }
}

function Copy-BackupFile([string]$Container, [string]$Remote, [string]$Local) {
    $sourceHash = "$(Invoke-BackupDocker @('exec',$Container,'sha256sum',$Remote))".Split(' ')[0]
    if ($sourceHash -notmatch '^[a-fA-F0-9]{64}$') { throw "No hash for $Remote" }
    Invoke-BackupDocker @('cp',"$($Container):$Remote",$Local) | Out-Null
    Assert-BackupFile $Local
    if ((Get-FileHash -LiteralPath $Local -Algorithm SHA256).Hash -ne $sourceHash) {
        throw "Corrupt copy of $Remote"
    }
}

function Get-RemoteFileState([string]$Remote) {

    # Only ENOENT means optional. I/O/permission failures propagate.
    $expr = "from pathlib import Path$nL" + "try:$nL    Path('$Remote').stat()$nL" +
            "except FileNotFoundError:$nL    print('missing')$nL" + "else:$nL    print('present')"
    $probe = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($expr))
    $state = "$(Invoke-BackupDocker @('exec',$AppContainer,'python','-c',"import base64; exec(base64.b64decode('$probe'))"))".Trim()
    if ($state -notin @('present','missing')) { throw "Could not check $Remote" }
    return $state
}

function Remove-OldBackups {
    $existing = @(Get-ChildItem -LiteralPath $root -Directory -Filter 'factorix-*' | Where-Object {
        $_.Name -cmatch '^factorix-\d{8}T\d{13}Z-[0-9a-f]{32}$' -and
        -not ($_.Attributes -band [IO.FileAttributes]::ReparsePoint) -and
        (Test-Path -LiteralPath (Join-Path $_.FullName 'COMPLETE.json') -PathType Leaf)
    } | Sort-Object Name -Descending)
    $kept = 1  # always keep the newly verified backup, even if the wall clock went backwards
    foreach ($item in $existing) {
        if ($item.Name -eq $name) { continue }
        try {
            $marker = Get-Content -LiteralPath (Join-Path $item.FullName 'COMPLETE.json') -Raw | ConvertFrom-Json
            if ($marker.installation -cne $installation -or $marker.directory -cne $item.Name) { continue }
            $hash = (Get-FileHash -LiteralPath (Join-Path $item.FullName 'SHA256SUMS.txt') -Algorithm SHA256).Hash
            if ($marker.manifest -ne $hash) { continue }
            if (Test-Path -LiteralPath (Join-Path $item.FullName 'KEEP')) { continue }
            if ($kept -lt $KeepCount) { $kept++; continue }
            Remove-Item -LiteralPath $item.FullName -Recurse -Force
        } catch { Write-Warning "Skipped retention for $($item.Name): $($_.Exception.Message)" }
    }
}

$nL = [char]10
$root = [IO.Path]::GetFullPath($BackupRoot)
[void][IO.Directory]::CreateDirectory($root)
$lock = [IO.File]::Open((Join-Path $root '.factorix-backup.lock'), 'OpenOrCreate', 'ReadWrite', 'None')
$id = [guid]::NewGuid().ToString('N')
$name = 'factorix-' + [datetime]::UtcNow.ToString('yyyyMMddTHHmmssfffffffZ') + '-' + $id
$stage = Join-Path $root ".partial-$id"
try {
    $project = Get-BackupProject $AppContainer
    if ((Get-BackupProject $TdContainer) -cne $project) { throw 'TDengine belongs to another project.' }
    if ($PgContainer) {
        $pgMatches = @(Invoke-BackupDocker @('ps','-a','--format','{{.Names}}'))
        if ($pgMatches -ccontains $PgContainer) {
            if ((Get-BackupProject $PgContainer) -cne $project) { throw 'PostgreSQL belongs to another project.' }
        } elseif ($PgContainer -ceq 'factorix-postgres') {
            $PgContainer = ''
        } else { throw 'Configured PostgreSQL container not found.' }
    }
    $installation = "$project/$AppContainer/$PgContainer/$TdContainer/$PgDb"
    [void][IO.Directory]::CreateDirectory($stage)
    Write-Host '[1/5] PostgreSQL'
    $pg = $PgContainer
    $pgPath = "/tmp/factorix-$id.dump"
    try {
        if ($pg) {
            Invoke-BackupDocker @('exec',$pg,'pg_dump','-U',$PgUser,'-Fc','-f',$pgPath,'-d',$PgDb) | Out-Null
            Invoke-BackupDocker @('exec',$pg,'pg_restore','--list',$pgPath) | Out-Null
        } else {
            $pg = $AppContainer
            $db = "$(Invoke-BackupDocker @('exec',$pg,'sh','-ec','printenv POSTGRES_DB || :'))".Trim()
            if (-not $db) { $db = $PgDb }
            if ($db -notmatch '^[a-zA-Z0-9_]+$') { throw 'Invalid embedded DB name.' }
            $installation = "$project/$AppContainer/embedded/$TdContainer/$db"
            $dir = '/usr/lib/postgresql/17/bin'
            Invoke-BackupDocker @('exec','-u','postgres',$pg,"$dir/pg_dump",'-U','postgres','-Fc','-f',$pgPath,'-d',$db) | Out-Null
            Invoke-BackupDocker @('exec','-u','postgres',$pg,"$dir/pg_restore",'--list',$pgPath) | Out-Null
        }
        Copy-BackupFile $pg $pgPath (Join-Path $stage "postgres-$PgDb.dump")
    } finally {
        if ($pg) { Invoke-BackupDocker @('exec',$pg,'rm','-f',$pgPath) | Out-Null }
    }

    Write-Host '[2/5] TDengine'
    $tdPath = "/tmp/factorix-td-$id"
    $tdOut = [IO.Directory]::CreateDirectory((Join-Path $stage 'tdengine')).FullName
    try {
        Invoke-BackupDocker @('exec',$TdContainer,'mkdir','-m','700',$tdPath) | Out-Null
        Invoke-BackupDocker @('exec',$TdContainer,'taosdump','-o',$tdPath) | Out-Null
        Invoke-BackupDocker @('cp',"$($TdContainer):$tdPath/.",$tdOut) | Out-Null
        $dbs = @(Get-ChildItem -LiteralPath $tdOut -Directory)
        if ($dbs.Count -eq 0) { throw 'No TDengine database dumps found.' }
        foreach ($d in $dbs) {
            Assert-BackupFile (Join-Path $d.FullName 'db.sql')
            if (-not (Test-Path -LiteralPath (Join-Path $d.FullName 'backup_complete.flag') -PathType Leaf)) {
                throw "TDengine backup incomplete: $($d.Name)"
            }
        }
    } finally {
        Invoke-BackupDocker @('exec',$TdContainer,'rm','-rf',$tdPath) | Out-Null
    }
    Write-Host '[3/5] Acquisition spool and last known configuration'
    $acq = [IO.Directory]::CreateDirectory((Join-Path $stage 'acquisition')).FullName
    $spool = "/tmp/factorix-$id.sqlite"
    $snapshot = @'
from pathlib import Path
import json, os, sqlite3, sys
src = Path("/data/acquisition/spool.sqlite")
try:
    src.stat()
except FileNotFoundError:
    print(json.dumps({"exists": False}))
else:
    os.umask(0o077)
    s = sqlite3.connect(src.as_uri()+"?mode=ro", uri=True)
    d = sqlite3.connect(sys.argv[1])
    try:
        s.backup(d)
        if d.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise RuntimeError("spool integrity check failed")
        counts = dict(d.execute("SELECT state, COUNT(*) FROM spool GROUP BY state"))
        print(json.dumps({"exists": True, "size_bytes": Path(sys.argv[1]).stat().st_size, "counts": counts}))
    finally:
        d.close()
        s.close()
'@
    $b64 = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($snapshot))
    try {
        $status = Invoke-BackupDocker @('exec',$AppContainer,'python','-c',"import base64; exec(base64.b64decode('$b64'))",$spool)
        $info = $status | ConvertFrom-Json
        if ($info.exists -isnot [bool]) { throw 'Invalid spool snapshot status.' }
        $status | Set-Content -LiteralPath (Join-Path $acq 'spool_status.json') -Encoding UTF8
        if ($info.exists) {
            Copy-BackupFile $AppContainer $spool (Join-Path $acq 'spool.sqlite')
        }
    } finally {
        Invoke-BackupDocker @('exec',$AppContainer,'rm','-f',$spool) | Out-Null
    }

    $lkg = $null
    foreach ($candidate in @('lkg-config.json','lkg_config.json')) {
        $path = "/data/acquisition/$candidate"
        if ((Get-RemoteFileState $path) -eq 'present') {
            Copy-BackupFile $AppContainer $path (Join-Path $acq $candidate)
            $lkg = $candidate
            break
        }
    }
    Write-Host '[4/5] TLS identity'
    $tls = [IO.Directory]::CreateDirectory((Join-Path $stage 'tls')).FullName
    $hasTls = (Get-RemoteFileState '/data/tls') -eq 'present'
    if ($hasTls) {
        foreach ($file in @('server.crt','server.key','fingerprint.sha256')) {
            Copy-BackupFile $AppContainer "/data/tls/$file" (Join-Path $tls $file)
        }
    } else {
        'TLS directory absent on source' | Set-Content -LiteralPath (Join-Path $tls 'MISSING.txt') -Encoding UTF8
    }

    Write-Host '[5/5] Verify and publish component backup'
    $manifest = Join-Path $stage 'SHA256SUMS.txt'
    $lines = @(Get-ChildItem -LiteralPath $stage -Recurse -File -Force | Sort-Object FullName | ForEach-Object {
        $rel = $_.FullName.Substring($stage.Length + 1).Replace('\','/')
        $hash = (Get-FileHash -LiteralPath $_.FullName -Algorithm SHA256).Hash.ToLowerInvariant()
        "$hash  $rel"
    })
    [IO.File]::WriteAllLines($manifest, [string[]]$lines, [Text.UTF8Encoding]::new($false))
    Assert-BackupFile $manifest
    @{
        directory=$name; installation=$installation; manifest=(Get-FileHash -LiteralPath $manifest -Algorithm SHA256).Hash
        spool=$info.exists; last_known_config=$lkg; tls=$hasTls; databases=@($dbs.Name); coordinated_restore=$false
    } | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $stage 'COMPLETE.json') -Encoding UTF8
    $target = Join-Path $root $name
    [IO.Directory]::Move($stage,$target)
    Remove-OldBackups
    Write-Host "Backup complete: $target (component snapshots only)"
    Write-Host 'Retain the separate data key. Mark a verified restore point with KEEP to exclude it from rotation.'
} finally {
    $lock.Dispose()
    if (Test-Path -LiteralPath $stage) {
        Write-Warning "Unpublished partial backup retained for review in $stage"
    }
}

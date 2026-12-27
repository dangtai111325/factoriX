# Contract tests. No real container commands or appliance files are used.
param([string]$ScriptPath = (Join-Path $PSScriptRoot '../../infrastructure/docker/backup_appliance.ps1'))
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$root = Join-Path ([IO.Path]::GetTempPath()) ('fx-backup-test-' + [guid]::NewGuid().ToString('N'))
$source = "$root-source"
[void][IO.Directory]::CreateDirectory($root)
[IO.File]::WriteAllText($source,'sample payload')
$hash = (Get-FileHash -LiteralPath $source -Algorithm SHA256).Hash
$fake = @{ scenario='ok'; copies=0; project='alpha' }
function Invoke-FixtureDocker {
    $global:LASTEXITCODE = 0
    $line = $args -join ' '
    if ($args[0] -eq 'inspect') {
        $p = $fake.project
        if ($fake.scenario -eq 'mixed' -and $args[-1] -eq 'factorix-tdengine') { $p='other' }
        return 'true|{"com.docker.compose.project":"' + $p + '"}'
    }
    if ($args[0] -eq 'ps') { return 'factorix-postgres' }
    if ($args[0] -eq 'exec') {
        if ($fake.scenario -eq 'index' -and $line -like '*pg_restore*') { $global:LASTEXITCODE=1; return }
        if ($line -like '*sha256sum*') { return "$hash  fixture" }
        if ($line -like '*python -c*') {
            if ($args[-1] -like '/tmp/*.sqlite') {
                if ($fake.scenario -eq 'fresh') { return '{"exists":false}' }
                return '{"exists":true,"counts":{"PENDING":3}}'
            }
            if ($fake.scenario -eq 'probe') { $global:LASTEXITCODE=1; return }
            if ($fake.scenario -eq 'fresh') { return 'missing' }
            return 'present'
        }
        return
    }
    if ($args[0] -ne 'cp') { throw "Unexpected command: $line" }
    $fake.copies++
    if ($fake.scenario -in @("cp$($fake.copies)",'all')) { $global:LASTEXITCODE=1; return }
    $dest = $args[-1]
    if ($args[1] -like '*factorix-td-*') {
        if ($fake.scenario -eq 'empty') { return }
        $dbdir = [IO.Directory]::CreateDirectory((Join-Path $dest 'fixture_db')).FullName
        Copy-Item -LiteralPath $source -Destination (Join-Path $dbdir 'db.sql')
        if ($fake.scenario -ne 'no-marker') { [IO.File]::WriteAllText((Join-Path $dbdir 'backup_complete.flag'),'') }
    } elseif ($fake.scenario -eq 'corrupt') {
        [IO.File]::WriteAllText($dest,'corrupt')
    } else { Copy-Item -LiteralPath $source -Destination $dest }
}
Set-Alias docker Invoke-FixtureDocker -Scope Local
function Get-Published { Get-ChildItem -LiteralPath $root -Directory -Filter 'factorix-*' }
function Invoke-BackupCase([string]$Scenario, [bool]$ExpectFail, [int]$Keep=1, [switch]$Embedded) {
    $fake.scenario=$Scenario
    $fake.copies=0
    $opts=@{ BackupRoot=$root; KeepCount=$Keep }
    if ($Embedded) { $opts.PgContainer='' }
    $errorText=''
    $lines=[Collections.Generic.List[string]]::new()
    try { & $ScriptPath @opts *>&1 | ForEach-Object { $lines.Add("$_") } }
    catch { $errorText=$_.Exception.Message }
    if ($ExpectFail -ne [bool]$errorText -or $ExpectFail -eq [bool]($lines -match 'Backup complete')) {
        throw "Unexpected result for $Scenario ($errorText) $($lines -join ' | ')"
    }
    Write-Host "PASS $Scenario (copies $($fake.copies))"
}
try {
    Invoke-BackupCase ok $false
    if ($fake.copies -ne 7) { throw 'Expected seven copies.' }
    $previous = (Get-Published).FullName
    foreach ($s in @('all','cp1','cp2','cp3','cp4','cp5','cp6','cp7','index','mixed','probe','corrupt','empty','no-marker')) {
        Invoke-BackupCase $s $true
        if (@(Get-Published).Count -ne 1 -or (Get-Published).FullName -ne $previous) { throw "Bad rotation on $s" }
    }
    Invoke-BackupCase bad-retention $true 0
    $held=[IO.File]::Open((Join-Path $root '.factorix-backup.lock'),'Open','ReadWrite','None')
    try { Invoke-BackupCase locked $true } finally { $held.Dispose() }
    Invoke-BackupCase fresh $false
    if ($fake.copies -ne 2 -or (Test-Path -LiteralPath $previous)) { throw 'Unexpected rotation or optional copy.' }
    $saved=(Get-Published).FullName
    [IO.File]::WriteAllText((Join-Path $saved 'KEEP'),'')
    Invoke-BackupCase keep $false
    Invoke-BackupCase embedded $false -Embedded
    $fake.project='bravo'
    Invoke-BackupCase different-project $false
    if (@(Get-Published).Count -ne 4 -or -not (Test-Path -LiteralPath $saved)) { throw 'Cross-project retention or KEEP failed.' }
} finally {
    if ((Split-Path -Leaf $root) -cmatch '^fx-backup-test-[a-f0-9]{32}$' -and
        [IO.Path]::GetFullPath($root).StartsWith([IO.Path]::GetFullPath([IO.Path]::GetTempPath()))) {
        Remove-Item -LiteralPath $source -Force
        Remove-Item -LiteralPath $root -Recurse -Force
    }
}

# Run only from a verified Windows-local tools snapshot, never in a Remote SSH terminal.
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [ValidateSet('init', 'build', 'publish', 'refresh', 'view', 'verify', 'accept-windows', 'import-windows-evidence')]
    [string]$Action,
    [ValidateSet('demo', 'staging')][string]$Profile,
    [string]$Version,
    [string]$Ref = 'HEAD',
    [string]$Package,
    [string]$Report,
    [string]$Approval
)
$ErrorActionPreference = 'Stop'
if ($env:OS -ne 'Windows_NT' -or $env:SSH_CONNECTION -or $env:SSH_CLIENT) {
    throw 'Run on the Windows release machine from a verified local tools snapshot (not Remote SSH or WSL).'
}
if (-not $env:FACTORIX_RELEASE_PYTHON) {
    $env:FACTORIX_RELEASE_PYTHON = Join-Path $env:LOCALAPPDATA 'FactoriXRelease\python\Scripts\python.exe'
}
if (-not $env:FACTORIX_RELEASE_PYTHON -or -not [IO.Path]::IsPathRooted($env:FACTORIX_RELEASE_PYTHON)) {
    throw 'Set FACTORIX_RELEASE_PYTHON to the absolute path of the verified local Python environment executable.'
}
$python = Get-Item -LiteralPath $env:FACTORIX_RELEASE_PYTHON
if ($python.PSIsContainer -or $python.Name -ne 'python.exe' -or ($python.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
    throw 'FACTORIX_RELEASE_PYTHON must refer to the verified local python.exe.'
}
$arguments = @($Action)
if ($Action -in @('init', 'publish', 'refresh', 'accept-windows', 'import-windows-evidence')) {
    if (-not $Profile) { throw "Specify -Profile demo or staging for $Action." }
    $arguments += @('--profile', $Profile)
}
if ($Action -in @('build', 'publish', 'accept-windows', 'import-windows-evidence')) {
    if ($Version -notmatch '^[0-9]+\.[0-9]+\.[0-9]+(?:-[A-Za-z0-9]+(?:[.-][A-Za-z0-9]+)*)?$') {
        throw 'Specify a release version such as 1.0.0 or 1.0.0-rc.1.'
    }
    $arguments += @('--version', $Version)
}
if ($Action -eq 'build') {
    if ($Ref -cnotmatch '^(HEAD|[0-9a-f]{40})$') { throw 'Use HEAD or a full lowercase commit SHA.' }
    $arguments += @('--ref', $Ref)
}
if ($Action -eq 'verify') {
    if (-not $Package -or $Package -match '["\r\n]' -or -not [IO.Path]::IsPathRooted($Package)) { throw 'Specify an absolute installer ZIP path.' }
    $arguments += @('--package', $Package)
}
if ($Action -eq 'import-windows-evidence') {
    if (-not $Report -or $Report -match '["\r\n]' -or -not [IO.Path]::IsPathRooted($Report)) { throw 'Specify an absolute Windows acceptance-report JSON path.' }
    $arguments += @('--report', $Report)
}
if ($Action -eq 'publish' -and $PSBoundParameters.ContainsKey('Approval')) {
    if ($Approval -match '[\r\n]') { throw 'Approval phrase must be a single line.' }
    $arguments += @('--approval', $Approval)
}
Push-Location -LiteralPath (Join-Path $PSScriptRoot '..\..')
try {
    & $python.FullName -B -m tools.release.owner @arguments
    $code = $LASTEXITCODE
} finally {
    Pop-Location
}
exit $code

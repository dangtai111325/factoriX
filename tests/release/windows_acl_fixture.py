"""Independent Windows ACL setup for ephemeral release test paths only."""
from pathlib import Path
import os
import subprocess


def current_sid() -> str:
    output = subprocess.check_output(["whoami", "/user", "/fo", "csv", "/nh"], text=True)
    sid = output.strip().rsplit(",", 1)[-1].strip().strip('"')
    assert sid.startswith("S-1-"), "unexpected whoami SID format"
    return sid


# Build the whole descriptor. Editing inherited ACEs alone can leave explicit
# entries from the runner's temporary directory policy in the fixture.
_FIXTURE_ACL = r"""
$ErrorActionPreference = 'Stop'
$path = $env:FX_TEST_ACL_TARGET
$sid = [System.Security.Principal.WindowsIdentity]::GetCurrent().User
if ($env:FX_TEST_ACL_KIND -eq 'directory') {
    $acl = New-Object System.Security.AccessControl.DirectorySecurity
    $flags = 'OICI'
} else {
    $acl = New-Object System.Security.AccessControl.FileSecurity
    $flags = ''
}
$acl.SetSecurityDescriptorSddlForm("O:$($sid.Value)D:P(A;$flags;FA;;;$($sid.Value))")
Set-Acl -LiteralPath $path -AclObject $acl
$actual = Get-Acl -LiteralPath $path
if ($actual.GetOwner([System.Security.Principal.SecurityIdentifier]) -ne $sid) {
    throw 'Unexpected fixture owner'
}
if (-not $actual.AreAccessRulesProtected -or $actual.Access.Count -ne 1) {
    throw 'Expected exactly one protected access rule'
}
"""


def set_owner_only(path: Path, is_dir: bool) -> None:
    shell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    env = {k: v for k, v in os.environ.items() if k.upper() != "PSMODULEPATH"}
    env.update(
        PSModulePath=str(shell.parent / "Modules"),
        FX_TEST_ACL_TARGET=str(path),
        FX_TEST_ACL_KIND="directory" if is_dir else "file",
    )
    subprocess.run(
        [str(shell), "-NoProfile", "-NonInteractive", "-Command", _FIXTURE_ACL],
        env=env,
        check=True,
        timeout=15,
    )

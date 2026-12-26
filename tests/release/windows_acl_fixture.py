"""Independent Windows ACL setup for ephemeral release test paths only."""
from pathlib import Path
import shutil
import subprocess


def current_sid() -> str:
    output = subprocess.check_output(["whoami", "/user", "/fo", "csv", "/nh"], text=True)
    sid = output.strip().rsplit(",", 1)[-1].strip().strip('"')
    assert sid.startswith("S-1-"), "unexpected whoami SID format"
    return sid


def set_owner_only(path: Path, is_dir: bool) -> None:
    icacls = shutil.which("icacls")
    assert icacls, "icacls is required for task-owned ACL fixture setup"
    # Elevated runners can assign the Administrators group as the default owner.
    # Explicit grants do not change ownership. The verifier requires both.
    principal = f"*{current_sid()}"
    subprocess.run(
        [icacls, str(path), "/setowner", principal, "/Q"],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )
    grant = f"{principal}:(OI)(CI)F" if is_dir else f"{principal}:F"
    subprocess.run(
        [icacls, str(path), "/inheritance:r", "/grant:r", grant, "/Q"],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )

"""Error types for the recovery package. Messages never contain secret material."""

from __future__ import annotations


class RecoveryError(Exception):
    """Base error for the recovery package."""


class FileSafetyError(RecoveryError):
    """Unsafe filesystem path, permissions, symlink or size."""


class GuardError(RecoveryError):
    """An explicit safety guard refused the operation."""


class ArchiveError(RecoveryError):
    """Base error for archive format / encryption failures."""


class ArchiveFormatError(ArchiveError):
    """Malformed archive header or unsupported format."""


class TruncatedArchiveError(ArchiveError):
    """Archive ended before its authenticated trailer/records completed."""


class TamperError(ArchiveError):
    """Authentication failed or authenticated structure was modified."""


class WrongKeyError(ArchiveError):
    """The supplied key/passphrase does not unlock this archive."""


class ManifestError(ArchiveError):
    """Manifest schema or cross-check failure."""


class CompatibilityError(RecoveryError):
    """Restore target does not satisfy the manifest compatibility contract."""


class BarrierError(RecoveryError):
    """Base error for maintenance barrier / fencing failures."""


class BarrierHeld(BarrierError):
    """Another unexpired maintenance lease is active."""


class BarrierLockUnavailable(BarrierError):
    """The distributed advisory mutex could not be acquired."""


class BarrierTimeout(BarrierError):
    """Required participants did not acknowledge the barrier in time."""


class FencedOut(BarrierError):
    """A lease/token/epoch was superseded, expired or otherwise fenced."""


class MaintenanceActive(BarrierError):
    """A participant attempted an operation while the maintenance barrier is active."""


class DockerError(RecoveryError):
    """Docker CLI operation failed (stderr is sanitized before raising)."""


class BackupError(RecoveryError):
    """Backup or restore operation failed."""


class RestoreVerificationError(RecoveryError):
    """Post-restore verification did not match the manifest."""


class KeyFileError(FileSafetyError):
    """Key or passphrase file is missing, unsafe or malformed."""

"""G3 recovery slice: coordinated encrypted backup and guarded restore.

The package is intentionally small and stdlib + ``cryptography`` only. It does not start a
daemon, does not implement custom cryptography, and never claims transparent database
encryption (TDE), HSM key custody or offsite replication.
"""

from __future__ import annotations

__all__ = ["__version__"]
__version__ = "0.1.0"

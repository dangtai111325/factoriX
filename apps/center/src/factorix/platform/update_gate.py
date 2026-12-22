"""Keep a managed candidate quiescent until its host commits the update.

The Agent is the sole writer of the control mount. A Linux abstract socket
confirms that this exact container reached preflight, including after restarts.
No port, marker file, database mutation or listener survives the process.
"""
from __future__ import annotations

import os
from pathlib import Path
import socket
import sys

MODE = Path("/run/factorix-update/mode")
PROBE = b"\0factorix-candidate-preflight"


def _mode(version: str, path: Path) -> str:
    value = path.read_bytes()
    if value == b"run\n":
        return "run"
    if version and value == f"hold:{version}\n".encode("ascii"):
        return "hold"
    raise RuntimeError("Update control does not authorize this release")


def wait_for_commit(version: str, path: Path = MODE) -> None:
    if _mode(version, path) == "run":
        return

    # Import the HTTP application without starting ASGI lifespan or any workers.
    from factorix.transport.app import app
    if not callable(app):
        raise RuntimeError("Web application failed preflight")
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as server:
        server.bind(PROBE)
        server.settimeout(0.5)
        server.listen(2)
        while _mode(version, path) == "hold":
            try:
                client, _ = server.accept()
            except TimeoutError:
                continue
            with client:
                try:
                    client.sendall(version.encode("ascii"))
                except BrokenPipeError:
                    continue


def check(version: str, path: Path = MODE) -> bool:
    try:
        if _mode(version, path) != "hold":
            return False
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.settimeout(1)
            client.connect(PROBE)
            with client.makefile("rb") as stream:
                return stream.read(128) == version.encode("ascii")
    except (OSError, RuntimeError):
        return False


if __name__ == "__main__":
    current = os.environ["FACTORIX_RELEASE_VERSION"]
    if sys.argv[1:] == ["--check"]:
        if not check(current):
            sys.exit(1)
        print(current)
    else:
        wait_for_commit(current)

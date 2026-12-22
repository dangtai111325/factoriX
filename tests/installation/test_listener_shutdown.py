"""Exercise Uvicorn's real signal replay, including ASGI shutdown failure."""
from __future__ import annotations

import os
from pathlib import Path
import signal
import subprocess
import sys

import pytest

_RUN = """
import os
import signal
import sys

import uvicorn
from serve import serve

async def app(scope, receive, send):
    assert (await receive())["type"] == "lifespan.startup"
    await send({"type": "lifespan.startup.complete"})
    os.kill(os.getpid(), signal.SIGTERM)
    assert (await receive())["type"] == "lifespan.shutdown"
    await send({"type": "lifespan.shutdown." + sys.argv[1]})
    print("shutdown observed", flush=True)

sys.exit(serve(uvicorn.Config(app, port=0, lifespan="on")))
"""


@pytest.mark.skipif(os.name != "posix", reason="appliance runs in a Linux container")
@pytest.mark.parametrize(("result", "expected"), [("complete", 0), ("failed", 1)])
def test_listener_shutdown_status(result: str, expected: int) -> None:
    pytest.importorskip("uvicorn")
    proc = subprocess.run(
        [sys.executable, "-B", "-c", _RUN, result],
        cwd=Path(__file__).resolve().parents[2] / "infrastructure/docker",
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert "shutdown observed" in proc.stdout, proc.stderr
    assert proc.returncode == expected, proc.stderr

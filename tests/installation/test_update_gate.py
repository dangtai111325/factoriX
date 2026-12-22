"""OTA preflight must never open the writer gate by itself."""
import importlib.util
import os
from pathlib import Path
import sys
import threading
import time
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location(
    "update_gate", ROOT / "apps/center/src/factorix/platform/update_gate.py"
)
gate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gate)


@pytest.mark.parametrize("mode", [b"", b"hold:1.0.1\n", b"run", b"run\nrun\n", b"invalid"])
def test_invalid_mode_never_allows_writes(tmp_path, mode):
    path = tmp_path / "mode"
    path.write_bytes(mode)
    with pytest.raises(RuntimeError):
        gate.wait_for_commit("1.0.0", path)
    assert not gate.check("1.0.0", path)


@pytest.mark.skipif(sys.platform != "linux", reason="appliance container is Linux")
def test_agent_must_release_live_probe_for_matching_candidate(tmp_path, monkeypatch):
    path = tmp_path / "mode"
    path.write_bytes(b"hold:1.0.1\n")
    monkeypatch.setitem(sys.modules, "factorix.transport.app", SimpleNamespace(app=lambda: None))
    monkeypatch.setattr(gate, "PROBE", b"\0fx-test-" + os.urandom(12))
    assert not gate.check("1.0.1", path)
    task = threading.Thread(target=gate.wait_for_commit, args=("1.0.1", path), daemon=True)
    task.start()
    try:
        deadline = time.monotonic() + 3
        while not gate.check("1.0.1", path):
            assert task.is_alive() and time.monotonic() < deadline
            time.sleep(0.01)
        assert not gate.check("1.0.0", path)
        assert task.is_alive()
    finally:
        new = tmp_path / "next"
        new.write_bytes(b"run\n")
        new.replace(path)
        task.join(3)
    assert not task.is_alive()
    assert not gate.check("1.0.1", path)
    gate.wait_for_commit("1.0.1", path)

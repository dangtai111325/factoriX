"""Keep the builder and Linux CI bound to the same complete wheel inventory."""
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[2]
DOCKER = ROOT / "infrastructure" / "docker"


def test_linux_lock_covers_inputs_and_approved_render_wheels():
    pins = {}
    for line in (DOCKER / "appliance-linux-amd64.lock").read_text().splitlines():
        if line.startswith("#"):
            continue
        assert re.fullmatch(r"[\w.-]+==[\w.+-]+ --hash=sha256:[a-f0-9]{64}", line)
        requirement, digest = line.lower().split()
        name = re.sub(r"[-_.]+", "-", requirement.split("==")[0])
        assert name not in pins
        pins[name] = (requirement, digest)
    for filename in ("requirements.txt", "requirements-render.txt"):
        for line in (DOCKER / filename).read_text().splitlines():
            if not line or line.startswith("#"):
                continue
            requirement, *approved = line.lower().split()
            name = re.sub(r"[-_.]+", "-", requirement.split("==")[0])
            selected, digest = pins[name]
            assert selected == requirement
            assert not approved or digest in approved


def test_builder_inputs_and_per_image_inventory():
    dockerfile = (ROOT / "Dockerfile").read_text()
    images = [line.split()[1] for line in dockerfile.splitlines() if line.startswith("FROM ")]
    assert len(images) == 2 and all(re.search(r"@sha256:[0-9a-f]{64}$", image) for image in images)
    assert "--require-hashes --only-binary=:all: -r /tmp/appliance.lock" in dockerfile
    assert "postgresql-17=" in dockerfile
    for filename in ("os-packages.tsv", "python-packages.txt", "node-lock.sha256"):
        assert filename in dockerfile
    assert "infrastructure/docker/appliance-linux-amd64.lock" in (ROOT / ".github/workflows/ci.yml").read_text()

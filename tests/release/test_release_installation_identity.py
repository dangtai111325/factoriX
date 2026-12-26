"""Exact-ZIP acceptance must inspect the running containers, not just local tags."""
import unittest
from pathlib import Path
from unittest.mock import Mock

from tools.release.ota_profile import ROOT_SHA256
from tools.release.validation import Acceptance, Runner, SERVICES


class ReleaseIdentityChecks(unittest.TestCase):
    def setUp(self):
        manifest = {
            "schema_version": 2,
            "version": "1.1.0",
            "source_commit": "a" * 40,
            "alembic_head": "0040_output_policy",
            "capabilities": {"ota": True},
            "images": {
                name: {
                    "alias": f"factorix/{name}:1.1.0",
                    "image_id": "sha256:" + f"{number:064x}",
                    "manifest_digest": "sha256:" + f"{number + 4:064x}",
                }
                for number, name in enumerate(SERVICES, 1)
            },
        }
        self.state = Acceptance(Runner(), Path("unused.zip"), Path("unused"), manifest)
        self.instance = {"project": "fixture", "instance_id": "fixture"}
        self.items = {
            name: {
                "Id": name,
                "Image": image["image_id"] if name == "app" else image["manifest_digest"],
                "Config": {"Labels": {
                    "com.factorix.managed": "true",
                    "com.factorix.instance-id": self.instance["instance_id"],
                    "com.factorix.release-version": manifest["version"],
                    "org.opencontainers.image.version": manifest["version"],
                    "org.opencontainers.image.revision": manifest["source_commit"],
                }},
            }
            for name, image in manifest["images"].items()
        }
        self.state._compose_containers = Mock(return_value={name: name for name in SERVICES})
        self.state.docker_json = Mock(side_effect=lambda *args: self.items[args[-1]])

    def test_container_digests_and_source_are_bound_to_manifest(self):
        observed = self.state._assert_containers(self.instance)
        self.assertEqual(set(observed["containers"]), set(SERVICES))
        for name in SERVICES:
            with self.subTest(service=name):
                image = self.items[name]["Image"]
                self.items[name]["Image"] = "sha256:" + "f" * 64
                with self.assertRaisesRegex(RuntimeError, "container image differs"):
                    self.state._assert_containers(self.instance)
                self.items[name]["Image"] = image

    def test_image_revision_and_version_must_be_present_and_exact(self):
        labels = self.items["app"]["Config"]["Labels"]
        for field in ("org.opencontainers.image.revision", "org.opencontainers.image.version"):
            with self.subTest(label=field):
                value = labels.pop(field)
                with self.assertRaisesRegex(RuntimeError, "differs"):
                    self.state._assert_containers(self.instance)
                labels[field] = "unexpected"
                with self.assertRaisesRegex(RuntimeError, "differs"):
                    self.state._assert_containers(self.instance)
                labels[field] = value

    def test_authenticated_profile_must_report_expected_release(self):
        client = Mock()
        client.post.return_value = {"status": 200}
        client.cookie.return_value = "fixture"
        self.instance["http"] = client
        for version in (None, "1.0.0"):
            with self.subTest(version=version):
                client.get.return_value = {"status": 200, "json": {"release_version": version}}
                with self.assertRaisesRegex(RuntimeError, "different release version"):
                    self.state._login(self.instance, "fixture", "fixture")
        client.get.return_value = {"status": 200, "json": {"release_version": "1.1.0"}}
        self.assertEqual(self.state._login(self.instance, "fixture", "fixture")["release_version"], "1.1.0")

    def test_build_info_matches_cli_profile_and_dual_digests(self):
        manifest = self.state.manifest
        images = manifest["images"]
        info = {
            **{field: manifest[field] for field in ("version", "source_commit", "alembic_head")},
            "platform": "linux/amd64",
            "packaging": "online",
            "images": {"app": {"alias": images["app"]["alias"], "image_id": images["app"]["image_id"]}},
            "dependency_pins": {name: image for name, image in images.items() if name != "app"},
            "ota_channel": "internal",
            "ota_root_sha256": ROOT_SHA256["internal"],
        }
        self.state._check_build_info(info)
        info["images"]["app"]["image_id"] = images["app"]["manifest_digest"]
        self.state._check_build_info(info)
        for key, value in (
            ("source_commit", "unexpected"),
            ("dependency_pins", {}),
            ("ota_root_sha256", "unexpected"),
            ("packaging", "offline"),
        ):
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.state._check_build_info({**info, key: value})

    def test_launcher_rejects_identity_drift_before_installation(self):
        fingerprint = "f" * 64
        self.state.runner.by_id["PKG-05"]["evidence"] = {"package_fingerprint": fingerprint}
        payload = {"version": "1.1.0", "package_profile": "online", "package_sha256": fingerprint}
        self.state._assert_launcher_identity(payload)
        for key in payload:
            with self.subTest(key=key), self.assertRaises(RuntimeError):
                self.state._assert_launcher_identity({**payload, key: None})

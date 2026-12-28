"""Exercise the delivery gate with local Git state and disposable evidence."""
from __future__ import annotations

import hashlib
import json
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from harness.handoff_check import REVIEW, artifacts, check


class HandoffCheck(TestCase):
    def setUp(self):
        out = TemporaryDirectory()
        self.addCleanup(out.cleanup)
        self.folder = Path(out.name)
        self.root = self.folder / "source"
        self.root.mkdir()
        self.git("init", "-q")
        self.git("commit", "--allow-empty", "-qm", "fixture")
        self.head = self.git("rev-parse", "HEAD")
        self.image = "sha256:" + "1" * 64
        (self.folder / "result.txt").write_text("example result")
        self.proof = {"status": "PASS", "evidence": "result.txt"}
        self.scope = {"items": ["A"], "targets": ["station"], "merge": True}
        run = dict(self.proof, conclusion="success", commit=self.head)
        self.results = {
            "revision": self.head,
            "items": {"A": dict(self.proof, assessment="PASS", reason="All fixtures matched")},
            "review": {key: self.proof.copy() for key in REVIEW},
            "targets": {"station": dict(self.proof, image=self.image, running_image=self.image,
                                        built=self.head, served=self.head, running=self.head,
                                        health="PASS", data_flow="PASS", browser="PASS")},
            "integration": {"merged": self.head, "synced": self.head, "candidate": self.head,
                            "premerge": run.copy(), "postmerge": run.copy()},
        }

    def git(self, *args):
        return subprocess.check_output(
            ["git", "-c", "user.name=Test", "-c", "user.email=qa@example.invalid",
             "-c", "commit.gpgsign=false", *args], cwd=self.root, text=True,
        ).strip()

    def verify(self, phase="final"):
        plan, report = self.folder / "scope.json", self.folder / "observed.json"
        plan.write_text(json.dumps(self.scope))
        report.write_text(json.dumps(self.results))
        return check(self.root, plan, report, phase)["status"]

    def test_distinct_scope_and_multiple_targets(self):
        self.assertEqual(self.verify(), "PASS")
        self.scope["targets"] += ["line-west", "line-north", "warehouse"]
        self.assertEqual(self.verify(), "FAIL")
        for name in self.scope["targets"]:
            self.results["targets"][name] = self.results["targets"]["station"].copy()
        self.assertEqual(self.verify(), "PASS")
        self.scope["items"].append("B")
        self.assertEqual(self.verify(), "FAIL")
        self.scope["items"].append("B")
        with self.assertRaises(ValueError):
            self.verify()

    def test_revision_health_and_handoff_boundaries(self):
        row = self.results["targets"]["station"]
        for key in ("running_image", "built", "running", "served", "health", "data_flow", "browser"):
            good, row[key] = row[key], "NOT_RUN"
            self.assertEqual(self.verify("candidate"), "FAIL", key)
            row[key] = good
        self.results["revision"] = "0" * 40
        self.assertEqual(self.verify("candidate"), "FAIL")

    def test_focused_success_does_not_override_partial_acceptance(self):
        item = self.results["items"]["A"]
        for value in ("PARTIAL", "FOCUSED_PASS", "SKIP", "NOT_RUN", None):
            item["assessment"] = value
            self.assertEqual(self.verify("candidate"), "FAIL")
        item.pop("assessment")
        self.assertEqual(self.verify(), "FAIL")
        item.update(assessment="PASS", reason="  ")
        self.assertEqual(self.verify(), "FAIL")

    def test_criteria_are_pinned_outside_the_checkout(self):
        path = self.folder / "criteria.md"
        path.write_bytes(b"check empty, full, replay and restart")
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        self.scope.update(criteria=path.name, criteria_sha256=digest)
        self.assertEqual(self.verify(), "FAIL")
        self.results.update(criteria_sha256=digest)
        self.assertEqual(self.verify(), "PASS")
        path.write_bytes(b"check empty")
        self.assertEqual(self.verify("candidate"), "FAIL")
        self.scope.update(criteria="../criteria.md")
        self.assertEqual(self.verify(), "FAIL")

    def test_clean_sources(self):
        self.assertEqual(len(list(artifacts(["src/a.pyc", "src/dist/a", "report.tmp", "src/main.py"]))), 3)
        (self.root / "scratch.log").write_text("leftover")
        self.assertEqual(self.verify(), "FAIL")
        self.git("add", "-f", "scratch.log")
        self.git("commit", "-qm", "temporary output")
        self.assertIn("scratch.log", list(artifacts(["scratch.log"])))
        self.assertEqual(self.verify(), "FAIL")

    def test_missing_checks_or_invalid_evidence(self):
        for change in ({"status": "BLOCKED"}, {"evidence": "../result.txt"}, {"evidence": "missing"}):
            self.results["review"]["general"] = dict(self.proof, **change)
            self.assertEqual(self.verify(), "FAIL")
        self.results["review"]["general"] = self.proof.copy()
        (self.folder / "result.txt").write_bytes(b"")
        self.assertEqual(self.verify(), "FAIL")

    def test_local_only_and_merged_ci(self):
        self.results["integration"]["postmerge"]["conclusion"] = "failure"
        self.assertEqual(self.verify("candidate"), "PASS")
        self.assertEqual(self.verify(), "FAIL")
        self.results.pop("integration")
        self.results["targets"] = {}
        self.scope.update(merge=False, targets=[])
        self.assertEqual(self.verify(), "PASS")

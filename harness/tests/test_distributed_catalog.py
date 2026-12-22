"""Small cross-checks for the product catalog, separate from the 12 routing fixtures."""
from pathlib import Path
import unittest

from harness import graph, query


ROOT = Path(__file__).resolve().parents[2]


class DistributedCatalogTest(unittest.TestCase):
    def test_software_updates_is_a_real_route(self):
        features = {item["id"]: item for item in graph.catalog(ROOT, "features")}
        feature = features["software-updates"]
        self.assertEqual(feature["status"], "implemented")
        routes = (ROOT / "apps/web/src/App.tsx").read_text(encoding="utf-8")
        self.assertIn('path="/administration/software-updates" element={<SoftwareUpdatesPage', routes)
        for path in feature["paths"] + feature["tests"]:
            self.assertTrue((ROOT / path).is_file(), path)
        for prompt in ("Software Updates agent offline", "Kiểm tra cập nhật phần mềm OTA"):
            results = query.match_flows(ROOT, prompt)
            self.assertIn("software-update-check", [item["id"] for item in results[:3]])

    def test_both_listener_roles_have_regressions(self):
        contract = next(c for c in graph.catalog(ROOT, "contracts") if c["id"] == "live-stream-ws")
        self.assertIn("apps/center/tests/unit/test_listener_reliability.py", contract["tests"])
        self.assertIn("apps/web/tests/liveStreamResync.test.ts", contract["tests"])

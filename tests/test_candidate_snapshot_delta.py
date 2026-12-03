import json
import tempfile
import unittest
from pathlib import Path

from scripts.build_incremental_candidates import build_snapshot_delta


class CandidateSnapshotDeltaTests(unittest.TestCase):
    def test_first_snapshot_has_no_comparison_baseline(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = build_snapshot_delta([{ "node_id": "a" * 64 }], Path(tmp) / "missing.json")
        self.assertFalse(result["baseline_available"])
        self.assertIsNone(result["added_count"])
        self.assertIsNone(result["removed_count"])

    def test_counts_added_removed_and_net_change_by_full_identity(self):
        with tempfile.TemporaryDirectory() as tmp:
            previous = Path(tmp) / "previous.json"
            previous.write_text(json.dumps({"nodes": [{"node_id": "a" * 64}, {"node_id": "b" * 64}]}))
            current = [{"node_id": "b" * 64}, {"node_id": "c" * 64}, {"node_id": "d" * 64}]
            result = build_snapshot_delta(current, previous)
        self.assertTrue(result["baseline_available"])
        self.assertEqual(result["previous_count"], 2)
        self.assertEqual(result["added_count"], 2)
        self.assertEqual(result["removed_count"], 1)
        self.assertEqual(result["net_change"], 1)

    def test_invalid_previous_manifest_fails_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            previous = Path(tmp) / "previous.json"
            previous.write_text(json.dumps({"nodes": [{"node_id": "short"}]}))
            with self.assertRaisesRegex(RuntimeError, "invalid or duplicate"):
                build_snapshot_delta([{ "node_id": "a" * 64 }], previous)


if __name__ == "__main__":
    unittest.main()

import hashlib
import json
import tempfile
import unittest
from pathlib import Path

import yaml

from scripts.prune_candidate_pool import prune_and_refresh
from scripts.source_snapshots import node_fingerprint


class SourcePoolReceiptTests(unittest.TestCase):
    def test_all_failed_receipt_can_empty_pool_and_finish(self):
        node = {"name": "dead", "type": "ss", "server": "dead.example", "port": 443}
        fingerprint = node_fingerprint(node)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "candidate"
            root.mkdir()
            pool_path = root / "pool.yaml"
            manifest_path = root / "manifest.json"
            receipt_path = root / "receipt.json"
            candidate_bytes = yaml.safe_dump({"proxies": [node]}, sort_keys=False).encode()
            digest = hashlib.sha256(candidate_bytes).hexdigest()
            manifest = {
                "schema_version": 1,
                "candidate_sha256": digest,
                "nodes": [{"node_id": fingerprint, "fingerprint": fingerprint,
                           "name": node["name"], "sources": ["source-001"]}],
            }
            pool_path.write_bytes(candidate_bytes)
            manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
            (root / "pool-manifest.json").write_text(json.dumps({
                "nodes": [{"fingerprint": fingerprint, "node_id": fingerprint,
                           "name": node["name"], "sources": ["source-001"]}]
            }), encoding="utf-8")
            (root / "probe-state.json").write_text(json.dumps({
                "schema_version": 1, "nodes": {fingerprint: {"status": "pending"}}
            }), encoding="utf-8")
            receipt_path.write_text(json.dumps({
                "task_id": "all-failed-receipt",
                "candidate_sha256": digest,
                "results": [{"node_id": fingerprint, "status": "failed"}],
            }), encoding="utf-8")

            prune_and_refresh(pool_path, manifest_path, receipt_path)

            self.assertEqual(yaml.safe_load(pool_path.read_text())["proxies"], [])
            self.assertEqual(yaml.safe_load((root / "subscription.yaml").read_text())["proxies"], [])
            updated_manifest = json.loads(manifest_path.read_text())
            self.assertEqual(updated_manifest["nodes"], [])
            self.assertEqual(updated_manifest["candidate_sha256"],
                             hashlib.sha256((root / "subscription.yaml").read_bytes()).hexdigest())
            state = json.loads((root / "probe-state.json").read_text())
            self.assertNotIn(fingerprint, state["nodes"])

    def test_receipt_keeps_only_passed_nodes_in_live_pool(self):
        a = {"name": "a", "type": "ss", "server": "one.example", "port": 443}
        b = {"name": "b", "type": "ss", "server": "two.example", "port": 443}
        c = {"name": "c", "type": "ss", "server": "old.example", "port": 443}
        d = {"name": "d", "type": "ss", "server": "three.example", "port": 443}
        proxies = [a, b, d]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "candidate"
            root.mkdir()
            pool_path = root / "pool.yaml"
            manifest_path = root / "manifest.json"
            receipt_path = root / "receipt.json"
            state_path = root / "probe-state.json"
            pool_manifest_path = root / "pool-manifest.json"

            pool_path.write_text(yaml.safe_dump({"proxies": proxies}, sort_keys=False), encoding="utf-8")
            fingerprints = [node_fingerprint(p) for p in proxies]
            stale_fingerprint = node_fingerprint(c)
            pool_manifest_path.write_text(json.dumps({"nodes": [
                {"fingerprint": fp, "node_id": fp, "name": p["name"], "sources": ["source-001"]}
                for p, fp in zip(proxies, fingerprints)
            ]}), encoding="utf-8")
            state_path.write_text(json.dumps({"schema_version": 1, "nodes": {
                fp: {"status": "pending"} for fp in fingerprints
            }}), encoding="utf-8")
            candidate = {"proxies": proxies}
            candidate_bytes = yaml.safe_dump(candidate, allow_unicode=True, sort_keys=False).encode()
            manifest = {
                "schema_version": 1,
                "candidate_sha256": hashlib.sha256(candidate_bytes).hexdigest(),
                "nodes": [
                    {"node_id": fp, "fingerprint": fp, "name": p["name"], "sources": ["source-001"]}
                    for p, fp in zip(proxies, fingerprints)
                ] + [
                    {"node_id": stale_fingerprint, "fingerprint": stale_fingerprint, "name": c["name"], "sources": ["source-001"]}
                ],
            }
            manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
            receipt_path.write_text(json.dumps({"task_id": "receipt-1", "candidate_sha256": hashlib.sha256(candidate_bytes).hexdigest(), "results": [
                {"node_id": fingerprints[0], "status": "passed"},
                {"node_id": fingerprints[1], "status": "confirmed_dead"},
                {"node_id": fingerprints[2], "status": "failed"},
                {"node_id": stale_fingerprint, "status": "passed"},
            ]}), encoding="utf-8")

            prune_and_refresh(pool_path, manifest_path, receipt_path)

            pool_after = yaml.safe_load(pool_path.read_text(encoding="utf-8"))
            queue_after = yaml.safe_load((root / "subscription.yaml").read_text(encoding="utf-8"))
            queue_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            state_after = json.loads(state_path.read_text(encoding="utf-8"))
            self.assertEqual(pool_after["proxies"], [a])
            self.assertEqual([p["server"] for p in queue_after["proxies"]], ["one.example"])
            self.assertEqual([item["node_id"] for item in queue_manifest["nodes"]],
                             [fingerprints[0]])
            self.assertEqual(queue_manifest["candidate_sha256"],
                             hashlib.sha256((root / "subscription.yaml").read_bytes()).hexdigest())
            self.assertEqual(set(state_after["nodes"]), {fingerprints[0]})
            self.assertEqual(state_after["nodes"][fingerprints[0]]["status"], "passed")


    def test_receipt_restores_passed_nodes_missing_from_live_pool(self):
        a = {"name": "a", "type": "ss", "server": "one.example", "port": 443}
        b = {"name": "b", "type": "ss", "server": "two.example", "port": 443}
        c = {"name": "c", "type": "ss", "server": "three.example", "port": 443}
        candidate = {"proxies": [a, b, c]}
        candidate_bytes = yaml.safe_dump(candidate, allow_unicode=True, sort_keys=False).encode()
        fingerprints = [node_fingerprint(p) for p in [a, b, c]]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "candidate"
            root.mkdir()
            pool_path = root / "pool.yaml"
            manifest_path = root / "manifest.json"
            receipt_path = root / "receipt.json"
            candidate_path = root / "receipt-candidate.yaml"
            pool_path.write_text(yaml.safe_dump({"proxies": [a]}, sort_keys=False), encoding="utf-8")
            candidate_path.write_bytes(candidate_bytes)
            (root / "pool-manifest.json").write_text(json.dumps({"nodes": [
                {"fingerprint": fingerprints[0], "node_id": fingerprints[0],
                 "name": "a", "sources": ["source-001"]}
            ]}), encoding="utf-8")
            (root / "probe-state.json").write_text(json.dumps({
                "schema_version": 1,
                "nodes": {fingerprints[0]: {"status": "pending"}}
            }), encoding="utf-8")
            digest = hashlib.sha256(candidate_bytes).hexdigest()
            manifest = {
                "schema_version": 1,
                "candidate_sha256": digest,
                "nodes": [
                    {"node_id": fp, "fingerprint": fp, "name": proxy["name"],
                     "sources": ["source-001"]}
                    for proxy, fp in zip([a, b, c], fingerprints)
                ],
            }
            manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
            receipt_path.write_text(json.dumps({
                "task_id": "receipt-with-missing-passed-nodes",
                "candidate_sha256": digest,
                "results": [
                    {"node_id": fingerprints[0], "status": "passed"},
                    {"node_id": fingerprints[1], "status": "passed"},
                    {"node_id": fingerprints[2], "status": "failed"},
                ],
            }), encoding="utf-8")

            prune_and_refresh(pool_path, manifest_path, receipt_path, candidate_path)

            pool_after = yaml.safe_load(pool_path.read_text(encoding="utf-8"))
            self.assertEqual([p["name"] for p in pool_after["proxies"]], ["a", "b"])
            pool_meta = json.loads((root / "pool-manifest.json").read_text(encoding="utf-8"))
            self.assertEqual([n["node_id"] for n in pool_meta["nodes"]], fingerprints[:2])
            state = json.loads((root / "probe-state.json").read_text(encoding="utf-8"))
            self.assertEqual({fp: rec["status"] for fp, rec in state["nodes"].items()},
                             {fingerprints[0]: "passed", fingerprints[1]: "passed"})
            queue = yaml.safe_load((root / "subscription.yaml").read_text(encoding="utf-8"))
            self.assertEqual([p["name"] for p in queue["proxies"]], ["a", "b"])


if __name__ == "__main__":
    unittest.main()

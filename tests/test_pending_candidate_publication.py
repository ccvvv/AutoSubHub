import unittest

from scripts.build_incremental_candidates import pending_candidate_pairs
from scripts.source_snapshots import node_fingerprint


class PendingCandidatePublicationTests(unittest.TestCase):
    def setUp(self):
        self.old_pending = {"name": "old-pending", "type": "ss", "server": "old.example", "port": 443}
        self.new_pending = {"name": "new-pending", "type": "ss", "server": "new.example", "port": 443}
        self.passed = {"name": "already-passed", "type": "ss", "server": "passed.example", "port": 443}
        self.failed = {"name": "failed", "type": "ss", "server": "failed.example", "port": 443}

    def pool(self):
        proxies = [self.old_pending, self.new_pending, self.passed, self.failed]
        return {
            "proxies": proxies,
            "nodes": [
                {"fingerprint": node_fingerprint(proxy), "sources": [proxy["name"]]}
                for proxy in proxies
            ],
        }

    def test_keeps_older_pending_nodes_in_next_published_batch(self):
        state = {
            node_fingerprint(self.old_pending): {"status": "pending"},
            node_fingerprint(self.new_pending): {"status": "pending"},
            node_fingerprint(self.passed): {"status": "passed"},
            node_fingerprint(self.failed): {"status": "failed"},
        }
        pairs = pending_candidate_pairs(self.pool(), state)
        self.assertEqual([proxy["name"] for proxy, _ in pairs], ["old-pending", "new-pending"])

    def test_excludes_passed_nodes(self):
        state = {
            node_fingerprint(self.old_pending): {"status": "passed"},
            node_fingerprint(self.new_pending): {"status": "pending"},
            node_fingerprint(self.passed): {"status": "passed"},
            node_fingerprint(self.failed): {"status": "pending"},
        }
        pairs = pending_candidate_pairs(self.pool(), state)
        self.assertEqual([proxy["name"] for proxy, _ in pairs], ["new-pending", "failed"])

    def test_rejects_pool_manifest_mismatch(self):
        pool = self.pool()
        pool["nodes"][0]["fingerprint"] = "0" * 64
        with self.assertRaisesRegex(RuntimeError, "fingerprint"):
            pending_candidate_pairs(pool, {})


if __name__ == "__main__":
    unittest.main()

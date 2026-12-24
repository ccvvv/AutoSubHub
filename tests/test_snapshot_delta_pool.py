import unittest

from scripts.source_snapshots import (
    apply_source_response,
    build_incremental_pool,
    node_fingerprint,
)


def proxy(name, server, port=443):
    return {
        "name": name, "type": "ss", "server": server, "port": port,
        "cipher": "aes-128-gcm", "password": "test",
    }


def snapshot(source_id, url, nodes):
    value, _ = apply_source_response(
        None, source_id, url, 200, nodes
    )
    return value


class SnapshotDeltaPoolTests(unittest.TestCase):
    def test_clean_bootstrap_adds_all_nodes_once(self):
        a = snapshot("source-001", "https://feed.example/a", [
            proxy("a", "a.example"), proxy("b", "b.example")
        ])
        pool, queue = build_incremental_pool(
            {"source-001": a}, {}, {"proxies": []}
        )
        self.assertEqual(len(pool["proxies"]), 2)
        self.assertEqual(len(queue["proxies"]), 2)

        # The same unchanged snapshot creates no new queue entries.
        pool2, queue2 = build_incremental_pool(
            {"source-001": a}, {"source-001": a}, pool,
            existing_nodes=pool["nodes"],
        )
        self.assertEqual(len(pool2["proxies"]), 2)
        self.assertEqual(queue2["proxies"], [])

    def test_changed_snapshot_requeues_all_latest_nodes_from_changed_source(self):
        old = snapshot("source-001", "https://feed.example/a", [
            proxy("old", "old.example")
        ])
        new, changed = apply_source_response(
            old, "source-001", "https://feed.example/a", 200,
            [proxy("old-renamed", "old.example"), proxy("new", "new.example")],
        )
        self.assertTrue(changed)
        existing = {"proxies": [proxy("old", "old.example")]}
        existing_meta = [{
            "node_id": node_fingerprint(existing["proxies"][0]),
            "fingerprint": node_fingerprint(existing["proxies"][0]),
            "name": "old", "sources": ["source-001"],
        }]
        pool, queue = build_incremental_pool(
            {"source-001": new}, {"source-001": old}, existing,
            existing_nodes=existing_meta,
        )
        self.assertEqual({p["server"] for p in pool["proxies"]},
                         {"old.example", "new.example"})
         self.assertEqual({p["server"] for p in queue["proxies"]}, {"old.example", "new.example"})

    def test_new_nodes_are_deduplicated_across_sources_and_against_current_pool(self):
        old_a = snapshot("source-001", "https://feed.example/a", [
            proxy("old", "old.example")
        ])
        old_b = snapshot("source-002", "https://feed.example/b", [
            proxy("old", "old.example")
        ])
        new_a, _ = apply_source_response(
            old_a, "source-001", "https://feed.example/a", 200,
            [proxy("old", "old.example"), proxy("shared-a", "shared.example"),
             proxy("already-in-pool", "pool.example")],
        )
        new_b, _ = apply_source_response(
            old_b, "source-002", "https://feed.example/b", 200,
            [proxy("old", "old.example"), proxy("shared-b", "shared.example")],
        )
        current = {"proxies": [proxy("pool-existing", "pool.example")]}
        pool, queue = build_incremental_pool(
            {"source-001": new_a, "source-002": new_b},
            {"source-001": old_a, "source-002": old_b},
            current,
        )
        self.assertEqual(len(pool["proxies"]), 2)
        self.assertEqual({p["server"] for p in queue["proxies"]}, {"old.example", "shared.example"})
        self.assertEqual(
            set(queue["nodes"][0]["sources"]),
            {"source-001", "source-002"},
        )

    def test_node_can_reenter_after_it_was_absent_from_source_snapshot(self):
        old = snapshot("source-001", "https://feed.example/a", [
            proxy("other", "other.example")
        ])
        reappeared, _ = apply_source_response(
            old, "source-001", "https://feed.example/a", 200,
            [proxy("other", "other.example"), proxy("returned", "returned.example")],
        )
        pool, queue = build_incremental_pool(
            {"source-001": reappeared}, {"source-001": old}, {"proxies": []}
        )
        self.assertEqual([p["server"] for p in queue["proxies"]], ["returned.example", "other.example"])

    def test_old_failed_probe_record_does_not_block_a_new_snapshot_delta(self):
        # Failed receipt records are not an eligibility blacklist. Once the
        # failed node has been removed from the live pool, it may re-enter
        # when it is absent from the previous source snapshot and appears again.
        failed_node = proxy("returned", "returned.example")
        previous = snapshot("source-001", "https://feed.example/a", [
            proxy("other", "other.example")
        ])
        current = snapshot("source-001", "https://feed.example/a", [
            proxy("other", "other.example"), failed_node
        ])
        historical_probe_state = {
            node_fingerprint(failed_node): {
                "status": "temporarily_failed",
                "result": "failed",
                "receipt_id": "old-receipt",
            }
        }
        # The production incremental-pool API deliberately has no probe-state
        # argument: only source snapshot delta and current pool govern admission.
        pool, queue = build_incremental_pool(
            {"source-001": current},
            {"source-001": previous},
            {"proxies": []},
        )
        self.assertIn(node_fingerprint(failed_node), historical_probe_state)
        self.assertEqual({p["server"] for p in queue["proxies"]}, {"other.example", "returned.example"})
        self.assertEqual({p["server"] for p in pool["proxies"]}, {"other.example", "returned.example"})

    def test_source_url_change_starts_a_new_snapshot_baseline(self):
        old = snapshot("source-001", "https://feed.example/old", [
            proxy("old", "old.example")
        ])
        current = snapshot("source-001", "https://feed.example/new", [
            proxy("new", "new.example")
        ])
        _, queue = build_incremental_pool(
            {"source-001": current}, {"source-001": old}, {"proxies": []}
        )
        self.assertEqual([p["server"] for p in queue["proxies"]], ["new.example"])


if __name__ == "__main__":
    unittest.main()

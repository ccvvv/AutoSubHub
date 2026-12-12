import unittest

from scripts.source_snapshots import (
    apply_source_response,
    apply_completed_receipt,
    build_queue_from_pool,
    can_retain_previous_snapshot,
    node_fingerprint,
    reconcile_sources,
    retain_eligible_pool_nodes,
    snapshot_new_fingerprints,
)


def proxy(name, server, port=443):
    return {"name": name, "type": "ss", "server": server, "port": port,
            "cipher": "aes-128-gcm", "password": "test"}


def snapshot(source_id, nodes, previous=None):
    return apply_source_response(
        previous, source_id, f"https://feed.example/{source_id}", 200, nodes
    )[0]


def delta(current, previous):
    return snapshot_new_fingerprints(current, previous)


def pool_pair(pool):
    return {"proxies": pool["proxies"], "nodes": pool["nodes"]}


class SourceSnapshotTests(unittest.TestCase):
    def test_304_reuses_snapshot_without_creating_additions(self):
        old = snapshot("source-001", [proxy("a", "a.example")])
        unchanged, changed = apply_source_response(
            old, "source-001", "https://feed.example/source-001", 304
        )
        self.assertFalse(changed)
        self.assertEqual(unchanged["nodes"], old["nodes"])
        self.assertEqual(delta({"source-001": unchanged}, {"source-001": old})["source-001"], set())

    def test_each_source_is_compared_only_with_its_own_snapshot(self):
        a = snapshot("source-001", [proxy("old-a", "a.example")])
        b = snapshot("source-002", [proxy("old-b", "b.example")])
        a2 = snapshot("source-001", [
            proxy("old-a", "a.example"), proxy("new-a", "new-a.example")
        ], a)
        additions = delta({"source-001": a2, "source-002": b},
                          {"source-001": a, "source-002": b})
        self.assertEqual(additions["source-001"], {node_fingerprint(proxy("new-a", "new-a.example"))})
        self.assertEqual(additions["source-002"], set())

    def test_initial_snapshots_seed_pool_and_deduplicate_across_sources(self):
        shared_a = proxy("first-name", "shared.example")
        shared_b = proxy("second-name", "shared.example")
        a = snapshot("source-001", [shared_a])
        b = snapshot("source-002", [shared_b])
        additions = delta({"source-001": a, "source-002": b}, {})
        pool, queue, state = reconcile_sources(
            {"source-001": a, "source-002": b},
            new_fingerprints_by_source=additions,
        )
        self.assertEqual(len(pool["proxies"]), 1)
        self.assertEqual(len(queue["nodes"]), 1)
        self.assertEqual(pool["nodes"][0]["sources"], ["source-001", "source-002"])
        self.assertEqual(len(state["nodes"]), 1)

    def test_new_source_duplicate_is_deduplicated_against_current_pool(self):
        shared = proxy("shared", "shared.example")
        a = snapshot("source-001", [shared])
        initial_delta = delta({"source-001": a}, {})
        pool1, _, state1 = reconcile_sources(
            {"source-001": a}, new_fingerprints_by_source=initial_delta
        )
        b = snapshot("source-002", [proxy("renamed", "shared.example")])
        current = {"source-001": a, "source-002": b}
        additions = delta(current, {"source-001": a})
        pool2, queue2, _ = reconcile_sources(
            current, state1, previous_pool=pool_pair(pool1),
            new_fingerprints_by_source=additions,
        )
        self.assertEqual(len(pool2["proxies"]), 1)
        self.assertEqual(len(queue2["nodes"]), 1)
        self.assertEqual(pool2["nodes"][0]["sources"], ["source-001", "source-002"])

    def test_old_pool_node_survives_when_any_source_still_contains_it(self):
        shared = proxy("shared", "shared.example")
        a = snapshot("source-001", [shared])
        b = snapshot("source-002", [shared])
        initial = {"source-001": a, "source-002": b}
        pool1, _, state1 = reconcile_sources(
            initial, new_fingerprints_by_source=delta(initial, {})
        )
        a2 = snapshot("source-001", [proxy("other", "other.example")], a)
        current = {"source-001": a2, "source-002": b}
        additions = delta(current, {"source-001": a, "source-002": b})
        pool2, _, state2 = reconcile_sources(
            current, state1, previous_pool=pool_pair(pool1),
            new_fingerprints_by_source=additions,
        )
        self.assertEqual({p["server"] for p in pool2["proxies"]},
                         {"shared.example", "other.example"})
        self.assertIn(node_fingerprint(shared), state2["nodes"])

    def test_removed_from_all_sources_leaves_pool_and_probe_state(self):
        old_node = proxy("old", "old.example")
        old = snapshot("source-001", [old_node])
        initial = {"source-001": old}
        pool1, _, state1 = reconcile_sources(
            initial, new_fingerprints_by_source=delta(initial, {})
        )
        old_fp = node_fingerprint(old_node)
        state1["nodes"][old_fp].update({"status": "temporarily_failed", "result": "failed"})
        replacement = snapshot("source-001", [proxy("replacement", "replacement.example")], old)
        current = {"source-001": replacement}
        additions = delta(current, initial)
        pool2, _, state2 = reconcile_sources(
            current, state1, previous_pool=pool_pair(pool1),
            new_fingerprints_by_source=additions,
        )
        self.assertEqual({p["server"] for p in pool2["proxies"]}, {"replacement.example"})
        self.assertNotIn(old_fp, state2["nodes"])

    def test_failed_fingerprint_can_reenter_after_absence_and_new_snapshot_addition(self):
        node = proxy("node", "node.example")
        old = snapshot("source-001", [node])
        initial = {"source-001": old}
        pool1, queue1, state1 = reconcile_sources(
            initial, new_fingerprints_by_source=delta(initial, {})
        )
        fingerprint = node_fingerprint(node)
        failed = apply_completed_receipt(state1, {"nodes": queue1["nodes"]}, {
            "task_id": "failed-once",
            "results": [{"node_id": fingerprint, "status": "failed"}],
        })
        absent = snapshot("source-001", [proxy("replacement", "replacement.example")], old)
        absent_map = {"source-001": absent}
        pool2, _, state2 = reconcile_sources(
            absent_map, failed, previous_pool=pool_pair({"proxies": [], "nodes": []}),
            new_fingerprints_by_source=delta(absent_map, initial),
        )
        self.assertNotIn(fingerprint, state2["nodes"])
        returned = snapshot("source-001", [node], absent)
        returned_map = {"source-001": returned}
        pool3, queue3, state3 = reconcile_sources(
            returned_map, state2, previous_pool=pool_pair(pool2),
            new_fingerprints_by_source=delta(returned_map, absent_map),
        )
        self.assertEqual(len(queue3["nodes"]), 1)
        self.assertEqual(queue3["nodes"][0]["fingerprint"], fingerprint)
        self.assertEqual(state3["nodes"][fingerprint]["status"], "pending")
        self.assertEqual(len(pool3["proxies"]), 1)

    def test_failed_node_in_unchanged_snapshot_does_not_reenter(self):
        node = proxy("failed", "failed.example")
        old = snapshot("source-001", [node])
        initial = {"source-001": old}
        pool1, queue1, state1 = reconcile_sources(
            initial, new_fingerprints_by_source=delta(initial, {})
        )
        failed = apply_completed_receipt(state1, {"nodes": queue1["nodes"]}, {
            "task_id": "failed",
            "results": [{"node_id": queue1["nodes"][0]["node_id"], "status": "failed"}],
        })
        empty_live_pool = {"proxies": [], "nodes": []}
        additions = delta({"source-001": old}, {"source-001": old})
        pool2, queue2, state2 = reconcile_sources(
            {"source-001": old}, failed, previous_pool=empty_live_pool,
            new_fingerprints_by_source=additions,
        )
        self.assertEqual(pool2["proxies"], [])
        self.assertEqual(queue2["nodes"], [])
        self.assertEqual(state2["nodes"], {})

    def test_newly_added_by_another_source_can_reenter_even_if_old_source_is_unchanged(self):
        node = proxy("failed", "failed.example")
        a = snapshot("source-001", [node])
        initial = {"source-001": a}
        pool1, queue1, state1 = reconcile_sources(
            initial, new_fingerprints_by_source=delta(initial, {})
        )
        failed = apply_completed_receipt(state1, {"nodes": queue1["nodes"]}, {
            "task_id": "failed",
            "results": [{"node_id": queue1["nodes"][0]["node_id"], "status": "failed"}],
        })
        b = snapshot("source-002", [proxy("renamed", "failed.example")])
        current = {"source-001": a, "source-002": b}
        additions = delta(current, {"source-001": a})
        pool2, queue2, state2 = reconcile_sources(
            current, failed, previous_pool={"proxies": [], "nodes": []},
            new_fingerprints_by_source=additions,
        )
        self.assertEqual(len(pool2["proxies"]), 1)
        self.assertEqual(len(queue2["nodes"]), 1)
        self.assertEqual(state2["nodes"][node_fingerprint(node)]["status"], "pending")

    def test_snapshot_without_new_nodes_keeps_only_live_pool(self):
        old_node = proxy("old", "old.example")
        old = snapshot("source-001", [old_node])
        initial = {"source-001": old}
        pool1, _, state1 = reconcile_sources(
            initial, new_fingerprints_by_source=delta(initial, {})
        )
        unchanged_delta = delta(initial, initial)
        pool2, queue2, _ = reconcile_sources(
            initial, state1, previous_pool=pool_pair(pool1),
            new_fingerprints_by_source=unchanged_delta,
        )
        self.assertEqual(pool2["proxies"], pool1["proxies"])
        self.assertEqual(queue2["proxies"], pool1["proxies"])

    def test_build_queue_uses_pool_not_historical_failure_records(self):
        node = proxy("current", "current.example")
        current = snapshot("source-001", [node])
        initial = {"source-001": current}
        pool, _, state = reconcile_sources(
            initial, new_fingerprints_by_source=delta(initial, {})
        )
        old_history = {"f" * 64: {"status": "confirmed_dead"}}
        queue, next_state = build_queue_from_pool(pool, {
            "schema_version": 1, "nodes": {**state["nodes"], **old_history}
        })
        self.assertEqual(len(queue["nodes"]), 1)
        self.assertEqual(set(next_state["nodes"]), {node_fingerprint(node)})

    def test_cloud_precheck_failure_is_removed_from_pool(self):
        passed = proxy("passed", "passed.example")
        rejected = proxy("rejected", "rejected.example")
        current = snapshot("source-001", [passed, rejected])
        initial = {"source-001": current}
        pool, _, state = reconcile_sources(
            initial, new_fingerprints_by_source=delta(initial, {})
        )
        state["nodes"][node_fingerprint(rejected)].update({
            "status": "precheck_failed", "reason": "tcp_connection_refused",
        })
        filtered, _ = retain_eligible_pool_nodes(pool, state)
        self.assertEqual({item["server"] for item in filtered["proxies"]},
                         {"passed.example"})

    def test_source_url_change_cannot_reuse_old_snapshot(self):
        old = snapshot("source-001", [proxy("a", "a.example")])
        self.assertTrue(can_retain_previous_snapshot(old, "https://feed.example/source-001"))
        self.assertFalse(can_retain_previous_snapshot(old, "https://feed.example/new-url"))

    def test_200_with_same_node_set_is_not_a_snapshot_change(self):
        node = proxy("a", "a.example")
        old = snapshot("source-001", [node])
        same, changed = apply_source_response(
            old, "source-001", "https://feed.example/source-001", 200, [node]
        )
        self.assertFalse(changed)
        self.assertEqual(delta({"source-001": same}, {"source-001": old})["source-001"], set())


if __name__ == "__main__":
    unittest.main()

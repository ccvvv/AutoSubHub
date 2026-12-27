import unittest

from scripts.source_snapshots import (
    apply_source_response, effective_changed_source_ids, reconcile_sources, node_fingerprint,
    build_queue_from_pool, build_incremental_pool, apply_completed_receipt,
    can_retain_previous_snapshot,
    retain_eligible_pool_nodes, compact_inactive_node_history,
    retain_passed_and_new_pool_nodes, build_pool_display,
)


def proxy(name, server, port=443):
    return {"name": name, "type": "ss", "server": server, "port": port,
            "cipher": "aes-128-gcm", "password": "test"}


class SourceSnapshotTests(unittest.TestCase):
    def test_compaction_keeps_failure_tombstones_but_removes_diagnostics(self):
        failed_id = "a" * 64
        removed_id = "b" * 64
        passed_id = "c" * 64
        state = {"schema_version": 1, "nodes": {
            failed_id: {
                "status": "temporarily_failed", "result": "failed",
                "reported_status": "failed", "reason": "timeout",
                "receipt_id": "receipt-1", "completed_at": "2026-01-01T00:00:00Z",
                "diagnostic": {"large": "payload"},
            },
            removed_id: {
                "status": "removed", "reason": "not_in_changed_snapshot",
                "last_seen_at": "2026-01-01T00:00:00Z",
            },
            passed_id: {"status": "passed", "result": "passed", "details": "keep"},
        }}
        compacted, count = compact_inactive_node_history(state)
        self.assertEqual(count, 2)
        self.assertEqual(compacted["nodes"][failed_id], {
            "status": "temporarily_failed", "result": "failed",
            "receipt_id": "receipt-1", "completed_at": "2026-01-01T00:00:00Z",
        })
        self.assertEqual(compacted["nodes"][removed_id], {"status": "removed"})
        self.assertEqual(compacted["nodes"][passed_id], state["nodes"][passed_id])
        # A compact tombstone still blocks the same fingerprint from re-entering.
        snapshot, _ = apply_source_response(
            None, "source-001", "https://feed.example/1", 200,
            [proxy("failed", "failed.example")],
        )
        failed_fp = node_fingerprint(proxy("failed", "failed.example"))
        compacted["nodes"][failed_fp] = compacted["nodes"].pop(failed_id)
        pool, queue, _ = reconcile_sources(
            {"source-001": snapshot}, compacted, changed_source_ids={"source-001"}
        )
        self.assertEqual(pool["proxies"], [])
        self.assertEqual(queue["nodes"], [])

    def test_304_reuses_its_own_previous_snapshot(self):
        old, _ = apply_source_response(None, "source-001", "https://feed.example/a",
                                       200, [proxy("a", "a.example")])
        kept, replaced = apply_source_response(old, "source-001", "https://feed.example/a",
                                               304, None)
        self.assertFalse(replaced)
        self.assertEqual(kept["nodes"], old["nodes"])
        self.assertEqual(kept["last_status"], 304)

    def test_changed_source_url_cannot_reuse_old_304_snapshot(self):
        old, _ = apply_source_response(None, "source-001", "https://feed.example/old",
                                       200, [proxy("a", "a.example")])
        with self.assertRaises(ValueError):
            apply_source_response(old, "source-001", "https://feed.example/new", 304)

    def test_previous_snapshot_is_retained_only_for_the_same_configured_url(self):
        old, _ = apply_source_response(None, "source-001", "https://feed.example/old",
                                       200, [proxy("a", "a.example")])
        self.assertTrue(can_retain_previous_snapshot(old, "https://feed.example/old"))
        self.assertFalse(can_retain_previous_snapshot(old, "https://feed.example/new"))

    def test_failed_or_empty_response_does_not_replace_previous_snapshot(self):
        old, _ = apply_source_response(None, "source-001", "https://feed.example/a",
                                       200, [proxy("a", "a.example")])
        for status, nodes in ((500, None), (200, []), (200, [{"name": "broken"}])):
            with self.assertRaises(ValueError):
                apply_source_response(old, "source-001", "https://feed.example/a",
                                      status, nodes)
        self.assertEqual(old["nodes"][0]["server"], "a.example")

    def test_one_source_update_and_two_304_keep_all_three_groups(self):
        a, _ = apply_source_response(None, "source-001", "https://feed.example/1",
                                     200, [proxy("a", "a.example")])
        b, _ = apply_source_response(None, "source-002", "https://feed.example/2",
                                     200, [proxy("b", "b.example")])
        c, _ = apply_source_response(None, "source-003", "https://feed.example/3",
                                     200, [proxy("c", "c.example")])
        a2, changed = apply_source_response(a, "source-001", "https://feed.example/1",
                                            200, [proxy("a-new", "new.example")])
        b2, _ = apply_source_response(b, "source-002", "https://feed.example/2", 304)
        c2, _ = apply_source_response(c, "source-003", "https://feed.example/3", 304)
        self.assertTrue(changed)
        pool, queue, _ = reconcile_sources(
            {"source-001": a2, "source-002": b2, "source-003": c2},
            generated_at="2026-01-01T00:00:00Z")
        self.assertEqual({p["server"] for p in pool["proxies"]},
                         {"new.example", "b.example", "c.example"})
        self.assertEqual(len(queue["nodes"]), 3)

    def test_same_node_from_multiple_sources_is_deduplicated_with_provenance(self):
        shared1 = proxy("first-name", "shared.example")
        shared2 = proxy("renamed", "shared.example")
        a, _ = apply_source_response(None, "source-001", "https://feed.example/1", 200, [shared1])
        b, _ = apply_source_response(None, "source-002", "https://feed.example/2", 200, [shared2])
        pool, queue, _ = reconcile_sources({"source-001": a, "source-002": b})
        self.assertEqual(len(pool["proxies"]), 1)
        self.assertEqual(len(queue["nodes"]), 1)
        self.assertEqual(pool["nodes"][0]["sources"], ["source-001", "source-002"])

    def test_node_remains_if_any_source_still_contains_it(self):
        shared = proxy("shared", "shared.example")
        a, _ = apply_source_response(None, "source-001", "https://feed.example/1", 200, [shared])
        b, _ = apply_source_response(None, "source-002", "https://feed.example/2", 200, [shared])
        pool1, _, state = reconcile_sources({"source-001": a, "source-002": b})
        state["nodes"][node_fingerprint(shared)]["status"] = "completed"
        a_empty_replacement, _ = apply_source_response(a, "source-001", "https://feed.example/1",
                                                        200, [proxy("other", "other.example")])
        pool2, queue2, state2 = reconcile_sources(
            {"source-001": a_empty_replacement, "source-002": b}, state)
        self.assertEqual(len(pool1["proxies"]), 1)
        self.assertEqual({p["server"] for p in pool2["proxies"]}, {"shared.example", "other.example"})
        self.assertEqual(len(queue2["nodes"]), 2)
        self.assertIn(node_fingerprint(shared), state2["nodes"])

    def test_node_removed_from_all_sources_leaves_pool_but_completed_history_remains(self):
        node = proxy("a", "a.example")
        a, _ = apply_source_response(None, "source-001", "https://feed.example/1", 200, [node])
        pool, queue, state = reconcile_sources({"source-001": a})
        fp = node_fingerprint(node)
        state["nodes"][fp]["status"] = "completed"
        replacement, _ = apply_source_response(a, "source-001", "https://feed.example/1",
                                                200, [proxy("b", "b.example")])
        pool2, queue2, state2 = reconcile_sources({"source-001": replacement}, state)
        self.assertEqual({p["server"] for p in pool2["proxies"]}, {"b.example"})
        self.assertEqual(len(queue2["nodes"]), 1)
        self.assertEqual(state2["nodes"][fp]["status"], "completed")

    def test_removed_tombstone_is_deleted_after_fingerprint_leaves_all_sources(self):
        node = proxy("retired", "retired.example")
        snapshot, _ = apply_source_response(
            None, "source-001", "https://feed.example/1", 200, [node]
        )
        _, _, state = reconcile_sources({"source-001": snapshot})
        fingerprint = node_fingerprint(node)
        state["nodes"][fingerprint] = {
            "status": "removed", "reason": "old_pending_node"
        }
        replacement, _ = apply_source_response(
            snapshot, "source-001", "https://feed.example/1", 200,
            [proxy("replacement", "replacement.example")],
        )
        _, _, cleaned = reconcile_sources(
            {"source-001": replacement}, state, changed_source_ids={"source-001"}
        )
        self.assertNotIn(fingerprint, cleaned["nodes"])

    def test_removed_failed_node_state_is_cleared_but_shared_failure_is_kept(self):
        node = proxy("a", "a.example")
        a, _ = apply_source_response(None, "source-001", "https://feed.example/1", 200, [node])
        b, _ = apply_source_response(None, "source-002", "https://feed.example/2", 200, [node])
        _, queue, state = reconcile_sources({"source-001": a, "source-002": b})
        fp = queue["nodes"][0]["fingerprint"]
        failed = apply_completed_receipt(state, {"nodes": queue["nodes"]}, {
            "task_id": "failed-shared",
            "results": [{"node_id": fp, "status": "failed"}],
        })
        # Removing it from one source must not clear the shared failure.
        a2, _ = apply_source_response(a, "source-001", "https://feed.example/1", 200,
                                     [proxy("other", "other.example")])
        _, _, kept = reconcile_sources({"source-001": a2, "source-002": b}, failed)
        self.assertEqual(kept["nodes"][fp]["status"], "temporarily_failed")
        self.assertEqual(kept["nodes"][fp]["reported_status"], "failed")
        # Once absent from every source, its stale failed record is retired.
        b2, _ = apply_source_response(b, "source-002", "https://feed.example/2", 200,
                                     [proxy("another", "another.example")])
        _, _, cleaned = reconcile_sources({"source-001": a2, "source-002": b2}, kept)
        self.assertNotIn(fp, cleaned["nodes"])

    def test_old_successful_node_is_retested_with_new_nodes(self):
        node = proxy("a", "a.example")
        a, _ = apply_source_response(None, "source-001", "https://feed.example/1", 200, [node])
        _, queue1, state = reconcile_sources({"source-001": a})
        state["nodes"][node_fingerprint(node)]["status"] = "completed"
        updated, _ = apply_source_response(a, "source-001", "https://feed.example/1",
                                           200, [proxy("renamed", "a.example"), proxy("new", "b.example")])
        _, queue2, _ = reconcile_sources({"source-001": updated}, state)
        self.assertEqual(len(queue1["nodes"]), 1)
        self.assertEqual({item["name"] for item in queue2["nodes"]}, {"renamed", "new"})

    def test_configuration_change_creates_a_new_fingerprint_and_queue_item(self):
        old = proxy("node", "a.example")
        new = proxy("node", "a.example", port=8443)
        a, _ = apply_source_response(None, "source-001", "https://feed.example/1", 200, [old])
        _, _, state = reconcile_sources({"source-001": a})
        state["nodes"][node_fingerprint(old)]["status"] = "completed"
        changed, _ = apply_source_response(a, "source-001", "https://feed.example/1", 200, [new])
        _, queue, _ = reconcile_sources({"source-001": changed}, state)
        self.assertEqual(len(queue["nodes"]), 1)
        self.assertEqual(queue["nodes"][0]["fingerprint"], node_fingerprint(new))


    def test_missing_probe_state_bootstraps_all_snapshots_even_after_304(self):
        self.assertEqual(
            effective_changed_source_ids(
                {"source-001": {"nodes": []}, "source-002": {"nodes": []}},
                set(),
                probe_state_exists=False,
            ),
            {"source-001", "source-002"},
        )

    def test_existing_probe_state_respects_only_actual_snapshot_changes(self):
        self.assertEqual(
            effective_changed_source_ids(
                {"source-001": {"nodes": []}, "source-002": {"nodes": []}},
                {"source-002"},
                probe_state_exists=True,
            ),
            {"source-002"},
        )

    def test_unchanged_source_keeps_passed_but_drops_old_pending_nodes(self):
        passed = proxy("passed", "passed.example")
        old_pending = proxy("old-pending", "old-pending.example")
        snapshot, _ = apply_source_response(
            None, "source-001", "https://feed.example/1", 200,
            [passed, old_pending],
        )
        _, _, state = reconcile_sources({"source-001": snapshot})
        state["nodes"][node_fingerprint(passed)]["status"] = "passed"

        pool, queue, next_state = reconcile_sources(
            {"source-001": snapshot}, state, changed_source_ids=set()
        )

        self.assertEqual(pool["proxies"], [passed])
        self.assertEqual(queue["proxies"], [passed])
        self.assertEqual(
            next_state["nodes"][node_fingerprint(old_pending)]["status"], "removed"
        )

    def test_changed_source_adds_only_new_fingerprints_and_keeps_passed_nodes(self):
        passed = proxy("passed", "passed.example")
        old_pending = proxy("old-pending", "old-pending.example")
        new_node = proxy("new", "new.example")
        snapshot, _ = apply_source_response(
            None, "source-001", "https://feed.example/1", 200,
            [passed, old_pending],
        )
        _, _, state = reconcile_sources({"source-001": snapshot})
        state["nodes"][node_fingerprint(passed)]["status"] = "passed"
        updated, changed = apply_source_response(
            snapshot, "source-001", "https://feed.example/1", 200,
            [passed, old_pending, new_node],
        )
        self.assertTrue(changed)

        pool, queue, next_state = reconcile_sources(
            {"source-001": updated}, state, changed_source_ids={"source-001"}
        )

        self.assertEqual(
            {item["server"] for item in pool["proxies"]},
            {"passed.example", "new.example"},
        )
        self.assertEqual(
            {item["server"] for item in queue["proxies"]},
            {"passed.example", "new.example"},
        )
        self.assertEqual(
            next_state["nodes"][node_fingerprint(old_pending)]["status"], "removed"
        )
        self.assertEqual(next_state["nodes"][node_fingerprint(new_node)]["status"], "pending")

    def test_published_pool_keeps_only_passed_and_current_source_delta(self):
        passed = proxy("passed", "passed.example")
        old_pending = proxy("old-pending", "old-pending.example")
        old_failed = proxy("old-failed", "old-failed.example")
        new_node = proxy("new", "new.example")
        proxies = [passed, old_pending, old_failed, new_node]
        nodes = [{
            "node_id": node_fingerprint(item),
            "fingerprint": node_fingerprint(item),
            "name": item["name"],
            "sources": ["source-001"],
        } for item in proxies]
        state = {"schema_version": 1, "nodes": {
            node_fingerprint(passed): {"status": "passed"},
            node_fingerprint(old_pending): {"status": "pending"},
            node_fingerprint(old_failed): {"status": "temporarily_failed"},
            node_fingerprint(new_node): {"status": "pending"},
        }}

        filtered = retain_passed_and_new_pool_nodes(
            {"proxies": proxies, "nodes": nodes},
            state,
            {node_fingerprint(new_node)},
        )

        self.assertEqual(
            {item["server"] for item in filtered["proxies"]},
            {"passed.example", "new.example"},
        )
        self.assertEqual(len(filtered["nodes"]), 2)

    def test_pool_display_counts_refreshed_existing_nodes_and_deduplicates_passed(self):
        passed_id = "a" * 64
        refreshed_existing_id = "b" * 64
        refreshed_new_id = "c" * 64
        rejected_id = "d" * 64
        outside_candidate_id = "e" * 64
        candidate_ids = {
            passed_id, refreshed_existing_id, refreshed_new_id, rejected_id,
        }
        state_nodes = {
            passed_id: {"status": "passed"},
            refreshed_existing_id: {"status": "pending"},
            refreshed_new_id: {"status": "pending"},
            rejected_id: {"status": "precheck_failed"},
            outside_candidate_id: {"status": "passed"},
        }

        display = build_pool_display(
            candidate_ids,
            state_nodes,
            {passed_id, refreshed_existing_id, refreshed_new_id},
        )

        self.assertEqual(display["passed_count"], 1)
        self.assertEqual(display["added_count"], 2)
        self.assertEqual(display["display_total"], 3)
        self.assertEqual(
            display["added_node_ids"],
            sorted([refreshed_existing_id, refreshed_new_id]),
        )


    def test_full_pool_queue_is_larger_than_source_delta(self):
        old_pending = proxy("old-pending", "old-pending.example")
        old_passed = proxy("old-passed", "old-passed.example")
        new_node = proxy("new", "new.example")
        url = "https://feed.example/1"
        previous, _ = apply_source_response(
            None, "source-001", url, 200, [old_pending, old_passed])
        current, _ = apply_source_response(
            previous, "source-001", url, 200,
            [old_pending, old_passed, new_node])
        existing = [old_pending, old_passed]
        existing_nodes = [{
            "node_id": node_fingerprint(item),
            "fingerprint": node_fingerprint(item),
            "name": item["name"],
            "sources": ["source-001"],
        } for item in existing]
        pool, delta = build_incremental_pool(
            {"source-001": current}, {"source-001": previous},
            {"proxies": existing}, existing_nodes=existing_nodes,
        )
        self.assertEqual([item["server"] for item in delta["proxies"]],
                         ["new.example"])
        state = {"schema_version": 1, "nodes": {
            node_fingerprint(old_pending): {"status": "pending"},
            node_fingerprint(old_passed): {"status": "passed"},
            node_fingerprint(new_node): {"status": "pending"},
        }}
        full_queue, _ = build_queue_from_pool(pool, state)
        self.assertEqual(
            {item["server"] for item in full_queue["proxies"]},
            {"old-pending.example", "old-passed.example", "new.example"},
        )

    def test_queue_rebuild_ignores_old_failure_when_node_is_still_in_live_pool(self):
        a, _ = apply_source_response(None, "source-001", "https://feed.example/1",
                                     200, [proxy("a", "a.example"), proxy("b", "b.example")])
        pool, queue, state = reconcile_sources({"source-001": a})
        manifest = {"nodes": queue["nodes"]}
        receipt = {"task_id": "receipt-1", "results": [
            {"node_id": item["node_id"], "status": status}
            for item, status in zip(queue["nodes"], ("passed", "failed"))
        ]}
        completed = apply_completed_receipt(state, manifest, receipt)
        pending, _ = build_queue_from_pool(pool, completed)
        self.assertEqual({item["node_id"] for item in pending["nodes"]},
                         {item["node_id"] for item in manifest["nodes"]})
        self.assertEqual(
            completed["nodes"][manifest["nodes"][1]["node_id"]]["status"],
            "temporarily_failed",
        )
        self.assertEqual(
            completed["nodes"][manifest["nodes"][1]["node_id"]]["result"],
            "failed",
        )
        self.assertEqual(
            completed["nodes"][manifest["nodes"][1]["node_id"]]["status"],
            "temporarily_failed",
        )
        outcomes = {v["result"] for v in completed["nodes"].values()}
        self.assertEqual(outcomes, {"passed", "failed"})
        self.assertEqual(completed["nodes"][manifest["nodes"][1]["node_id"]]["status"], "temporarily_failed")


    def test_download_prefilter_and_dns_errors_are_consumed_as_non_passed(self):
        nodes = [
            proxy("prefilter-failed", "prefilter-failed.example"),
            proxy("prefilter-error", "prefilter-error.example"),
            proxy("dns-error", "dns-error.example"),
        ]
        snapshot, _ = apply_source_response(
            None, "source-001", "https://feed.example/prefilter", 200, nodes)
        pool, queue, state = reconcile_sources({"source-001": snapshot})
        statuses = ("prefilter_failed", "prefilter_error", "dns_error")
        receipt = {
            "task_id": "prefilter-dns-errors",
            "results": [
                {"node_id": item["node_id"], "status": status}
                for item, status in zip(queue["nodes"], statuses)
            ],
        }

        completed = apply_completed_receipt(state, {"nodes": queue["nodes"]}, receipt)

        for item, reported in zip(queue["nodes"], statuses):
            record = completed["nodes"][item["node_id"]]
            self.assertEqual(record["status"], "temporarily_failed")
            self.assertEqual(record["result"], reported)
            self.assertEqual(record["reported_status"], reported)

        # The receipt consumer must persist these as non-passing lifecycle
        # outcomes. Queue rebuilding can intentionally re-test live source
        # nodes; it must not reinterpret these receipt results as approvals.
        self.assertEqual(
            {completed["nodes"][item["node_id"]]["status"] for item in queue["nodes"]},
            {"temporarily_failed"},
        )
        self.assertEqual(
            {completed["nodes"][item["node_id"]]["result"] for item in queue["nodes"]},
            set(statuses),
        )

    def test_intermediate_phone_stage_statuses_are_consumed_as_non_passed(self):
        nodes = [proxy(f"stage-{index}", f"stage-{index}.example") for index in range(4)]
        snapshot, _ = apply_source_response(
            None, "source-001", "https://feed.example/stages", 200, nodes)
        pool, queue, state = reconcile_sources({"source-001": snapshot})
        statuses = ("tcp_passed", "singbox_passed", "application_passed", "streaming_passed")
        receipt = {
            "task_id": "staged-receipt",
            "results": [
                {"node_id": item["node_id"], "status": status}
                for item, status in zip(queue["nodes"], statuses)
            ],
        }

        completed = apply_completed_receipt(state, {"nodes": queue["nodes"]}, receipt)

        for item, reported in zip(queue["nodes"], statuses):
            record = completed["nodes"][item["node_id"]]
            self.assertEqual(record["status"], "temporarily_failed")
            self.assertEqual(record["result"], reported)
            self.assertEqual(record["reported_status"], reported)

        # Intermediate stage successes are never carried forward as approved nodes.
        pending, _ = build_queue_from_pool(pool, completed)
        self.assertEqual({item["node_id"] for item in pending["nodes"]},
                         {item["node_id"] for item in queue["nodes"]})


    def test_legacy_failed_nodes_are_removed_from_pool_and_queue(self):
        a, _ = apply_source_response(None, "source-001", "https://feed.example/1",
                                     200, [proxy("a", "a.example"), proxy("b", "b.example")])
        pool, queue, state = reconcile_sources({"source-001": a})
        manifest = {"nodes": queue["nodes"]}
        receipt = {"task_id": "receipt-2", "results": [
            {"node_id": item["node_id"], "status": status}
            for item, status in zip(queue["nodes"], ("passed", "failed"))
        ]}
        completed = apply_completed_receipt(state, manifest, receipt)
        next_pool, next_queue, _ = reconcile_sources({"source-001": a}, completed)
        self.assertEqual({p["server"] for p in next_pool["proxies"]}, {"a.example"})
        self.assertEqual({p["server"] for p in next_queue["proxies"]}, {"a.example"})

    def test_legacy_failed_node_stays_removed_when_source_snapshot_is_unchanged(self):
        node = proxy("a", "a.example")
        a, _ = apply_source_response(None, "source-001", "https://feed.example/1", 200, [node])
        _, queue, state = reconcile_sources({"source-001": a})
        receipt = {"task_id": "receipt-3", "results": [
            {"node_id": queue["nodes"][0]["node_id"], "status": "failed"}
        ]}
        failed_state = apply_completed_receipt(state, {"nodes": queue["nodes"]}, receipt)
        _, next_queue, _ = reconcile_sources({"source-001": a}, failed_state)
        self.assertEqual(next_queue["nodes"], [])


    def test_source_update_queues_only_new_fingerprint_and_keeps_old_failure_removed(self):
        node = proxy("a", "a.example")
        a, _ = apply_source_response(None, "source-001", "https://feed.example/1", 200, [node])
        _, queue, state = reconcile_sources({"source-001": a})
        receipt = {"task_id": "receipt-update", "results": [{"node_id": queue["nodes"][0]["node_id"], "status": "failed"}]}
        failed = apply_completed_receipt(state, {"nodes": queue["nodes"]}, receipt)
        changed, is_changed = apply_source_response(a, "source-001", "https://feed.example/1", 200,
                                                   [node, proxy("b", "b.example")])
        self.assertTrue(is_changed)
        _, next_queue, next_state = reconcile_sources({"source-001": changed}, failed)
        self.assertEqual({item["fingerprint"] for item in next_queue["nodes"]},
                         {node_fingerprint(proxy("b", "b.example"))})
        self.assertEqual(next_state["nodes"][node_fingerprint(node)]["status"], "temporarily_failed")

    def test_every_phone_failure_is_excluded_from_reconcile_and_queue(self):
        dead = proxy("dead", "dead.example")
        alive = proxy("alive", "alive.example")
        snapshot, _ = apply_source_response(None, "source-001", "https://feed.example/1",
                                            200, [dead, alive])
        pool, queue, state = reconcile_sources({"source-001": snapshot})
        dead_id = node_fingerprint(dead)
        alive_id = node_fingerprint(alive)
        receipt = {"task_id": "confirmed-dead", "results": [
            {"node_id": dead_id, "status": "confirmed_dead"},
            {"node_id": alive_id, "status": "service_restricted"},
        ]}
        updated = apply_completed_receipt(state, {"nodes": queue["nodes"]}, receipt)
        pool2, queue2, state2 = reconcile_sources({"source-001": snapshot}, updated)
        self.assertEqual(pool2["proxies"], [])
        self.assertEqual(queue2["proxies"], [])
        self.assertEqual(state2["nodes"][alive_id]["status"], "service_restricted")
        self.assertEqual(state2["nodes"][dead_id]["status"], "confirmed_dead")

    def test_legacy_failed_state_is_migrated_to_terminal_failure(self):
        node = proxy("legacy", "legacy.example")
        snapshot, _ = apply_source_response(None, "source-001", "https://feed.example/1",
                                            200, [node])
        _, _, state = reconcile_sources({"source-001": snapshot})
        fp = node_fingerprint(node)
        state["nodes"][fp]["status"] = "failed"
        _, queue, migrated = reconcile_sources({"source-001": snapshot}, state)
        self.assertEqual(len(queue["nodes"]), 0)
        self.assertEqual(migrated["nodes"][fp]["status"], "temporarily_failed")
        self.assertEqual(migrated["nodes"][fp]["reported_status"], "failed")

    def test_200_with_same_node_set_is_not_an_update(self):
        node = proxy("a", "a.example")
        old, _ = apply_source_response(None, "source-001", "https://feed.example/1", 200, [node])
        _, changed = apply_source_response(old, "source-001", "https://feed.example/1", 200, [node])
        self.assertFalse(changed)

    def test_receipt_must_match_full_fingerprint_manifest_exactly(self):
        a, _ = apply_source_response(None, "source-001", "https://feed.example/1",
                                     200, [proxy("a", "a.example")])
        _, queue, state = reconcile_sources({"source-001": a})
        with self.assertRaises(ValueError):
            apply_completed_receipt(state, {"nodes": queue["nodes"]},
                                    {"results": []})

    def test_probe_history_does_not_filter_the_live_pool(self):
        passed = proxy("passed", "passed.example")
        pending = proxy("pending", "pending.example")
        previously_rejected = proxy("rejected", "rejected.example")
        pool, _, state = reconcile_sources({
            "source-001": apply_source_response(
                None, "source-001", "https://feed.example/1", 200,
                [passed, pending, previously_rejected],
            )[0]
        })
        state["nodes"][node_fingerprint(passed)]["status"] = "passed"
        state["nodes"][node_fingerprint(previously_rejected)].update({
            "status": "precheck_failed", "reason": "http_latency",
        })

        retained, retained_state = retain_eligible_pool_nodes(pool, state)

        self.assertEqual(
            {item["server"] for item in retained["proxies"]},
            {"passed.example", "pending.example", "rejected.example"},
        )
        self.assertEqual(len(retained["nodes"]), 3)
        self.assertEqual(
            retained_state["nodes"][node_fingerprint(previously_rejected)]["status"],
            "precheck_failed",
        )

    def test_historical_cloud_failure_does_not_exclude_a_live_pool_node(self):
        a, _ = apply_source_response(None, "source-001", "https://feed.example/1",
                                     200, [proxy("a", "a.example")])
        pool, queue, state = reconcile_sources({"source-001": a})
        fp = queue["nodes"][0]["fingerprint"]
        state["nodes"][fp].update({"status": "precheck_failed", "reason": "http_latency"})
        pending, migrated = build_queue_from_pool(pool, state)
        self.assertEqual(len(pending["nodes"]), 1)
        self.assertEqual(pending["nodes"][0]["fingerprint"], fp)
        self.assertEqual(migrated["nodes"][fp]["status"], "pending")

    def test_historical_phone_failure_does_not_exclude_a_live_pool_node(self):
        node = proxy("phone-failed-before", "phone-failed-before.example")
        snapshot, _ = apply_source_response(None, "source-001", "https://feed.example/1",
                                            200, [node])
        pool, queue, state = reconcile_sources({"source-001": snapshot})
        fp = queue["nodes"][0]["fingerprint"]
        state["nodes"][fp].update({
            "status": "temporarily_failed",
            "result": "failed",
            "reported_status": "failed",
        })
        pending, migrated = build_queue_from_pool(pool, state)
        self.assertEqual([item["fingerprint"] for item in pending["nodes"]], [fp])
        self.assertEqual(migrated["nodes"][fp]["status"], "pending")


    def test_duplicate_receipt_is_idempotent_but_conflicting_receipt_is_rejected(self):
        a, _ = apply_source_response(None, "source-001", "https://feed.example/1",
                                     200, [proxy("a", "a.example")])
        _, queue, state = reconcile_sources({"source-001": a})
        manifest = {"nodes": queue["nodes"]}
        result = {"results": [{"node_id": queue["nodes"][0]["node_id"], "status": "passed"}]}
        first = apply_completed_receipt(state, manifest, {**result, "task_id": "same"})
        second = apply_completed_receipt(first, manifest, {**result, "task_id": "same"})
        self.assertEqual(first["nodes"], second["nodes"])
        refreshed = apply_completed_receipt(first, manifest, {**result, "task_id": "different"})
        self.assertEqual(refreshed["nodes"][queue["nodes"][0]["node_id"]]["receipt_id"], "different")
        with self.assertRaises(ValueError):
            apply_completed_receipt(first, manifest, {
                "task_id": "same",
                "results": [{"node_id": queue["nodes"][0]["node_id"], "status": "failed"}],
            })


    def test_speed_rejected_node_is_removed_but_changed_config_can_reenter(self):
        node = proxy("slow", "slow.example")
        snapshot, _ = apply_source_response(
            None, "source-001", "https://feed.example/1", 200, [node])
        pool, queue, state = reconcile_sources({"source-001": snapshot})
        fingerprint = node_fingerprint(node)
        receipt = {
            "task_id": "speed-rejected-receipt",
            "results": [{"node_id": fingerprint, "status": "speed_rejected",
                         "download_speed_bps": 350000}],
        }
        rejected_state = apply_completed_receipt(
            state, {"nodes": queue["nodes"]}, receipt)
        pool2, queue2, state2 = reconcile_sources(
            {"source-001": snapshot}, rejected_state)
        self.assertEqual(pool2["proxies"], [])
        self.assertEqual(queue2["nodes"], [])
        self.assertEqual(state2["nodes"][fingerprint]["status"], "speed_rejected")
        self.assertEqual(state2["nodes"][fingerprint]["result"], "speed_rejected")

        changed, _ = apply_source_response(
            snapshot, "source-001", "https://feed.example/1", 200,
            [proxy("slow", "slow.example", port=8443)])
        _, changed_queue, changed_state = reconcile_sources(
            {"source-001": changed}, state2)
        self.assertEqual(len(changed_queue["nodes"]), 1)
        self.assertNotEqual(changed_queue["nodes"][0]["fingerprint"], fingerprint)


    def test_legacy_http_latency_record_does_not_filter_live_pool(self):
        node = proxy("latency", "latency.example")
        snapshot, _ = apply_source_response(None, "source-001", "https://feed.example/1",
                                            200, [node])
        pool, _, state = reconcile_sources({"source-001": snapshot})
        fp = node_fingerprint(node)
        state["nodes"][fp].update({
            "status": "receipt_rejected",
            "reported_status": "precheck_failed",
            "reason": "http_latency",
        })
        filtered, migrated = retain_eligible_pool_nodes(pool, state)
        self.assertEqual(filtered["proxies"], [node])
        self.assertEqual(migrated["nodes"][fp]["status"], "receipt_rejected")
        pending, rebuilt = build_queue_from_pool(filtered, migrated)
        self.assertEqual(len(pending["nodes"]), 1)
        self.assertEqual(rebuilt["nodes"][fp]["status"], "pending")

    def test_legacy_confirmed_dead_record_does_not_filter_live_pool(self):
        node = proxy("dead", "dead.example")
        snapshot, _ = apply_source_response(None, "source-001", "https://feed.example/1",
                                            200, [node])
        pool, queue, state = reconcile_sources({"source-001": snapshot})
        fp = node_fingerprint(node)
        state["nodes"][fp].update({
            "status": "receipt_rejected",
            "reported_status": "confirmed_dead",
            "result": "confirmed_dead",
        })
        filtered, migrated = retain_eligible_pool_nodes(pool, state)
        self.assertEqual(filtered["proxies"], [node])
        self.assertEqual(migrated["nodes"][fp]["status"], "receipt_rejected")
        pending, rebuilt = build_queue_from_pool(filtered, migrated)
        self.assertEqual(len(pending["nodes"]), 1)
        self.assertEqual(rebuilt["nodes"][fp]["status"], "pending")


if __name__ == "__main__":
    unittest.main()

"""Per-source subscription snapshots and a fingerprint-based incremental probe queue.

Raw subscription URLs are never persisted: only their SHA-256 identifiers are stored.
A 304 response reuses that source's previous snapshot. A failed or empty 200 response
must be rejected by the caller and must never replace a known-good snapshot.
"""
from __future__ import annotations

import hashlib
import json
from collections import OrderedDict
from datetime import datetime, timezone
from typing import Any

from scripts.node_identity import node_fingerprint


def url_fingerprint(url: str) -> str:
    return hashlib.sha256(url.encode("utf-8")).hexdigest()


def normalize_rejected_record(record: dict[str, Any]) -> dict[str, Any]:
    """Normalize legacy states; a phone failure is terminal for this fingerprint.

    Only an explicit passed result remains eligible. A changed proxy configuration
    has a new SHA-256 fingerprint and may enter the pool as a new node.
    """
    status = record.get("status")
    reported = record.get("reported_status") or record.get("result")
    reason = record.get("reason")

    if status == "receipt_rejected":
        if reported == "confirmed_dead":
            record["status"] = "confirmed_dead"
        elif reason in {"invalid_reality", "mihomo_config"}:
            record["status"] = "precheck_failed"
        elif reported == "precheck_failed" and reason == "http_latency":
            record["status"] = "precheck_failed"
        elif reported == "http_latency" and reason == "http_latency":
            record["status"] = "precheck_failed"
        elif reported == "passed":
            record["status"] = "passed"
        elif reported in {
            "temporarily_failed", "service_restricted", "test_error",
            "insufficient_data", "speed_rejected", "failed",
        }:
            record["status"] = "temporarily_failed" if reported == "failed" else reported
        else:
            record["status"] = "temporarily_failed"
    elif status == "failed":
        record.setdefault("reported_status", "failed")
        record["status"] = "temporarily_failed"
    elif status == "pending":
        # Recover older records whose lifecycle status was overwritten while
        # their original phone/cloud outcome remained in diagnostic fields.
        if reported == "precheck_failed" and reason == "http_latency":
            record["status"] = "precheck_failed"
        elif reported == "passed" or record.get("result") == "passed":
            record["status"] = "passed"
        elif reported in {
            "failed", "temporarily_failed", "service_restricted",
            "test_error", "insufficient_data", "speed_rejected", "confirmed_dead",
        }:
            record["status"] = "temporarily_failed" if reported == "failed" else reported
    elif (status == "temporarily_failed"
          and record.get("reported_status") == "precheck_failed"
          and reason == "http_latency"):
        record["status"] = "precheck_failed"
    return record


def is_terminal_precheck(record: dict[str, Any]) -> bool:
    """Return true for every failed fingerprint; only passed/new nodes survive."""
    return record.get("status") in {
        "receipt_rejected", "confirmed_dead", "precheck_failed",
        "temporarily_failed", "service_restricted", "test_error",
        "insufficient_data", "speed_rejected", "failed",
    }

def compact_inactive_node_history(state: dict[str, Any]) -> tuple[dict[str, Any], int]:
    """Strip diagnostic detail from terminal/retired nodes while preserving tombstones.

    The fingerprint key plus canonical status prevents a failed node that is still
    present in a source snapshot from being re-imported as a new candidate. Receipt
    identity/result are retained for duplicate-receipt conflict protection.
    """
    nodes = state.get("nodes")
    if not isinstance(nodes, dict):
        raise ValueError("Probe state requires a nodes object")
    compacted: dict[str, dict[str, Any]] = {}
    changed = 0
    compact_statuses = {
        "receipt_rejected", "confirmed_dead", "precheck_failed",
        "temporarily_failed", "service_restricted", "test_error",
        "insufficient_data", "speed_rejected", "failed", "removed",
    }
    for fingerprint, raw_record in nodes.items():
        if not isinstance(raw_record, dict):
            continue
        record = dict(raw_record)
        if record.get("status") in compact_statuses:
            minimal = {"status": record["status"]}
            for key in ("result", "receipt_id", "completed_at", "removed_at"):
                value = record.get(key)
                if value is not None:
                    minimal[key] = value
            if minimal != record:
                changed += 1
            record = minimal
        compacted[fingerprint] = record
    return {**state, "nodes": compacted}, changed


def retain_eligible_pool_nodes(
    pool: dict[str, Any],
    previous_state: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Remove terminal failures discovered after source reconciliation.

    The cloud Mihomo/latency precheck runs after the initial pool snapshot is
    written. Re-apply probe state before publishing so precheck failures do not
    remain in the persistent pool for one extra cycle.
    """
    proxies = pool.get("proxies")
    nodes = pool.get("nodes")
    if not isinstance(proxies, list) or not isinstance(nodes, list) or len(proxies) != len(nodes):
        raise ValueError("Candidate pool requires matching proxy and node metadata lists")
    state = previous_state if isinstance(previous_state, dict) else {}
    state_nodes = {key: dict(value) for key, value in state.get("nodes", {}).items()
                   if isinstance(value, dict)}
    kept_proxies: list[dict[str, Any]] = []
    kept_nodes: list[dict[str, Any]] = []
    for proxy, meta in zip(proxies, nodes):
        if not isinstance(proxy, dict) or not isinstance(meta, dict):
            raise ValueError("Candidate pool contains invalid proxy metadata")
        fingerprint = node_fingerprint(proxy)
        if meta.get("fingerprint") != fingerprint or meta.get("node_id") != fingerprint:
            raise ValueError("Candidate pool metadata fingerprint mismatch")
        record = normalize_rejected_record(state_nodes.get(fingerprint, {}))
        state_nodes[fingerprint] = record
        if is_terminal_precheck(record):
            continue
        kept_proxies.append(proxy)
        kept_nodes.append(meta)
    return (
        {**pool, "proxies": kept_proxies, "nodes": kept_nodes},
        {**state, "nodes": state_nodes},
    )


def can_retain_previous_snapshot(previous: dict[str, Any] | None, url: str) -> bool:
    """Only reuse a failed source's snapshot when its configured URL is unchanged."""
    return (isinstance(previous, dict)
            and previous.get("source_url_sha256") == url_fingerprint(url))


def validate_nodes(nodes: Any) -> list[dict[str, Any]]:
    if not isinstance(nodes, list) or not nodes:
        raise ValueError("Subscription snapshot is empty or has no proxy list")
    validated: list[dict[str, Any]] = []
    for index, proxy in enumerate(nodes, 1):
        if not isinstance(proxy, dict):
            raise ValueError(f"Proxy #{index} is not an object")
        if not isinstance(proxy.get("name"), str) or not proxy["name"].strip():
            raise ValueError(f"Proxy #{index} has no valid name")
        if not isinstance(proxy.get("server"), str) or not proxy["server"].strip():
            raise ValueError(f"Proxy #{index} has no valid server")
        port = proxy.get("port")
        if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
            raise ValueError(f"Proxy #{index} has an invalid port")
        validated.append(dict(proxy))
    return validated


def apply_source_response(
    previous: dict[str, Any] | None,
    source_id: str,
    url: str,
    status_code: int,
    nodes: list[dict[str, Any]] | None = None,
    headers: dict[str, str] | None = None,
    fetched_at: str | None = None,
) -> tuple[dict[str, Any], bool]:
    """Return the next snapshot and whether its node set was replaced."""
    url_hash = url_fingerprint(url)
    now = fetched_at or datetime.now(timezone.utc).isoformat()
    if status_code == 304:
        if not isinstance(previous, dict):
            raise ValueError(f"{source_id}: HTTP 304 without an existing snapshot")
        if previous.get("source_url_sha256") != url_hash:
            raise ValueError(f"{source_id}: HTTP 304 does not match the saved source URL")
        saved_nodes = validate_nodes(previous.get("nodes"))
        snapshot = dict(previous)
        snapshot.update({"checked_at": now, "last_status": 304, "nodes": saved_nodes})
        return snapshot, False
    if status_code != 200:
        raise ValueError(f"{source_id}: unexpected HTTP status {status_code}")
    clean_nodes = validate_nodes(nodes)
    snapshot = {
        "schema_version": 1,
        "source_id": source_id,
        "source_url_sha256": url_hash,
        "fetched_at": now,
        "checked_at": now,
        "last_status": 200,
        "etag": (headers or {}).get("ETag") or (headers or {}).get("etag"),
        "last_modified": (headers or {}).get("Last-Modified") or (headers or {}).get("last-modified"),
        "nodes": clean_nodes,
    }
    previous_fingerprints = {node_fingerprint(item) for item in previous.get("nodes", [])} if isinstance(previous, dict) else set()
    current_fingerprints = {node_fingerprint(item) for item in clean_nodes}
    return snapshot, previous_fingerprints != current_fingerprints



def build_queue_from_pool(
    pool: dict[str, Any],
    previous_state: dict[str, Any] | None = None,
    generated_at: str | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Rebuild the pending phone queue from the current source-derived pool."""
    now = generated_at or datetime.now(timezone.utc).isoformat()
    proxies = pool.get("proxies")
    nodes = pool.get("nodes")
    if not isinstance(proxies, list) or not isinstance(nodes, list):
        raise ValueError("Candidate pool requires proxies and node metadata lists")
    by_fingerprint = {node_fingerprint(proxy): proxy for proxy in validate_nodes(proxies)}
    if len(by_fingerprint) != len(proxies):
        raise ValueError("Candidate pool contains duplicate node fingerprints")
    if {item.get("fingerprint") for item in nodes if isinstance(item, dict)} != set(by_fingerprint):
        raise ValueError("Candidate pool manifest does not match its proxy list")

    state = previous_state if isinstance(previous_state, dict) else {}
    if state.get("schema_version", 1) != 1 or not isinstance(state.get("nodes", {}), dict):
        raise ValueError("Unsupported probe state schema")
    state_nodes = {key: dict(value) for key, value in state.get("nodes", {}).items()
                   if isinstance(value, dict)}
    queue_proxies: list[dict[str, Any]] = []
    queue_nodes: list[dict[str, Any]] = []
    used_names: set[str] = set()
    for meta in nodes:
        fingerprint = meta["fingerprint"]
        proxy = dict(by_fingerprint[fingerprint])
        record = state_nodes.get(fingerprint, {})
        # Migrate old phone receipt outcomes too: a non-passed result is terminal
        # for this exact fingerprint, even if it was stored under a legacy status.
        record = normalize_rejected_record(record)
        if is_terminal_precheck(record):
            continue
        name = str(meta.get("name") or proxy.get("name") or fingerprint[:12])
        if name in used_names:
            name = f"{name} [{fingerprint[:6]}]"
        if name in used_names:
            raise ValueError("Unable to generate unique queue node names")
        used_names.add(name)
        proxy["name"] = name
        queue_proxies.append(proxy)
        queue_nodes.append({
            "node_id": fingerprint,
            "fingerprint": fingerprint,
            "name": name,
            "sources": list(meta.get("sources") or []),
        })
        if record.get("status") == "failed":
            record["status"] = "temporarily_failed"
            if record.get("result") == "failed":
                record["reported_status"] = "failed"
                record["result"] = "temporarily_failed"
        if record.get("status") not in {
            "passed", "completed", "temporarily_failed", "service_restricted",
            "test_error", "insufficient_data", "speed_rejected",
        }:
            record["status"] = "pending"
        record["last_seen_at"] = now
        record.setdefault("first_seen_at", now)
        state_nodes[fingerprint] = record

    return (
        {"schema_version": 1, "generated_at": now, "proxies": queue_proxies,
         "nodes": queue_nodes},
        {"schema_version": 1, "updated_at": now, "nodes": state_nodes},
    )


def apply_completed_receipt(
    previous_state: dict[str, Any],
    manifest: dict[str, Any],
    receipt: dict[str, Any],
    processed_at: str | None = None,
) -> dict[str, Any]:
    """Apply phone-owned node states from a fully matched receipt."""
    nodes = manifest.get("nodes")
    results = receipt.get("results")
    if not isinstance(nodes, list) or not isinstance(results, list):
        raise ValueError("Receipt or manifest is malformed")
    by_id: dict[str, str] = {}
    for node in nodes:
        if not isinstance(node, dict):
            raise ValueError("Manifest contains an invalid node")
        node_id = node.get("node_id")
        fingerprint = node.get("fingerprint")
        if (not isinstance(node_id, str) or not isinstance(fingerprint, str)
                or len(fingerprint) != 64 or fingerprint != node_id):
            raise ValueError("Manifest is missing a verifiable full node fingerprint")
        if node_id in by_id:
            raise ValueError("Manifest contains duplicate node IDs")
        by_id[node_id] = fingerprint
    seen: set[str] = set()
    result_by_id: dict[str, dict[str, Any]] = {}
    for item in results:
        if not isinstance(item, dict):
            raise ValueError("Receipt contains an invalid result")
        node_id = item.get("node_id")
        if not isinstance(node_id, str) or node_id not in by_id or node_id in seen:
            raise ValueError("Receipt contains an unknown or duplicate node ID")
        reported_status = item.get("status")
        if reported_status in {
            "passed", "failed", "temporarily_failed", "service_restricted",
            "test_error", "insufficient_data", "confirmed_dead", "speed_rejected",
        }:
            # A fully validated current receipt is authoritative: only passed
            # nodes remain in the pool. Preserve the exact reported result below.
            normalized_status = reported_status
        else:
            raise ValueError("Receipt contains an unsupported node status")
        seen.add(node_id)
        result_by_id[node_id] = {**item, "_normalized_status": normalized_status,
                                 "_reported_status": reported_status}
    if seen != set(by_id):
        raise ValueError("Receipt does not cover the exact candidate manifest")
    now = processed_at or datetime.now(timezone.utc).isoformat()
    state = previous_state if isinstance(previous_state, dict) else {}
    state_nodes = {key: dict(value) for key, value in state.get("nodes", {}).items()
                   if isinstance(value, dict)}
    receipt_id = receipt.get("task_id") or receipt.get("receipt_id") or receipt.get("candidate_sha256")
    for node_id, fingerprint in by_id.items():
        item = result_by_id[node_id]
        record = state_nodes.get(fingerprint, {})
        if (record.get("status") == "failed"
                or (record.get("result") == "failed" and record.get("status") != "receipt_rejected")):
            record["status"] = "temporarily_failed"
            record["result"] = "temporarily_failed"
            record["reported_status"] = "failed"
        result_status = item["_normalized_status"]
        if record.get("receipt_id") == receipt_id and receipt_id:
            if record.get("result") and record.get("result") != result_status:
                raise ValueError("Duplicate receipt conflicts with the recorded node result")
            # Replaying the same receipt is idempotent.
            if record.get("result") == result_status:
                continue
        if result_status == "confirmed_dead":
            lifecycle_status = "confirmed_dead"
        elif result_status == "failed":
            lifecycle_status = "temporarily_failed"
        else:
            # Temporary, restricted, incomplete, and slow results stay eligible
            # for another phone probe; final publication still applies its own
            # explicit high-speed threshold.
            lifecycle_status = result_status
        record.update({
            "status": "passed" if result_status == "passed" else lifecycle_status,
            "result": result_status,
            "reported_status": item["_reported_status"],
            "completed_at": now,
            "receipt_id": receipt_id or record.get("receipt_id"),
        })
        state_nodes[fingerprint] = record
    return {"schema_version": 1, "updated_at": now, "nodes": state_nodes}


def effective_changed_source_ids(
    snapshots: dict[str, dict[str, Any]],
    changed_source_ids: set[str],
    probe_state_exists: bool,
) -> set[str]:
    """Bootstrap all retained snapshots if probe history is missing.

    Without a probe-state file there is no trustworthy record of which
    fingerprints were already tested. Treat current snapshots as the initial
    baseline once, rather than silently publishing an empty candidate pool on
    HTTP 304 responses.
    """
    if not probe_state_exists:
        return set(snapshots)
    return set(changed_source_ids)


def snapshot_new_fingerprints(
    snapshots: dict[str, dict[str, Any]],
    previous_snapshots: dict[str, dict[str, Any]],
) -> dict[str, set[str]]:
    """Return per-source additions by comparing each source with its own snapshot."""
    additions: dict[str, set[str]] = {}
    for source_id, snapshot in snapshots.items():
        current_ids = {node_fingerprint(proxy) for proxy in validate_nodes(snapshot.get("nodes"))}
        previous = previous_snapshots.get(source_id)
        previous_ids = (
            {node_fingerprint(proxy) for proxy in validate_nodes(previous.get("nodes"))}
            if isinstance(previous, dict) else set()
        )
        additions[source_id] = current_ids - previous_ids
    return additions


def reconcile_sources(
    snapshots: dict[str, dict[str, Any]],
    previous_state: dict[str, Any] | None = None,
    generated_at: str | None = None,
    changed_source_ids: set[str] | None = None,
    previous_pool: dict[str, Any] | None = None,
    new_fingerprints_by_source: dict[str, set[str]] | None = None,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    """Keep the live pool and add only nodes new to an individual source snapshot.

    Fingerprints are transient identities for deduplication, not historical
    exclusion records. The current pool is the only existing-node baseline.
    A node removed from every source leaves the pool and its state; if a later
    snapshot adds it again, it is eligible again regardless of old receipts.
    """
    now = generated_at or datetime.now(timezone.utc).isoformat()
    merged: OrderedDict[str, dict[str, Any]] = OrderedDict()
    for source_id in sorted(snapshots):
        snapshot = snapshots[source_id]
        if not isinstance(snapshot, dict) or snapshot.get("source_id") != source_id:
            raise ValueError(f"Invalid source snapshot: {source_id}")
        for proxy in validate_nodes(snapshot.get("nodes")):
            fingerprint = node_fingerprint(proxy)
            entry = merged.setdefault(fingerprint, {
                "proxy": dict(proxy), "sources": [], "source_names": [],
            })
            if source_id not in entry["sources"]:
                entry["sources"].append(source_id)
            if proxy["name"] not in entry["source_names"]:
                entry["source_names"].append(proxy["name"])

    current_ids = set(merged)
    existing_pool: OrderedDict[str, dict[str, Any]] = OrderedDict()
    if previous_pool is not None:
        pool_proxies = previous_pool.get("proxies")
        pool_nodes = previous_pool.get("nodes")
        if not isinstance(pool_proxies, list) or not isinstance(pool_nodes, list) or len(pool_proxies) != len(pool_nodes):
            raise ValueError("Previous pool requires matching proxy and node metadata lists")
        for proxy, meta in zip(pool_proxies, pool_nodes):
            if not isinstance(proxy, dict) or not isinstance(meta, dict):
                raise ValueError("Previous pool contains invalid node metadata")
            fingerprint = node_fingerprint(proxy)
            if (meta.get("fingerprint") != fingerprint or meta.get("node_id") != fingerprint
                    or fingerprint in existing_pool):
                raise ValueError("Previous pool fingerprint metadata is invalid or duplicated")
            if fingerprint in current_ids:
                existing_pool[fingerprint] = dict(proxy)

    if new_fingerprints_by_source is None:
        new_ids = current_ids if previous_pool is None else set()
    else:
        new_ids = set()
        for source_id, fingerprints in new_fingerprints_by_source.items():
            if source_id not in snapshots:
                raise ValueError(f"New-node delta references unknown source: {source_id}")
            if not isinstance(fingerprints, (set, list, tuple)):
                raise ValueError(f"Invalid new-node delta for source: {source_id}")
            source_ids = {
                node_fingerprint(proxy) for proxy in validate_nodes(snapshots[source_id].get("nodes"))
            }
            source_new = set(fingerprints)
            if not source_new.issubset(source_ids):
                raise ValueError(f"New-node delta contains nodes absent from source: {source_id}")
            new_ids.update(source_new)

    selected_ids = list(existing_pool)
    selected_set = set(selected_ids)
    for source_id in sorted(snapshots):
        for proxy in validate_nodes(snapshots[source_id].get("nodes")):
            fingerprint = node_fingerprint(proxy)
            if fingerprint in new_ids and fingerprint not in selected_set:
                selected_ids.append(fingerprint)
                selected_set.add(fingerprint)

    state = previous_state if isinstance(previous_state, dict) else {}
    if state.get("schema_version", 1) != 1 or not isinstance(state.get("nodes", {}), dict):
        raise ValueError("Unsupported probe state schema")
    old_state_nodes = {
        key: dict(value) for key, value in state.get("nodes", {}).items()
        if isinstance(value, dict)
    }

    proxies: list[dict[str, Any]] = []
    manifest_nodes: list[dict[str, Any]] = []
    queue_nodes: list[dict[str, Any]] = []
    used_names: set[str] = set()
    next_state_nodes: dict[str, dict[str, Any]] = {}
    for fingerprint in selected_ids:
        entry = merged[fingerprint]
        proxy = dict(entry["proxy"])
        base_name = str(proxy["name"])
        name = base_name
        if name in used_names:
            name = f"{base_name} [{fingerprint[:6]}]"
        if name in used_names:
            name = f"{base_name} [{fingerprint[:12]}]"
        if name in used_names:
            raise ValueError("Unable to generate unique node names")
        proxy["name"] = name
        used_names.add(name)
        proxies.append(proxy)
        manifest_nodes.append({
            "node_id": fingerprint,
            "fingerprint": fingerprint,
            "name": name,
            "sources": entry["sources"],
            "source_names": entry["source_names"],
        })
        queue_nodes.append({
            "node_id": fingerprint,
            "fingerprint": fingerprint,
            "name": name,
            "sources": entry["sources"],
        })

        if fingerprint in existing_pool:
            record = old_state_nodes.get(fingerprint, {})
            if not record:
                record = {"status": "pending", "first_seen_at": now}
        else:
            record = {"status": "pending", "first_seen_at": now}
        record["last_seen_at"] = now
        next_state_nodes[fingerprint] = record

    pool = {
        "schema_version": 1,
        "generated_at": now,
        "proxies": proxies,
        "nodes": manifest_nodes,
    }
    queue = {
        "schema_version": 1,
        "generated_at": now,
        "proxies": [dict(proxy) for proxy in proxies],
        "nodes": queue_nodes,
    }
    next_state = {
        "schema_version": 1,
        "updated_at": now,
        "nodes": next_state_nodes,
    }
    return pool, queue, next_state

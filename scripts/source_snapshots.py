"""Per-source subscription snapshots and snapshot-delta candidate-pool helpers.

Raw subscription URLs are never persisted: only their SHA-256 identifiers are stored.
A 304 response reuses that source's previous snapshot. New candidates are derived
from each source's own snapshot delta, then de-duplicated against the current pool.
Historical probe/receipt fingerprints are not an eligibility blacklist.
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
        # Eligibility is determined by the live pool and the current
        # source-delta/receipt event, never by an old probe-state tombstone.
        # Historical results remain available in archived receipts for audit.
        record = state_nodes.get(fingerprint, {})
        state_nodes[fingerprint] = dict(record) if isinstance(record, dict) else {}
        kept_proxies.append(proxy)
        kept_nodes.append(meta)
    return (
        {**pool, "proxies": kept_proxies, "nodes": kept_nodes},
        {**state, "nodes": state_nodes},
    )


def retain_passed_and_new_pool_nodes(
    pool: dict[str, Any],
    probe_state: dict[str, Any],
    new_node_ids: set[str],
) -> dict[str, Any]:
    """Keep only phone-passed nodes and additions from the current source delta."""
    proxies = pool.get("proxies")
    nodes = pool.get("nodes")
    if not isinstance(proxies, list) or not isinstance(nodes, list) or len(proxies) != len(nodes):
        raise ValueError("Candidate pool requires matching proxy and node metadata lists")
    state_nodes = probe_state.get("nodes", {})
    if not isinstance(state_nodes, dict):
        raise ValueError("Probe state requires a nodes object")
    eligible_ids = set(new_node_ids)
    eligible_ids.update(
        fingerprint for fingerprint, record in state_nodes.items()
        if isinstance(record, dict) and record.get("status") == "passed"
    )
    kept_proxies: list[dict[str, Any]] = []
    kept_nodes: list[dict[str, Any]] = []
    seen: set[str] = set()
    for proxy, meta in zip(proxies, nodes):
        if not isinstance(proxy, dict) or not isinstance(meta, dict):
            raise ValueError("Candidate pool contains invalid proxy metadata")
        fingerprint = node_fingerprint(proxy)
        if meta.get("fingerprint") != fingerprint or meta.get("node_id") != fingerprint:
            raise ValueError("Candidate pool metadata fingerprint mismatch")
        if fingerprint in seen:
            raise ValueError("Candidate pool contains duplicate node fingerprints")
        seen.add(fingerprint)
        if fingerprint in eligible_ids:
            kept_proxies.append(proxy)
            kept_nodes.append(meta)
    return {**pool, "proxies": kept_proxies, "nodes": kept_nodes}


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




def build_incremental_pool(
    snapshots: dict[str, dict[str, Any]],
    previous_snapshots: dict[str, dict[str, Any]] | None = None,
    existing_pool: dict[str, Any] | None = None,
    existing_nodes: list[dict[str, Any]] | None = None,
    generated_at: str | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Merge retained successful nodes with every node from changed sources.

    A source whose fingerprint set changed contributes its complete latest
    snapshot, allowing previously failed nodes to re-enter. Unchanged sources
    contribute no new candidates. Full fingerprints de-duplicate changed
    snapshots against each other and against the current pool.

    source_refresh_ids records every fingerprint from changed snapshots,
    including nodes already in the pool, so legacy failed pool entries can be
    made eligible again. The returned queue contains only nodes that are new
    to the current pool and therefore need the cloud-side prefilter.
    """
    now = generated_at or datetime.now(timezone.utc).isoformat()
    previous_snapshots = previous_snapshots if isinstance(previous_snapshots, dict) else {}
    existing_pool = existing_pool if isinstance(existing_pool, dict) else {"proxies": []}
    existing_proxies = existing_pool.get("proxies")
    if not isinstance(existing_proxies, list):
        raise ValueError("Current candidate pool requires a proxies list")
    if existing_proxies:
        existing_proxies = validate_nodes(existing_proxies)
    existing_nodes = existing_nodes if isinstance(existing_nodes, list) else []
    meta_by_fp: dict[str, dict[str, Any]] = {}
    for meta in existing_nodes:
        if not isinstance(meta, dict):
            raise ValueError("Current pool manifest contains invalid node metadata")
        fingerprint = meta.get("fingerprint")
        if not isinstance(fingerprint, str) or len(fingerprint) != 64:
            raise ValueError("Current pool manifest contains an invalid fingerprint")
        if fingerprint in meta_by_fp:
            raise ValueError("Current pool manifest contains duplicate fingerprints")
        meta_by_fp[fingerprint] = dict(meta)

    merged: OrderedDict[str, dict[str, Any]] = OrderedDict()
    for proxy in existing_proxies:
        fingerprint = node_fingerprint(proxy)
        if fingerprint in merged:
            continue
        merged[fingerprint] = {
            "proxy": dict(proxy),
            "sources": list(meta_by_fp.get(fingerprint, {}).get("sources") or []),
            "source_names": list(meta_by_fp.get(fingerprint, {}).get("source_names") or []),
            "meta": dict(meta_by_fp.get(fingerprint, {})),
            "is_new": False,
        }

    additions: OrderedDict[str, dict[str, Any]] = OrderedDict()
    current_sources: dict[str, set[str]] = {}
    current_source_names: dict[str, set[str]] = {}
    for source_id in sorted(snapshots):
        snapshot = snapshots[source_id]
        if not isinstance(snapshot, dict) or snapshot.get("source_id") != source_id:
            raise ValueError(f"Invalid source snapshot: {source_id}")
        previous = previous_snapshots.get(source_id)
        if (not isinstance(previous, dict)
                or previous.get("source_url_sha256") != snapshot.get("source_url_sha256")):
            previous_ids: set[str] = set()
        else:
            previous_ids = {node_fingerprint(item) for item in validate_nodes(previous.get("nodes"))}
        current_source_nodes = validate_nodes(snapshot.get("nodes"))
        current_ids = {node_fingerprint(item) for item in current_source_nodes}
        # A changed source is a fresh testing batch: re-import every node in
        # its latest snapshot, not only fingerprints absent from the old
        # snapshot. This lets previously failed nodes re-enter on any source
        # update. Unchanged snapshots contribute nothing.
        if current_ids == previous_ids:
            for proxy in current_source_nodes:
                fingerprint = node_fingerprint(proxy)
                current_sources.setdefault(fingerprint, set()).add(source_id)
                current_source_names.setdefault(fingerprint, set()).add(str(proxy.get("name", "")))
            continue
        for proxy in current_source_nodes:
            fingerprint = node_fingerprint(proxy)
            current_sources.setdefault(fingerprint, set()).add(source_id)
            current_source_names.setdefault(fingerprint, set()).add(str(proxy.get("name", "")))
            entry = additions.setdefault(fingerprint, {
                "proxy": dict(proxy), "sources": [], "source_names": [],
            })
            if source_id not in entry["sources"]:
                entry["sources"].append(source_id)
            source_name = str(proxy.get("name", ""))
            if source_name and source_name not in entry["source_names"]:
                entry["source_names"].append(source_name)

    added_ids: list[str] = []
    refreshed_ids: set[str] = set(additions)
    for fingerprint, entry in additions.items():
        if fingerprint in merged:
            existing = merged[fingerprint]
            for source_id in entry["sources"]:
                if source_id not in existing["sources"]:
                    existing["sources"].append(source_id)
            for source_name in entry["source_names"]:
                if source_name not in existing["source_names"]:
                    existing["source_names"].append(source_name)
            continue
        merged[fingerprint] = {
            "proxy": dict(entry["proxy"]),
            "sources": list(entry["sources"]),
            "source_names": list(entry["source_names"]),
            "meta": {},
            "is_new": True,
        }
        added_ids.append(fingerprint)

    # Refresh provenance for nodes already in the current pool without using
    # their historical test outcome as an eligibility decision.
    for fingerprint, source_ids in current_sources.items():
        if fingerprint in merged:
            entry = merged[fingerprint]
            for source_id in sorted(source_ids):
                if source_id not in entry["sources"]:
                    entry["sources"].append(source_id)
            for source_name in sorted(current_source_names.get(fingerprint, set())):
                if source_name and source_name not in entry["source_names"]:
                    entry["source_names"].append(source_name)

    used_names: set[str] = set()
    pool_proxies: list[dict[str, Any]] = []
    pool_nodes: list[dict[str, Any]] = []
    queue_proxies: list[dict[str, Any]] = []
    queue_nodes: list[dict[str, Any]] = []
    added_set = set(added_ids)
    for fingerprint, entry in merged.items():
        proxy = dict(entry["proxy"])
        base_name = str(proxy.get("name") or fingerprint[:12])
        name = base_name
        if name in used_names:
            name = f"{base_name} [{fingerprint[:6]}]"
        if name in used_names:
            name = f"{base_name} [{fingerprint[:12]}]"
        if name in used_names:
            raise ValueError("Unable to generate unique node names in current pool")
        proxy["name"] = name
        used_names.add(name)
        old_meta = entry.get("meta") or {}
        meta = {
            **old_meta,
            "node_id": fingerprint,
            "fingerprint": fingerprint,
            "name": name,
            "sources": entry["sources"],
            "source_names": entry["source_names"],
        }
        pool_proxies.append(proxy)
        pool_nodes.append(meta)
        if fingerprint in added_set:
            queue_proxies.append(dict(proxy))
            queue_nodes.append(dict(meta))

    return (
        {"schema_version": 1, "generated_at": now,
         "proxies": pool_proxies, "nodes": pool_nodes,
         "source_refresh_ids": sorted(refreshed_ids)},
        {"schema_version": 1, "generated_at": now,
         "proxies": queue_proxies, "nodes": queue_nodes},
    )

def build_pool_display(
    candidate_ids: set[str],
    state_nodes: dict[str, Any],
    refreshed_ids: set[str],
) -> dict[str, Any]:
    """Count passed nodes plus all surviving nodes refreshed by changed sources."""
    candidate_ids = set(candidate_ids)
    passed_ids = {
        fingerprint for fingerprint, record in state_nodes.items()
        if isinstance(record, dict) and record.get("status") == "passed"
        and fingerprint in candidate_ids
    }
    added_ids = (set(refreshed_ids) & candidate_ids) - passed_ids
    return {
        "passed_count": len(passed_ids),
        "added_count": len(added_ids),
        "display_total": len(passed_ids) + len(added_ids),
        "added_node_ids": sorted(added_ids),
    }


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
        record = normalize_rejected_record(record)
        if is_terminal_precheck(record):
            # This node is present in the live pool, so a historical failure
            # must not suppress it. Reset only its active lifecycle marker;
            # receipt archives retain the old result for audit.
            record = {"status": "pending",
                      "first_seen_at": record.get("first_seen_at", now)}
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
            "tcp_passed", "singbox_passed", "application_passed", "streaming_passed",
            # Raw Android receipt outcomes from the download-prefilter/DNS stages.
            "prefilter_passed", "prefilter_failed", "prefilter_error", "dns_error",
        }:
            # A fully validated current receipt is authoritative: only final
            # "passed" nodes remain in the pool. Preserve intermediate stage
            # outcomes as reported results, but never treat them as approvals.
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
        elif result_status in {
            "failed", "tcp_passed", "singbox_passed",
            "application_passed", "streaming_passed",
            "prefilter_failed", "prefilter_error", "dns_error",
        }:
            # Intermediate-stage failures are non-passing terminal outcomes for
            # this exact fingerprint. Preserve the original result for audit. The
            # exact stage is retained in "result"/"reported_status" for audit,
            # while the active lifecycle is marked non-passing.
            lifecycle_status = "temporarily_failed"
        else:
            # Temporary, restricted, incomplete, and slow results stay eligible
            # for another phone probe; final publication still applies its own
            # explicit quality gate.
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


def reconcile_sources(
    snapshots: dict[str, dict[str, Any]],
    previous_state: dict[str, Any] | None = None,
    generated_at: str | None = None,
    changed_source_ids: set[str] | None = None,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    """Retain passed fingerprints and newly discovered nodes from changed sources.

    Unchanged (304 or identical 200) snapshots do not re-import old pending nodes.
    Passed nodes remain in the pool across source refreshes; genuinely new
    fingerprints from changed snapshots enter the pool once for phone probing.
    Terminal phone/cloud failures remain excluded by their recorded fingerprint.
    """
    now = generated_at or datetime.now(timezone.utc).isoformat()
    changed_ids = set(snapshots) if changed_source_ids is None else set(changed_source_ids)
    unknown_changed = changed_ids - set(snapshots)
    if unknown_changed:
        raise ValueError(f"Changed source IDs have no current snapshot: {sorted(unknown_changed)}")

    merged: OrderedDict[str, dict[str, Any]] = OrderedDict()
    for source_id in sorted(snapshots):
        snapshot = snapshots[source_id]
        if not isinstance(snapshot, dict) or snapshot.get("source_id") != source_id:
            raise ValueError(f"Invalid source snapshot: {source_id}")
        for proxy in validate_nodes(snapshot.get("nodes")):
            fingerprint = node_fingerprint(proxy)
            entry = merged.setdefault(fingerprint, {
                "proxy": dict(proxy), "sources": [], "source_names": [],
                "changed_sources": [],
            })
            if source_id not in entry["sources"]:
                entry["sources"].append(source_id)
            if source_id in changed_ids and source_id not in entry["changed_sources"]:
                entry["changed_sources"].append(source_id)
            if proxy["name"] not in entry["source_names"]:
                entry["source_names"].append(proxy["name"])

    state = previous_state if isinstance(previous_state, dict) else {}
    if state.get("schema_version", 1) != 1 or not isinstance(state.get("nodes", {}), dict):
        raise ValueError("Unsupported probe state schema")
    state_nodes = {key: dict(value) for key, value in state.get("nodes", {}).items()
                   if isinstance(value, dict)}
    current_ids = set(merged)

    proxies: list[dict[str, Any]] = []
    manifest_nodes: list[dict[str, Any]] = []
    used_names: set[str] = set()
    queue_nodes: list[dict[str, Any]] = []
    queue_proxies: list[dict[str, Any]] = []
    for fingerprint, entry in merged.items():
        existed = fingerprint in state_nodes
        record = normalize_rejected_record(state_nodes.get(fingerprint, {}))
        if is_terminal_precheck(record):
            record["last_seen_at"] = now
            state_nodes[fingerprint] = record
            continue

        status = record.get("status")
        is_already_passed = status in {"completed", "passed"}
        is_new_from_changed_source = bool(entry["changed_sources"]) and not existed
        if not is_already_passed and not is_new_from_changed_source:
            # A previous pending fingerprint is not a successful node. Do not
            # carry it forward merely because an unchanged snapshot still lists it.
            if existed and status == "pending":
                record["status"] = "removed"
                record["removed_at"] = now
                record["reason"] = "unchanged_or_existing_fingerprint_not_requeued"
                state_nodes[fingerprint] = record
            continue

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
        if not is_already_passed:
            record["status"] = "pending"
            record["first_seen_at"] = record.get("first_seen_at") or now
        record["last_seen_at"] = now
        state_nodes[fingerprint] = record
        queue_proxies.append(dict(proxy))
        queue_nodes.append({
            "node_id": fingerprint,
            "fingerprint": fingerprint,
            "name": name,
            "sources": entry["sources"],
        })

    # Retire records that disappeared from every configured source. Failed
    # history is discarded only after the fingerprint is absent everywhere.
    for fingerprint, record in list(state_nodes.items()):
        if fingerprint in current_ids:
            continue
        if record.get("status") == "pending":
            record["status"] = "removed"
            record["removed_at"] = now
            state_nodes[fingerprint] = record
        elif record.get("status") in {
            "failed", "temporarily_failed", "service_restricted", "test_error",
            "insufficient_data", "confirmed_dead", "precheck_failed", "speed_rejected",
            "receipt_rejected", "removed",
        }:
            # Once absent from every configured source, this tombstone can no
            # longer prevent an unchanged snapshot from re-queuing the node.
            # If it reappears in a future changed snapshot, it is genuinely new.
            del state_nodes[fingerprint]

    pool = {
        "schema_version": 1,
        "generated_at": now,
        "proxies": proxies,
        "nodes": manifest_nodes,
    }
    queue = {
        "schema_version": 1,
        "generated_at": now,
        "proxies": queue_proxies,
        "nodes": queue_nodes,
    }
    next_state = {
        "schema_version": 1,
        "updated_at": now,
        "nodes": state_nodes,
    }
    return pool, queue, next_state

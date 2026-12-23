#!/usr/bin/env python3
"""Apply a validated phone receipt; retain passed nodes and remove every failure."""
from __future__ import annotations

import hashlib
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import yaml

from scripts.source_snapshots import apply_completed_receipt, build_queue_from_pool
from scripts.node_identity import node_fingerprint, is_full_fingerprint


def atomic_json(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n",
                         encoding="utf-8")
    temporary.replace(path)


class QuotedYamlString(str):
    pass


class AutoHubSafeDumper(yaml.SafeDumper):
    pass


def represent_quoted_string(dumper, value):
    return dumper.represent_scalar("tag:yaml.org,2002:str", value, style="'")


AutoHubSafeDumper.add_representer(QuotedYamlString, represent_quoted_string)


def yaml_bytes(value: dict) -> bytes:
    for proxy in value.get("proxies", []):
        if not isinstance(proxy, dict):
            continue
        options = proxy.get("reality-opts")
        if isinstance(options, dict) and isinstance(options.get("short-id"), str):
            options["short-id"] = QuotedYamlString(options["short-id"])
    return yaml.dump(value, Dumper=AutoHubSafeDumper, allow_unicode=True,
                     sort_keys=False).encode("utf-8")


def atomic_yaml(path: Path, value: dict) -> bytes:
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = yaml_bytes(value)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_bytes(raw)
    temporary.replace(path)
    return raw


def prune_and_refresh(pool_path: Path, manifest_path: Path, receipt_path: Path,
                      candidate_path: Path | None = None) -> None:
    pool = yaml.safe_load(pool_path.read_text(encoding="utf-8")) or {}
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    candidate_by_id = {}
    if candidate_path is not None:
        candidate_bytes = candidate_path.read_bytes()
        if hashlib.sha256(candidate_bytes).hexdigest() != manifest.get("candidate_sha256"):
            raise SystemExit("Receipt candidate file hash mismatch; pool left unchanged")
        candidate_data = yaml.safe_load(candidate_bytes) or {}
        candidate_proxies = candidate_data.get("proxies")
        if not isinstance(candidate_proxies, list):
            raise SystemExit("Receipt candidate file has no proxies list; pool left unchanged")
        for proxy in candidate_proxies:
            if not isinstance(proxy, dict) or not proxy.get("name"):
                raise SystemExit("Receipt candidate contains an invalid proxy; pool left unchanged")
            fingerprint = node_fingerprint(proxy)
            if fingerprint in candidate_by_id:
                raise SystemExit("Receipt candidate contains duplicate fingerprints; pool left unchanged")
            candidate_by_id[fingerprint] = proxy
    manifest_nodes = manifest.get("nodes")
    results = receipt.get("results")
    if not isinstance(manifest_nodes, list) or not isinstance(results, list):
        raise SystemExit("Malformed manifest or receipt; pool left unchanged")
    expected = [item.get("node_id") for item in manifest_nodes if isinstance(item, dict)]
    actual = [item.get("node_id") for item in results if isinstance(item, dict)]
    if (len(expected) != len(manifest_nodes) or len(actual) != len(results)
            or any(not is_full_fingerprint(value) for value in expected + actual)
            or len(set(expected)) != len(expected) or set(actual) != set(expected)
            or len(actual) != len(expected)):
        raise SystemExit("Receipt must exactly match the complete 64-character fingerprint manifest")
    if (not manifest.get("candidate_sha256")
            or receipt.get("candidate_sha256") != manifest.get("candidate_sha256")):
        raise SystemExit("Receipt/manifest candidate SHA256 mismatch; pool left unchanged")
    if candidate_path is not None:
        expected_names = {item["node_id"]: item.get("name") for item in manifest_nodes}
        if set(candidate_by_id) != set(expected):
            raise SystemExit("Receipt candidate file does not exactly match its manifest")
        if any(candidate_by_id[fingerprint].get("name") != name
               for fingerprint, name in expected_names.items()):
            raise SystemExit("Receipt candidate names do not match its manifest")

    pool_manifest_path = pool_path.parent / "pool-manifest.json"
    state_path = pool_path.parent / "probe-state.json"
    if not pool_manifest_path.is_file():
        raise SystemExit("Persistent pool manifest missing; refusing receipt processing")

    # Phone, candidate manifest, receipt and cloud pool share the complete
    # SHA-256 fingerprint. No short-ID or name-based resolution is permitted.
    pool_meta = json.loads(pool_manifest_path.read_text(encoding="utf-8"))
    if not state_path.is_file():
        raise SystemExit("Persistent probe state missing; refusing receipt processing")
    state = json.loads(state_path.read_text(encoding="utf-8"))
    pool_proxies = pool.get("proxies")
    pool_nodes = pool_meta.get("nodes")
    if not isinstance(pool_proxies, list) or not isinstance(pool_nodes, list) or len(pool_proxies) != len(pool_nodes):
        raise SystemExit("Persistent pool metadata does not match pool; pool left unchanged")

    meta_by_id = {}
    for proxy, meta in zip(pool_proxies, pool_nodes):
        if not isinstance(proxy, dict) or not isinstance(meta, dict):
            raise SystemExit("Persistent pool contains invalid node metadata; pool left unchanged")
        fingerprint = node_fingerprint(proxy)
        if (not is_full_fingerprint(meta.get("fingerprint"))
                or meta.get("fingerprint") != fingerprint
                or meta.get("node_id") != fingerprint
                or fingerprint in meta_by_id):
            raise SystemExit("Persistent pool full fingerprint mismatch; pool left unchanged")
        meta_by_id[fingerprint] = fingerprint

    # Restore a phone-passed node from the exact immutable receipt snapshot
    # when it is missing from the live pool. Never restore a failed node.
    result_by_id = {item["node_id"]: item for item in results}
    matched_nodes = []
    for item in manifest_nodes:
        fingerprint = item.get("fingerprint", item.get("node_id"))
        if item.get("node_id") != fingerprint or not is_full_fingerprint(fingerprint):
            raise SystemExit("Phone manifest lacks a valid full SHA-256 fingerprint")
        if fingerprint in meta_by_id:
            matched_nodes.append({**item, "fingerprint": fingerprint})
        elif (candidate_path is not None
              and result_by_id[fingerprint].get("status") == "passed"):
            matched_nodes.append({**item, "fingerprint": fingerprint})
    matched_ids = {item["node_id"] for item in matched_nodes}
    missing_ids = [item["node_id"] for item in manifest_nodes if item["node_id"] not in matched_ids]
    matched_results = [item for item in results if item["node_id"] in matched_ids]
    internal_manifest = {**manifest, "nodes": matched_nodes}
    internal_receipt = {**receipt, "results": matched_results}
    completed_state = apply_completed_receipt(state, internal_manifest, internal_receipt)
    result_by_id = {item["node_id"]: item for item in matched_results}
    # A validated current receipt is authoritative: only explicit passed
    # results remain in the persistent pool. Every other phone result is removed
    # for this exact fingerprint and cannot re-enter from unchanged snapshots.
    rejected_ids = {
        item["node_id"] for item in matched_nodes
        if result_by_id[item["node_id"]]["status"] != "passed"
    }
    if missing_ids:
        print(f"Receipt snapshot has {len(missing_ids)} full fingerprints already absent from the live pool; skipped safely")
    kept_pairs = [
        (proxy, meta) for proxy, meta in zip(pool_proxies, pool_nodes)
        if meta["fingerprint"] not in rejected_ids
    ]
    kept_ids = {meta["fingerprint"] for _, meta in kept_pairs}
    # Add missing passed nodes from the exact receipt candidate snapshot.
    if candidate_path is not None:
        for item in matched_nodes:
            fingerprint = item["node_id"]
            if fingerprint in kept_ids or result_by_id[fingerprint].get("status") != "passed":
                continue
            proxy = candidate_by_id.get(fingerprint)
            if proxy is None:
                raise SystemExit("Passed receipt node is missing from the exact candidate snapshot")
            meta = dict(item)
            meta["fingerprint"] = fingerprint
            meta["node_id"] = fingerprint
            kept_pairs.append((dict(proxy), meta))
            kept_ids.add(fingerprint)
    next_pool = {"proxies": [proxy for proxy, _ in kept_pairs]}
    next_pool_meta = {"schema_version": pool_meta.get("schema_version", 1),
                      "generated_at": pool_meta.get("generated_at"),
                      "nodes": [meta for _, meta in kept_pairs]}
    if next_pool["proxies"]:
        queue, completed_state = build_queue_from_pool(
            {"proxies": next_pool["proxies"], "nodes": next_pool_meta["nodes"]},
            completed_state,
        )
    else:
        # An all-failed receipt can legitimately empty the persistent pool.
        # Do not pass that valid empty state to validate_nodes(), which is
        # intentionally strict for downloaded source snapshots. Persist an
        # empty, hash-consistent queue and finish consuming the receipt.
        queue = {"proxies": [], "nodes": []}
    candidate_path = pool_path.parent / "subscription.yaml"
    candidate_bytes = yaml_bytes({"proxies": queue["proxies"]})
    # Prefer the latest published snapshot on the data branch. The receipt sidecar
    # can be older when the phone finishes after the cloud has already refreshed.
    published_manifest_path = pool_path.parent / "manifest.json"
    published_manifest = {}
    if published_manifest_path.is_file():
        try:
            published_manifest = json.loads(published_manifest_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise SystemExit(f"Latest published candidate manifest is unreadable: {exc}")
        previous_nodes = published_manifest.get("nodes") if isinstance(published_manifest, dict) else None
        if not isinstance(previous_nodes, list):
            raise SystemExit("Latest published candidate manifest has no nodes array")
    else:
        # First-generation/test fallback: the validated receipt manifest is the baseline.
        previous_nodes = manifest_nodes
    previous_ids = {item.get("node_id") for item in previous_nodes if isinstance(item, dict)}
    next_ids = {item.get("node_id") for item in queue["nodes"] if isinstance(item, dict)}
    if (len(previous_ids) != len(previous_nodes) or len(next_ids) != len(queue["nodes"])
            or any(not is_full_fingerprint(value) for value in previous_ids | next_ids)):
        raise SystemExit("Cannot calculate candidate snapshot delta from invalid node identities")
    snapshot_delta = {
        "baseline_available": True,
        "previous_count": len(previous_ids),
        "added_count": len(next_ids - previous_ids),
        "removed_count": len(previous_ids - next_ids),
        "net_change": len(next_ids) - len(previous_ids),
    }
    # Preserve the source-delta cohort from the latest published manifest.
    # Receipt processing may shrink that cohort, but must not turn the
    # persistent-pool size into the phone's displayed "passed + new" count.
    previous_display = (
        published_manifest.get("pool_display", {})
        if isinstance(published_manifest, dict) else {}
    )
    previous_added_ids = previous_display.get("added_node_ids", [])
    if not isinstance(previous_added_ids, list):
        previous_added_ids = []
    passed_ids = {
        fingerprint for fingerprint, record in completed_state.get("nodes", {}).items()
        if isinstance(record, dict) and record.get("status") == "passed"
        and fingerprint in next_ids
    }
    added_ids = {
        fingerprint for fingerprint in previous_added_ids
        if isinstance(fingerprint, str) and fingerprint in next_ids
        and fingerprint not in passed_ids
    }
    pool_display = {
        "passed_count": len(passed_ids),
        "added_count": len(added_ids),
        "display_total": len(passed_ids) + len(added_ids),
        "added_node_ids": sorted(added_ids),
    }
    next_manifest = {
        "schema_version": 1,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "candidate_sha256": hashlib.sha256(candidate_bytes).hexdigest(),
        "snapshot_delta": snapshot_delta,
        "pool_display": pool_display,
        "nodes": queue["nodes"],
    }
    # All validation and derived outputs are complete before any live file changes.
    atomic_yaml(pool_path, next_pool)
    atomic_json(pool_manifest_path, next_pool_meta)
    candidate_path.parent.mkdir(parents=True, exist_ok=True)
    temporary = candidate_path.with_suffix(candidate_path.suffix + ".tmp")
    temporary.write_bytes(candidate_bytes)
    temporary.replace(candidate_path)
    atomic_json(pool_path.parent / "manifest.json", next_manifest)
    # Keep lifecycle records only for nodes still present in the current pool.
    # Removed/failed fingerprints are not retained as a historical blacklist.
    active_pool_ids = {node_fingerprint(proxy) for proxy in next_pool["proxies"]}
    completed_state["nodes"] = {
        fingerprint: record
        for fingerprint, record in completed_state.get("nodes", {}).items()
        if fingerprint in active_pool_ids and isinstance(record, dict)
    }
    atomic_json(state_path, completed_state)
    return


def main() -> None:
    if len(sys.argv) not in {4, 5}:
        raise SystemExit("usage: prune_candidate_pool.py pool.yaml manifest.json receipt.json [receipt-candidate.yaml]")
    pool_path, manifest_path, receipt_path = map(Path, sys.argv[1:4])
    candidate_path = Path(sys.argv[4]) if len(sys.argv) == 5 else None
    prune_and_refresh(pool_path, manifest_path, receipt_path, candidate_path)


if __name__ == "__main__":
    main()

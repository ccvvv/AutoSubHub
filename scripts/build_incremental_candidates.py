#!/usr/bin/env python3
"""Build the complete phone candidate snapshot from the persistent pool."""
from __future__ import annotations

import hashlib
import json
import os
import errno
import socket
from pathlib import Path
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone

import requests
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.subscription_sources import load_subscription_sources
import build as builder
from scripts.source_cache import load_cache, empty_cache, conditional_headers, record_response, save_cache
from scripts.source_snapshots import (
    apply_source_response, build_incremental_pool, build_queue_from_pool,
    node_fingerprint, url_fingerprint, can_retain_previous_snapshot,
    retain_passed_and_new_pool_nodes, build_pool_display,
)
from scripts.security_classification import classify_proxy_security, classify_nodes
from scripts.export_singbox import export_lxbox_candidate

USER_AGENT = builder.USER_AGENT


def is_mainland_china_node_name(name: str) -> bool:
    """Match mainland-China names, while explicitly preserving Taiwan labels."""
    import re

    value = name.strip()
    if re.search(r"台湾|台灣|\btaiwan\b|\btwn\b|\btw\b|🇹🇼", value, re.IGNORECASE):
        return False

    patterns = (
        r"中国大陆|中國大陸|大陆中国|大陸中國|\bmainland\s*china\b|\bchina\s*mainland\b|(?<![A-Za-z])china(?![A-Za-z])",
        r"中华人民共和国|中華人民共和國|\bprc\b",
        r"中国|中國|🇨🇳|深圳|上海|北京|广州|廣州|杭州|南京|成都|重庆|重慶|武汉|武漢|西安|苏州|蘇州|天津|厦门|廈門",
        r"(?<![A-Za-z0-9])CN(?![A-Za-z0-9])",
    )
    return any(re.search(pattern, value, re.IGNORECASE) for pattern in patterns)




def now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def canonicalize_candidate_output(
    proxies: list[dict], manifest_nodes: list[dict]
) -> list[dict]:
    """Canonicalize final YAML names and synchronize the phone manifest by fingerprint."""
    canonical = builder.unique_names([dict(proxy) for proxy in proxies])
    names_by_fingerprint = {
        node_fingerprint(proxy): proxy.get("name", "") for proxy in canonical
    }
    if len(names_by_fingerprint) != len(canonical):
        raise RuntimeError("Final candidate contains duplicate proxy fingerprints")
    manifest_fingerprints = set()
    for node in manifest_nodes:
        fingerprint = node.get("fingerprint")
        if not isinstance(fingerprint, str) or fingerprint not in names_by_fingerprint:
            raise RuntimeError("Final candidate manifest does not match proxy fingerprints")
        if fingerprint in manifest_fingerprints:
            raise RuntimeError("Final candidate manifest contains duplicate fingerprints")
        manifest_fingerprints.add(fingerprint)
        node["name"] = names_by_fingerprint[fingerprint]
    if manifest_fingerprints != set(names_by_fingerprint):
        raise RuntimeError("Final candidate YAML and manifest contain different nodes")
    normalized_names = [str(proxy.get("name") or "").strip() for proxy in canonical]
    if any(not name for name in normalized_names) or len(set(normalized_names)) != len(normalized_names):
        raise RuntimeError("Final candidate contains empty or duplicate normalized proxy names")
    manifest_names = [str(node.get("name") or "").strip() for node in manifest_nodes]
    if manifest_names != normalized_names:
        raise RuntimeError("Final candidate manifest names do not match YAML proxy names")
    return canonical


def atomic_bytes(path: Path, raw: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        Path(temporary).replace(path)
    except Exception:
        Path(temporary).unlink(missing_ok=True)
        raise


def atomic_json(path: Path, value: dict) -> None:
    atomic_bytes(path, (json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode())


def atomic_json_compact(path: Path, value: dict) -> None:
    """Write compact JSON for large machine-consumed manifests."""
    atomic_bytes(path, (json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True) + "\n").encode())


def atomic_yaml(path: Path, value: dict) -> bytes:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    builder.write_yaml(str(temporary), value)
    raw = temporary.read_bytes()
    temporary.replace(path)
    return raw


def configured_sources() -> list[dict[str, str]]:
    config_path = os.getenv("SUBSCRIPTION_SOURCES_FILE", "source-config/sources.json")
    sources = load_subscription_sources(config_path, builder.resolve_source_url)
    print(f"Loaded {len(sources)} enabled sources from subscription-sources/sources.json")
    return sources


def load_snapshots(directory: Path) -> dict[str, dict]:
    result = {}
    if not directory.exists():
        return result
    for path in sorted(directory.glob("source-*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        source_id = data.get("source_id")
        if not isinstance(source_id, str) or path.stem != source_id:
            raise RuntimeError(f"Invalid source snapshot file: {path}")
        result[source_id] = data
    return result


def fetch_one(source: dict, cache: dict, previous: dict | None):
    source_id, url = source["id"], source["url"]
    headers = {"User-Agent": USER_AGENT}
    # A validator is safe only when its matching full source snapshot exists.
    if can_retain_previous_snapshot(previous, url):
        headers.update(conditional_headers(cache, url))
    response = None
    for attempt in range(3):
        response = requests.get(url, headers=headers, timeout=25)
        if response.status_code == 304:
            snapshot, _ = apply_source_response(previous, source_id, url, 304, None)
            return source_id, snapshot, [], 304, dict(response.headers), 0, False
        if response.status_code == 429 or response.status_code >= 500:
            if attempt < 2:
                time.sleep(2 ** (attempt + 1))
                continue
        response.raise_for_status()
        break
    parsed, rejected = builder.parse_source(
        response.text, source.get("format"), source.get("proxy_type")
    )
    snapshot, changed = apply_source_response(
        previous, source_id, url, response.status_code, parsed, dict(response.headers)
    )
    return source_id, snapshot, parsed, response.status_code, dict(response.headers), rejected, changed


def build_snapshot_delta(current_nodes: list[dict], previous_manifest_path: Path) -> dict:
    """Compare phone-test snapshots using complete SHA-256 node identities."""
    current_ids = [item.get("node_id") for item in current_nodes if isinstance(item, dict)]
    if (len(current_ids) != len(current_nodes)
            or any(not isinstance(value, str) or len(value) != 64
                   or any(char not in "0123456789abcdef" for char in value)
                   for value in current_ids)
            or len(set(current_ids)) != len(current_ids)):
        raise RuntimeError("Current candidate manifest contains invalid or duplicate full SHA-256 node IDs")

    if not previous_manifest_path.is_file():
        return {
            "baseline_available": False,
            "previous_count": None,
            "added_count": None,
            "removed_count": None,
            "net_change": None,
        }

    try:
        previous = json.loads(previous_manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"Previous published candidate manifest is unreadable: {exc}") from exc
    previous_nodes = previous.get("nodes") if isinstance(previous, dict) else None
    if not isinstance(previous_nodes, list):
        raise RuntimeError("Previous published candidate manifest has no valid nodes array")
    previous_ids = [item.get("node_id") for item in previous_nodes if isinstance(item, dict)]
    if (len(previous_ids) != len(previous_nodes)
            or any(not isinstance(value, str) or len(value) != 64
                   or any(char not in "0123456789abcdef" for char in value)
                   for value in previous_ids)
            or len(set(previous_ids)) != len(previous_ids)):
        raise RuntimeError("Previous published candidate manifest contains invalid or duplicate full SHA-256 node IDs")

    current_set, previous_set = set(current_ids), set(previous_ids)
    return {
        "baseline_available": True,
        "previous_count": len(previous_ids),
        "added_count": len(current_set - previous_set),
        "removed_count": len(previous_set - current_set),
        "net_change": len(current_set) - len(previous_set),
    }

UDP_QUIC_PROXY_TYPES = {"hysteria", "hysteria2", "tuic", "wireguard", "mieru", "juicity"}
UDP_QUIC_NETWORKS = {"udp", "quic"}


def tcp_prefilter(proxy: dict, timeout: float = 3.0) -> tuple[str, str]:
    """Only reject an explicit TCP connection refusal; preserve every uncertain result."""
    proxy_type = str(proxy.get("type", "")).strip().lower()
    network = str(proxy.get("network", "")).strip().lower()
    if proxy_type in UDP_QUIC_PROXY_TYPES or network in UDP_QUIC_NETWORKS:
        return "skipped", "udp_quic"
    server = proxy.get("server")
    port = proxy.get("port")
    if not isinstance(server, str) or not server.strip():
        return "preserved", "missing_server"
    try:
        port = int(port)
    except (TypeError, ValueError):
        return "preserved", "invalid_port"
    if not 1 <= port <= 65535:
        return "preserved", "invalid_port"
    try:
        with socket.create_connection((server.strip(), port), timeout=timeout):
            return "connected", "tcp_connected"
    except OSError as exc:
        if exc.errno == errno.ECONNREFUSED or getattr(exc, "winerror", None) == 10061:
            return "rejected", "tcp_connection_refused"
        return "preserved", f"uncertain_{type(exc).__name__}"


def run_tcp_prefilter(proxies: list[dict]) -> tuple[list[dict], list[dict]]:
    """One TCP attempt per eligible node; no retries and no timeout-based deletion."""
    if not proxies:
        return [], []
    workers = min(100, len(proxies))
    kept, rejected = [], []
    counts = {"connected": 0, "skipped": 0, "preserved": 0, "rejected": 0}
    reasons = {}
    with ThreadPoolExecutor(max_workers=workers) as executor:
        futures = {executor.submit(tcp_prefilter, proxy): proxy for proxy in proxies}
        for future in as_completed(futures):
            proxy = futures[future]
            try:
                status, reason = future.result()
            except Exception as exc:
                status, reason = "preserved", f"uncertain_{type(exc).__name__}"
            counts[status] += 1
            reasons[reason] = reasons.get(reason, 0) + 1
            if status == "rejected":
                rejected.append(proxy)
            else:
                kept.append(proxy)
    print(
        "Cloud TCP prefilter (single attempt; only ECONNREFUSED is rejected): "
        f"connected={counts['connected']}, skipped_udp_quic={counts['skipped']}, "
        f"preserved_uncertain={counts['preserved']}, explicitly_refused={counts['rejected']}"
    )
    for reason, count in sorted(reasons.items()):
        print(f"Cloud TCP result {reason}: {count}")
    return kept, rejected

def sanitized_mihomo_output(result, proxies: list[dict]) -> str:
    """Return useful Mihomo diagnostics without exposing proxy credentials or endpoints."""
    output = "\n".join(
        part.strip() for part in (result.stdout or "", result.stderr or "") if part.strip()
    )
    secrets = set()

    def collect(value):
        if isinstance(value, dict):
            for item in value.values():
                collect(item)
        elif isinstance(value, list):
            for item in value:
                collect(item)
        elif isinstance(value, str) and value:
            secrets.add(value)

    collect(proxies)
    for secret in sorted(secrets, key=len, reverse=True):
        output = output.replace(secret, "[REDACTED]")
    lines = [line[:500] for line in output.splitlines() if line.strip()]
    return "\n".join(lines[:30]) or "(Mihomo returned no diagnostic text)"


def main() -> None:
    sources = configured_sources()
    snapshot_dir = Path("source-snapshots")
    old_snapshots = load_snapshots(snapshot_dir)
    cache_path = os.getenv("SOURCE_CACHE_PATH", "source-cache.json")
    try:
        cache = load_cache(cache_path)
    except ValueError as exc:
        print(f"Source validator cache invalid; fetching unconditionally: {exc}")
        cache = empty_cache()

    fetched: dict[str, dict] = {}
    changed_source_ids: set[str] = set()
    source_status: dict[str, dict] = {}
    cache_changed = False
    failures = []

    def fetch_job(source):
        source_id, url = source["id"], source["url"]
        previous = old_snapshots.get(source_id)
        try:
            return ("ok", source_id, url, previous, fetch_one(source, cache, previous), None)
        except Exception as exc:
            return ("error", source_id, url, previous, None, exc)

    results = []
    workers = max(1, min(int(os.getenv("SOURCE_WORKERS", "10") or "10"), len(sources)))
    with ThreadPoolExecutor(max_workers=workers) as executor:
        futures = [executor.submit(fetch_job, source) for source in sources]
        for future in as_completed(futures):
            results.append(future.result())

    for outcome, source_id, url, previous, result, error in sorted(results, key=lambda row: row[1]):
        if outcome == "ok":
            source_id, snapshot, parsed, status, headers, *tail = result
            fetched[source_id] = snapshot
            rejected = tail[0] if tail else 0
            snapshot_changed = bool(tail[1]) if len(tail) > 1 else False
            if snapshot_changed:
                changed_source_ids.add(source_id)
            source_status[source_id] = {
                "status": status, "node_count": len(snapshot["nodes"]),
                "snapshot_changed": snapshot_changed,
                "rejected_http": rejected, "configured_url_sha256": url_fingerprint(url),
            }
            if status == 200:
                cache_changed = record_response(cache, url, status, headers) or cache_changed
            print(f"{source_id}: HTTP {status}; snapshot nodes={len(snapshot['nodes'])}; rejected HTTP={rejected}")
            continue
        current_url_hash = url_fingerprint(url)
        if previous is None:
            source_status[source_id] = {
                "status": "missing", "node_count": 0,
                "error": type(error).__name__,
                "source_url_sha256": current_url_hash,
                "configured_url_sha256": current_url_hash,
            }
            failures.append(source_id)
            print(f"{source_id}: initial fetch failed ({type(error).__name__}: {error}); no empty snapshot created")
            continue
        if not can_retain_previous_snapshot(previous, url):
            source_status[source_id] = {
                "status": "source_changed_error", "node_count": 0,
                "error": type(error).__name__,
                "source_url_sha256": None,
                "configured_url_sha256": current_url_hash,
            }
            failures.append(source_id)
            print(f"{source_id}: configured URL changed and fetch failed ({type(error).__name__}: {error}); old source snapshot discarded")
            continue
        fetched[source_id] = previous
        source_status[source_id] = {
            "status": "error", "node_count": len(previous.get("nodes", [])),
            "error": type(error).__name__,
            "configured_url_sha256": current_url_hash,
        }
        failures.append(source_id)
        print(f"{source_id}: fetch/parse failed; retained matching previous snapshot ({type(error).__name__}: {error})")

    if not fetched:
        raise RuntimeError("No usable source snapshots are available; refusing to replace the existing pool")
    if os.getenv("FULL_SOURCE_REFRESH", "").strip().lower() == "true" and failures:
        raise RuntimeError(
            "Full source refresh incomplete; refusing to publish a partial reset. "
            + "Failed enabled sources: " + ", ".join(sorted(failures))
        )

    # Drop source groups whose configured URL changed but could not be fetched; never reuse an old URL's nodes.
    snapshot_dir.mkdir(parents=True, exist_ok=True)
    for old_id in set(old_snapshots) - set(fetched):
        (snapshot_dir / f"{old_id}.json").unlink(missing_ok=True)
    for source_id, snapshot in fetched.items():
        atomic_json(snapshot_dir / f"{source_id}.json", snapshot)
    source_manifest = {
        "schema_version": 1,
        "updated_at": now_iso(),
        "sources": [
            {
                "source_id": source["id"],
                "name": source["name"],
                "source_url_sha256": fetched.get(source["id"], {}).get("source_url_sha256"),
                "configured_url_sha256": source_status.get(source["id"], {}).get(
                    "configured_url_sha256",
                    source_status.get(source["id"], {}).get("source_url_sha256"),
                ),
                "fetched_at": fetched.get(source["id"], {}).get("fetched_at"),
                "checked_at": fetched.get(source["id"], {}).get("checked_at"),
                "last_status": source_status.get(source["id"], {}).get("status", "missing"),
                "node_count": source_status.get(source["id"], {}).get("node_count", 0),
                "error": source_status.get(source["id"], {}).get("error"),
            }
            for source in sources
        ],
    }
    atomic_json(Path("source-manifest.json"), source_manifest)
    if cache_changed:
        save_cache(cache_path, cache)

    # Name-only mainland-China filter. Taiwan labels take precedence and are retained.
    # Persisted per-source snapshots remain raw; filter only this build's working copies.
    excluded_mainland_names = 0
    for snapshot in fetched.values():
        retained = []
        for proxy in snapshot.get("nodes", []):
            if is_mainland_china_node_name(str(proxy.get("name", ""))):
                excluded_mainland_names += 1
            else:
                retained.append(proxy)
        snapshot["nodes"] = retained
    if not any(snapshot.get("nodes") for snapshot in fetched.values()):
        raise RuntimeError("Mainland-China name filter removed every source node; refusing to replace the existing pool")
    print(f"Mainland-China name filter: excluded={excluded_mainland_names}; Taiwan labels preserved")

    state_path = Path("candidate/probe-state.json")
    state = json.loads(state_path.read_text(encoding="utf-8")) if state_path.is_file() else {
        "schema_version": 1, "nodes": {}
    }
    state_nodes = state.setdefault("nodes", {})

    pool_path = Path("candidate/pool.yaml")
    if pool_path.is_file():
        existing_pool = yaml.safe_load(pool_path.read_text(encoding="utf-8")) or {"proxies": []}
    else:
        existing_pool = {"proxies": []}
    pool_manifest_path = Path("candidate/pool-manifest.json")
    if pool_manifest_path.is_file():
        existing_pool_manifest = json.loads(pool_manifest_path.read_text(encoding="utf-8"))
        existing_pool_nodes = existing_pool_manifest.get("nodes", [])
        # Preserve the previous persistent-pool baseline before overwriting it.
        # The phone candidate manifest may previously have contained only a
        # source delta, so it is not a valid baseline for total-pool change counts.
        atomic_json(Path("previous-pool-manifest.json"), {
            "schema_version": 1, "nodes": existing_pool_nodes,
        })
    else:
        existing_pool_nodes = []

    # Build the next pool strictly from per-source snapshot additions plus
    # the current pool. Probe/receipt history is not used to decide eligibility.
    pool, queue = build_incremental_pool(
        fetched, old_snapshots, existing_pool,
        existing_nodes=existing_pool_nodes, generated_at=now_iso(),
    )
    print(
        f"Snapshot delta: added_unique={len(queue['proxies'])}; "
        f"current_pool_before_cloud_prefilter={len(pool['proxies'])}"
    )

    # A node that reappears as a new snapshot delta starts with a fresh lifecycle
    # record. Old receipt fingerprints are not a permanent blacklist.
    # Every node in a changed source snapshot is eligible for this phone
    # cycle, including a fingerprint that may still exist in a legacy pool
    # with a failed lifecycle marker. Existing passed nodes keep their status.
    current_new_ids = set(pool.get("source_refresh_ids", []))
    for fingerprint in current_new_ids:
        if fingerprint in state_nodes and state_nodes[fingerprint].get("status") == "passed":
            continue
        state_nodes[fingerprint] = {
            "status": "pending",
            "first_seen_at": now_iso(),
            "last_seen_at": now_iso(),
        }

    pool_security_by_fp = {
        node_fingerprint(proxy): classify_proxy_security(proxy)
        for proxy in pool["proxies"]
    }
    for meta in pool["nodes"]:
        meta["security"] = pool_security_by_fp[meta["fingerprint"]]
    queue_security_by_fp = {
        node_fingerprint(proxy): classify_proxy_security(proxy)
        for proxy in queue["proxies"]
    }
    for meta in queue["nodes"]:
        meta["security"] = queue_security_by_fp[meta["fingerprint"]]
    security_summary = classify_nodes(pool["proxies"])

    # Run the existing cloud-side safety prefilter only on new snapshot-delta entries.
    candidates = queue["proxies"]
    state_nodes = state["nodes"]
    rejected_this_run: set[str] = set()
    validated = []
    for proxy in candidates:
        fingerprint = node_fingerprint(proxy)
        if builder.valid_reality_node(proxy):
            validated.append(proxy)
        else:
            rejected_this_run.add(fingerprint)
            state_nodes[fingerprint].update({
                "status": "precheck_failed", "reason": "invalid_reality",
                "completed_at": now_iso(),
            })

    # Persist the exact same canonical names that were used by the cloud
    # prefilter. Previously unique_names() was applied only to temporary
    # Mihomo test copies, while the published YAML/manifest kept raw names.
    validated = builder.unique_names(validated)

    if validated:
        with tempfile.TemporaryDirectory(prefix="autohub-incremental-") as tmp:
            test_path = str(Path(tmp) / "test.yaml")
            builder.write_yaml(test_path, builder.test_config(
                builder.unique_names(validated), builder.PROBE_WORKERS
            ))
            mihomo_bin = os.getenv("MIHOMO_BIN", "./mihomo")
            check = __import__("subprocess").run(
                [mihomo_bin, "-t", "-f", test_path], capture_output=True, text=True, timeout=45
            )
            if check.returncode:
                rejected = builder.find_mihomo_rejected_proxies(validated, mihomo_bin)
                if not rejected:
                    raise RuntimeError("Mihomo rejected the incremental queue but no invalid node could be isolated")
                rejected_ids = {node_fingerprint(item) for item in rejected}
                rejected_this_run.update(rejected_ids)
                for fingerprint in rejected_ids:
                    state_nodes[fingerprint].update({"status": "precheck_failed", "reason": "mihomo_config", "completed_at": now_iso()})
                validated = [item for item in validated if node_fingerprint(item) not in rejected_ids]
                if validated:
                    builder.write_yaml(test_path, builder.test_config(
                        builder.unique_names(validated), builder.PROBE_WORKERS
                    ))
                    retry = __import__("subprocess").run(
                        [mihomo_bin, "-t", "-f", test_path], capture_output=True, text=True, timeout=45
                    )
                    if retry.returncode:
                        print("Mihomo full-worker config validation failed; checking the same remaining nodes with one worker.")
                        diagnostic_path = str(Path(tmp) / "diagnostic-one-worker.yaml")
                        builder.write_yaml(diagnostic_path, builder.test_config(
                            builder.unique_names(validated), 1
                        ))
                        diagnostic = __import__("subprocess").run(
                            [mihomo_bin, "-t", "-f", diagnostic_path],
                            capture_output=True, text=True, timeout=45
                        )
                        print(f"Mihomo one-worker diagnostic return code: {diagnostic.returncode}")
                        print("Mihomo one-worker diagnostic output (redacted):")
                        print(sanitized_mihomo_output(diagnostic, validated))
                        print("Mihomo full-worker retry output (redacted):")
                        print(sanitized_mihomo_output(retry, validated))
                        raise RuntimeError(
                            "Mihomo rejected the remaining queue after node isolation; "
                            f"one_worker_returncode={diagnostic.returncode}, "
                            f"full_worker_returncode={retry.returncode}"
                        )

    # One TCP attempt: only an explicit connection refusal is grounds for deletion.
    validated, tcp_rejected = run_tcp_prefilter(validated)
    for proxy in tcp_rejected:
        fingerprint = node_fingerprint(proxy)
        rejected_this_run.add(fingerprint)
        state_nodes[fingerprint].update({
            "status": "precheck_failed",
            "reason": "tcp_connection_refused",
            "completed_at": now_iso(),
        })

    # Keep only nodes that have passed on the phone, plus surviving additions
    # from this build's source delta. This also cleans legacy pending entries
    # that were retained by earlier full-pool queue builds.
    current_new_ids.difference_update(rejected_this_run)
    pool = retain_passed_and_new_pool_nodes(pool, state, current_new_ids)
    active_ids = {node_fingerprint(proxy) for proxy in pool["proxies"]}
    state["nodes"] = {
        fingerprint: record for fingerprint, record in state_nodes.items()
        if fingerprint in active_ids and isinstance(record, dict)
    }
    state_nodes = state["nodes"]

    pool_security_by_fp = {
        node_fingerprint(proxy): classify_proxy_security(proxy)
        for proxy in pool["proxies"]
    }
    for meta in pool["nodes"]:
        meta["security"] = pool_security_by_fp[meta["fingerprint"]]
    security_summary = classify_nodes(pool["proxies"])
    atomic_yaml(Path("candidate/pool.yaml"), {"proxies": pool["proxies"]})
    atomic_json(Path("candidate/pool-manifest.json"), {
        "schema_version": 1, "generated_at": pool["generated_at"],
        "security_summary": security_summary, "nodes": pool["nodes"],
    })

    # Rebuild the complete phone candidate snapshot from the persistent pool.
    # New snapshot additions have passed the cloud prefilter above; existing
    # pool nodes must remain represented even when their source snapshots are
    # unchanged. This preserves the established receipt/pool lifecycle semantics.
    phone_queue, state = build_queue_from_pool(pool, state, generated_at=now_iso())
    state_nodes = state["nodes"]
    candidate_proxies = [dict(node) for node in phone_queue["proxies"]]
    queue_manifest_nodes = [dict(item) for item in phone_queue["nodes"]]
    security_by_fingerprint = {
        item["fingerprint"]: item.get("security") for item in pool["nodes"]
    }
    for item in queue_manifest_nodes:
        security = security_by_fingerprint.get(item["fingerprint"])
        if security is not None:
            item["security"] = security

    # Enforce name uniqueness at the final serialization boundary, then sync
    # the manifest by immutable node fingerprint.
    candidate_proxies = canonicalize_candidate_output(candidate_proxies, queue_manifest_nodes)
    candidate_path = Path("candidates/candidates.yaml")
    candidate_path.parent.mkdir(parents=True, exist_ok=True)
    candidate_bytes = atomic_yaml(candidate_path, {"proxies": candidate_proxies})

    # Publish a parallel sing-box document specifically for L×Box imports.
    # It contains node outbounds only; L×Box builds its own runtime/TUN profile.
    lxbox_document, lxbox_report = export_lxbox_candidate(candidate_proxies)
    atomic_json(Path("candidates/candidates-lxbox.json"), lxbox_document)
    atomic_json(Path("candidates/lxbox-compatibility.json"), lxbox_report)
    print(
        "L×Box candidate export: "
        f"{lxbox_report['exported_nodes']}/{lxbox_report['source_nodes']} nodes; "
        f"skipped={lxbox_report['skipped_nodes']}"
    )
    for item in lxbox_report["skipped"]:
        print(
            "L×Box candidate skipped: "
            f"name={item['name']!r}, type={item['type']!r}, reason={item['reason']}"
        )

    snapshot_delta = build_snapshot_delta(
        queue_manifest_nodes, Path("previous-pool-manifest.json")
    )
    # Phone display count is intentionally independent of the persistent pool
    # size: count previously phone-passed nodes plus this build's source-delta
    # nodes. Keep the source-delta IDs so receipt processing can preserve this
    # display meaning when it refreshes the manifest later.
    candidate_ids = {item["fingerprint"] for item in queue_manifest_nodes}
    # source_refresh_ids includes both genuinely new nodes and nodes already
    # in the pool that became eligible again because their source changed.
    # current_new_ids has already had cloud/TCP/Mihomo rejections removed and
    # the candidate intersection excludes anything filtered from the final pool.
    pool_display = build_pool_display(candidate_ids, state_nodes, current_new_ids)
    if len(candidate_proxies) != pool_display["display_total"]:
        raise RuntimeError(
            "Phone candidate count does not match passed-plus-new display count: "
            f"yaml={len(candidate_proxies)}, display={pool_display['display_total']}"
        )
    # The backend's canonical identity is already carried in node_id. The
    # fingerprint field is byte-for-byte identical and is optional in the
    # Android contract, so omit that duplicate from the published manifest.
    # Keep per-node security metadata: Android displays it in node history and
    # copies it into phone receipts.
    candidate_manifest_nodes = [
        {key: value for key, value in item.items() if key != "fingerprint"}
        for item in queue_manifest_nodes
    ]
    candidate_manifest = {
        "schema_version": 1,
        "generated_at": now_iso(),
        "candidate_sha256": hashlib.sha256(candidate_bytes).hexdigest(),
        "security_summary": security_summary,
        "snapshot_delta": snapshot_delta,
        "pool_display": pool_display,
        "nodes": candidate_manifest_nodes,
    }
    atomic_json_compact(Path("candidates/manifest.json"), candidate_manifest)
    atomic_json(state_path, state)

    os.makedirs("candidates", exist_ok=True)
    with open(os.getenv("GITHUB_OUTPUT", "/dev/null"), "a", encoding="utf-8") as output:
        output.write(f"has_candidates={'true' if candidate_proxies else 'false'}\n")
        output.write("has_source_updates=true\n")
        output.write(f"has_cache_updates={'true' if cache_changed else 'false'}\n")

    status_counts = {}
    for record in state_nodes.values():
        status = str(record.get("status", "unset"))
        status_counts[status] = status_counts.get(status, 0) + 1
    status_summary = ",".join(
        f"{status}={count}" for status, count in sorted(status_counts.items())
    ) or "none"
    print(
        f"Probe state distribution: {status_summary}"
    )
    print(
        "Native security classification: "
        f"encrypted={security_summary['encrypted']}, "
        f"unencrypted={security_summary['unencrypted']}, "
        f"unknown={security_summary['unknown']}; "
        f"enabled={security_summary['enabled']}; "
        f"not_enabled={security_summary['not_enabled']}; "
        f"status_unknown={security_summary['status_unknown']}; "
        f"native_capability={security_summary['native_capability']}; "
        f"optional_tls_capability={security_summary['optional_tls_capability']}; "
        f"server_support_unknown={security_summary['server_support_unknown']}; "
        f"certificate_verification_disabled={security_summary['certificate_verification_disabled']} "
        "(configuration-only; not live verified)"
    )
    print(
        f"Incremental build complete: source_groups={len(fetched)}, "
        f"source_failures_retained={len(failures)}, pool_nodes={len(pool['proxies'])}, "
        f"new_snapshot_nodes={len(queue['nodes'])}, published_pool_snapshot={len(candidate_proxies)}"
    )


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""Repair names in the existing published candidate without dropping nodes."""
from __future__ import annotations

import hashlib
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import build
from scripts.node_identity import node_fingerprint, validate_candidate_identity


def normalize_published_candidate(subscription_path: Path, manifest_path: Path) -> int:
    candidate = yaml.safe_load(subscription_path.read_text(encoding="utf-8"))
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    proxies = candidate.get("proxies") if isinstance(candidate, dict) else None
    nodes = manifest.get("nodes") if isinstance(manifest, dict) else None
    if not isinstance(proxies, list) or not isinstance(nodes, list) or len(proxies) != len(nodes):
        raise ValueError("Published subscription and manifest node lists do not match")

    manifest_by_fingerprint = {}
    for node in nodes:
        if not isinstance(node, dict):
            raise ValueError("Published manifest contains an invalid node")
        fingerprint = node.get("fingerprint")
        if not isinstance(fingerprint, str) or node.get("node_id") != fingerprint:
            raise ValueError("Published manifest has an invalid node fingerprint")
        if fingerprint in manifest_by_fingerprint:
            raise ValueError("Published manifest contains duplicate fingerprints")
        manifest_by_fingerprint[fingerprint] = node

    original_fingerprints = [node_fingerprint(proxy) for proxy in proxies]
    if len(set(original_fingerprints)) != len(original_fingerprints):
        raise ValueError("Published subscription contains duplicate proxy configurations")
    if set(original_fingerprints) != set(manifest_by_fingerprint):
        raise ValueError("Published subscription and manifest fingerprints do not match")

    normalized = build.unique_names(proxies)
    for proxy, fingerprint in zip(normalized, original_fingerprints):
        manifest_by_fingerprint[fingerprint]["name"] = proxy["name"]
    candidate["proxies"] = normalized

    yaml_bytes = yaml.safe_dump(
        candidate, allow_unicode=True, sort_keys=False, default_flow_style=False
    ).encode("utf-8")
    normalized_names = [str(proxy.get("name") or "").strip() for proxy in normalized]
    if any(not name for name in normalized_names) or len(set(normalized_names)) != len(normalized_names):
        raise ValueError("Published subscription still has empty or duplicate normalized names")
    if [node.get("name") for node in nodes] != [proxy["name"] for proxy in normalized]:
        raise ValueError("Published manifest names do not match subscription names")
    candidate["proxies"] = normalized
    validate_candidate_identity(candidate, manifest)
    manifest["candidate_sha256"] = hashlib.sha256(yaml_bytes).hexdigest()
    manifest["generated_at"] = datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")

    subscription_path.write_bytes(yaml_bytes)
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\\n", encoding="utf-8")
    return len(normalized)


if __name__ == "__main__":
    if len(sys.argv) != 3:
        raise SystemExit("usage: normalize_published_candidate.py subscription.yaml manifest.json")
    count = normalize_published_candidate(Path(sys.argv[1]), Path(sys.argv[2]))
    print(f"Normalized existing published candidate: {count} nodes")

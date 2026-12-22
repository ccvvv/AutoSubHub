#!/usr/bin/env python3
"""Build the LxBox import feed and identity sidecar from a published snapshot."""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts.export_singbox import (
    build_lxbox_identity_manifest,
    export_lxbox_candidate,
)
from scripts.node_identity import validate_candidate_identity


def write_json(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(
        json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    temporary.replace(path)


def build_snapshot(
    subscription_path: Path,
    manifest_path: Path,
    lxbox_path: Path,
    identity_path: Path,
) -> tuple[int, int]:
    candidate_bytes = subscription_path.read_bytes()
    candidate = yaml.safe_load(candidate_bytes.decode("utf-8")) or {}
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    proxies = candidate.get("proxies") if isinstance(candidate, dict) else None
    nodes = manifest.get("nodes") if isinstance(manifest, dict) else None
    if not isinstance(proxies, list) or not isinstance(nodes, list):
        raise ValueError("Published candidate or manifest is malformed")
    candidate_sha256 = hashlib.sha256(candidate_bytes).hexdigest()
    if manifest.get("candidate_sha256") != candidate_sha256:
        raise ValueError("Published candidate YAML hash does not match manifest")
    validate_candidate_identity(candidate, manifest)

    document, report = export_lxbox_candidate(proxies)
    sidecar = build_lxbox_identity_manifest(
        proxies, nodes, document, report, candidate_sha256
    )
    write_json(lxbox_path, document)
    write_json(identity_path, sidecar)
    return report["exported_nodes"], report["skipped_nodes"]


if __name__ == "__main__":
    if len(sys.argv) != 5:
        raise SystemExit(
            "usage: build_lxbox_candidate_snapshot.py "
            "subscription.yaml manifest.json subscription-lxbox.json lxbox-identity.json"
        )
    exported, skipped = build_snapshot(*(Path(arg) for arg in sys.argv[1:]))
    print(f"LxBox candidate snapshot: exported={exported}, unsupported={skipped}")

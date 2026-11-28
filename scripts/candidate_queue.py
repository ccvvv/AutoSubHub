"""Helpers for merging immutable phone-probe candidate batches."""
from __future__ import annotations

import hashlib
import json
import subprocess
from collections import OrderedDict
from pathlib import Path

import requests
import yaml

from scripts.node_identity import node_fingerprint


def canonical_fingerprint(proxy: dict) -> str:
    """Compatibility alias for the one canonical system-wide fingerprint."""
    return node_fingerprint(proxy)


def merge_candidate_snapshots(snapshots: list[tuple[str, dict, dict]]) -> tuple[dict, dict, list[str]]:
    """Merge (commit, candidate, manifest) snapshots; retain first name and all provenance."""
    merged = OrderedDict()
    commits = []
    for commit, candidate, manifest in snapshots:
        if commit not in commits:
            commits.append(commit)
        proxies = candidate.get("proxies")
        nodes = manifest.get("nodes")
        if not isinstance(proxies, list) or not isinstance(nodes, list):
            raise ValueError(f"Invalid candidate snapshot at {commit}")
        by_name = {item.get("name"): item for item in proxies
                   if isinstance(item, dict) and isinstance(item.get("name"), str)}
        if len(by_name) != len(proxies):
            raise ValueError(f"Invalid or duplicate proxy names at {commit}")
        manifest_by_name = {item.get("name"): item for item in nodes
                            if isinstance(item, dict) and isinstance(item.get("name"), str)}
        if len(manifest_by_name) != len(nodes) or set(manifest_by_name) != set(by_name):
            raise ValueError(f"Manifest does not match candidate at {commit}")
        for name, proxy in by_name.items():
            fingerprint = canonical_fingerprint(proxy)
            declared_id = manifest_by_name[name].get("node_id")
            declared_fingerprint = manifest_by_name[name].get("fingerprint")
            # Every published candidate manifest must carry the complete SHA-256 ID.
            if declared_id != fingerprint:
                raise ValueError(f"Candidate manifest identity mismatch at {commit}: {name}")
            if declared_fingerprint is not None and declared_fingerprint != fingerprint:
                raise ValueError(f"Candidate full fingerprint mismatch at {commit}: {name}")
            entry = merged.setdefault(fingerprint, {
                "proxy": dict(proxy), "source_commits": [], "source_names": [],
            })
            if commit not in entry["source_commits"]:
                entry["source_commits"].append(commit)
            if name not in entry["source_names"]:
                entry["source_names"].append(name)

    proxies = []
    nodes = []
    used_names = set()
    for fingerprint, entry in merged.items():
        proxy = dict(entry["proxy"])
        original_name = proxy["name"]
        if original_name in used_names:
            proxy["name"] = f"{original_name} [{fingerprint[:6]}]"
        used_names.add(proxy["name"])
        proxies.append(proxy)
        nodes.append({
            "node_id": fingerprint,
            "fingerprint": fingerprint,
            "name": proxy["name"],
            "source_commits": entry["source_commits"],
            "source_names": entry["source_names"],
        })
    return {"proxies": proxies}, {"nodes": nodes}, commits


def collect_pending_candidate_batches(remote: str, repo: str, branch: str,
                                      session: requests.Session, state_path: Path,
                                      bootstrap_limit: int = 20) -> tuple[dict, dict, list[str], str]:
    """Fetch every candidate revision newer than the last uploaded phone receipt."""
    ref = f"refs/heads/{branch}"
    shallow = subprocess.run(
        ["git", "rev-parse", "--is-shallow-repository"],
        check=True, capture_output=True, text=True, timeout=10,
    ).stdout.strip() == "true"
    fetch_args = ["git", "fetch", "--quiet"]
    fetch_args += ["--unshallow"] if shallow else []
    fetch_args += [remote, ref]
    subprocess.run(fetch_args, check=True, capture_output=True, text=True, timeout=180)
    # A commit that deletes candidate/subscription.yaml is present in ordinary
    # path history too, but it is not a downloadable candidate batch. Include
    # only commits that add or modify the immutable candidate snapshot.
    commits_text = subprocess.run(
        ["git", "log", "--diff-filter=AM", "FETCH_HEAD", "--format=%H",
         "--", "candidate/subscription.yaml"],
        check=True, capture_output=True, text=True, timeout=30,
    ).stdout
    history = [line.strip().lower() for line in commits_text.splitlines() if line.strip()]
    if not history:
        raise RuntimeError("No candidate subscription history found on published branch")
    tip = history[0]
    try:
        state = json.loads(state_path.read_text(encoding="utf-8"))
        local_cursor = state.get("last_uploaded_candidate_commit", "")
    except (OSError, ValueError, TypeError):
        local_cursor = ""

    # Both the durable processed ledger and a newer pending receipt are
    # authoritative remote facts. Check both and choose the furthest cursor.
    # Network/HTTP/JSON errors fail closed; never silently trust local cache.
    remote_cursors = []
    root = f"https://raw.githubusercontent.com/{repo}/{branch}/receipts"

    processed_response = session.get(f"{root}/processed/latest.json", timeout=20)
    if processed_response.status_code == 200:
        processed_data = processed_response.json()
        if (not isinstance(processed_data, dict)
                or processed_data.get("schema_version") != 1
                or processed_data.get("status") != "processed"):
            raise RuntimeError("Remote processed receipt ledger is malformed; refusing to advance queue")
        receipt_sha = processed_data.get("receipt_sha256")
        if not isinstance(receipt_sha, str) or len(receipt_sha) != 64:
            raise RuntimeError("Remote processed receipt SHA is invalid; refusing to advance queue")
        immutable_response = session.get(
            f"{root}/processed/{receipt_sha}.json", timeout=20
        )
        immutable_response.raise_for_status()
        immutable_data = immutable_response.json()
        if immutable_data != processed_data:
            raise RuntimeError("Remote latest/immutable processing records differ; refusing to advance queue")
        processed_commit = processed_data.get("candidate_commit")
        if not isinstance(processed_commit, str) or processed_commit not in history:
            raise RuntimeError(
                "Remote processed receipt cursor is not present in published history; "
                "refusing to skip candidate batches."
            )
        remote_cursors.append(processed_commit)
    elif processed_response.status_code != 404:
        processed_response.raise_for_status()

    # A pending receipt can be newer than the last processed ledger. It must
    # also advance the queue so a second phone batch cannot retest its nodes.
    pending_response = session.get(f"{root}/latest.json", timeout=20)
    if pending_response.status_code == 200:
        pending_data = pending_response.json()
        pending_commit = pending_data.get("candidate_commit") if isinstance(pending_data, dict) else None
        if not isinstance(pending_commit, str) or pending_commit not in history:
            raise RuntimeError(
                "Remote pending receipt cursor is invalid or absent from published history; "
                "refusing to skip candidate batches."
            )
        remote_cursors.append(pending_commit)
    elif pending_response.status_code != 404:
        pending_response.raise_for_status()

    remote_cursor = min(remote_cursors, key=history.index) if remote_cursors else ""

    if not remote_cursor:
        # One-time migration: before durable records existed, the cloud workflow
        # deleted the receipt in a commit whose parent still contains the exact
        # successfully processed receipt. Recover that cursor from remote Git history.
        consumed = subprocess.run(
            ["git", "log", "--grep=Consume successfully processed phone receipt",
             "-1", "--format=%H", "FETCH_HEAD"],
            check=True, capture_output=True, text=True, timeout=30,
        ).stdout.strip()
        if consumed:
            parent = subprocess.run(
                ["git", "rev-parse", f"{consumed}^"],
                check=True, capture_output=True, text=True, timeout=10,
            ).stdout.strip()
            old_receipt = subprocess.run(
                ["git", "show", f"{parent}:receipts/latest.json"],
                check=True, capture_output=True, text=True, timeout=10,
            ).stdout
            try:
                old_data = json.loads(old_receipt)
            except (TypeError, ValueError) as exc:
                raise RuntimeError("Legacy consumed receipt in remote Git history is invalid") from exc
            legacy_commit = old_data.get("candidate_commit") if isinstance(old_data, dict) else None
            if not isinstance(legacy_commit, str) or legacy_commit not in history:
                raise RuntimeError(
                    "Legacy remote receipt cursor is not present in published history; "
                    "refusing to skip candidate batches."
                )
            remote_cursor = legacy_commit

    if remote_cursor:
        # The GitHub receipt/processing record is the only cursor authority.
        # Local state is a cache and must never skip batches on its own.
        pending = history[:history.index(remote_cursor)]
    else:
        # No verifiable remote receipt exists. Ignore any stale local cursor and
        # backfill a bounded window rather than risk silently skipping batches.
        pending = history[:max(1, bootstrap_limit)]
    if not pending:
        raise RuntimeError("No new candidate batches since the last successful receipt upload")

    ordered_commits = list(reversed(pending))
    snapshots = []
    for commit in ordered_commits:
        base = f"https://raw.githubusercontent.com/{repo}/{commit}/candidate/"
        mirrors = (
            ("GitHub Raw", base),
            ("GHFast", f"https://ghfast.top/{base}"),
            ("GH-Proxy", f"https://gh-proxy.com/{base}"),
        )
        errors = []
        verified = None
        for source, mirror in mirrors:
            try:
                candidate_response = session.get(mirror + "subscription.yaml", timeout=45)
                candidate_response.raise_for_status()
                manifest_response = session.get(mirror + "manifest.json", timeout=45)
                manifest_response.raise_for_status()
                candidate_bytes = candidate_response.content
                manifest = manifest_response.json()
                digest = hashlib.sha256(candidate_bytes).hexdigest()
                if manifest.get("candidate_sha256") != digest:
                    raise ValueError("candidate/manifest SHA256 mismatch")
                verified = (candidate_bytes, manifest)
                print(f"Candidate batch {commit[:10]} verified via {source}")
                break
            except (requests.RequestException, ValueError, json.JSONDecodeError) as exc:
                errors.append(f"{source}: {type(exc).__name__}: {exc}")
        if verified is None:
            raise RuntimeError(
                f"Unable to download candidate batch {commit}: " + " | ".join(errors)
            )
        candidate_bytes, manifest = verified
        candidate = yaml.safe_load(candidate_bytes) or {}
        snapshots.append((commit, candidate, manifest))

    merged_candidate, merged_manifest, source_commits = merge_candidate_snapshots(snapshots)
    return merged_candidate, merged_manifest, source_commits, tip

#!/usr/bin/env python3
"""Verify the local phone receipt against the published GitHub data branch."""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

import requests

DEFAULT_REPO = "ccvvv/AutoSubHub"
DEFAULT_BRANCH = "published-subscriptions"


def get_json(session: requests.Session, url: str):
    response = session.get(url, timeout=20)
    if response.status_code == 404:
        return None
    response.raise_for_status()
    value = response.json()
    if not isinstance(value, dict):
        raise ValueError(f"Remote JSON is not an object: {url}")
    return value


def inspect_receipt(receipt_path: Path, repo: str, branch: str) -> dict:
    if not receipt_path.is_file():
        return {"status": "no_local_receipt", "verified": False}
    raw = receipt_path.read_bytes()
    if not raw:
        raise ValueError("Local receipt is empty")
    digest = hashlib.sha256(raw).hexdigest()
    local = json.loads(raw.decode("utf-8"))
    if not isinstance(local, dict) or local.get("status") != "completed":
        raise ValueError("Local receipt is not a completed receipt")

    root = f"https://raw.githubusercontent.com/{repo}/{branch}/receipts"
    with requests.Session() as session:
        ledger_url = f"{root}/processed/{digest}.json"
        ledger = get_json(session, ledger_url)
        if ledger is not None:
            if (ledger.get("schema_version") != 1
                    or ledger.get("status") != "processed"
                    or ledger.get("receipt_sha256") != digest
                    or ledger.get("candidate_commit") != local.get("candidate_commit")):
                raise ValueError("Remote processing record does not match local receipt SHA/candidate commit")
            return {
                "status": "processed",
                "verified": True,
                "receipt_sha256": digest,
                "candidate_commit": ledger.get("candidate_commit", ""),
                "processed_at": ledger.get("processed_at", ""),
                "receipt_commit": ledger.get("receipt_commit", ""),
            }

        pending = get_json(session, f"{root}/latest.json")
        if pending is not None:
            pending_raw = session.get(f"{root}/latest.json", timeout=20)
            pending_raw.raise_for_status()
            remote_digest = hashlib.sha256(pending_raw.content).hexdigest()
            if remote_digest == digest:
                remote_data = json.loads(pending_raw.content.decode("utf-8"))
                if remote_data.get("candidate_commit") != local.get("candidate_commit"):
                    raise ValueError("Remote pending receipt candidate commit mismatch")
                return {
                    "status": "uploaded_pending",
                    "verified": True,
                    "receipt_sha256": digest,
                    "candidate_commit": local.get("candidate_commit", ""),
                }
        return {
            "status": "unverified",
            "verified": False,
            "receipt_sha256": digest,
            "candidate_commit": local.get("candidate_commit", ""),
            "reason": "No matching pending receipt or durable processed record exists on GitHub",
        }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", default="receipt.json")
    parser.add_argument("--repo", default=DEFAULT_REPO)
    parser.add_argument("--branch", default=DEFAULT_BRANCH)
    args = parser.parse_args()
    try:
        result = inspect_receipt(Path(args.input).expanduser(), args.repo, args.branch)
        print(json.dumps(result, ensure_ascii=False))
        return 0 if result.get("verified") else 2
    except (OSError, UnicodeError, ValueError, requests.RequestException) as exc:
        print(json.dumps({
            "status": "unverified",
            "verified": False,
            "reason": f"{type(exc).__name__}: {exc}",
        }, ensure_ascii=False))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

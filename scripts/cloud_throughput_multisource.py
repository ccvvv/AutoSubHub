#!/usr/bin/env python3
"""Multi-source wrapper for the isolated cloud-throughput experiment.

The existing probe pipeline and SFA export remain unchanged. Each phone-approved
node is tested against Cloudflare first, then OVHcloud if Cloudflare fails.
A successful fallback is a successful node. No official subscription is written.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
if str(REPOSITORY_ROOT) not in sys.path:
    sys.path.insert(0, str(REPOSITORY_ROOT))

from scripts import cloud_throughput_test as base

DOWNLOAD_SOURCES = [
    {
        "name": "cloudflare",
        "url": "https://speed.cloudflare.com/__down?bytes=10485760",
        "expected_bytes": 10 * 1024 * 1024,
    },
    {
        "name": "ovhcloud",
        "url": "https://lil1-rbx.speedtest.network.ovh.net/files/10Mb.dat",
        "expected_bytes": 10 * 1024 * 1024,
    },
]
_thread_state = threading.local()


def classify_failure(curl_code: int, http_status: int, stderr: str,
                     downloaded: int, expected: int) -> str:
    message = (stderr or "").lower()
    if http_status == 429:
        return "rate_limited"
    if curl_code == 28 or "timed out" in message or "timeout" in message:
        return "timeout"
    if curl_code in (5, 6, 7, 35, 52, 55, 56) or http_status == 0:
        return "connection_failed"
    if http_status >= 400:
        return "http_failed"
    if downloaded < expected:
        return "incomplete_download"
    return "http_failed"


def download_from_source(port: int, timeout: float, source: dict) -> dict:
    command = [
        "curl", "--silent", "--show-error", "--location",
        "--connect-timeout", str(timeout), "--max-time", str(timeout),
        "--proxy", f"socks5h://127.0.0.1:{port}",
        "--output", os.devnull,
        "--write-out", "%{http_code}\\t%{size_download}\\t%{time_total}",
        source["url"],
    ]
    started = time.monotonic()
    try:
        result = subprocess.run(
            command, capture_output=True, text=True, timeout=timeout + 1
        )
        elapsed = max(time.monotonic() - started, 0.000001)
        fields = (result.stdout or "").strip().split("\\t")
        status = int(fields[0]) if fields and fields[0].isdigit() else 0
        downloaded = int(float(fields[1])) if len(fields) > 1 and fields[1] else 0
        reported_elapsed = float(fields[2]) if len(fields) > 2 and fields[2] else elapsed
        passed = (
            result.returncode == 0
            and status == 200
            and downloaded == source["expected_bytes"]
        )
        failure = "" if passed else classify_failure(
            result.returncode, status, result.stderr, downloaded,
            source["expected_bytes"],
        )
        return {
            "source": source["name"],
            "url": source["url"],
            "status": "passed" if passed else failure,
            "http_status": status,
            "downloaded_bytes": downloaded,
            "expected_bytes": source["expected_bytes"],
            "elapsed_seconds": round(reported_elapsed, 4),
            "speed_bps": round(downloaded / reported_elapsed, 2) if reported_elapsed > 0 else 0,
            "curl_exit_code": result.returncode,
            "reason": "" if passed else (result.stderr.strip()[-400:] or failure),
        }
    except subprocess.TimeoutExpired:
        return {
            "source": source["name"],
            "url": source["url"],
            "status": "timeout",
            "http_status": 0,
            "downloaded_bytes": 0,
            "expected_bytes": source["expected_bytes"],
            "elapsed_seconds": round(timeout, 3),
            "speed_bps": 0,
            "curl_exit_code": 28,
            "reason": "download_process_timeout",
        }


def multi_source_download_once(port: int, timeout: float) -> dict:
    attempts = []
    for index, source in enumerate(DOWNLOAD_SOURCES):
        # The first source is paced by the original probe function. Pace every
        # additional source globally as well, keeping aggregate starts at >=1s.
        if index:
            base.pace_download()
        outcome = download_from_source(port, timeout, source)
        attempts.append(outcome)
        if outcome["status"] == "passed":
            _thread_state.source_attempts = attempts
            return {
                "passed": True,
                "downloaded_bytes": outcome["downloaded_bytes"],
                "elapsed_seconds": outcome["elapsed_seconds"],
                "speed_bps": outcome["speed_bps"],
                "http_status": outcome["http_status"],
                "reason": "",
                "source": outcome["source"],
            }

    _thread_state.source_attempts = attempts
    # A synthetic non-429 status prevents the legacy single-source retry loop
    # from repeating the entire source list. Every source has already been tried.
    return {
        "passed": False,
        "downloaded_bytes": 0,
        "elapsed_seconds": 0,
        "speed_bps": 0,
        "http_status": 503,
        "reason": "all_download_sources_failed",
    }


_original_probe_node = base.probe_node
base.download_once = multi_source_download_once


def multi_source_probe_node(node: dict, outbound: dict, binary: str,
                            port: int, timeout: float) -> dict:
    _thread_state.source_attempts = []
    result = _original_probe_node(node, outbound, binary, port, timeout)
    attempts = list(getattr(_thread_state, "source_attempts", []))
    result["source_attempts"] = attempts

    successful = next((item for item in attempts if item["status"] == "passed"), None)
    if successful:
        result["status"] = "passed"
        result["download_source_used"] = successful["source"]
        result["http_status"] = successful["http_status"]
        result["downloaded_bytes"] = successful["downloaded_bytes"]
        result["elapsed_seconds"] = successful["elapsed_seconds"]
        result["speed_bps"] = successful["speed_bps"]
        result["reason"] = ""
    elif attempts:
        failures = [item["status"] for item in attempts]
        if all(status == "rate_limited" for status in failures):
            result["status"] = "rate_limited"
        elif all(status == "timeout" for status in failures):
            result["status"] = "timeout"
        elif all(status == "connection_failed" for status in failures):
            result["status"] = "connection_failed"
        else:
            result["status"] = "failed"
        result["reason"] = "all_download_sources_failed: " + ", ".join(
            f'{item["source"]}={item["status"]}' for item in attempts
        )
    return result


base.probe_node = multi_source_probe_node


def main() -> None:
    base.main()
    if len(sys.argv) < 4:
        raise SystemExit("Expected final_yaml, output_json, and report_json arguments")
    report_path = Path(sys.argv[3])
    report = json.loads(report_path.read_text(encoding="utf-8"))
    ranking = report.get("ranking", [])
    source_attempts = [
        attempt for node in ranking for attempt in node.get("source_attempts", [])
    ]
    report["test"]["download_sources"] = [
        {
            "name": item["name"],
            "url": item["url"],
            "expected_bytes": item["expected_bytes"],
            "fallback_order": index + 1,
        }
        for index, item in enumerate(DOWNLOAD_SOURCES)
    ]
    report["test"]["fallback_policy"] = (
        "Try Cloudflare first; on any non-success try OVHcloud; "
        "a node passes if either source downloads the complete test file."
    )
    report["rate_limited_nodes"] = sum(
        node.get("status") == "rate_limited" for node in ranking
    )
    report["timeout_nodes"] = sum(
        node.get("status") == "timeout" for node in ranking
    )
    report["connection_failed_nodes"] = sum(
        node.get("status") == "connection_failed" for node in ranking
    )
    report["http_failed_source_attempts"] = sum(
        item["status"] == "http_failed" for item in source_attempts
    )
    report["incomplete_download_source_attempts"] = sum(
        item["status"] == "incomplete_download" for item in source_attempts
    )
    report["source_rate_limited_attempts"] = sum(
        item["status"] == "rate_limited" for item in source_attempts
    )
    report["source_timeout_attempts"] = sum(
        item["status"] == "timeout" for item in source_attempts
    )
    report["source_connection_failed_attempts"] = sum(
        item["status"] == "connection_failed" for item in source_attempts
    )
    report["fallback_success_nodes"] = sum(
        node.get("status") == "passed"
        and node.get("download_source_used") == DOWNLOAD_SOURCES[1]["name"]
        for node in ranking
    )
    report["download_source_successes"] = {
        source["name"]: sum(
            node.get("download_source_used") == source["name"] for node in ranking
        )
        for source in DOWNLOAD_SOURCES
    }
    report["cloud_passed_nodes"] = sum(
        node.get("status") == "passed" for node in ranking
    )
    report["cloud_failed_nodes"] = len(ranking) - report["cloud_passed_nodes"]
    report["status_counts"] = {
        status: sum(node.get("status") == status for node in ranking)
        for status in ("passed", "rate_limited", "timeout", "connection_failed", "failed")
    }
    report_path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\\n",
        encoding="utf-8",
    )
    print(
        "Multi-source summary: "
        f"passed={report['cloud_passed_nodes']}, "
        f"failed={report['cloud_failed_nodes']}, "
        f"rate-limited-nodes={report['rate_limited_nodes']}, "
        f"timeouts={report['timeout_nodes']}, "
        f"connection-failures={report['connection_failed_nodes']}, "
        f"fallback-successes={report['fallback_success_nodes']}"
    )


if __name__ == "__main__":
    main()

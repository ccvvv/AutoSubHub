#!/usr/bin/env python3
"""Measure phone-approved nodes with an independent cloud 10 MiB proxy download.

A node is eligible only when it is already present in final/latest.yaml, which is
produced from a fully accepted phone receipt. Cloud failures never delete or
rewrite the official phone-approved final subscription.
"""
from __future__ import annotations

import argparse
import json
import os
import queue
import socket
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import yaml

# When this file is executed as `python scripts/cloud_throughput_test.py`,
# Python puts scripts/ (not the repository root) on sys.path. Add the root so
# the shared exporter can be imported both as a CLI script and as a test module.
REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
if str(REPOSITORY_ROOT) not in sys.path:
    sys.path.insert(0, str(REPOSITORY_ROOT))

from scripts.export_singbox import convert

URL_TEST_URL = "https://www.gstatic.com/generate_204"
DOWNLOAD_URL = "https://speed.cloudflare.com/__down?bytes=10485760"
DOWNLOAD_BYTES = 10 * 1024 * 1024
DNS_SERVER = {
    "type": "https",
    "tag": "remote-dns",
    "server": "1.1.1.1",
    "server_port": 443,
    "path": "/dns-query",
    "tls": {"enabled": True, "server_name": "cloudflare-dns.com"},
}


def make_probe_config(outbound: dict, listen_port: int) -> dict:
    tag = outbound["tag"]
    dns = dict(DNS_SERVER)
    dns["detour"] = tag
    return {
        "log": {"level": "error"},
        "dns": {"servers": [dns], "final": "remote-dns", "strategy": "prefer_ipv4"},
        "inbounds": [{
            "type": "mixed", "tag": "probe-in",
            "listen": "127.0.0.1", "listen_port": listen_port,
        }],
        "outbounds": [outbound, {"type": "direct", "tag": "DIRECT"}],
        "route": {
            "rules": [{"protocol": "dns", "action": "hijack-dns"}],
            "final": tag,
            "auto_detect_interface": True,
        },
    }


def wait_for_listener(process: subprocess.Popen, port: int, timeout: float = 8.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if process.poll() is not None:
            return False
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.25):
                return True
        except OSError:
            time.sleep(0.1)
    return False


def url_test_once(port: int, timeout: float) -> dict:
    """Measure a sing-box-style HTTPS HEAD probe through the tested proxy."""
    command = [
        "curl", "--silent", "--show-error", "--head", "--location",
        "--connect-timeout", str(timeout), "--max-time", str(timeout),
        "--proxy", f"socks5h://127.0.0.1:{port}",
        "--output", os.devnull,
        "--write-out", "%{time_starttransfer}\t%{http_code}",
        URL_TEST_URL,
    ]
    started = time.monotonic()
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=timeout + 1)
        elapsed = max(time.monotonic() - started, 0.000001)
        fields = (result.stdout or "").strip().replace("\\t", "\t").split("\t")
        response_seconds = float(fields[0]) if fields and fields[0] else elapsed
        status = int(fields[1]) if len(fields) > 1 and fields[1] else 0
        passed = result.returncode == 0 and status == 204
        return {
            "passed": passed,
            "response_time_ms": round(response_seconds * 1000, 2),
            "http_status": status,
            "reason": "" if passed else (result.stderr.strip()[-500:] or f"http_status_{status}_curl_exit_{result.returncode}"),
        }
    except subprocess.TimeoutExpired:
        return {"passed": False, "response_time_ms": round(timeout * 1000, 2),
                "http_status": 0, "reason": "url_test_timeout"}


def download_once(port: int, timeout: float) -> dict:
    command = [
        "curl", "--silent", "--show-error", "--location", "--fail",
        "--connect-timeout", str(timeout), "--max-time", str(timeout),
        "--proxy", f"socks5h://127.0.0.1:{port}",
        "--output", os.devnull,
        "--write-out", "%{size_download}\t%{time_total}\t%{http_code}",
        DOWNLOAD_URL,
    ]
    started = time.monotonic()
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=timeout + 1)
        elapsed = max(time.monotonic() - started, 0.000001)
        fields = (result.stdout or "").strip().split("\t")
        downloaded = int(float(fields[0])) if fields and fields[0] else 0
        reported_elapsed = float(fields[1]) if len(fields) > 1 and fields[1] else elapsed
        status = int(fields[2]) if len(fields) > 2 and fields[2] else 0
        passed = result.returncode == 0 and status == 200 and downloaded == DOWNLOAD_BYTES
        return {
            "passed": passed,
            "downloaded_bytes": downloaded,
            "elapsed_seconds": round(reported_elapsed, 4),
            "speed_bps": round(downloaded / reported_elapsed, 2) if reported_elapsed > 0 else 0,
            "http_status": status,
            "reason": "" if passed else (result.stderr.strip()[-500:] or f"curl_exit_{result.returncode}"),
        }
    except subprocess.TimeoutExpired:
        return {
            "passed": False, "downloaded_bytes": 0, "elapsed_seconds": round(timeout, 3),
            "speed_bps": 0, "http_status": 0, "reason": "download_process_timeout",
        }


def probe_node(node: dict, outbound: dict, binary: str, port: int,
               timeout: float) -> dict:
    name = str(node.get("name") or outbound.get("tag") or "(unnamed)")
    attempts = 0
    last = {"passed": False, "downloaded_bytes": 0, "elapsed_seconds": 0,
            "speed_bps": 0, "http_status": 0, "reason": "not_started"}
    with tempfile.TemporaryDirectory(prefix="autohub-cloud-speed-") as temp_dir:
        config_path = Path(temp_dir) / "probe.json"
        config_path.write_text(
            json.dumps(make_probe_config(outbound, port), ensure_ascii=False),
            encoding="utf-8",
        )
        log_path = Path(temp_dir) / "sing-box.log"
        with log_path.open("w", encoding="utf-8") as log:
            process = subprocess.Popen(
                [binary, "run", "-c", str(config_path)],
                stdout=log, stderr=subprocess.STDOUT,
            )
            try:
                if not wait_for_listener(process, port):
                    detail = log_path.read_text(encoding="utf-8", errors="replace")[-1200:]
                    return {
                        "name": name, "tag": outbound["tag"], "status": "failed",
                        "attempts": 0, "downloaded_bytes": 0, "elapsed_seconds": 0,
                        "speed_bps": 0, "reason": "sing_box_start_failed: " + detail,
                    }
                url_test = url_test_once(port, timeout)
                if not url_test["passed"]:
                    return {
                        "name": name, "tag": outbound["tag"], "status": "failed",
                        "attempts": 0, "url_test_passed": False,
                        "url_test_response_time_ms": url_test["response_time_ms"],
                        "url_test_http_status": url_test["http_status"],
                        "url_test_reason": url_test["reason"],
                        "downloaded_bytes": 0, "elapsed_seconds": 0, "speed_bps": 0,
                        "reason": "url_test_failed: " + url_test["reason"],
                    }
                attempts = 1
                last = download_once(port, timeout)
                return {
                    "name": name, "tag": outbound["tag"],
                    "status": "passed" if last["passed"] else "failed",
                    "attempts": attempts, "url_test_passed": True,
                    "url_test_response_time_ms": url_test["response_time_ms"],
                    "url_test_http_status": url_test["http_status"],
                    "downloaded_bytes": last["downloaded_bytes"],
                    "elapsed_seconds": last["elapsed_seconds"],
                    "speed_bps": last["speed_bps"],
                    "http_status": last["http_status"],
                    "reason": last["reason"],
                }
            finally:
                process.terminate()
                try:
                    process.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=2)


def build_sfa_config(passed: list[tuple[dict, dict]], top_n: int = 30) -> dict:
    # Input is already sorted by cloud throughput. Keep every passing node for
    # manual choice, while the automatic URLTest group is restricted to the
    # cloud's top throughput candidates. SFA then chooses by its native latency test.
    outbounds = [item[1] for item in passed]
    tags = [item["tag"] for item in outbounds]
    auto_tags = tags[:max(1, min(top_n, len(tags)))]
    selector = {
        "type": "selector", "tag": "手动选择",
        "outbounds": ["自动选择"] + tags,
    }
    urltest = {
        "type": "urltest", "tag": "自动选择",
        "outbounds": auto_tags,
        "url": "https://www.gstatic.com/generate_204",
        "interval": "3m",
        "tolerance": 80,
    }
    dns = dict(DNS_SERVER)
    dns["detour"] = "手动选择"
    config = {
        "log": {"level": "warn"},
        "dns": {"servers": [dns], "final": "remote-dns", "strategy": "prefer_ipv4"},
        "inbounds": [{
            "type": "tun", "tag": "tun-in",
            "address": ["172.19.0.1/30"],
            "auto_route": True, "strict_route": True, "dns_mode": "hijack",
        }],
        "outbounds": [selector, urltest] + outbounds + [{"type": "direct", "tag": "DIRECT"}],
        "route": {
            "rules": [{"protocol": "dns", "action": "hijack-dns"}],
            "final": "手动选择",
            "auto_detect_interface": True,
        },
    }
    validate_best_subscription(config)
    return config


def validate_best_subscription(config: dict) -> None:
    """Fail closed unless every automatic candidate is also manually selectable."""
    outbounds = config.get("outbounds")
    if not isinstance(outbounds, list):
        raise ValueError("Best subscription has no outbounds list")
    by_tag = {}
    for item in outbounds:
        if not isinstance(item, dict) or not item.get("tag"):
            raise ValueError("Best subscription contains an outbound without a tag")
        tag = item["tag"]
        if tag in by_tag:
            raise ValueError(f"Best subscription has duplicate outbound tag: {tag}")
        by_tag[tag] = item
    manual = by_tag.get("手动选择")
    automatic = by_tag.get("自动选择")
    if not manual or manual.get("type") != "selector":
        raise ValueError("Best subscription is missing the manual selector")
    if not automatic or automatic.get("type") != "urltest":
        raise ValueError("Best subscription is missing the automatic urltest group")
    manual_members = manual.get("outbounds")
    automatic_members = automatic.get("outbounds")
    if not isinstance(manual_members, list) or not manual_members or manual_members[0] != "自动选择":
        raise ValueError("Manual selector must expose 自动选择 as its first entry")
    if len(manual_members) != len(set(manual_members)):
        raise ValueError("Manual selector contains duplicate entries")
    if not isinstance(automatic_members, list) or not automatic_members:
        raise ValueError("Automatic selector has no candidates")
    if len(automatic_members) != len(set(automatic_members)):
        raise ValueError("Automatic selector contains duplicate candidates")
    missing = sorted(set(automatic_members) - (set(manual_members) - {"自动选择"}))
    if missing:
        raise ValueError(
            "Automatic candidates are not all present in manual selector: "
            + ", ".join(missing[:10])
        )
    missing_definitions = sorted(
        (set(manual_members) | set(automatic_members)) - set(by_tag)
    )
    if missing_definitions:
        raise ValueError(
            "Best selector references missing outbound definitions: "
            + ", ".join(missing_definitions[:10])
        )


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("final_yaml")
    parser.add_argument("output_json")
    parser.add_argument("report_json")
    parser.add_argument("--sing-box", required=True)
    parser.add_argument("--workers", type=int, default=20)
    parser.add_argument("--timeout", type=float, default=10.0)
    parser.add_argument("--top-n", type=int, default=30)
    args = parser.parse_args()

    source = yaml.safe_load(Path(args.final_yaml).read_text(encoding="utf-8")) or {}
    nodes = source.get("proxies") or []
    if not isinstance(nodes, list):
        raise SystemExit("Phone-approved final YAML has no valid proxies list")

    jobs = []
    skipped = []
    for node in nodes:
        try:
            outbound = convert(node)
            jobs.append((node, outbound))
        except Exception as exc:
            skipped.append({"name": node.get("name", "(unnamed)"), "reason": str(exc)})

    ports = queue.Queue()
    for port in range(23000, 23000 + max(1, args.workers)):
        ports.put(port)

    results = []
    print(
        f"Cloud throughput test: phone-approved={len(nodes)}, convertible={len(jobs)}, "
        f"workers={args.workers}, size={DOWNLOAD_BYTES}, timeout={args.timeout}s, retries=0"
    )

    def run_one(item):
        node, outbound = item
        port = ports.get()
        try:
            return probe_node(node, outbound, args.sing_box, port, args.timeout)
        finally:
            ports.put(port)

    with ThreadPoolExecutor(max_workers=max(1, args.workers)) as executor:
        futures = [executor.submit(run_one, item) for item in jobs]
        for future in as_completed(futures):
            result = future.result()
            results.append(result)
            print(
                f"{result['status'].upper()}: {result['name']} "
                f"speed={result['speed_bps']:.0f} B/s attempts={result['attempts']}"
            )

    passed_by_name = {item["name"]: item for item in results if item["status"] == "passed"}
    outbound_by_name = {node.get("name"): outbound for node, outbound in jobs}
    ranked = sorted(
        ((passed_by_name[name], outbound_by_name[name]) for name in passed_by_name),
        key=lambda pair: pair[0]["speed_bps"],
        reverse=True,
    )

    output_path = Path(args.output_json)
    if ranked:
        config = build_sfa_config(ranked, args.top_n)
        output_path.write_text(json.dumps(config, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


    report = {
        "schema_version": 1,
        "status": "complete" if not skipped else "partial",
        "test": {
            "url_test_url": URL_TEST_URL,
            "url_test_method": "HEAD",
            "url_test_expected_http_status": 204,
            "url_test_timing": "time_to_response_headers_ms",
            "url_test_timeout_seconds": args.timeout,
            "download_url": DOWNLOAD_URL,
            "download_bytes": DOWNLOAD_BYTES,
            "timeout_seconds": args.timeout,
            "retries_after_first_attempt": 0,
            "attempts_per_node": 1,
            "workers": args.workers,
        },
        "phone_approved_nodes": len(nodes),
        "convertible_nodes": len(jobs),
        "url_test_passed_nodes": sum(1 for item in results if item.get("url_test_passed")),
        "url_test_failed_nodes": sum(1 for item in results if not item.get("url_test_passed")),
        "cloud_passed_nodes": len(ranked),
        "cloud_failed_nodes": len(results) - len(ranked),
        "conversion_skipped_nodes": len(skipped),
        "automatic_urltest_candidate_count": min(args.top_n, len(ranked)),
        "ranking": results,
        "conversion_skipped": skipped,
    }
    Path(args.report_json).write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(
        f"Cloud throughput summary: phone-approved={len(nodes)}, passed={len(ranked)}, "
        f"failed={len(results)-len(ranked)}, conversion-skipped={len(skipped)}"
    )


if __name__ == "__main__":
    main()

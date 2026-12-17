#!/usr/bin/env python3
"""Use isolated Sing-box workers to scan actual node egress IPs in parallel.

Report-only: this script never edits nodes, receipts, pools, or subscriptions.
"""
from __future__ import annotations

import argparse
import ipaddress
import json
import os
import subprocess
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from urllib.parse import quote

import requests

from ip_purity import run as build_purity_report

SECRET = "autosubhub-ip-purity-pr1"
USER_AGENT = "AutoSubHub-IP-Purity-Scanner/1.0"
EXCLUDED_TYPES = {"selector", "urltest", "direct", "block", "dns", "reject"}


def node_outbounds(config: dict) -> list[dict]:
    rows = []
    seen = set()
    for item in config.get("outbounds", []):
        if not isinstance(item, dict):
            continue
        tag = item.get("tag")
        kind = item.get("type")
        if not tag or kind in EXCLUDED_TYPES or tag in seen:
            continue
        seen.add(tag)
        rows.append(item)
    return rows


def make_worker_config(source: dict, rows: list[dict], api_port: int, mixed_port: int) -> dict:
    cfg = json.loads(json.dumps(source))
    tags = [item["tag"] for item in rows]
    if not tags:
        raise ValueError("Sing-box worker received no node outbounds")
    cfg["outbounds"] = rows + [{
        "type": "selector",
        "tag": "purity-selector",
        "outbounds": tags,
        "default": tags[0],
    }, {"type": "direct", "tag": "direct"}]
    cfg["inbounds"] = [{
        "type": "mixed",
        "tag": "purity-mixed-in",
        "listen": "127.0.0.1",
        "listen_port": mixed_port,
    }]
    for server in cfg.get("dns", {}).get("servers", []):
        if server.get("detour") == "手动选择":
            server["detour"] = "purity-selector"
    cfg["route"] = {
        "rules": [{"protocol": "dns", "action": "hijack-dns"}],
        "final": "purity-selector",
        "auto_detect_interface": True,
    }
    cfg["experimental"] = {
        "clash_api": {
            "external_controller": f"127.0.0.1:{api_port}",
            "secret": SECRET,
        }
    }
    return cfg


def scan_worker(worker_id: int, rows: list[dict], source: dict, sing_box: str,
                api_port: int, mixed_port: int) -> list[dict]:
    """One isolated Sing-box instance owns one selector; workers never race selectors."""
    discovered = []
    process = None
    try:
        with tempfile.TemporaryDirectory(prefix=f"autosubhub-purity-worker-{worker_id}-") as temp:
            config_path = Path(temp) / "config.json"
            config = make_worker_config(source, rows, api_port, mixed_port)
            config_path.write_text(json.dumps(config, ensure_ascii=False), encoding="utf-8")
            check = subprocess.run([sing_box, "check", "-c", str(config_path)],
                                   capture_output=True, text=True, timeout=45)
            if check.returncode:
                raise RuntimeError("Sing-box rejected worker config: " +
                                   (check.stderr or check.stdout)[-1200:])
            process = subprocess.Popen([sing_box, "run", "-c", str(config_path)],
                                       stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT)
            session = requests.Session()
            session.headers.update({"Authorization": f"Bearer {SECRET}",
                                    "User-Agent": USER_AGENT})
            api = f"http://127.0.0.1:{api_port}"
            proxy = f"http://127.0.0.1:{mixed_port}"
            for _ in range(60):
                if process.poll() is not None:
                    raise RuntimeError("Sing-box exited during worker startup")
                try:
                    response = session.get(api + "/version", timeout=1)
                    if response.ok:
                        break
                except requests.RequestException:
                    time.sleep(0.5)
            else:
                raise RuntimeError("Sing-box Clash API did not start for worker")

            selector_url = api + "/proxies/" + quote("purity-selector", safe="")
            for index, node in enumerate(rows, 1):
                tag = node["tag"]
                row = {"node_id": tag, "name": tag, "exit_ip": ""}
                try:
                    switched = session.put(selector_url, json={"name": tag}, timeout=12)
                    switched.raise_for_status()
                    confirmed = session.get(selector_url, timeout=8)
                    confirmed.raise_for_status()
                    selected = confirmed.json().get("now")
                    if selected != tag:
                        raise RuntimeError(f"Sing-box selected {selected!r}, expected {tag!r}")
                    response = requests.get(
                        "https://api.ipify.org?format=json",
                        proxies={"http": proxy, "https": proxy},
                        timeout=(8, 15),
                        headers={"User-Agent": USER_AGENT},
                    )
                    response.raise_for_status()
                    ip = str(response.json().get("ip") or "").strip()
                    parsed = ipaddress.ip_address(ip)
                    if not parsed.is_global:
                        raise ValueError("proxy returned a non-public IP")
                    row["exit_ip"] = ip
                except Exception as exc:
                    row["probe_error"] = f"{type(exc).__name__}: {str(exc)[:240]}"
                discovered.append(row)
                if index % 10 == 0 or index == len(rows):
                    print(f"Worker {worker_id}: {index}/{len(rows)} nodes processed", flush=True)
    except Exception as exc:
        # Preserve every input node in the report even if this worker cannot start.
        existing = {item["node_id"] for item in discovered}
        for node in rows:
            if node["tag"] not in existing:
                discovered.append({
                    "node_id": node["tag"], "name": node["tag"], "exit_ip": "",
                    "probe_error": f"worker failure: {type(exc).__name__}: {str(exc)[:240]}",
                })
    finally:
        if process is not None and process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
    return discovered


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True, help="Published Sing-box JSON subscription")
    parser.add_argument("--output", default="ip-purity-report.json")
    parser.add_argument("--sing-box", default="./sing-box")
    parser.add_argument("--limit", type=int, default=0, help="0 means all node outbounds")
    parser.add_argument("--workers", type=int, default=8, help="Isolated Sing-box worker count")
    parser.add_argument("--api-port", type=int, default=19091)
    parser.add_argument("--mixed-port", type=int, default=19100)
    args = parser.parse_args()

    if args.workers < 1 or args.workers > 32:
        raise SystemExit("--workers must be between 1 and 32")
    source = json.loads(Path(args.input).read_text(encoding="utf-8"))
    rows = node_outbounds(source)
    if args.limit:
        rows = rows[:args.limit]
    if not rows:
        raise SystemExit("No proxy outbounds found in published Sing-box config")

    worker_count = min(args.workers, len(rows))
    partitions = [rows[i::worker_count] for i in range(worker_count)]
    discovered = []
    with ThreadPoolExecutor(max_workers=worker_count) as executor:
        futures = {
            executor.submit(scan_worker, i, part, source, args.sing_box,
                            args.api_port + i * 2, args.mixed_port + i * 2): i
            for i, part in enumerate(partitions)
        }
        for future in as_completed(futures):
            worker_rows = future.result()
            discovered.extend(worker_rows)
            print(f"Worker {futures[future]} finished: {len(worker_rows)} nodes", flush=True)

    # Restore published subscription order after workers finish out of order.
    order = {node["tag"]: index for index, node in enumerate(rows)}
    discovered.sort(key=lambda item: order.get(item["node_id"], len(order)))

    fd, input_name = tempfile.mkstemp(prefix="autosubhub-egress-input-", suffix=".json")
    os.close(fd)
    input_path = Path(input_name)
    try:
        input_path.write_text(json.dumps({"nodes": discovered}, ensure_ascii=False, indent=2),
                              encoding="utf-8")
        report = build_purity_report(input_path, Path(args.output))
    finally:
        input_path.unlink(missing_ok=True)

    report["source_subscription"] = args.input
    report["egress_probe"] = {
        "engine": "Sing-box 1.14.9",
        "method": "parallel isolated Sing-box selectors via Clash API + HTTPS request to api.ipify.org",
        "worker_count": worker_count,
        "nodes_attempted": len(discovered),
        "nodes_with_public_exit_ip": sum(bool(x["exit_ip"]) for x in discovered),
        "nodes_without_exit_ip": sum(not bool(x["exit_ip"]) for x in discovered),
    }
    Path(args.output).write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\\n",
                                 encoding="utf-8")
    print(json.dumps({"nodes_attempted": len(discovered),
                      "egress_probe": report["egress_probe"],
                      "purity_counts": report["counts"],
                      "unique_exit_ips": report["unique_exit_ips"],
                      "report": args.output}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

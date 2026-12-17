#!/usr/bin/env python3
"""Use Sing-box and its Clash-compatible selector API to scan actual node egress IPs.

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


def make_worker_config(source: dict, api_port: int, mixed_port: int) -> dict:
    cfg = json.loads(json.dumps(source))
    rows = node_outbounds(cfg)
    tags = [item["tag"] for item in rows]
    if not tags:
        raise ValueError("Sing-box config contains no node outbounds")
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


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True, help="Published Sing-box JSON subscription")
    parser.add_argument("--output", default="ip-purity-report.json")
    parser.add_argument("--sing-box", default="./sing-box")
    parser.add_argument("--limit", type=int, default=0, help="0 means all node outbounds")
    parser.add_argument("--api-port", type=int, default=19091)
    parser.add_argument("--mixed-port", type=int, default=19100)
    args = parser.parse_args()

    source = json.loads(Path(args.input).read_text(encoding="utf-8"))
    rows = node_outbounds(source)
    if args.limit:
        rows = rows[:args.limit]
    if not rows:
        raise SystemExit("No proxy outbounds found in published Sing-box config")

    with tempfile.TemporaryDirectory(prefix="autosubhub-singbox-purity-") as temp:
        temp_path = Path(temp)
        config_path = temp_path / "config.json"
        config = make_worker_config(source, args.api_port, args.mixed_port)
        config["outbounds"] = [x for x in config["outbounds"]
                               if x.get("type") in EXCLUDED_TYPES or
                               x.get("tag") == "purity-selector" or
                               x.get("type") == "direct" or
                               x.get("tag") in {r["tag"] for r in rows}]
        config["outbounds"] = [
            ({**x, "outbounds": [t for t in x.get("outbounds", [])
                                  if t in {r["tag"] for r in rows}]}
             if x.get("tag") == "purity-selector" else x)
            for x in config["outbounds"]
        ]
        config_path.write_text(json.dumps(config, ensure_ascii=False), encoding="utf-8")
        check = subprocess.run([args.sing_box, "check", "-c", str(config_path)],
                               capture_output=True, text=True, timeout=45)
        if check.returncode:
            raise SystemExit("Sing-box rejected generated purity config: " +
                             (check.stderr or check.stdout)[-2000:])
        process = subprocess.Popen([args.sing_box, "run", "-c", str(config_path)],
                                   stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT)
        session = requests.Session()
        session.headers.update({"Authorization": f"Bearer {SECRET}",
                                "User-Agent": USER_AGENT})
        api = f"http://127.0.0.1:{args.api_port}"
        proxy = f"http://127.0.0.1:{args.mixed_port}"
        discovered = []
        try:
            for _ in range(60):
                if process.poll() is not None:
                    raise RuntimeError("Sing-box exited during startup")
                try:
                    response = session.get(api + "/version", timeout=1)
                    if response.ok:
                        break
                except requests.RequestException:
                    time.sleep(0.5)
            else:
                raise RuntimeError("Sing-box Clash API did not start")

            for index, node in enumerate(rows, 1):
                tag = node["tag"]
                row = {"node_id": tag, "name": tag, "exit_ip": ""}
                try:
                    selector_url = api + "/proxies/" + quote("purity-selector", safe="")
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
                    print(f"Sing-box egress discovery: {index}/{len(rows)}")
        finally:
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)

    # The Sing-box temp directory is already removed here. Keep the intermediate
    # egress list in a separate short-lived file for reputation processing.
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
        "method": "per-node selector via Clash API + HTTPS request to api.ipify.org",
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

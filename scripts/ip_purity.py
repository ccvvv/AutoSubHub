#!/usr/bin/env python3
"""One-shot IP reputation classification for known proxy egress IPs.

Input is JSON: {"nodes":[{"node_id":"...","name":"...","exit_ip":"1.2.3.4"}]}.
Only exit_ip values obtained through the actual proxy tunnel are accepted.
This module never removes or edits nodes; it writes a separate JSON report.
"""
from __future__ import annotations

import argparse
import ipaddress
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import requests

API_URL = "http://ip-api.com/batch"
FIELDS = "status,message,query,countryCode,isp,org,as,proxy,hosting,mobile"
TIMEOUT = 20


def classify(record: dict[str, Any]) -> dict[str, Any]:
    if record.get("status") != "success":
        return {"level": "unknown", "score": None, "reasons": ["信誉查询失败或无结果"]}
    proxy = record.get("proxy") is True
    hosting = record.get("hosting") is True
    mobile = record.get("mobile") is True
    reasons: list[str] = []
    score = 0
    if proxy:
        score += 80
        reasons.append("信誉数据库标记为代理/VPN/Tor")
    if hosting:
        score += 35
        reasons.append("出口属于托管/数据中心网络")
    if mobile:
        score = max(0, score - 15)
        reasons.append("数据库标记为移动网络（仅作辅助信号）")
    if proxy or score >= 80:
        level = "severe"
    elif hosting or score >= 35:
        level = "moderate"
    elif mobile:
        level = "low"
    else:
        level = "low"
        reasons.append("当前信誉源未标记代理或托管属性；不代表保证可登录")
    return {
        "level": level,
        "score": min(100, score),
        "reasons": reasons,
        "country": record.get("countryCode"),
        "isp": record.get("isp"),
        "org": record.get("org"),
        "as": record.get("as"),
        "proxy": proxy,
        "hosting": hosting,
        "mobile": mobile,
    }


def load_nodes(path: Path) -> list[dict[str, Any]]:
    data = json.loads(path.read_text(encoding="utf-8"))
    nodes = data.get("nodes") if isinstance(data, dict) else None
    if not isinstance(nodes, list):
        raise ValueError('Input must contain a "nodes" array')
    cleaned = []
    for item in nodes:
        if not isinstance(item, dict):
            continue
        ip = str(item.get("exit_ip") or "").strip()
        try:
            ipaddress.ip_address(ip)
        except ValueError:
            ip = ""
        cleaned.append({
            "node_id": item.get("node_id"),
            "name": item.get("name"),
            "exit_ip": ip,
        })
    return cleaned


def query_batch(ips: list[str], session: requests.Session | None = None) -> list[dict[str, Any]]:
    client = session or requests.Session()
    payload = [{"query": ip, "fields": FIELDS} for ip in ips]
    response = client.post(API_URL, json=payload, timeout=TIMEOUT)
    response.raise_for_status()
    data = response.json()
    if not isinstance(data, list) or len(data) != len(ips):
        raise ValueError("IP reputation provider returned an unexpected batch response")
    return data


def run(input_path: Path, output_path: Path) -> dict[str, Any]:
    nodes = load_nodes(input_path)
    unique_ips = list(dict.fromkeys(node["exit_ip"] for node in nodes if node["exit_ip"]))
    lookup: dict[str, dict[str, Any]] = {}
    for offset in range(0, len(unique_ips), 100):
        batch_ips = unique_ips[offset:offset + 100]
        try:
            records = query_batch(batch_ips)
            lookup.update({ip: classify(record) for ip, record in zip(batch_ips, records)})
        except Exception as exc:
            for ip in batch_ips:
                lookup[ip] = {"level": "unknown", "score": None,
                              "reasons": [f"查询不可用：{type(exc).__name__}"]}
    results = []
    for node in nodes:
        if not node["exit_ip"]:
            result = {"level": "unknown", "score": None,
                      "reasons": ["未能通过节点代理取得有效公网出口 IP"]}
        else:
            result = lookup.get(node["exit_ip"], {
                "level": "unknown", "score": None, "reasons": ["没有查询结果"]
            })
        results.append({**node, **result})
    counts = {level: sum(item["level"] == level for item in results)
              for level in ("low", "moderate", "severe", "unknown")}
    report = {
        "schema_version": 1,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "provider": "ip-api.com",
        "provider_scope": "proxy/VPN/Tor and hosting/mobile classification; not a comprehensive abuse blacklist",
        "nodes_checked": len(results),
        "unique_exit_ips": len(unique_ips),
        "counts": counts,
        "results": results,
        "retention_policy": "report-only; no node is removed or modified",
    }
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n",
                           encoding="utf-8")
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True, help="JSON file with actual proxy exit IPs")
    parser.add_argument("--output", default="ip-purity-report.json")
    args = parser.parse_args()
    try:
        report = run(Path(args.input), Path(args.output))
    except Exception as exc:
        print(f"IP purity run failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    print(json.dumps({"nodes_checked": report["nodes_checked"],
                      "unique_exit_ips": report["unique_exit_ips"],
                      "counts": report["counts"],
                      "report": args.output}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
"""Multi-provider IP reputation lookup for actual proxy egress IPs.

All providers are independent evidence sources. Missing credentials and provider
errors are reported separately; they never turn into a clean result.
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

IP_API_URL = "http://ip-api.com/batch"
TIMEOUT = 20


def _get_json(session: requests.Session, url: str, **kwargs: Any) -> dict[str, Any]:
    response = session.get(url, timeout=TIMEOUT, **kwargs)
    response.raise_for_status()
    data = response.json()
    if not isinstance(data, dict):
        raise ValueError("provider returned a non-object response")
    return data


def query_ip_api(ip: str, session: requests.Session) -> dict[str, Any]:
    response = session.post(IP_API_URL, json=[{
        "query": ip,
        "fields": "status,message,query,countryCode,isp,org,as,proxy,hosting,mobile"
    }], timeout=TIMEOUT)
    response.raise_for_status()
    data = response.json()
    if not isinstance(data, list) or len(data) != 1 or not isinstance(data[0], dict):
        raise ValueError("unexpected ip-api batch response")
    return data[0]


def query_abuseipdb(ip: str, session: requests.Session, key: str) -> dict[str, Any]:
    return _get_json(session, "https://api.abuseipdb.com/api/v2/check",
                     params={"ipAddress": ip, "maxAgeInDays": 90},
                     headers={"Key": key, "Accept": "application/json"}).get("data", {})


def query_ipqualityscore(ip: str, session: requests.Session, key: str) -> dict[str, Any]:
    return _get_json(session, f"https://ipqualityscore.com/api/json/ip/{key}/{ip}",
                     params={"strictness": 1, "allow_public_access_points": "true"})


def query_scamalytics(ip: str, session: requests.Session, username: str,
                      key: str, api_node: str) -> dict[str, Any]:
    base = "https://api11.scamalytics.com/v3" if api_node == "us" else "https://api12.scamalytics.com/v3"
    return _get_json(session, f"{base}/{username}",
                     params={"key": key, "ip": ip})


def query_ipinfo(ip: str, session: requests.Session, token: str) -> dict[str, Any]:
    return _get_json(session, f"https://ipinfo.io/{ip}/privacy",
                     params={"token": token})


def query_maxmind(ip: str, session: requests.Session, account_id: str,
                  license_key: str) -> dict[str, Any]:
    response = session.post(
        "https://minfraud.maxmind.com/minfraud/v2.0/insights",
        json={"ip_address": ip},
        auth=(account_id, license_key),
        headers={"Accept": "application/json"},
        timeout=TIMEOUT,
    )
    response.raise_for_status()
    data = response.json()
    if not isinstance(data, dict):
        raise ValueError("unexpected MaxMind response")
    return data


def _provider_result(fn, *args) -> dict[str, Any]:
    try:
        return {"status": "ok", "data": fn(*args)}
    except requests.HTTPError as exc:
        status = exc.response.status_code if exc.response is not None else None
        return {"status": "error", "error": f"HTTP {status}" if status else "HTTP error"}
    except requests.RequestException as exc:
        return {"status": "error", "error": type(exc).__name__}
    except Exception as exc:
        return {"status": "error", "error": type(exc).__name__}


def lookup_all(ip: str, session: requests.Session | None = None) -> dict[str, Any]:
    client = session or requests.Session()
    result: dict[str, Any] = {
        "ip_api": _provider_result(query_ip_api, ip, client)
    }
    configs = [
        ("abuseipdb", os.getenv("ABUSEIPDB_API_KEY"),
         lambda key: query_abuseipdb(ip, client, key)),
        ("ipqualityscore", os.getenv("IPQUALITYSCORE_API_KEY"),
         lambda key: query_ipqualityscore(ip, client, key)),
        ("ipinfo", os.getenv("IPINFO_TOKEN"),
         lambda key: query_ipinfo(ip, client, key)),
    ]
    for name, credential, call in configs:
        result[name] = ({"status": "skipped_no_credentials"}
                        if not credential else _provider_result(call, credential))
    scam_user, scam_key = os.getenv("SCAMALYTICS_USERNAME"), os.getenv("SCAMALYTICS_API_KEY")
    if scam_user and scam_key:
        result["scamalytics"] = _provider_result(
            query_scamalytics, ip, client, scam_user, scam_key,
            os.getenv("SCAMALYTICS_API_NODE", "eu").lower())
    else:
        result["scamalytics"] = {"status": "skipped_no_credentials"}
    mm_id, mm_key = os.getenv("MAXMIND_ACCOUNT_ID"), os.getenv("MAXMIND_LICENSE_KEY")
    if mm_id and mm_key:
        result["maxmind"] = _provider_result(query_maxmind, ip, client, mm_id, mm_key)
    else:
        result["maxmind"] = {"status": "skipped_no_credentials"}
    return result


def _data(providers: dict[str, Any], name: str) -> dict[str, Any]:
    item = providers.get(name, {})
    return item.get("data", {}) if item.get("status") == "ok" else {}


def classify_providers(providers: dict[str, Any]) -> dict[str, Any]:
    """Conservative consensus; provider-native scores are never averaged."""
    flags: list[str] = []
    hosting_flags: list[str] = []
    abuse_score = _data(providers, "abuseipdb").get("abuseConfidenceScore")
    ipqs_score = _data(providers, "ipqualityscore").get("fraud_score")
    scam = _data(providers, "scamalytics")
    scam_obj = scam.get("scamalytics", {}) if isinstance(scam.get("scamalytics"), dict) else {}
    scam_score = scam_obj.get("scamalytics_score", scam.get("scamalytics_score"))
    ip_api = _data(providers, "ip_api")
    ipinfo = _data(providers, "ipinfo")
    maxmind = _data(providers, "maxmind")
    anonymizer = maxmind.get("anonymizer", {}) if isinstance(maxmind.get("anonymizer"), dict) else {}

    if ip_api.get("proxy") is True: flags.append("ip_api:proxy")
    if ipinfo.get("vpn") or ipinfo.get("proxy") or ipinfo.get("tor") or ipinfo.get("relay"):
        flags.append("ipinfo:anonymous_ip")
    if ipqs_score is not None and float(ipqs_score) >= 90: flags.append("ipqualityscore:fraud_score>=90")
    if scam_score is not None and float(scam_score) >= 90: flags.append("scamalytics:score>=90")
    if anonymizer.get("is_anonymous") or anonymizer.get("is_anonymous_vpn") or anonymizer.get("is_public_proxy") or anonymizer.get("is_tor_exit_node") or anonymizer.get("is_residential_proxy"):
        flags.append("maxmind:anonymous_ip")
    if abuse_score is not None and float(abuse_score) >= 75:
        flags.append("abuseipdb:abuse_score>=75")

    if ip_api.get("hosting") is True: hosting_flags.append("ip_api:hosting")
    if ipinfo.get("hosting") is True: hosting_flags.append("ipinfo:hosting")
    if anonymizer.get("is_hosting_provider") is True: hosting_flags.append("maxmind:hosting")

    successful = sum(item.get("status") == "ok" for item in providers.values())
    configured = sum(item.get("status") != "skipped_no_credentials" for item in providers.values())
    if len(flags) >= 2:
        level = "severe"
    elif flags or len(hosting_flags) >= 2:
        level = "moderate"
    elif successful >= 3:
        level = "low"
    else:
        level = "unknown"
    return {
        "level": level,
        "anonymity_or_abuse_signals": flags,
        "hosting_signals": hosting_flags,
        "providers_successful": successful,
        "providers_configured": configured,
        "note": "Provider-native scores are not averaged; hosting alone is not proof of abuse.",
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
        cleaned.append({"node_id": item.get("node_id"), "name": item.get("name"), "exit_ip": ip})
    return cleaned


def run(input_path: Path, output_path: Path) -> dict[str, Any]:
    nodes = load_nodes(input_path)
    unique_ips = list(dict.fromkeys(node["exit_ip"] for node in nodes if node["exit_ip"]))
    lookup = {ip: lookup_all(ip) for ip in unique_ips}
    results = []
    for node in nodes:
        providers = lookup.get(node["exit_ip"]) if node["exit_ip"] else None
        if providers is None:
            providers = {name: {"status": "not_checked_no_exit_ip"} for name in
                         ("ip_api", "abuseipdb", "ipqualityscore", "scamalytics", "ipinfo", "maxmind")}
            summary = {"level": "unknown", "anonymity_or_abuse_signals": [],
                       "hosting_signals": [], "providers_successful": 0,
                       "providers_configured": 0, "note": "No valid public egress IP"}
        else:
            summary = classify_providers(providers)
        results.append({**node, "providers": providers, **summary})
    counts = {level: sum(item["level"] == level for item in results)
              for level in ("low", "moderate", "severe", "unknown")}
    report = {
        "schema_version": 2,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "providers": ["ip-api.com", "AbuseIPDB", "IPQualityScore", "Scamalytics", "IPinfo", "MaxMind"],
        "nodes_checked": len(results),
        "unique_exit_ips": len(unique_ips),
        "counts": counts,
        "results": results,
        "retention_policy": "report-only; no node is removed or modified",
        "credential_note": "Optional providers without configured GitHub Actions secrets are marked skipped_no_credentials, never clean.",
    }
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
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
                      "counts": report["counts"], "report": args.output}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

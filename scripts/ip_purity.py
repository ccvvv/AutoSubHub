#!/usr/bin/env python3
"""Multi-provider IP reputation lookup for actual proxy egress IPs."""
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
IP_API_FIELDS = "status,message,query,countryCode,isp,org,as,proxy,hosting,mobile"


def _response_error(response: requests.Response) -> str:
    """Return a short provider error without exposing request credentials."""
    try:
        body = response.json()
        if isinstance(body, dict):
            for key in ("message", "error", "detail"):
                if isinstance(body.get(key), str):
                    return body[key][:240]
            for key in ("errors",):
                value = body.get(key)
                if isinstance(value, list) and value and isinstance(value[0], dict):
                    detail = value[0].get("detail")
                    if isinstance(detail, str):
                        return detail[:240]
            nested = body.get("scamalytics")
            if isinstance(nested, dict) and isinstance(nested.get("error"), str):
                return nested["error"][:240]
    except (ValueError, requests.RequestException):
        pass
    return f"HTTP {response.status_code}"


def _get_json(session: requests.Session, url: str, **kwargs: Any) -> dict[str, Any]:
    response = session.get(url, timeout=TIMEOUT, **kwargs)
    if not response.ok:
        raise requests.HTTPError(_response_error(response), response=response)
    data = response.json()
    if not isinstance(data, dict):
        raise ValueError("provider returned a non-object response")
    return data


def query_ip_api(ip: str, session: requests.Session) -> dict[str, Any]:
    response = session.post(IP_API_URL, json=[{
        "query": ip, "fields": IP_API_FIELDS
    }], timeout=TIMEOUT)
    response.raise_for_status()
    data = response.json()
    if not isinstance(data, list) or len(data) != 1 or not isinstance(data[0], dict):
        raise ValueError("unexpected ip-api batch response")
    if data[0].get("status") != "success":
        raise ValueError(str(data[0].get("message") or "ip-api lookup failed"))
    return data[0]


def query_ip_api_batch(ips: list[str], session: requests.Session) -> dict[str, dict[str, Any]]:
    """Use documented batches of at most 100 IPs, avoiding per-IP rate exhaustion."""
    results: dict[str, dict[str, Any]] = {}
    for start in range(0, len(ips), 100):
        batch = ips[start:start + 100]
        response = session.post(
            IP_API_URL,
            json=[{"query": ip, "fields": IP_API_FIELDS} for ip in batch],
            timeout=TIMEOUT,
        )
        response.raise_for_status()
        payload = response.json()
        if not isinstance(payload, list) or len(payload) != len(batch):
            raise ValueError("unexpected ip-api batch response length")
        for requested_ip, item in zip(batch, payload):
            if isinstance(item, dict) and item.get("status") == "success":
                results[requested_ip] = {"status": "ok", "data": item}
            else:
                message = item.get("message", "ip-api lookup failed") if isinstance(item, dict) else "invalid ip-api row"
                results[requested_ip] = {"status": "error", "error": str(message)[:240]}
    return results


def query_abuseipdb(ip: str, session: requests.Session, key: str) -> dict[str, Any]:
    data = _get_json(session, "https://api.abuseipdb.com/api/v2/check",
                     params={"ipAddress": ip, "maxAgeInDays": 90},
                     headers={"Key": key, "Accept": "application/json"}).get("data")
    if not isinstance(data, dict):
        raise ValueError("AbuseIPDB response is missing data")
    return data


def query_ipqualityscore(ip: str, session: requests.Session, key: str) -> dict[str, Any]:
    data = _get_json(session, f"https://ipqualityscore.com/api/json/ip/{key}/{ip}",
                     params={"strictness": 1, "allow_public_access_points": "true"})
    if data.get("success") is not True:
        raise ValueError(str(data.get("message") or "IPQualityScore lookup was not successful")[:240])
    return data


def query_scamalytics(ip: str, session: requests.Session, username: str,
                      key: str, api_node: str) -> dict[str, Any]:
    # Scamalytics account credentials are bound to the US (api11) or EU (api12) node.
    base = "https://api11.scamalytics.com/v3" if api_node == "us" else "https://api12.scamalytics.com/v3"
    data = _get_json(session, f"{base}/{username}", params={"key": key, "ip": ip})
    score = data.get("scamalytics")
    if isinstance(score, dict) and score.get("status") == "error":
        raise ValueError(str(score.get("error") or "Scamalytics returned an application error")[:240])
    if not isinstance(score, dict) or score.get("status") != "ok":
        raise ValueError("Scamalytics response did not contain a successful score")
    return data


def query_ipinfo(ip: str, session: requests.Session, token: str) -> dict[str, Any]:
    return _get_json(session, f"https://ipinfo.io/{ip}/privacy", params={"token": token})


def query_maxmind(ip: str, session: requests.Session, account_id: str,
                  license_key: str) -> dict[str, Any]:
    response = session.post(
        "https://minfraud.maxmind.com/minfraud/v2.0/insights",
        json={"ip_address": ip}, auth=(account_id, license_key),
        headers={"Accept": "application/json"}, timeout=TIMEOUT,
    )
    if not response.ok:
        raise requests.HTTPError(_response_error(response), response=response)
    data = response.json()
    if not isinstance(data, dict):
        raise ValueError("unexpected MaxMind response")
    return data


def _provider_result(fn, *args) -> dict[str, Any]:
    try:
        return {"status": "ok", "data": fn(*args)}
    except requests.HTTPError as exc:
        status = exc.response.status_code if exc.response is not None else None
        detail = str(exc)[:240] or (f"HTTP {status}" if status else "HTTP error")
        return {"status": "error", "error": detail, "http_status": status}
    except requests.RequestException as exc:
        return {"status": "error", "error": type(exc).__name__}
    except Exception as exc:
        return {"status": "error", "error": str(exc)[:240] or type(exc).__name__}


def lookup_all(ip: str, session: requests.Session | None = None,
               ip_api_result: dict[str, Any] | None = None) -> dict[str, Any]:
    client = session or requests.Session()
    result: dict[str, Any] = {
        "ip_api": ip_api_result if ip_api_result is not None
        else _provider_result(query_ip_api, ip, client)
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
    if any(ipinfo.get(k) is True for k in ("vpn", "proxy", "tor", "relay")):
        flags.append("ipinfo:anonymous_ip")
    if ipqs_score is not None and float(ipqs_score) >= 90: flags.append("ipqualityscore:fraud_score>=90")
    if scam_score is not None and float(scam_score) >= 90: flags.append("scamalytics:score>=90")
    if any(anonymizer.get(k) is True for k in (
        "is_anonymous", "is_anonymous_vpn", "is_public_proxy",
        "is_tor_exit_node", "is_residential_proxy"
    )):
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
        "level": level, "anonymity_or_abuse_signals": flags,
        "hosting_signals": hosting_flags,
        "providers_successful": successful, "providers_configured": configured,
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
    # One/two batched requests replace dozens of individual ip-api calls.
    ip_api_results = _provider_result(query_ip_api_batch, unique_ips, requests.Session()) if unique_ips else {"status": "ok", "data": {}}
    ip_api_map = ip_api_results.get("data", {}) if ip_api_results.get("status") == "ok" else {}
    lookup = {
        ip: lookup_all(ip, ip_api_result=ip_api_map.get(
            ip, {"status": "error", "error": ip_api_results.get("error", "ip-api batch result missing")}))
        for ip in unique_ips
    }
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
        "schema_version": 3,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "providers": ["ip-api.com", "AbuseIPDB", "IPQualityScore", "Scamalytics", "IPinfo", "MaxMind"],
        "nodes_checked": len(results), "unique_exit_ips": len(unique_ips),
        "counts": counts, "results": results,
        "retention_policy": "report-only; no node is removed or modified",
        "credential_note": "Providers with missing credentials or failed authentication are not counted as successful or clean.",
        "ip_api_batch": {"unique_ips": len(unique_ips), "request_count": (len(unique_ips) + 99) // 100},
    }
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True)
    parser.add_argument("--output", default="ip-purity-report.json")
    args = parser.parse_args()
    try:
        report = run(Path(args.input), Path(args.output))
    except Exception as exc:
        print(f"IP purity run failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    print(json.dumps({"nodes_checked": report["nodes_checked"],
                      "unique_exit_ips": report["unique_exit_ips"],
                      "counts": report["counts"], "ip_api_batch": report["ip_api_batch"],
                      "report": args.output}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

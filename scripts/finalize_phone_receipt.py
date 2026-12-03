#!/usr/bin/env python3
"""Validate a phone receipt and build the final subscription from phone-owned lifecycle statuses."""
import base64, hashlib, json, os, sys, yaml
from pathlib import Path
from urllib.parse import parse_qs, quote, urlencode, urlparse

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.node_identity import validate_candidate_identity
from scripts.security_classification import classify_proxy_security
candidate_path = sys.argv[1]
manifest_path = sys.argv[2]
receipt_path = sys.argv[3]
out_path = sys.argv[4]

with open(candidate_path, encoding="utf-8") as f:
    candidate = yaml.safe_load(f) or {}
with open(manifest_path, encoding="utf-8") as f:
    manifest = json.load(f)
with open(receipt_path, encoding="utf-8") as f:
    receipt = json.load(f)

with open(candidate_path, "rb") as f:
    actual_hash = hashlib.sha256(f.read()).hexdigest()
candidate_commit = receipt.get("candidate_commit")
if not isinstance(candidate_commit, str) or len(candidate_commit) != 40 or any(c not in "0123456789abcdef" for c in candidate_commit):
    raise SystemExit("Receipt candidate_commit is missing or invalid; refusing to publish")
if receipt.get("candidate_sha256") != actual_hash or manifest.get("candidate_sha256") != actual_hash:
    raise SystemExit("Receipt/candidate hash mismatch; refusing to publish")
if receipt.get("status") != "completed":
    raise SystemExit("Phone receipt is not marked completed; refusing to publish")
queue_count = receipt.get("queue_candidate_count")
receipt_count = receipt.get("receipt_candidate_count")
if queue_count is not None or receipt_count is not None:
    if (type(queue_count) is not int or type(receipt_count) is not int
            or queue_count < 1 or receipt_count < 1
            or queue_count != receipt_count):
        raise SystemExit("Receipt covers only part of the cumulative queue; refusing to publish")

proxies = candidate.get("proxies")
nodes = manifest.get("nodes")
results = receipt.get("results")
if not isinstance(proxies, list) or not isinstance(nodes, list) or not isinstance(results, list):
    raise SystemExit("Invalid candidate or receipt result metadata")
try:
    validate_candidate_identity(candidate, manifest)
except ValueError as exc:
    raise SystemExit(f"Full SHA-256 fingerprint verification failed: {exc}") from exc

proxy_by_name = {p.get("name"): p for p in proxies if isinstance(p, dict) and p.get("name")}
id_to_name = {n.get("node_id"): n.get("name") for n in nodes if isinstance(n, dict)}
if (len(id_to_name) != len(nodes) or len(set(id_to_name.values())) != len(nodes)
        or set(id_to_name.values()) != set(proxy_by_name)):
    raise SystemExit("Manifest does not exactly match candidate nodes")

included_ids = set()
seen = set()
allowed_statuses = {
    "passed", "failed", "temporarily_failed", "service_restricted",
    "test_error", "insufficient_data", "confirmed_dead",
}
for item in results:
    if not isinstance(item, dict):
        raise SystemExit("Malformed receipt result")
    node_id = item.get("node_id")
    if not isinstance(node_id, str) or node_id not in id_to_name or node_id in seen:
        raise SystemExit("Unknown or duplicate node_id in receipt")
    status = item.get("status")
    if status not in allowed_statuses:
        raise SystemExit("Unsupported phone node status: " + repr(status))
    seen.add(node_id)
    # The phone is the sole authority for node lifecycle. Legacy v1 "failed"
    # is ambiguous, so it remains published until a newer receipt explicitly
    # marks the node confirmed_dead.
    speed_gate = item.get("speed_gate")
    speed_value = item.get("download_speed_bps")
    # Read legacy receipts conservatively; current NewApp receipts use speed_gate.
    low_speed_rejected = (
        (isinstance(speed_gate, dict) and speed_gate.get("status") == "rejected")
        or item.get("speed_category") == "rejected"
        or (status == "passed" and isinstance(speed_value, (int, float))
            and not isinstance(speed_value, bool) and speed_value < 200000)
    )
    if status != "confirmed_dead" and not low_speed_rejected:
        included_ids.add(node_id)

if seen != set(id_to_name):
    missing = len(set(id_to_name) - seen)
    raise SystemExit(f"Incomplete receipt: {missing} candidate nodes were not tested")
if receipt_count is not None and receipt_count != len(seen):
    raise SystemExit("Receipt tested-node count does not match its results")

final_nodes = [proxy_by_name[id_to_name[nid]] for nid in id_to_name if nid in included_ids]
if not final_nodes:
    # A fully confirmed-dead batch must clear the stale final subscription.
    with open(out_path, "w", encoding="utf-8") as handle:
        yaml.safe_dump({"proxies": [], "proxy-groups": [], "rules": []},
                       handle, allow_unicode=True, sort_keys=False)
    if len(sys.argv) > 5:
        with open(sys.argv[5], "w", encoding="utf-8") as handle:
            handle.write("")
    if len(sys.argv) > 6:
        with open(sys.argv[6], "w", encoding="utf-8") as handle:
            json.dump({"schema_version": 1, "scope": "accepted_phone_receipt_final_nodes_only",
                       "classification": {"encrypted": 0, "unencrypted": 0, "unknown": 0, "total": 0},
                       "auto_encryption": {"attempted": 0, "converted": 0, "skipped": 0,
                                           "reason": "No final nodes in accepted receipt"}}, handle, ensure_ascii=False, indent=2)
            handle.write("\\n")
    if len(sys.argv) > 7:
        Path(sys.argv[7]).parent.mkdir(parents=True, exist_ok=True)
        with open(sys.argv[7], "w", encoding="utf-8") as handle:
            yaml.safe_dump({"proxies": []}, handle, allow_unicode=True, sort_keys=False)
    if len(sys.argv) > 8:
        Path(sys.argv[8]).write_text("", encoding="utf-8")
    output_path = os.getenv("GITHUB_OUTPUT")
    if output_path:
        with open(output_path, "a", encoding="utf-8") as handle:
            handle.write("has_final_nodes=false\n")
            handle.write("has_final_config=true\n")
    print("All candidate nodes are confirmed dead; publish an empty final subscription and consume the complete receipt.")
    raise SystemExit(0)

# # Classify only nodes covered by this fully accepted phone receipt.
# High/normal labels and speed-based proxy groups are disabled. The phone's explicit
# minimum-speed gate still excludes low-speed nodes.
security_by_name = {node["name"]: classify_proxy_security(node) for node in final_nodes}
encrypted_nodes = [node for node in final_nodes if security_by_name[node["name"]]["classification"] == "encrypted"]
unencrypted_nodes = [node for node in final_nodes if security_by_name[node["name"]]["classification"] == "unencrypted"]
unknown_nodes = [node for node in final_nodes if security_by_name[node["name"]]["classification"] == "unknown"]
published_nodes = [dict(node) for node in final_nodes]
node_names = [node["name"] for node in published_nodes]
groups = []
for group_name, selected in (("已加密", encrypted_nodes), ("未加密", unencrypted_nodes), ("加密状态未知", unknown_nodes)):
    if selected:
        groups.append({"name": group_name, "type": "select", "proxies": [node["name"] for node in selected]})
groups.extend([
    {"name": "AUTO", "type": "url-test", "proxies": node_names,
     "url": "https://www.gstatic.com/generate_204", "interval": 300, "tolerance": 80},
    {"name": "手动选择", "type": "select",
     "proxies": ["AUTO"] + [group["name"] for group in groups] + node_names},
])
final_config = {
    "mixed-port": 7890, "allow-lan": False, "mode": "rule",
    "log-level": "warning", "ipv6": False,
    "proxies": published_nodes, "proxy-groups": groups,
    "rules": ["MATCH,手动选择"],
}

if len(sys.argv) > 6:
    security_report = {
        "schema_version": 1,
        "scope": "accepted_phone_receipt_final_nodes_only",
        "classification": {"encrypted": len(encrypted_nodes), "unencrypted": len(unencrypted_nodes),
                           "unknown": len(unknown_nodes), "total": len(final_nodes)},
        "auto_encryption": {
            "attempted": 0, "converted": 0,
            "skipped": len(unencrypted_nodes) + len(unknown_nodes),
            "reason": "No trusted server-side TLS/REALITY parameters are present; refusing to invent encryption settings",
        },
        "nodes": [
            {"node_id": next(nid for nid, name in id_to_name.items() if name == node["name"]),
             "name": node["name"], **security_by_name[node["name"]]}
            for node in final_nodes
        ],
    }
    with open(sys.argv[6], "w", encoding="utf-8") as handle:
        json.dump(security_report, handle, ensure_ascii=False, indent=2)
        handle.write("\n")

def build_v2raytun_subscription(nodes):
    """Encode supported final nodes as a base64 V2Ray share-link subscription."""
    links = []
    for node in nodes:
        kind = str(node.get("type", "")).lower()
        name = str(node.get("name") or node.get("server") or kind)
        server = str(node.get("server") or "")
        port = int(node.get("port") or 0)
        if not server or not 1 <= port <= 65535:
            continue
        tag = quote(name, safe="")
        try:
            if kind == "vmess":
                obj = {
                    "v": "2", "ps": name, "add": server, "port": str(port),
                    "id": str(node.get("uuid") or ""), "aid": str(node.get("alterId", 0)),
                    "scy": str(node.get("cipher") or "auto"),
                    "net": str(node.get("network") or "tcp"),
                    "type": "none", "host": "", "path": "", "tls": "tls" if node.get("tls") else "",
                    "sni": str(node.get("servername") or ""),
                }
                ws = node.get("ws-opts") or {}
                if isinstance(ws, dict):
                    obj["path"] = str(ws.get("path") or "")
                    headers = ws.get("headers") or {}
                    if isinstance(headers, dict):
                        obj["host"] = str(headers.get("Host") or headers.get("host") or "")
                raw = base64.urlsafe_b64encode(json.dumps(obj, separators=(",", ":")).encode()).decode().rstrip("=")
                links.append("vmess://" + raw)
            elif kind == "ss":
                method, password = str(node.get("cipher") or ""), str(node.get("password") or "")
                if not method or not password:
                    continue
                userinfo = base64.urlsafe_b64encode(f"{method}:{password}".encode()).decode().rstrip("=")
                links.append(f"ss://{userinfo}@{server}:{port}#{tag}")
            elif kind in ("vless", "trojan"):
                credential = str((node.get("uuid") if kind == "vless" else node.get("password")) or "")
                if not credential:
                    continue
                params = {}
                network = str(node.get("network") or "tcp")
                if network and network != "tcp":
                    params["type"] = network
                if node.get("tls") or kind == "trojan":
                    params["security"] = "tls"
                    if node.get("servername"):
                        params["sni"] = str(node["servername"])
                    if node.get("client-fingerprint"):
                        params["fp"] = str(node["client-fingerprint"])
                    alpn = node.get("alpn")
                    if isinstance(alpn, list) and alpn:
                        params["alpn"] = ",".join(map(str, alpn))
                if kind == "vless" and node.get("flow"):
                    params["flow"] = str(node["flow"])
                if network == "ws":
                    ws = node.get("ws-opts") or {}
                    if isinstance(ws, dict):
                        if ws.get("path"):
                            params["path"] = str(ws["path"])
                        headers = ws.get("headers") or {}
                        if isinstance(headers, dict) and (headers.get("Host") or headers.get("host")):
                            params["host"] = str(headers.get("Host") or headers.get("host"))
                elif network == "grpc":
                    grpc = node.get("grpc-opts") or {}
                    if isinstance(grpc, dict) and grpc.get("grpc-service-name"):
                        params["serviceName"] = str(grpc["grpc-service-name"])
                if kind == "vless":
                    reality = node.get("reality-opts") or {}
                    if isinstance(reality, dict) and reality:
                        params["security"] = "reality"
                        if reality.get("public-key"):
                            params["pb"] = str(reality["public-key"])
                        if reality.get("short-id"):
                            params["sid"] = str(reality["short-id"])
                query = urlencode(params, quote_via=quote)
                scheme = kind
                links.append(f"{scheme}://{quote(credential, safe='')}@{server}:{port}" + (f"?{query}" if query else "") + f"#{tag}")
            elif kind == "socks5":
                username = str(node.get("username") or "")
                password = str(node.get("password") or "")
                auth = f"{quote(username, safe='')}:{quote(password, safe='')}@" if username else ""
                links.append(f"socks5://{auth}{server}:{port}#{tag}")
        except (TypeError, ValueError, KeyError):
            continue
    payload = "\n".join(links)
    return base64.b64encode(payload.encode("utf-8")).decode("ascii") + ("\n" if links else "")


with open(out_path, "w", encoding="utf-8") as f:
    yaml.safe_dump(final_config, f, allow_unicode=True, sort_keys=False)

# Publish a separate importable Clash/Mihomo subscription containing only
# nodes classified as encrypted from the accepted phone-tested receipt.
if len(sys.argv) > 7:
    encrypted_path = sys.argv[7]
    Path(encrypted_path).parent.mkdir(parents=True, exist_ok=True)
    with open(encrypted_path, "w", encoding="utf-8") as handle:
        yaml.safe_dump({"proxies": [dict(node) for node in encrypted_nodes]},
                       handle, allow_unicode=True, sort_keys=False)
if len(sys.argv) > 8:
    encrypted_v2ray_path = sys.argv[8]
    Path(encrypted_v2ray_path).parent.mkdir(parents=True, exist_ok=True)
    Path(encrypted_v2ray_path).write_text(
        build_v2raytun_subscription(encrypted_nodes), encoding="utf-8"
    )

output_path = os.getenv("GITHUB_OUTPUT")
if output_path:
    with open(output_path, "a", encoding="utf-8") as handle:
        handle.write("has_final_nodes=true\n")
        handle.write("has_final_config=true\n")

if len(sys.argv) > 5:
    v2ray_path = sys.argv[5]
    encoded = build_v2raytun_subscription(published_nodes)
    if not encoded.strip():
        raise SystemExit("No nodes supported by V2Ray share-link format; refusing empty output")
    with open(v2ray_path, "w", encoding="utf-8") as f:
        f.write(encoded)
    print(f"V2Ray share-link subscription generated: {len(base64.b64decode(encoded).decode('utf-8').splitlines())} nodes")


print(f"Phone receipt accepted: {len(final_nodes)}/{len(proxies)} nodes; encrypted={len(encrypted_nodes)}, unencrypted={len(unencrypted_nodes)}, unknown={len(unknown_nodes)}; separate encrypted subscription contains {len(encrypted_nodes)} nodes")

#!/usr/bin/env python3
"""Export the phone-approved Clash final subscription as a separate Sing-box JSON config.

Unsupported Clash proxy types are reported explicitly and never affect the Clash output.
"""
import hashlib
import json
import re
import sys
from pathlib import Path

import yaml


def _mbps(value):
    """Parse Mihomo bandwidth values such as 30, '30 Mbps', or '1 Gbps'."""
    match = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*(gbps|mbps|kbps)?\s*", str(value), re.I)
    if not match:
        raise ValueError(f"invalid bandwidth value: {value}")
    amount = float(match.group(1))
    unit = (match.group(2) or "mbps").lower()
    if unit == "gbps":
        amount *= 1000
    elif unit == "kbps":
        amount /= 1000
    return max(1, int(amount))


def convert(node):
    kind = str(node.get("type", "")).lower()
    base = {
        "tag": str(node.get("name") or f"{kind}-{node.get('server')}:{node.get('port')}"),
        "server": node["server"],
        "server_port": int(node["port"]),
    }
    tls = None
    if node.get("tls") or kind in {"trojan", "anytls", "hysteria2", "tuic"}:
        tls = {"enabled": True}
        server_name = node.get("servername") or node.get("sni")
        if server_name:
            tls["server_name"] = server_name
        if node.get("skip-cert-verify") or node.get("skip_cert_verify"):
            tls["insecure"] = True
        alpn = node.get("alpn")
        if alpn:
            tls["alpn"] = alpn if isinstance(alpn, list) else [alpn]
        fingerprint = node.get("client-fingerprint")
        if fingerprint:
            tls["utls"] = {"enabled": True, "fingerprint": fingerprint}
        reality = node.get("reality-opts") or {}
        if reality:
            public_key = reality.get("public-key")
            if not public_key:
                raise ValueError("Reality is missing public-key")
            tls["reality"] = {
                "enabled": True,
                "public_key": public_key,
                "short_id": reality.get("short-id", ""),
            }

    if kind == "ss":
        base.update(type="shadowsocks", method=node.get("cipher"), password=node.get("password"))
        if node.get("plugin"):
            raise ValueError("Shadowsocks plugin requires explicit compatibility mapping")
    elif kind == "vmess":
        base.update(type="vmess", uuid=node.get("uuid"), security=node.get("cipher") or "auto",
                    alter_id=int(node.get("alterId", 0)))
        if tls:
            base["tls"] = tls
    elif kind == "vless":
        base.update(type="vless", uuid=node.get("uuid"))
        if node.get("flow"):
            base["flow"] = node["flow"]
        if tls:
            base["tls"] = tls
    elif kind == "trojan":
        base.update(type="trojan", password=node.get("password"), tls=tls or {"enabled": True})
    elif kind == "http":
        base["type"] = "http"
        if node.get("username"):
            base["username"] = node["username"]
        if node.get("password"):
            base["password"] = node["password"]
        if tls:
            base["tls"] = tls
    elif kind == "anytls":
        password = node.get("password")
        if not password:
            raise ValueError("AnyTLS is missing password")
        base.update(type="anytls", password=password, tls=tls or {"enabled": True})
    elif kind == "tuic":
        uuid = node.get("uuid")
        password = node.get("password")
        if not uuid or not password:
            raise ValueError("TUIC is missing uuid or password")
        base.update(
            type="tuic",
            uuid=uuid,
            password=password,
            congestion_control=node.get("congestion-controller") or "cubic",
            udp_relay_mode=node.get("udp-relay-mode") or "native",
            tls=tls or {"enabled": True},
        )
        reduce_rtt = node.get("reduce-rtt") or node.get("zero-rtt-handshake")
        if str(reduce_rtt).strip().lower() in {"1", "true", "yes", "on"}:
            base["zero_rtt_handshake"] = True
    elif kind == "hysteria":
        base.update(
            type="hysteria",
            auth_str=node.get("auth-str") or node.get("auth_str") or "",
            tls=tls or {"enabled": True},
        )
        if node.get("up") is not None:
            base["up_mbps"] = _mbps(node["up"])
        if node.get("down") is not None:
            base["down_mbps"] = _mbps(node["down"])
        protocol = str(node.get("protocol") or "").lower()
        if protocol in {"tcp", "udp"}:
            base["network"] = protocol
    elif kind == "hysteria2":
        password = node.get("password")
        if not password:
            raise ValueError("Hysteria2 is missing password")
        base.update(type="hysteria2", password=password, tls=tls or {"enabled": True})
        if node.get("up") is not None:
            base["up_mbps"] = _mbps(node["up"])
        if node.get("down") is not None:
            base["down_mbps"] = _mbps(node["down"])
        obfs_type = str(node.get("obfs") or "").strip().lower()
        if obfs_type:
            if obfs_type not in {"salamander", "gecko"}:
                raise ValueError(f"unsupported Hysteria2 obfs type: {obfs_type}")
            obfs_password = node.get("obfs-password") or node.get("obfs_password")
            if not obfs_password:
                raise ValueError("Hysteria2 obfs is missing obfs-password")
            obfs = {"type": obfs_type, "password": obfs_password}
            if obfs_type == "gecko":
                if node.get("obfs-min-packet-size") is not None:
                    obfs["min_packet_size"] = int(node["obfs-min-packet-size"])
                if node.get("obfs-max-packet-size") is not None:
                    obfs["max_packet_size"] = int(node["obfs-max-packet-size"])
            base["obfs"] = obfs
        ports = node.get("ports")
        if ports:
            base.pop("server_port", None)
            base["server_ports"] = [part.strip() for part in str(ports).split(",") if part.strip()]
            if not base["server_ports"]:
                raise ValueError("Hysteria2 ports is empty")
        if node.get("hop-interval") is not None:
            interval = int(node["hop-interval"])
            if interval > 0:
                base["hop_interval"] = f"{interval}s"
    elif kind == "socks5":
        base["type"] = "socks"
        if node.get("username"):
            base["username"] = node["username"]
        if node.get("password"):
            base["password"] = node["password"]
    else:
        raise ValueError(f"unsupported Clash proxy type: {kind or 'unknown'}")

    network = str(node.get("network") or "").lower()
    if network in {"ws", "grpc", "httpupgrade"}:
        if network == "ws":
            opts = node.get("ws-opts") or {}
            transport = {"type": "ws", "path": opts.get("path") or "/"}
            headers = opts.get("headers") or {}
            if headers:
                transport["headers"] = headers
        elif network == "grpc":
            opts = node.get("grpc-opts") or {}
            transport = {"type": "grpc"}
            service = opts.get("grpc-service-name")
            if service:
                transport["service_name"] = service
        else:
            opts = node.get("http-upgrade-opts") or {}
            transport = {"type": "httpupgrade", "path": opts.get("path") or "/"}
            headers = opts.get("headers") or {}
            if headers:
                transport["headers"] = headers
        base["transport"] = transport
    elif network == "http":
        # Mihomo's VMess HTTP transport maps to sing-box's V2Ray HTTP transport.
        # Mihomo permits a list of paths; sing-box accepts one path, so retain
        # the first configured path (the current published nodes use one path).
        opts = node.get("http-opts") or {}
        raw_path = opts.get("path") or ["/"]
        if isinstance(raw_path, list):
            path = next((str(item) for item in raw_path if item), "/")
        else:
            path = str(raw_path) or "/"
        transport = {
            "type": "http",
            "path": path,
            "method": str(opts.get("method") or "GET").upper(),
        }
        headers = dict(opts.get("headers") or {})
        host = None
        for key in list(headers):
            if str(key).lower() == "host":
                host = headers.pop(key)
                break
        if host:
            transport["host"] = host if isinstance(host, list) else [str(host)]
        if headers:
            transport["headers"] = headers
        base["transport"] = transport
    elif network == "h2":
        raise ValueError("transport h2 is not mapped yet")

    required = ("server",) if kind == "hysteria2" and node.get("ports") else ("server", "server_port")
    if any(not base.get(key) for key in required):
        raise ValueError("missing server or port")
    if kind in {"ss", "vmess", "vless", "trojan", "anytls", "tuic"} and not base.get(
        "password" if kind in {"trojan", "anytls", "tuic"}
        else "uuid" if kind in {"vmess", "vless", "tuic"}
        else "method"
    ):
        raise ValueError("missing authentication field")
    if kind == "hysteria" and not base.get("auth_str"):
        raise ValueError("missing Hysteria auth_str")
    return base


def export_lxbox_candidate(proxies):
    """Export a raw candidate pool as an L×Box-importable sing-box node document.

    This is intentionally not a VPN runtime profile: L×Box imports outbounds
    as source nodes and creates its own runtime/TUN configuration.
    """
    outbounds = []
    skipped = []
    tags = set()
    for node in proxies:
        name = str(node.get("name") or "(unnamed)")
        kind = str(node.get("type") or "").lower()
        if kind == "hysteria":
            skipped.append({
                "name": name,
                "type": kind,
                "reason": "protocol_extension_unsupported_on_mobile",
            })
            continue
        try:
            outbound = convert(node)
            if outbound.get("type") in {"direct", "block", "dns", "selector", "urltest"}:
                raise ValueError("non-node outbound is not importable as a candidate")
            tag = str(outbound.get("tag") or "")
            if not tag or tag in tags:
                raise ValueError("missing or duplicate outbound tag")
            tags.add(tag)
            outbounds.append(outbound)
        except Exception as exc:
            skipped.append({
                "name": name,
                "type": kind,
                "reason": str(exc)[:240],
            })
    return {"outbounds": outbounds}, {
        "source_nodes": len(proxies),
        "exported_nodes": len(outbounds),
        "skipped_nodes": len(skipped),
        "skipped": skipped,
        "status": "complete" if not skipped else "partial",
    }



def build_lxbox_identity_manifest(
    proxies, manifest_nodes, lxbox_document, lxbox_report, candidate_sha256
):
    """Bind every original candidate fingerprint to its exported LxBox outbound.

    Tags are lookup labels only. The authoritative identity is the full SHA-256
    fingerprint independently recomputed from the original Clash proxy object
    and checked against the canonical phone manifest.
    """
    from scripts.node_identity import node_fingerprint

    if not isinstance(proxies, list) or not isinstance(manifest_nodes, list):
        raise ValueError("Candidate proxies and manifest nodes must be lists")
    if not isinstance(candidate_sha256, str) or len(candidate_sha256) != 64:
        raise ValueError("Invalid canonical candidate SHA-256")

    manifest_by_fingerprint = {}
    manifest_names = set()
    for item in manifest_nodes:
        if not isinstance(item, dict):
            raise ValueError("Malformed candidate manifest entry")
        fingerprint = item.get("fingerprint")
        node_id = item.get("node_id")
        name = item.get("name")
        if (not isinstance(fingerprint, str) or len(fingerprint) != 64
                or node_id != fingerprint or not isinstance(name, str) or not name):
            raise ValueError("Manifest entry has invalid full node identity")
        if fingerprint in manifest_by_fingerprint or name in manifest_names:
            raise ValueError("Duplicate fingerprint or candidate name in manifest")
        manifest_by_fingerprint[fingerprint] = item
        manifest_names.add(name)

    if len(proxies) != len(manifest_nodes):
        raise ValueError("Candidate and manifest counts do not match")

    outbound_items = lxbox_document.get("outbounds") if isinstance(lxbox_document, dict) else None
    if not isinstance(outbound_items, list):
        raise ValueError("LxBox export has no outbound list")
    outbound_by_tag = {}
    for outbound in outbound_items:
        if not isinstance(outbound, dict):
            raise ValueError("Malformed LxBox outbound")
        tag = outbound.get("tag")
        if not isinstance(tag, str) or not tag or tag in outbound_by_tag:
            raise ValueError("Missing or duplicate LxBox outbound tag")
        outbound_by_tag[tag] = outbound

    skipped_by_name = {}
    for item in (lxbox_report.get("skipped") or []):
        if isinstance(item, dict) and isinstance(item.get("name"), str):
            skipped_by_name[item["name"]] = str(item.get("reason") or "unsupported")

    rows = []
    seen_fingerprints = set()
    seen_names = set()
    for proxy in proxies:
        if not isinstance(proxy, dict):
            raise ValueError("Malformed canonical candidate proxy")
        fingerprint = node_fingerprint(proxy)
        name = proxy.get("name")
        manifest_item = manifest_by_fingerprint.get(fingerprint)
        if (manifest_item is None or manifest_item.get("node_id") != fingerprint
                or manifest_item.get("name") != name):
            raise ValueError("Canonical proxy does not exactly match manifest identity")
        if fingerprint in seen_fingerprints or name in seen_names:
            raise ValueError("Duplicate candidate identity or name")
        seen_fingerprints.add(fingerprint)
        seen_names.add(name)

        outbound = outbound_by_tag.get(name)
        if outbound is not None:
            canonical_outbound = json.dumps(
                outbound, ensure_ascii=False, sort_keys=True, separators=(",", ":")
            ).encode("utf-8")
            rows.append({
                "node_id": fingerprint,
                "fingerprint": fingerprint,
                "source_name": name,
                "outbound_tag": name,
                "status": "exported",
                "outbound_sha256": hashlib.sha256(canonical_outbound).hexdigest(),
            })
        else:
            rows.append({
                "node_id": fingerprint,
                "fingerprint": fingerprint,
                "source_name": name,
                "status": "unsupported",
                "reason": skipped_by_name.get(name, "not_exported"),
            })

    if seen_fingerprints != set(manifest_by_fingerprint):
        raise ValueError("Identity sidecar does not cover the complete manifest")
    if set(outbound_by_tag) != {
        row["outbound_tag"] for row in rows if row["status"] == "exported"
    }:
        raise ValueError("LxBox outbound list and identity sidecar do not match")

    feed_bytes = (
        json.dumps(lxbox_document, ensure_ascii=False, indent=2, sort_keys=True) + "\\n"
    ).encode("utf-8")
    return {
        "schema_version": 1,
        "candidate_sha256": candidate_sha256,
        "lxbox_feed_sha256": hashlib.sha256(feed_bytes).hexdigest(),
        "candidate_node_count": len(rows),
        "exported_node_count": sum(row["status"] == "exported" for row in rows),
        "unsupported_node_count": sum(row["status"] == "unsupported" for row in rows),
        "nodes": rows,
    }


def main():
    source, output, report_path = map(Path, sys.argv[1:4])
    config = yaml.safe_load(source.read_text(encoding="utf-8")) or {}
    proxies = config.get("proxies") or []
    outbounds = []
    skipped = []
    tags = set()
    for node in proxies:
        name = str(node.get("name") or "(unnamed)")
        try:
            outbound = convert(node)
            if outbound["tag"] in tags:
                raise ValueError("duplicate outbound tag")
            tags.add(outbound["tag"])
            outbounds.append(outbound)
        except Exception as exc:
            skipped.append({"name": name, "type": node.get("type"), "reason": str(exc)})

    node_tags = [item["tag"] for item in outbounds]
    direct = {"type": "direct", "tag": "DIRECT"}
    if node_tags:
        selector = {"type": "selector", "tag": "手动选择", "outbounds": ["自动选择"] + node_tags}
        urltest = {
            "type": "urltest", "tag": "自动选择", "outbounds": node_tags,
            "url": "https://cp.cloudflare.com/generate_204", "interval": "3m", "tolerance": 80,
        }
        final_outbounds = [selector, urltest] + outbounds + [direct]
        final_route = "手动选择"
    else:
        final_outbounds = [direct]
        final_route = "DIRECT"
    # A complete Android VPN profile needs a TUN inbound.
    result = {
        "log": {"level": "warn"},
        "dns": {
            "servers": [{
                "type": "https",
                "tag": "remote-dns",
                "server": "1.1.1.1",
                "server_port": 443,
                "path": "/dns-query",
                "tls": {"enabled": True, "server_name": "cloudflare-dns.com"},
                "detour": final_route,
            }],
            "final": "remote-dns",
            "strategy": "prefer_ipv4",
        },
        "inbounds": [{
            "type": "tun",
            "tag": "tun-in",
            "address": ["172.19.0.1/30"],
            "auto_route": True,
            "strict_route": True,
            "dns_mode": "hijack",
        }],
        "outbounds": final_outbounds,
        "route": {
            "rules": [{"protocol": "dns", "action": "hijack-dns"}],
            "final": final_route,
            "auto_detect_interface": True,
        },
    }
    output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    report = {
        "source_nodes": len(proxies),
        "exported_nodes": len(outbounds),
        "skipped_nodes": len(skipped),
        "skipped": skipped,
        "status": "complete" if not skipped else "partial",
    }
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Sing-box export: {len(outbounds)}/{len(proxies)} nodes; skipped={len(skipped)}")
    if skipped:
        print("Some Clash nodes need additional Sing-box mapping; see the export report.")


if __name__ == "__main__":
    if len(sys.argv) != 4:
        raise SystemExit("usage: export_singbox.py final.yaml output.json report.json")
    main()

#!/usr/bin/env python3
"""Export the phone-approved Clash final subscription as a separate Sing-box JSON config.

Unsupported Clash proxy types are reported explicitly and never affect the Clash output.
"""
import json
import sys
from pathlib import Path

import yaml


def convert(node):
    kind = str(node.get("type", "")).lower()
    base = {
        "tag": str(node.get("name") or f"{kind}-{node.get('server')}:{node.get('port')}"),
        "server": node["server"],
        "server_port": int(node["port"]),
    }
    tls = None
    if node.get("tls") or kind in {"trojan", "anytls"}:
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
            # Plugin option syntax differs between Clash and Sing-box; do not guess.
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
    elif kind == "hysteria":
        base.update(
            type="hysteria",
            auth_str=node.get("auth-str") or node.get("auth_str") or "",
            tls=tls or {"enabled": True},
        )
        if node.get("up") is not None:
            base["up_mbps"] = int(float(node["up"]))
        if node.get("down") is not None:
            base["down_mbps"] = int(float(node["down"]))
        protocol = str(node.get("protocol") or "").lower()
        if protocol in {"tcp", "udp"}:
            base["network"] = protocol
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
    elif network in {"h2", "http"}:
        raise ValueError(f"transport {network} is not mapped yet")

    required = ("server", "server_port")
    if any(not base.get(key) for key in required):
        raise ValueError("missing server or port")
    if kind in {"ss", "vmess", "vless", "trojan"} and not base.get("password" if kind == "trojan" else "uuid" if kind in {"vmess", "vless"} else "method"):
        raise ValueError("missing authentication field")
    if kind == "hysteria" and not base.get("auth_str"):
        raise ValueError("missing Hysteria auth_str")
    return base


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
            "url": "https://www.gstatic.com/generate_204", "interval": "3m", "tolerance": 80,
        }
        final_outbounds = [selector, urltest] + outbounds + [direct]
        final_route = "手动选择"
    else:
        final_outbounds = [direct]
        final_route = "DIRECT"
    result = {
        "log": {"level": "warn"},
        "outbounds": final_outbounds,
        "route": {"final": final_route, "auto_detect_interface": True},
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

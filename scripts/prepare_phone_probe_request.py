#!/usr/bin/env python3
"""Prepare an immutable phone-probe candidate from an SSH-uploaded source request.

This job is intentionally read-only with respect to the candidate pool and published
subscriptions. It only creates a response bundle for the matching request UUID.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

from scripts.node_identity import node_fingerprint
from scripts.export_singbox import convert as clash_to_singbox

MAX_SOURCE_BYTES = 20 * 1024 * 1024
IGNORED_OUTBOUND_TYPES = {"direct", "block", "dns", "selector", "urltest", "wireguard", "tailscale"}


def canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def from_singbox_outbound(item: dict[str, Any]) -> dict[str, Any]:
    kind = str(item.get("type") or "").lower()
    if kind in IGNORED_OUTBOUND_TYPES:
        raise ValueError("non-node outbound")
    if kind not in {"shadowsocks", "vmess", "vless", "trojan", "http", "socks", "anytls", "hysteria", "hysteria2", "tuic"}:
        raise ValueError("unsupported sing-box outbound type: " + (kind or "unknown"))
    result: dict[str, Any] = {
        "name": str(item.get("tag") or "").strip(),
        "server": item.get("server"),
        "port": item.get("server_port"),
    }
    if not result["name"] or not result["server"] or not isinstance(result["port"], int):
        raise ValueError("outbound requires tag, server and server_port")
    tls = item.get("tls")
    if tls is not None:
        if not isinstance(tls, dict) or tls.get("enabled") is not True:
            raise ValueError("unsupported TLS configuration")
        result["tls"] = True
        if tls.get("server_name"): result["servername"] = tls["server_name"]
        if tls.get("insecure") is True: result["skip-cert-verify"] = True
        if tls.get("alpn"): result["alpn"] = tls["alpn"]
        if isinstance(tls.get("utls"), dict) and tls["utls"].get("fingerprint"):
            result["client-fingerprint"] = tls["utls"]["fingerprint"]
        reality = tls.get("reality")
        if reality is not None:
            if not isinstance(reality, dict) or reality.get("enabled") is not True or not reality.get("public_key"):
                raise ValueError("invalid Reality TLS options")
            result["reality-opts"] = {
                "public-key": reality["public_key"],
                "short-id": reality.get("short_id", ""),
            }
    if kind == "shadowsocks":
        result.update(type="ss", cipher=item.get("method"), password=item.get("password"))
    elif kind == "vmess":
        result.update(type="vmess", uuid=item.get("uuid"), cipher=item.get("security", "auto"),
                      alterId=item.get("alter_id", 0))
    elif kind == "vless":
        result.update(type="vless", uuid=item.get("uuid"))
        if item.get("flow"): result["flow"] = item["flow"]
    elif kind == "trojan":
        result.update(type="trojan", password=item.get("password"))
    elif kind == "http":
        result.update(type="http", username=item.get("username"), password=item.get("password"))
    elif kind == "socks":
        result.update(type="socks5", username=item.get("username"), password=item.get("password"))
    elif kind == "anytls":
        result.update(type="anytls", password=item.get("password"))
    elif kind == "hysteria":
        result.update(type="hysteria", **{"auth-str": item.get("auth_str") or item.get("auth")},
                      up=item.get("up_mbps"), down=item.get("down_mbps"))
    elif kind == "hysteria2":
        result.update(type="hysteria2", password=item.get("password"),
                      up=item.get("up_mbps"), down=item.get("down_mbps"))
        obfs = item.get("obfs")
        if obfs is not None:
            if not isinstance(obfs, dict) or obfs.get("type") != "salamander":
                raise ValueError("only Hysteria2 salamander obfs is supported by the phone probe")
            result["obfs"] = "salamander"
            result["obfs-password"] = obfs.get("password")
    elif kind == "tuic":
        result.update(type="tuic", uuid=item.get("uuid"), password=item.get("password"),
                      **{"congestion-controller": item.get("congestion_control"),
                         "udp-relay-mode": item.get("udp_relay_mode")})
    transport = item.get("transport")
    if transport is not None:
        if not isinstance(transport, dict):
            raise ValueError("invalid transport")
        transport_type = str(transport.get("type") or "").lower()
        if transport_type == "ws":
            result["network"] = "ws"
            result["ws-opts"] = {"path": transport.get("path") or "/",
                                 "headers": transport.get("headers") or {}}
        elif transport_type == "grpc":
            result["network"] = "grpc"
            result["grpc-opts"] = {"grpc-service-name": transport.get("service_name") or ""}
        elif transport_type == "http":
            result["network"] = "http"
            result["http-opts"] = {"path": [transport.get("path") or "/"],
                                   "method": transport.get("method") or "GET",
                                   "headers": transport.get("headers") or {}}
            if transport.get("host"):
                result["http-opts"]["headers"]["Host"] = transport["host"]
        else:
            raise ValueError("unsupported sing-box transport: " + (transport_type or "unknown"))
    # Reject options whose semantics cannot be represented by the phone's Clash-shaped converter.
    unsupported = {"detour", "bind_interface", "routing_mark", "reuse_addr", "connect_timeout",
                   "domain_resolver", "domain_strategy", "multiplex", "tcp_fast_open",
                   "tcp_multi_path", "udp_fragment"}
    present = sorted(key for key in unsupported if key in item)
    if present:
        raise ValueError("unsupported outbound options: " + ",".join(present))
    return {key: value for key, value in result.items() if value is not None}


def parse_source(raw: bytes, pool_path: Path | None) -> tuple[list[dict[str, Any]], str, int]:
    text = raw.decode("utf-8-sig")
    root: Any = None
    try:
        root = yaml.safe_load(text)
    except yaml.YAMLError:
        try:
            root = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ValueError("source is neither valid Clash YAML nor sing-box JSON") from exc
    if isinstance(root, dict) and isinstance(root.get("proxies"), list):
        source_type = "clash"
        proxies = root["proxies"]
    elif isinstance(root, dict) and isinstance(root.get("outbounds"), list):
        source_type = "sing-box"
        proxies = []
        for outbound in root["outbounds"]:
            if not isinstance(outbound, dict):
                raise ValueError("sing-box outbounds entries must be objects")
            try:
                proxies.append(from_singbox_outbound(outbound))
            except ValueError as exc:
                if str(exc) == "non-node outbound":
                    continue
                raise
    else:
        # Also accept Base64-wrapped Clash YAML.
        compact = re.sub(r"\s+", "", text)
        try:
            decoded = base64.b64decode(compact, validate=False)
            decoded_root = yaml.safe_load(decoded.decode("utf-8-sig"))
        except Exception as exc:
            raise ValueError("unsupported source format; expected Clash YAML or sing-box JSON") from exc
        if not isinstance(decoded_root, dict) or not isinstance(decoded_root.get("proxies"), list):
            raise ValueError("Base64 source does not contain a Clash proxies list")
        source_type, proxies = "clash-base64", decoded_root["proxies"]
    if not proxies:
        raise ValueError("source contains no supported proxy nodes")

    # For sing-box exports, resolve exact canonical outbound equivalence against the
    # current pool. No tag/name-only matching is permitted.
    pool_by_outbound: dict[str, list[dict[str, Any]]] = {}
    if source_type == "sing-box" and pool_path and pool_path.is_file():
        pool_root = yaml.safe_load(pool_path.read_text(encoding="utf-8")) or {}
        for node in pool_root.get("proxies") or []:
            if not isinstance(node, dict):
                continue
            try:
                exported = clash_to_singbox(node)
                key = canonical({k: v for k, v in exported.items() if k != "tag"})
                pool_by_outbound.setdefault(key, []).append(node)
            except Exception:
                continue

    unique: dict[str, dict[str, Any]] = {}
    used_names: set[str] = set()
    duplicates = 0
    for index, raw_node in enumerate(proxies):
        if not isinstance(raw_node, dict):
            raise ValueError(f"node {index + 1} is not an object")
        node = dict(raw_node)
        name = str(node.get("name") or "").strip()
        if not name:
            raise ValueError(f"node {index + 1} has no name/tag")
        node["name"] = name
        if source_type == "sing-box":
            try:
                exported = clash_to_singbox(node)
                key = canonical({k: v for k, v in exported.items() if k != "tag"})
                matches = pool_by_outbound.get(key, [])
                if len(matches) == 1:
                    node = dict(matches[0])
                elif len(matches) > 1:
                    raise ValueError("ambiguous exact sing-box-to-pool mapping")
            except Exception:
                # Keep the converted node as an external-only identity. Failed
                # nodes absent from the pool are skipped by the existing finalizer.
                pass
        fingerprint = node_fingerprint(node)
        if fingerprint in unique:
            duplicates += 1
            continue
        final_name = name
        if final_name in used_names:
            final_name = f"{name} [{fingerprint[:6]}]"
        if final_name in used_names:
            raise ValueError("node name collision after normalization")
        node["name"] = final_name
        used_names.add(final_name)
        unique[fingerprint] = node
    if not unique:
        raise ValueError("no unique supported proxy nodes")
    return list(unique.values()), source_type, duplicates


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("request_dir", type=Path)
    parser.add_argument("response_dir", type=Path)
    parser.add_argument("--pool", type=Path)
    args = parser.parse_args()
    request_dir = args.request_dir
    response_dir = args.response_dir
    request = json.loads((request_dir / "request.json").read_text(encoding="utf-8"))
    request_id = str(request.get("request_id") or "")
    if str(uuid.UUID(request_id)) != request_id:
        raise SystemExit("invalid request UUID")
    raw = (request_dir / "source.txt").read_bytes()
    if not raw or len(raw) > MAX_SOURCE_BYTES:
        raise SystemExit("source size is empty or exceeds 20 MiB")
    digest = hashlib.sha256(raw).hexdigest()
    if request.get("source_sha256") != digest:
        raise SystemExit("request source SHA-256 mismatch")
    proxies, source_type, duplicates = parse_source(raw, args.pool)
    candidate_bytes = yaml.safe_dump({"proxies": proxies}, allow_unicode=True, sort_keys=False).encode("utf-8")
    candidate_sha = hashlib.sha256(candidate_bytes).hexdigest()
    nodes = []
    for proxy in proxies:
        fingerprint = node_fingerprint(proxy)
        nodes.append({"node_id": fingerprint, "fingerprint": fingerprint, "name": proxy["name"]})
    manifest = {
        "schema_version": 1,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "candidate_sha256": candidate_sha,
        "source_type": "user_subscription",
        "source_format": source_type,
        "nodes": nodes,
    }
    response_dir.mkdir(parents=True, exist_ok=True)
    (response_dir / "candidate.yaml").write_bytes(candidate_bytes)
    (response_dir / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    result = {
        "schema_version": 1,
        "request_id": request_id,
        "status": "ready",
        "source_format": source_type,
        "source_sha256": digest,
        "candidate_sha256": candidate_sha,
        "candidate_commit": hashlib.sha1(candidate_bytes).hexdigest(),
        "node_count": len(proxies),
        "duplicates_skipped": duplicates,
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    (response_dir / "result.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()

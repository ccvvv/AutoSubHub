"""Conservative proxy encryption status and capability classification.

This is configuration analysis only. It does not prove a live handshake and
never invents server-side TLS/REALITY settings.
"""
from __future__ import annotations

from typing import Any

SECURE_SS_CIPHERS = {
    "aes-128-gcm", "aes-192-gcm", "aes-256-gcm",
    "chacha20-ietf-poly1305", "xchacha20-ietf-poly1305",
    "aes-128-cfb", "aes-192-cfb", "aes-256-cfb",
    "aes-128-ctr", "aes-192-ctr", "aes-256-ctr",
    "chacha20", "chacha20-ietf", "salsa20", "rc4-md5",
    "2022-blake3-aes-128-gcm", "2022-blake3-aes-256-gcm",
    "2022-blake3-chacha20-poly1305",
}
VMESS_SECURE_CIPHERS = {"auto", "aes-128-gcm", "chacha20-poly1305"}
NATIVE_ENCRYPTED_PROTOCOLS = {
    "trojan", "hysteria", "hysteria2", "tuic", "wireguard", "ssh", "anytls",
}


def _truthy(value: Any) -> bool:
    return value is True or (isinstance(value, str) and value.strip().lower() in {"true", "1", "yes"})


def classify_proxy_security(proxy: dict[str, Any]) -> dict[str, Any]:
    """Return legacy label plus separate enabled/capability/server-support fields."""
    if not isinstance(proxy, dict):
        raise TypeError("proxy must be a mapping")

    protocol = str(proxy.get("type", "")).strip().lower()
    tls = _truthy(proxy.get("tls"))
    reality = proxy.get("reality-opts")
    reality_key_present = isinstance(reality, dict) and bool(
        str(reality.get("public-key", "")).strip()
    )
    reality_enabled = reality_key_present
    skip_verify = _truthy(proxy.get("skip-cert-verify"))

    def result(
        classification: str,
        method: str,
        reason: str,
        status: str,
        capability: str,
        server_support: str,
    ) -> dict[str, Any]:
        return {
            "classification": classification,
            "encryption_status": status,
            "encryption_capability": capability,
            "server_support": server_support,
            "method": method,
            "reason": reason,
            "certificate_verification": (
                "disabled" if skip_verify and (tls or reality_enabled)
                else "enabled_or_default" if tls or reality_enabled
                else "not_applicable_or_unknown"
            ),
            "auto_enable_eligible": False,
            "config_only": True,
            "live_verified": False,
        }

    if protocol in NATIVE_ENCRYPTED_PROTOCOLS:
        return result(
            "encrypted", "protocol_native", f"{protocol} uses an encrypted transport",
            "enabled", "native_protocol", "confirmed_by_protocol",
        )

    if protocol == "vless":
        if reality_enabled:
            return result(
                "encrypted", "reality", "REALITY public-key parameters are configured",
                "enabled", "optional_tls_or_reality", "confirmed_by_active_config",
            )
        if tls:
            return result(
                "encrypted", "tls", "TLS is explicitly enabled in the node config",
                "enabled", "optional_tls_or_reality", "confirmed_by_active_config",
            )
        return result(
            "unencrypted", "none", "TLS/REALITY is not enabled in this node config",
            "not_enabled", "optional_tls_or_reality", "unknown",
        )

    if protocol == "vmess":
        cipher = str(proxy.get("cipher", "auto")).strip().lower()
        if cipher in VMESS_SECURE_CIPHERS:
            return result(
                "encrypted", "vmess_cipher", f"VMess cipher is {cipher}",
                "enabled", "native_cipher", "confirmed_by_active_config",
            )
        if cipher in {"none", "zero", "plain"}:
            return result(
                "unencrypted", "none", f"VMess cipher is {cipher}",
                "not_enabled", "native_cipher", "unknown",
            )
        return result(
            "unknown", "unknown", f"VMess cipher is not recognized: {cipher or '(empty)'}",
            "unknown", "unknown", "unknown",
        )

    if protocol == "ss":
        cipher = str(proxy.get("cipher", "")).strip().lower()
        if cipher in SECURE_SS_CIPHERS:
            return result(
                "encrypted", "shadowsocks_cipher", f"Shadowsocks cipher is {cipher}",
                "enabled", "native_cipher", "confirmed_by_active_config",
            )
        if cipher in {"none", "plain", "dummy"}:
            return result(
                "unencrypted", "none", f"Shadowsocks cipher is {cipher}",
                "not_enabled", "native_cipher", "unknown",
            )
        return result(
            "unknown", "unknown", f"Shadowsocks cipher is not recognized: {cipher or '(missing)'}",
            "unknown", "native_cipher", "unknown",
        )

    if protocol in {"socks5", "socks", "http"}:
        if tls:
            return result(
                "encrypted", "tls", f"{protocol} TLS transport is explicitly enabled",
                "enabled", "optional_tls", "confirmed_by_active_config",
            )
        return result(
            "unencrypted", "none", f"{protocol} TLS transport is not enabled in this config",
            "not_enabled", "optional_tls", "unknown",
        )

    if protocol == "snell":
        return result(
            "unknown", "unknown", "Snell security cannot be inferred safely from generic fields",
            "unknown", "unknown", "unknown",
        )

    return result(
        "unknown", "unknown", f"Unsupported or unrecognized proxy protocol: {protocol or '(missing)'}",
        "unknown", "unknown", "unknown",
    )


def classify_nodes(proxies: list[dict[str, Any]]) -> dict[str, int]:
    """Return aggregate legacy labels and the separate status/capability counts."""
    counts = {
        "encrypted": 0, "unencrypted": 0, "unknown": 0,
        "enabled": 0, "not_enabled": 0, "status_unknown": 0,
        "native_capability": 0, "optional_tls_capability": 0, "capability_unknown": 0,
        "server_support_confirmed": 0, "server_support_unknown": 0,
        "certificate_verification_disabled": 0,
    }
    for proxy in proxies:
        item = classify_proxy_security(proxy)
        counts[item["classification"]] += 1
        status_key = {
            "enabled": "enabled",
            "not_enabled": "not_enabled",
            "unknown": "status_unknown",
        }[item["encryption_status"]]
        counts[status_key] += 1
        capability_key = {
            "native_protocol": "native_capability",
            "native_cipher": "native_capability",
            "optional_tls": "optional_tls_capability",
            "optional_tls_or_reality": "optional_tls_capability",
            "unknown": "capability_unknown",
        }[item["encryption_capability"]]
        counts[capability_key] += 1
        support_key = (
            "server_support_confirmed"
            if item["server_support"] in {"confirmed_by_protocol", "confirmed_by_active_config"}
            else "server_support_unknown"
        )
        counts[support_key] += 1
        if item["certificate_verification"] == "disabled":
            counts["certificate_verification_disabled"] += 1
    return counts

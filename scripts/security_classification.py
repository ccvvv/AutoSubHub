"""Conservative, configuration-only classification of native proxy encryption.

This module never upgrades a plaintext proxy by inventing TLS/REALITY settings.
A server must explicitly support the selected transport security.
"""
from __future__ import annotations

from typing import Any

SECURE_SS_CIPHERS = {
    "aes-128-gcm",
    "aes-192-gcm",
    "aes-256-gcm",
    "chacha20-ietf-poly1305",
    "xchacha20-ietf-poly1305",
    "aes-128-cfb",
    "aes-192-cfb",
    "aes-256-cfb",
    "aes-128-ctr",
    "aes-192-ctr",
    "aes-256-ctr",
    "chacha20",
    "chacha20-ietf",
    "salsa20",
    "rc4-md5",
    "2022-blake3-aes-128-gcm",
    "2022-blake3-aes-256-gcm",
    "2022-blake3-chacha20-poly1305",
}

VMESS_SECURE_CIPHERS = {
    "auto",
    "aes-128-gcm",
    "chacha20-poly1305",
}


def _truthy(value: Any) -> bool:
    return value is True or (isinstance(value, str) and value.strip().lower() in {"true", "1", "yes"})


def classify_proxy_security(proxy: dict[str, Any]) -> dict[str, Any]:
    """Return a stable security label without changing the proxy configuration.

    encrypted means the supplied config explicitly selects a known encrypted
    proxy protocol/cipher or TLS transport. It is not a live handshake proof.
    """
    if not isinstance(proxy, dict):
        raise TypeError("proxy must be a mapping")

    protocol = str(proxy.get("type", "")).strip().lower()
    tls = _truthy(proxy.get("tls"))
    reality = proxy.get("reality-opts")
    reality_key_present = isinstance(reality, dict) and bool(
        str(reality.get("public-key", "")).strip()
    )

    def result(classification: str, method: str, reason: str) -> dict[str, Any]:
        return {
            "classification": classification,
            "method": method,
            "reason": reason,
            "config_only": True,
            "live_verified": False,
        }

    if protocol in {"trojan", "hysteria", "hysteria2", "tuic", "wireguard", "ssh", "anytls"}:
        return result("encrypted", "protocol_native", f"{protocol} uses an encrypted transport")

    if protocol == "vless":
        if reality_key_present:
            return result("encrypted", "reality", "VLESS config contains REALITY public-key parameters")
        if tls:
            return result("encrypted", "tls", "VLESS config explicitly enables TLS")
        return result("unencrypted", "none", "VLESS config has neither TLS nor REALITY")

    if protocol == "vmess":
        cipher = str(proxy.get("cipher", "auto")).strip().lower()
        if cipher in VMESS_SECURE_CIPHERS:
            return result("encrypted", "vmess_cipher", f"VMess cipher is {cipher}")
        if cipher in {"none", "zero", "plain"}:
            return result("unencrypted", "none", f"VMess cipher is {cipher}")
        return result("unknown", "unknown", f"VMess cipher is not recognized: {cipher or '(empty)'}")

    if protocol == "ss":
        cipher = str(proxy.get("cipher", "")).strip().lower()
        if cipher in SECURE_SS_CIPHERS:
            return result("encrypted", "shadowsocks_cipher", f"Shadowsocks cipher is {cipher}")
        if cipher in {"none", "plain", "dummy"}:
            return result("unencrypted", "none", f"Shadowsocks cipher is {cipher}")
        return result("unknown", "unknown", f"Shadowsocks cipher is not recognized: {cipher or '(missing)'}")

    if protocol in {"socks5", "socks"}:
        if tls:
            return result("encrypted", "tls", "SOCKS proxy config explicitly enables TLS transport")
        return result("unencrypted", "none", "Plain SOCKS proxy config has no TLS transport")

    if protocol == "http":
        if tls:
            return result("encrypted", "tls", "HTTP proxy config explicitly enables TLS transport")
        return result("unencrypted", "none", "Plain HTTP proxy config has no TLS transport")

    if protocol == "snell":
        return result("unknown", "unknown", "Snell security cannot be inferred safely from these generic fields")

    return result("unknown", "unknown", f"Unsupported or unrecognized proxy protocol: {protocol or '(missing)'}")


def classify_nodes(proxies: list[dict[str, Any]]) -> dict[str, int]:
    """Return aggregate counts for encrypted, unencrypted, and unknown nodes."""
    counts = {"encrypted": 0, "unencrypted": 0, "unknown": 0}
    for proxy in proxies:
        label = classify_proxy_security(proxy)["classification"]
        counts[label] += 1
    return counts

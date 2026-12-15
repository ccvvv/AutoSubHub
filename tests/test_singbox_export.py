import unittest

# CI also validates generated configs with the pinned official Sing-box 1.14.7 core.
# The workflow additionally checks the live published final YAML and uploads a short-lived test artifact.

from scripts.export_singbox import convert


class SingBoxExportTests(unittest.TestCase):
    def test_vless_reality_ws(self):
        node = {
            "name": "reality-ws", "type": "vless", "server": "example.com",
            "port": 443, "uuid": "00000000-0000-0000-0000-000000000001",
            "tls": True, "servername": "example.com",
            "client-fingerprint": "chrome",
            "reality-opts": {"public-key": "test-public-key", "short-id": "abcd"},
            "network": "ws", "ws-opts": {"path": "/edge", "headers": {"Host": "cdn.example.com"}},
        }
        result = convert(node)
        self.assertEqual(result["type"], "vless")
        self.assertEqual(result["tls"]["reality"]["public_key"], "test-public-key")
        self.assertEqual(result["transport"]["path"], "/edge")
        self.assertEqual(result["transport"]["headers"]["Host"], "cdn.example.com")

    def test_shadowsocks(self):
        result = convert({
            "name": "ss", "type": "ss", "server": "example.com",
            "port": 8388, "cipher": "aes-128-gcm", "password": "secret",
        })
        self.assertEqual(result["type"], "shadowsocks")
        self.assertEqual(result["method"], "aes-128-gcm")

    def test_trojan_tls(self):
        result = convert({
            "name": "trojan", "type": "trojan", "server": "example.com",
            "port": 443, "password": "secret", "tls": True, "servername": "example.com",
        })
        self.assertEqual(result["tls"]["server_name"], "example.com")

    def test_http_tls_and_empty_auth(self):
        result = convert({
            "name": "http-tls", "type": "http", "server": "example.com",
            "port": 443, "tls": True, "skip-cert-verify": True,
            "username": "", "password": "",
        })
        self.assertEqual(result["type"], "http")
        self.assertTrue(result["tls"]["enabled"])
        self.assertTrue(result["tls"]["insecure"])
        self.assertNotIn("username", result)

    def test_legacy_hysteria(self):
        result = convert({
            "name": "hysteria-v1", "type": "hysteria", "server": "example.com",
            "port": 443, "auth_str": "auth-secret", "up": 11, "down": 55,
            "protocol": "udp", "sni": "bing.com", "tls": True,
            "skip-cert-verify": True, "alpn": ["h3"],
        })
        self.assertEqual(result["type"], "hysteria")
        self.assertEqual(result["auth_str"], "auth-secret")
        self.assertEqual(result["up_mbps"], 11)
        self.assertEqual(result["down_mbps"], 55)
        self.assertEqual(result["network"], "udp")
        self.assertEqual(result["tls"]["server_name"], "bing.com")
        self.assertTrue(result["tls"]["insecure"])
        self.assertEqual(result["tls"]["alpn"], ["h3"])

    def test_current_final_shape_fixture_has_full_coverage(self):
        from pathlib import Path
        import yaml
        fixture = Path("tests/fixtures/final-singbox-sample.yaml")
        nodes = yaml.safe_load(fixture.read_text(encoding="utf-8"))["proxies"]
        converted = [convert(node) for node in nodes]
        self.assertEqual(len(converted), 3)
        self.assertEqual([item["type"] for item in converted], ["http", "http", "hysteria"])

    def test_unsupported_protocol_is_not_silently_mapped(self):
        with self.assertRaisesRegex(ValueError, "unsupported Clash proxy type"):
            convert({"name": "hysteria2", "type": "hysteria2", "server": "example.com", "port": 443})


if __name__ == "__main__":
    unittest.main()

import unittest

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

    def test_hysteria2_tls_auth_and_bandwidth(self):
        result = convert({
            "name": "hy2", "type": "hysteria2", "server": "example.com",
            "port": 443, "password": "secret", "sni": "www.example.com",
            "skip-cert-verify": True, "alpn": ["h3"], "up": "30 Mbps", "down": "1 Gbps",
        })
        self.assertEqual(result["type"], "hysteria2")
        self.assertEqual(result["password"], "secret")
        self.assertEqual(result["tls"]["server_name"], "www.example.com")
        self.assertTrue(result["tls"]["insecure"])
        self.assertEqual(result["tls"]["alpn"], ["h3"])
        self.assertEqual(result["up_mbps"], 30)
        self.assertEqual(result["down_mbps"], 1000)

    def test_hysteria2_obfs_gecko_and_port_hopping(self):
        result = convert({
            "name": "hy2-gecko", "type": "hysteria2", "server": "example.com",
            "port": 443, "ports": "20000-21000,22000", "hop-interval": 15,
            "password": "secret", "obfs": "gecko", "obfs-password": "obfs-secret",
            "obfs-min-packet-size": 512, "obfs-max-packet-size": 1200,
        })
        self.assertEqual(result["server_ports"], ["20000-21000", "22000"])
        self.assertNotIn("server_port", result)
        self.assertEqual(result["hop_interval"], "15s")
        self.assertEqual(result["obfs"], {
            "type": "gecko", "password": "obfs-secret",
            "min_packet_size": 512, "max_packet_size": 1200,
        })

    def test_hysteria2_requires_auth_and_obfs_password(self):
        with self.assertRaisesRegex(ValueError, "missing password"):
            convert({"type": "hysteria2", "server": "example.com", "port": 443})
        with self.assertRaisesRegex(ValueError, "missing obfs-password"):
            convert({
                "type": "hysteria2", "server": "example.com", "port": 443,
                "password": "secret", "obfs": "salamander",
            })

    def test_vmess_http_transport(self):
        result = convert({
            "name": "vmess-http", "type": "vmess", "server": "example.com",
            "port": 52056, "uuid": "00000000-0000-0000-0000-000000000001",
            "cipher": "auto", "alterId": 0, "tls": False, "network": "http",
            "http-opts": {
                "method": "GET",
                "path": ["/ABCDE", "/fallback"],
                "headers": {"Host": ["cdn.example.com"], "X-Test": "ok"},
            },
        })
        self.assertEqual(result["type"], "vmess")
        self.assertEqual(result["transport"], {
            "type": "http",
            "path": "/ABCDE",
            "method": "GET",
            "host": ["cdn.example.com"],
            "headers": {"X-Test": "ok"},
        })

    def test_vmess_http_transport_defaults(self):
        result = convert({
            "name": "vmess-http-default", "type": "vmess", "server": "example.com",
            "port": 80, "uuid": "00000000-0000-0000-0000-000000000001",
            "network": "http",
        })
        self.assertEqual(result["transport"], {
            "type": "http", "path": "/", "method": "GET",
        })

    def test_unsupported_protocol_is_not_silently_mapped(self):
        with self.assertRaisesRegex(ValueError, "unsupported Clash proxy type"):
            convert({"name": "unknown", "type": "unknown-protocol", "server": "example.com", "port": 443})


if __name__ == "__main__":
    unittest.main()

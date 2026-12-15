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

    def test_unsupported_protocol_is_not_silently_mapped(self):
        with self.assertRaisesRegex(ValueError, "unsupported Clash proxy type"):
            convert({"name": "hysteria2", "type": "hysteria2", "server": "example.com", "port": 443})


if __name__ == "__main__":
    unittest.main()

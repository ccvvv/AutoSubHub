import unittest

from scripts.security_classification import classify_proxy_security, classify_nodes


class SecurityClassificationTests(unittest.TestCase):
    def classify(self, protocol, **fields):
        return classify_proxy_security({"type": protocol, **fields})["classification"]

    def test_plain_socks_and_http_are_unencrypted(self):
        self.assertEqual(self.classify("socks5"), "unencrypted")
        self.assertEqual(self.classify("http"), "unencrypted")

    def test_tls_wrapped_socks_and_http_are_encrypted(self):
        self.assertEqual(self.classify("socks5", tls=True), "encrypted")
        self.assertEqual(self.classify("http", tls=True), "encrypted")

    def test_vless_requires_tls_or_reality(self):
        self.assertEqual(self.classify("vless"), "unencrypted")
        self.assertEqual(self.classify("vless", tls=True), "encrypted")
        self.assertEqual(self.classify("vless", **{"reality-opts": {"public-key": "key"}}), "encrypted")

    def test_shadowsocks_cipher_is_classified_conservatively(self):
        self.assertEqual(self.classify("ss", cipher="aes-128-gcm"), "encrypted")
        self.assertEqual(self.classify("ss", cipher="none"), "unencrypted")
        self.assertEqual(self.classify("ss", cipher="vendor-custom"), "unknown")
        self.assertEqual(self.classify("ss"), "unknown")

    def test_vmess_cipher(self):
        self.assertEqual(self.classify("vmess", cipher="auto"), "encrypted")
        self.assertEqual(self.classify("vmess", cipher="none"), "unencrypted")
        self.assertEqual(self.classify("vmess", cipher="future-mode"), "unknown")

    def test_native_encrypted_protocols(self):
        for protocol in ("trojan", "hysteria", "hysteria2", "tuic", "wireguard", "ssh", "anytls"):
            with self.subTest(protocol=protocol):
                self.assertEqual(self.classify(protocol), "encrypted")

    def test_snell_is_not_guessed(self):
        self.assertEqual(self.classify("snell"), "unknown")

    def test_classification_does_not_mutate_input(self):
        proxy = {"type": "vless", "tls": False, "name": "test"}
        before = dict(proxy)
        classify_proxy_security(proxy)
        self.assertEqual(proxy, before)

    def test_counts(self):
        counts = classify_nodes([
            {"type": "socks5"},
            {"type": "trojan"},
            {"type": "snell"},
        ])
        self.assertEqual(counts, {"encrypted": 1, "unencrypted": 1, "unknown": 1})


if __name__ == "__main__":
    unittest.main()

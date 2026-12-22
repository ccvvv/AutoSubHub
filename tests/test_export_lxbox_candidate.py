import unittest

from scripts.export_singbox import export_lxbox_candidate


class LxBoxCandidateExportTests(unittest.TestCase):
    def test_exports_mobile_supported_nodes_and_excludes_hysteria_v1(self):
        proxies = [
            {
                "name": "VLESS mobile",
                "type": "vless",
                "server": "vless.example.com",
                "port": 443,
                "uuid": "11111111-1111-4111-8111-111111111111",
                "tls": True,
                "servername": "vless.example.com",
            },
            {
                "name": "Hysteria v1 desktop-only",
                "type": "hysteria",
                "server": "hy.example.com",
                "port": 443,
                "auth-str": "secret",
                "tls": True,
            },
            {
                "name": "Hysteria2 mobile",
                "type": "hysteria2",
                "server": "hy2.example.com",
                "port": 443,
                "password": "secret",
                "tls": True,
            },
            {
                "name": "AnyTLS mobile",
                "type": "anytls",
                "server": "anytls.example.com",
                "port": 443,
                "password": "secret",
            },
            {
                "name": "TUIC mobile",
                "type": "tuic",
                "server": "tuic.example.com",
                "port": 443,
                "uuid": "22222222-2222-4222-8222-222222222222",
                "password": "secret",
            },
        ]

        document, report = export_lxbox_candidate(proxies)

        self.assertEqual(
            [item["tag"] for item in document["outbounds"]],
            ["VLESS mobile", "Hysteria2 mobile", "AnyTLS mobile", "TUIC mobile"],
        )
        self.assertEqual(report["source_nodes"], 3)
        self.assertEqual(report["exported_nodes"], 4)
        self.assertEqual(report["skipped_nodes"], 1)
        self.assertEqual(
            report["skipped"][0]["reason"],
            "protocol_extension_unsupported_on_mobile",
        )

    def test_invalid_node_is_reported_without_dropping_neighbors(self):
        proxies = [
            {"name": "broken", "type": "vless", "port": 443},
            {
                "name": "valid",
                "type": "trojan",
                "server": "trojan.example.com",
                "port": 443,
                "password": "secret",
            },
        ]

        document, report = export_lxbox_candidate(proxies)

        self.assertEqual([item["tag"] for item in document["outbounds"]], ["valid"])
        self.assertEqual(report["skipped_nodes"], 1)
        self.assertEqual(report["status"], "partial")


if __name__ == "__main__":
    unittest.main()

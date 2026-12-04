import unittest

import build


class PublicProxyFeedParserTests(unittest.TestCase):
    def test_databay_ip_port_http(self):
        nodes, rejected = build.parse_source(
            "192.0.2.10:8080\n# comment\n198.51.100.7:3128\n",
            "ip_port",
            "http",
        )
        self.assertEqual(rejected, 0)
        self.assertEqual(len(nodes), 2)
        self.assertEqual(nodes[0]["type"], "http")
        self.assertEqual(nodes[0]["server"], "192.0.2.10")
        self.assertEqual(nodes[0]["port"], 8080)

    def test_databay_ip_port_socks5(self):
        nodes, _ = build.parse_source("192.0.2.10:1080\n", "ip_port", "socks5")
        self.assertEqual(nodes[0]["type"], "socks5")
        self.assertTrue(nodes[0]["udp"])

    def test_monosans_mixed_uri_feed(self):
        nodes, _ = build.parse_source(
            "http://192.0.2.10:8080\nsocks5://198.51.100.7:1080\nsocks4://203.0.113.8:1080\n"
        )
        self.assertEqual([node["type"] for node in nodes], ["http", "socks5"])

    def test_proxifly_proxy_uri_yaml(self):
        nodes, _ = build.parse_source(
            "- proxy: socks5://192.0.2.10:1080\n"
            "  protocol: socks5\n"
            "  ip: 192.0.2.10\n"
            "  port: 1080\n",
            "proxy_uri_yaml",
        )
        self.assertEqual(len(nodes), 1)
        self.assertEqual(nodes[0]["type"], "socks5")
        self.assertEqual(nodes[0]["server"], "192.0.2.10")

    def test_ip_port_parser_fails_closed_without_supported_type(self):
        with self.assertRaisesRegex(ValueError, "requires proxy_type"):
            build.parse_source("192.0.2.10:1080\n", "ip_port")


if __name__ == "__main__":
    unittest.main()

import json
import tempfile
import unittest
from pathlib import Path

import yaml

from scripts.prepare_phone_probe_request import parse_source
from scripts.export_singbox import convert
from scripts.node_identity import node_fingerprint


class PreparePhoneProbeRequestTests(unittest.TestCase):
    def test_clash_yaml_keeps_backend_fingerprint(self):
        node = {
            "name": "test-ss", "type": "ss", "server": "example.com",
            "port": 8388, "cipher": "aes-128-gcm", "password": "secret",
        }
        proxies, source_type, duplicates = parse_source(
            yaml.safe_dump({"proxies": [node]}, allow_unicode=True).encode(), None
        )
        self.assertEqual(source_type, "clash")
        self.assertEqual(duplicates, 0)
        self.assertEqual(node_fingerprint(proxies[0]), node_fingerprint(node))

    def test_singbox_outbound_maps_back_to_exact_pool_node(self):
        pool_node = {
            "name": "pool-name", "type": "ss", "server": "example.com",
            "port": 8388, "cipher": "aes-128-gcm", "password": "secret",
        }
        outbound = convert(pool_node)
        outbound["tag"] = "renamed-by-subscription"
        with tempfile.TemporaryDirectory() as directory:
            pool_path = Path(directory) / "pool.yaml"
            pool_path.write_text(yaml.safe_dump({"proxies": [pool_node]}), encoding="utf-8")
            source = json.dumps({"outbounds": [outbound]}).encode()
            proxies, source_type, duplicates = parse_source(source, pool_path)
        self.assertEqual(source_type, "sing-box")
        self.assertEqual(duplicates, 0)
        self.assertEqual(proxies[0]["name"], "pool-name")
        self.assertEqual(node_fingerprint(proxies[0]), node_fingerprint(pool_node))

    def test_unmatched_singbox_outbound_gets_external_identity(self):
        outbound = {
            "type": "shadowsocks", "tag": "external", "server": "other.example",
            "server_port": 8388, "method": "aes-128-gcm", "password": "secret",
        }
        proxies, source_type, _ = parse_source(json.dumps({"outbounds": [outbound]}).encode(), None)
        self.assertEqual(source_type, "sing-box")
        self.assertEqual(proxies[0]["type"], "ss")
        self.assertEqual(proxies[0]["name"], "external")
        self.assertEqual(node_fingerprint(proxies[0]), node_fingerprint({
            "name": "external", "server": "other.example", "port": 8388,
            "type": "ss", "cipher": "aes-128-gcm", "password": "secret",
        }))


if __name__ == "__main__":
    unittest.main()

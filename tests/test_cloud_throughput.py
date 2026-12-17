import json
import unittest

from scripts.cloud_throughput_test import build_best_yaml, build_sfa_config, make_probe_config


class CloudThroughputTests(unittest.TestCase):
    def test_probe_config_routes_dns_and_traffic_through_tested_node(self):
        outbound = {"type": "vless", "tag": "node-a", "server": "example.com", "server_port": 443, "uuid": "x"}
        config = make_probe_config(outbound, 23000)
        self.assertEqual(config["route"]["final"], "node-a")
        self.assertEqual(config["dns"]["servers"][0]["detour"], "node-a")
        self.assertEqual(config["inbounds"][0]["listen_port"], 23000)

    def test_sfa_config_uses_cloud_top_speed_candidates_for_local_urltest(self):
        passed = [
            ({"name": "fast"}, {"type": "vless", "tag": "fast"}),
            ({"name": "medium"}, {"type": "vless", "tag": "medium"}),
            ({"name": "slow"}, {"type": "vless", "tag": "slow"}),
        ]
        config = build_sfa_config(passed, top_n=2)
        selector = next(x for x in config["outbounds"] if x.get("tag") == "手动选择")
        urltest = next(x for x in config["outbounds"] if x.get("tag") == "自动选择")
        self.assertEqual(selector["outbounds"], ["自动选择", "fast", "medium", "slow"])
        self.assertEqual(urltest["outbounds"], ["fast", "medium"])
        self.assertEqual(config["route"]["final"], "手动选择")

    def test_best_yaml_contains_only_cloud_passed_nodes_in_rank_order(self):
        source = {"proxies": [{"name": "fast"}, {"name": "failed"}, {"name": "medium"}], "proxy-groups": []}
        passed = [
            ({"name": "fast"}, {"type": "vless", "tag": "fast"}),
            ({"name": "medium"}, {"type": "vless", "tag": "medium"}),
        ]
        result = build_best_yaml(source, passed)
        self.assertEqual([node["name"] for node in result["proxies"]], ["fast", "medium"])
        self.assertEqual(result["proxy-groups"], [])

    def test_config_is_json_serializable(self):
        config = build_sfa_config([
            ({"name": "fast"}, {"type": "vless", "tag": "fast"}),
        ])
        self.assertIn('"自动选择"', json.dumps(config, ensure_ascii=False))


if __name__ == "__main__":
    unittest.main()

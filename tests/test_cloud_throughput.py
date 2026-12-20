import json
import unittest
from unittest.mock import patch
from subprocess import CompletedProcess

from scripts.cloud_throughput_test import URL_TEST_URL, build_lxbox_config, build_sfa_config, make_probe_config, url_test_once


class CloudThroughputTests(unittest.TestCase):
    def test_probe_config_routes_dns_and_traffic_through_tested_node(self):
        outbound = {"type": "vless", "tag": "node-a", "server": "example.com", "server_port": 443, "uuid": "x"}
        config = make_probe_config(outbound, 23000)
        self.assertEqual(config["route"]["final"], "node-a")
        self.assertEqual(config["dns"]["servers"][0]["detour"], "node-a")
        self.assertEqual(config["inbounds"][0]["listen_port"], 23000)

    @patch("scripts.cloud_throughput_test.subprocess.run")
    def test_husi_style_url_test_uses_head_and_requires_http_204(self, run):
        run.return_value = CompletedProcess([], 0, "0.123\\t204", "")
        result = url_test_once(23000, 10)
        self.assertTrue(result["passed"])
        self.assertEqual(result["http_status"], 204)
        self.assertEqual(result["response_time_ms"], 123.0)
        command = run.call_args.args[0]
        self.assertIn("--head", command)
        self.assertEqual(command[-1], URL_TEST_URL)

    @patch("scripts.cloud_throughput_test.subprocess.run")
    def test_url_test_rejects_non_204_status(self, run):
        run.return_value = CompletedProcess([], 0, "0.250\\t200", "")
        result = url_test_once(23000, 10)
        self.assertFalse(result["passed"])
        self.assertEqual(result["http_status"], 200)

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

    def test_lxbox_config_keeps_groups_independent_without_nested_members(self):
        passed = [
            ({"name": "fast"}, {"type": "vless", "tag": "fast"}),
            ({"name": "medium"}, {"type": "vless", "tag": "medium"}),
            ({"name": "slow"}, {"type": "vless", "tag": "slow"}),
        ]
        config = build_lxbox_config(passed, top_n=2)
        selector = next(x for x in config["outbounds"] if x.get("tag") == "手动选择")
        urltest = next(x for x in config["outbounds"] if x.get("tag") == "自动选择")
        self.assertEqual(selector["outbounds"], ["fast", "medium", "slow"])
        self.assertEqual(selector["default"], "fast")
        self.assertEqual(urltest["outbounds"], ["fast", "medium"])
        self.assertNotIn("自动选择", selector["outbounds"])
        self.assertEqual(config["dns"]["servers"][0]["detour"], "自动选择")
        self.assertEqual(config["route"]["final"], "手动选择")

    def test_config_is_json_serializable(self):
        config = build_sfa_config([
            ({"name": "fast"}, {"type": "vless", "tag": "fast"}),
        ])
        self.assertIn('"自动选择"', json.dumps(config, ensure_ascii=False))


if __name__ == "__main__":
    unittest.main()

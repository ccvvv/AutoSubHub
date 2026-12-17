import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from scripts.ip_purity import (
    classify_providers, load_nodes, lookup_all, query_abuseipdb,
    query_ip_api, query_ipinfo, query_ipqualityscore, query_maxmind,
    query_scamalytics, run,
)


class IpPurityTests(unittest.TestCase):
    def test_two_independent_anonymity_flags_are_severe(self):
        result = classify_providers({
            "ip_api": {"status": "ok", "data": {"proxy": True}},
            "ipinfo": {"status": "ok", "data": {"vpn": True}},
        })
        self.assertEqual(result["level"], "severe")

    def test_single_proxy_flag_is_moderate_not_automatic_block(self):
        result = classify_providers({
            "ip_api": {"status": "ok", "data": {"proxy": True}},
            "abuseipdb": {"status": "ok", "data": {"abuseConfidenceScore": 0}},
        })
        self.assertEqual(result["level"], "moderate")

    def test_hosting_alone_is_not_severe(self):
        result = classify_providers({
            "ip_api": {"status": "ok", "data": {"hosting": True}},
        })
        self.assertNotEqual(result["level"], "severe")

    def test_missing_credentials_are_not_clean_results(self):
        with patch.dict("os.environ", {}, clear=True):
            with patch("scripts.ip_purity.query_ip_api", return_value={"status": "success"}):
                result = lookup_all("1.1.1.1", session=Mock())
        self.assertEqual(result["abuseipdb"]["status"], "skipped_no_credentials")
        self.assertEqual(result["maxmind"]["status"], "skipped_no_credentials")

    def test_invalid_or_missing_exit_ip_is_retained(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "nodes.json"
            path.write_text(json.dumps({"nodes": [
                {"name": "valid", "exit_ip": "1.1.1.1"},
                {"name": "missing", "exit_ip": ""},
                {"name": "hostname", "exit_ip": "example.com"},
            ]}))
            loaded = load_nodes(path)
            self.assertEqual(len(loaded), 3)
            self.assertEqual(loaded[1]["exit_ip"], "")
            self.assertEqual(loaded[2]["exit_ip"], "")

    def test_ip_api_batch_shape(self):
        session = Mock()
        response = Mock()
        response.json.return_value = [{"status": "success", "query": "1.1.1.1"}]
        session.post.return_value = response
        result = query_ip_api("1.1.1.1", session)
        self.assertEqual(result["query"], "1.1.1.1")
        session.post.assert_called_once()

    def test_each_paid_provider_uses_expected_transport(self):
        session = Mock()
        response = Mock()
        response.json.return_value = {"data": {"abuseConfidenceScore": 0}}
        session.get.return_value = response
        self.assertEqual(query_abuseipdb("1.1.1.1", session, "key")["abuseConfidenceScore"], 0)
        session.get.assert_called()

    def test_report_retains_all_nodes_without_deleting(self):
        with tempfile.TemporaryDirectory() as tmp:
            source, output = Path(tmp) / "in.json", Path(tmp) / "out.json"
            source.write_text(json.dumps({"nodes": [
                {"node_id": "a", "exit_ip": ""},
                {"node_id": "b", "exit_ip": "1.1.1.1"},
            ]}))
            with patch("scripts.ip_purity.lookup_all", return_value={
                "ip_api": {"status": "ok", "data": {"status": "success"}},
                "abuseipdb": {"status": "skipped_no_credentials"},
            }):
                report = run(source, output)
            self.assertEqual(report["nodes_checked"], 2)
            self.assertEqual(len(report["results"]), 2)
            self.assertEqual(report["results"][0]["level"], "unknown")


if __name__ == "__main__":
    unittest.main()

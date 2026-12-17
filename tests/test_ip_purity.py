import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from scripts.ip_purity import classify, load_nodes, query_batch, run


class IpPurityTests(unittest.TestCase):
    def test_proxy_flag_is_severe(self):
        result = classify({"status": "success", "proxy": True, "hosting": False})
        self.assertEqual(result["level"], "severe")

    def test_hosting_only_is_moderate_and_not_deleted(self):
        result = classify({"status": "success", "proxy": False, "hosting": True})
        self.assertEqual(result["level"], "moderate")

    def test_failed_lookup_is_unknown(self):
        self.assertEqual(classify({"status": "fail"})["level"], "unknown")

    def test_invalid_or_missing_exit_ip_is_retained_as_unknown_input(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "nodes.json"
            path.write_text(json.dumps({"nodes": [
                {"name": "valid", "exit_ip": "1.1.1.1"},
                {"name": "missing", "exit_ip": ""},
                {"name": "hostname-is-not-an-ip", "exit_ip": "example.com"},
            ]}))
            loaded = load_nodes(path)
            self.assertEqual(len(loaded), 3)
            self.assertEqual(loaded[1]["exit_ip"], "")
            self.assertEqual(loaded[2]["exit_ip"], "")

    def test_batch_api_shape(self):
        session = Mock()
        response = Mock()
        response.json.return_value = [{"status": "success", "query": "1.1.1.1"}]
        session.post.return_value = response
        result = query_batch(["1.1.1.1"], session=session)
        self.assertEqual(len(result), 1)
        session.post.assert_called_once()


if __name__ == "__main__":
    unittest.main()

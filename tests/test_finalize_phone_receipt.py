#!/usr/bin/env python3
"""Integration tests for phone receipt validation and final Mihomo config output."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import yaml

from scripts.node_identity import node_fingerprint

ROOT = Path(__file__).resolve().parents[1]
VALIDATOR = ROOT / "scripts" / "finalize_phone_receipt.py"
MIHOMO = Path(os.environ.get("MIHOMO_BIN", ROOT / "mihomo"))


class FinalizePhoneReceiptTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.work = Path(self.tmp.name)
        self.candidate = self.work / "candidate.yaml"
        self.manifest = self.work / "manifest.json"
        self.receipt = self.work / "receipt.json"
        self.output = self.work / "final.yaml"
        config = {"proxies": [
            {"name": "fast-node", "type": "ss", "server": "127.0.0.1", "port": 443, "cipher": "aes-128-gcm", "password": "test-password"},
            {"name": "slow-node", "type": "ss", "server": "127.0.0.1", "port": 444, "cipher": "aes-128-gcm", "password": "test-password"},
            {"name": "failed-node", "type": "ss", "server": "127.0.0.1", "port": 445, "cipher": "aes-128-gcm", "password": "test-password"},
        ]}
        self.candidate.write_text(yaml.safe_dump(config, allow_unicode=True, sort_keys=False), encoding="utf-8")
        digest = hashlib.sha256(self.candidate.read_bytes()).hexdigest()
        self.ids = {p["name"]: node_fingerprint(p) for p in config["proxies"]}
        self.manifest.write_text(json.dumps({
            "candidate_sha256": digest,
            "nodes": [{"node_id": nid, "fingerprint": nid, "name": name} for name, nid in self.ids.items()],
        }), encoding="utf-8")
        self.base_receipt = {
            "status": "completed", "candidate_commit": "a" * 40, "candidate_sha256": digest,
            "max_download_bytes": 5242880,
            "results": [
                {"node_id": self.ids["fast-node"], "status": "passed", "download_speed_bps": 800000,
                 "downloaded_bytes": 5242880, "expected_download_bytes": 5242880,
                 "application_checks": {app: {"status": "passed"} for app in ("youtube", "telegram", "google", "chatgpt", "github")}},
                {"node_id": self.ids["slow-node"], "status": "passed", "download_speed_bps": 400000,
                 "downloaded_bytes": 5242880, "expected_download_bytes": 5242880,
                 "application_checks": {app: {"status": "passed"} for app in ("youtube", "telegram", "google", "chatgpt", "github")}},
                {"node_id": self.ids["failed-node"], "status": "failed", "download_speed_bps": 0,
                 "application_checks": {app: {"status": "passed"} for app in ("youtube", "telegram", "google", "chatgpt", "github")}},
            ],
        }

    def run_validator(self, receipt=None):
        self.receipt.write_text(json.dumps(receipt or self.base_receipt), encoding="utf-8")
        return subprocess.run(
            [sys.executable, str(VALIDATOR), str(self.candidate), str(self.manifest), str(self.receipt), str(self.output)],
            cwd=ROOT, text=True, capture_output=True,
        )

    def test_publishes_all_phone_passed_nodes_and_emits_valid_config(self):
        result = self.run_validator()
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        final = yaml.safe_load(self.output.read_text(encoding="utf-8"))
        self.assertEqual([p["name"] for p in final["proxies"]],
                         ["fast-node", "slow-node"])
        groups = {g["name"]: g["proxies"] for g in final["proxy-groups"]}
        self.assertEqual(groups["AUTO"], ["fast-node", "slow-node"])
        self.assertNotIn("普通节点", groups)
        self.assertNotIn("高速节点", groups)
        self.assertEqual(final["mixed-port"], 7890)
        self.assertIn("AUTO", groups)
        self.assertIn("手动选择", groups)
        self.assertEqual(groups["手动选择"], ["AUTO", "fast-node", "slow-node"])
        self.assertEqual(final["rules"], ["MATCH,手动选择"])
        self.assertTrue(MIHOMO.exists(), f"Mihomo binary not found: {MIHOMO}")
        checked = subprocess.run([str(MIHOMO), "-t", "-f", str(self.output)], cwd=ROOT, text=True, capture_output=True)
        self.assertEqual(checked.returncode, 0, checked.stderr + checked.stdout)

    def test_legacy_receipt_is_accepted_without_download_metadata(self):
        receipt = dict(self.base_receipt)
        receipt.pop("max_download_bytes")
        receipt.pop("download_url", None)
        receipt["results"] = [dict(item) for item in self.base_receipt["results"]]
        result = self.run_validator(receipt)
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        final = yaml.safe_load(self.output.read_text(encoding="utf-8"))
        self.assertEqual(len(final["proxies"]), 2)

    def test_partial_download_does_not_override_phone_node_status(self):
        receipt = dict(self.base_receipt)
        receipt["results"] = [dict(item) for item in self.base_receipt["results"]]
        receipt["results"][0]["downloaded_bytes"] = 5242879
        result = self.run_validator(receipt)
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        final = yaml.safe_load(self.output.read_text(encoding="utf-8"))
        self.assertEqual(len(final["proxies"]), 2)

    def test_untrusted_download_url_does_not_affect_phone_status_decision(self):
        receipt = dict(self.base_receipt)
        receipt.pop("max_download_bytes")
        receipt["download_url"] = "https://example.com/file?bytes=5242880"
        result = self.run_validator(receipt)
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        final = yaml.safe_load(self.output.read_text(encoding="utf-8"))
        self.assertEqual(len(final["proxies"]), 2)

    def test_incomplete_receipt_is_rejected(self):
        receipt = dict(self.base_receipt)
        receipt["results"] = receipt["results"][:-1]
        result = self.run_validator(receipt)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Incomplete receipt", result.stderr + result.stdout)
        self.assertFalse(self.output.exists())

    def test_partial_cumulative_queue_is_rejected_even_if_marked_completed(self):
        receipt = dict(self.base_receipt)
        receipt["queue_candidate_count"] = 500
        receipt["receipt_candidate_count"] = 300
        result = self.run_validator(receipt)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("part of the cumulative queue", result.stderr + result.stdout)
        self.assertFalse(self.output.exists())

    def test_hash_mismatch_is_rejected(self):
        receipt = dict(self.base_receipt)
        receipt["candidate_sha256"] = "0" * 64
        result = self.run_validator(receipt)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("hash mismatch", (result.stderr + result.stdout).lower())
        self.assertFalse(self.output.exists())

    def test_application_checks_do_not_override_phone_node_status(self):
        receipt = dict(self.base_receipt)
        receipt["results"] = [dict(item) for item in self.base_receipt["results"]]
        checks = dict(receipt["results"][0]["application_checks"])
        for app in ("telegram", "google", "chatgpt", "github"):
            checks[app] = {"status": "failed"}
        receipt["results"][0]["application_checks"] = checks
        result = self.run_validator(receipt)
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        final = yaml.safe_load(self.output.read_text(encoding="utf-8"))
        self.assertEqual(len(final["proxies"]), 2)

    def test_all_application_checks_failed_do_not_exclude_node(self):
        receipt = dict(self.base_receipt)
        receipt["results"] = [dict(item) for item in self.base_receipt["results"]]
        receipt["results"][0]["application_checks"] = {
            app: {"status": "failed"} for app in ("youtube", "telegram", "google", "chatgpt", "github")
        }
        result = self.run_validator(receipt)
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        final = yaml.safe_load(self.output.read_text(encoding="utf-8"))
        self.assertEqual(len(final["proxies"]), 2)


    def test_128k_receipt_without_speed_publishes_completed_downloads(self):
        receipt = dict(self.base_receipt)
        receipt["download_speed_gate_enabled"] = False
        receipt["download_probe_bytes"] = 131072
        receipt["results"] = [
            {"node_id": self.ids["fast-node"], "status": "passed",
             "download_check": {"status": "passed", "downloaded_bytes": 131072, "expected_download_bytes": 131072}},
            {"node_id": self.ids["slow-node"], "status": "passed",
             "download_check": {"status": "passed", "downloaded_bytes": 131072, "expected_download_bytes": 131072}},
            {"node_id": self.ids["failed-node"], "status": "failed",
             "download_check": {"status": "failed", "downloaded_bytes": 0, "expected_download_bytes": 131072}},
        ]
        result = self.run_validator(receipt)
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        final = yaml.safe_load(self.output.read_text(encoding="utf-8"))
        self.assertEqual([p["name"] for p in final["proxies"]],
                         ["fast-node", "slow-node"])

    def test_apple_small_receipt_schema_publishes_nonempty_successful_probes(self):
        receipt = dict(self.base_receipt)
        receipt["download_speed_gate_enabled"] = False
        receipt["download_probe_type"] = "apple_networkquality_small"
        receipt["download_url"] = "https://mensura.cdn-apple.com/api/v1/gm/small"
        receipt["results"] = [
            {"node_id": self.ids["fast-node"], "status": "passed",
             "download_check": {"status": "passed", "response_bytes": 1,
                                "endpoint": receipt["download_url"]}},
            {"node_id": self.ids["slow-node"], "status": "passed",
             "download_check": {"status": "passed", "response_bytes": 1,
                                "endpoint": receipt["download_url"]}},
            {"node_id": self.ids["failed-node"], "status": "failed",
             "download_check": {"status": "failed", "response_bytes": 0,
                                "endpoint": receipt["download_url"]}},
        ]
        result = self.run_validator(receipt)
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        final = yaml.safe_load(self.output.read_text(encoding="utf-8"))
        self.assertEqual([p["name"] for p in final["proxies"]],
                         ["fast-node", "slow-node"])

    def test_apple_small_receipt_rejects_empty_or_wrong_endpoint_response(self):
        receipt = dict(self.base_receipt)
        receipt["download_speed_gate_enabled"] = False
        receipt["download_probe_type"] = "apple_networkquality_small"
        receipt["download_url"] = "https://mensura.cdn-apple.com/api/v1/gm/small"
        receipt["results"] = [
            {"node_id": self.ids["fast-node"], "status": "passed",
             "download_check": {"status": "passed", "response_bytes": 0,
                                "endpoint": receipt["download_url"]}},
            {"node_id": self.ids["slow-node"], "status": "passed",
             "download_check": {"status": "passed", "response_bytes": 1,
                                "endpoint": "https://example.com/"}},
            {"node_id": self.ids["failed-node"], "status": "failed",
             "download_check": {"status": "failed", "response_bytes": 0,
                                "endpoint": receipt["download_url"]}},
        ]
        result = self.run_validator(receipt)
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        final = yaml.safe_load(self.output.read_text(encoding="utf-8"))
        self.assertEqual(final["proxies"], [])

    def test_128k_receipt_rejects_incomplete_download_even_if_status_passed(self):
        receipt = dict(self.base_receipt)
        receipt["download_speed_gate_enabled"] = False
        receipt["download_probe_bytes"] = 131072
        receipt["results"] = [
            {"node_id": self.ids["fast-node"], "status": "passed",
             "download_check": {"status": "passed", "downloaded_bytes": 131072, "expected_download_bytes": 131072}},
            {"node_id": self.ids["slow-node"], "status": "passed",
             "download_check": {"status": "failed", "downloaded_bytes": 65536, "expected_download_bytes": 131072}},
            {"node_id": self.ids["failed-node"], "status": "failed",
             "download_check": {"status": "failed", "downloaded_bytes": 0, "expected_download_bytes": 131072}},
        ]
        result = self.run_validator(receipt)
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        final = yaml.safe_load(self.output.read_text(encoding="utf-8"))
        self.assertEqual([p["name"] for p in final["proxies"]],
                         ["fast-node"])

    def test_network_quality_receipt_publishes_only_measured_gate_passes(self):
        receipt = dict(self.base_receipt)
        receipt["network_quality_engine"] = "sing-box-1.14.7-tools-networkquality"
        quality = {
            "status": "measured", "idle_latency_ms": 45,
            "download_capacity_bps": 12000000, "upload_capacity_bps": 4000000,
            "download_rpm": 28, "upload_rpm": 36,
            "download_capacity_accuracy": "Medium", "upload_capacity_accuracy": "Medium",
            "download_rpm_accuracy": "Low", "upload_rpm_accuracy": "Low",
        }
        receipt["results"] = [
            {"node_id": self.ids["fast-node"], "status": "passed",
             "network_quality_check": dict(quality), "network_quality_gate": {"status": "passed"}},
            {"node_id": self.ids["slow-node"], "status": "passed",
             "network_quality_check": dict(quality), "network_quality_gate": {"status": "failed"}},
            {"node_id": self.ids["failed-node"], "status": "failed",
             "network_quality_check": dict(quality), "network_quality_gate": {"status": "passed"}},
        ]
        result = self.run_validator(receipt)
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        final = yaml.safe_load(self.output.read_text(encoding="utf-8"))
        self.assertEqual([p["name"] for p in final["proxies"]], ["[1.5 MB/s] fast-node"])

    def test_network_quality_full_receipt_accepts_skipped_idle_latency(self):
        receipt = dict(self.base_receipt)
        receipt["network_quality_engine"] = "sing-box-1.14.11-tools-networkquality"
        quality = {
            "status": "measured", "idle_latency_ms": 0, "idle_latency_skipped": True,
            "download_capacity_bps": 16000000, "download_capacity_accuracy": "High",
            "download_rpm": 31, "download_rpm_accuracy": "High",
            "upload_capacity_bps": 4000000, "upload_capacity_accuracy": "Medium",
            "upload_rpm": 24, "upload_rpm_accuracy": "Medium",
            "skip_upload": False,
        }
        receipt["results"] = [
            {"node_id": self.ids["fast-node"], "status": "passed",
             "network_quality_check": dict(quality), "network_quality_gate": {"status": "passed"}},
            {"node_id": self.ids["slow-node"], "status": "failed"},
            {"node_id": self.ids["failed-node"], "status": "failed"},
        ]
        result = self.run_validator(receipt)
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        final = yaml.safe_load(self.output.read_text(encoding="utf-8"))
        self.assertEqual([p["name"] for p in final["proxies"]], ["[2.0 MB/s] fast-node"])

    def test_network_quality_full_receipt_still_rejects_missing_upload_metrics(self):
        receipt = dict(self.base_receipt)
        receipt["network_quality_engine"] = "sing-box-1.14.11-tools-networkquality"
        quality = {
            "status": "measured", "idle_latency_ms": 0, "idle_latency_skipped": True,
            "download_capacity_bps": 16000000, "download_capacity_accuracy": "High",
            "download_rpm": 31, "download_rpm_accuracy": "High",
            "upload_capacity_bps": 0, "upload_capacity_accuracy": "Low",
            "upload_rpm": 0, "upload_rpm_accuracy": "Low",
            "skip_upload": False,
        }
        receipt["results"] = [
            {"node_id": self.ids["fast-node"], "status": "passed",
             "network_quality_check": dict(quality), "network_quality_gate": {"status": "passed"}},
            {"node_id": self.ids["slow-node"], "status": "failed"},
            {"node_id": self.ids["failed-node"], "status": "failed"},
        ]
        result = self.run_validator(receipt)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("refusing to publish an empty subscription", result.stderr + result.stdout)
        self.assertFalse(self.output.exists())

    def test_network_quality_download_only_receipt_accepts_zero_upload_metrics(self):
        receipt = dict(self.base_receipt)
        receipt["network_quality_engine"] = "sing-box-1.14.11-tools-networkquality"
        quality = {
            "status": "measured", "idle_latency_ms": 42,
            "download_capacity_bps": 16000000, "download_capacity_accuracy": "High",
            "download_rpm": 31, "download_rpm_accuracy": "High",
            "upload_capacity_bps": 0, "upload_capacity_accuracy": "Low",
            "upload_rpm": 0, "upload_rpm_accuracy": "Low",
            "skip_upload": True, "upload_test_status": "未执行（仅下载模式）",
        }
        receipt["results"] = [
            {"node_id": self.ids["fast-node"], "status": "passed",
             "network_quality_check": dict(quality), "network_quality_gate": {"status": "passed"}},
            {"node_id": self.ids["slow-node"], "status": "failed",
             "network_quality_check": dict(quality), "network_quality_gate": {"status": "failed"}},
            {"node_id": self.ids["failed-node"], "status": "failed"},
        ]
        result = self.run_validator(receipt)
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        final = yaml.safe_load(self.output.read_text(encoding="utf-8"))
        self.assertEqual([p["name"] for p in final["proxies"]], ["[2.0 MB/s] fast-node"])

    def test_network_quality_download_only_rejects_missing_download_measurement(self):
        receipt = dict(self.base_receipt)
        receipt["network_quality_engine"] = "sing-box-1.14.11-tools-networkquality"
        quality = {
            "status": "measured", "idle_latency_ms": 42,
            "download_capacity_bps": 0, "download_capacity_accuracy": "Low",
            "download_rpm": 0, "download_rpm_accuracy": "Low",
            "upload_capacity_bps": 0, "upload_capacity_accuracy": "Low",
            "upload_rpm": 0, "upload_rpm_accuracy": "Low",
            "skip_upload": True, "upload_test_status": "未执行（仅下载模式）",
        }
        receipt["results"] = [
            {"node_id": self.ids["fast-node"], "status": "passed",
             "network_quality_check": dict(quality), "network_quality_gate": {"status": "passed"}},
            {"node_id": self.ids["slow-node"], "status": "failed"},
            {"node_id": self.ids["failed-node"], "status": "failed"},
        ]
        result = self.run_validator(receipt)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("refusing to publish an empty subscription", result.stderr + result.stdout)

    def test_network_quality_passed_nodes_sorted_by_download_capacity_descending(self):
        receipt = dict(self.base_receipt)
        receipt["network_quality_engine"] = "sing-box-1.14.11-tools-networkquality"

        def quality(download_bps):
            return {
                "status": "measured", "idle_latency_ms": 35,
                "download_capacity_bps": download_bps, "upload_capacity_bps": 3000000,
                "download_rpm": 30, "upload_rpm": 25,
                "download_capacity_accuracy": "High", "upload_capacity_accuracy": "Medium",
                "download_rpm_accuracy": "Medium", "upload_rpm_accuracy": "Medium",
            }

        receipt["results"] = [
            {"node_id": self.ids["fast-node"], "status": "passed",
             "network_quality_check": quality(5000000), "network_quality_gate": {"status": "passed"}},
            {"node_id": self.ids["slow-node"], "status": "passed",
             "network_quality_check": quality(18000000), "network_quality_gate": {"status": "passed"}},
            {"node_id": self.ids["failed-node"], "status": "failed",
             "network_quality_check": quality(30000000), "network_quality_gate": {"status": "failed"}},
        ]
        result = self.run_validator(receipt)
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        final = yaml.safe_load(self.output.read_text(encoding="utf-8"))
        self.assertEqual([p["name"] for p in final["proxies"]],
                         ["[2.3 MB/s] slow-node", "[0.6 MB/s] fast-node"])
        groups = {g["name"]: g["proxies"] for g in final["proxy-groups"]}
        self.assertEqual(groups["AUTO"], ["[2.3 MB/s] slow-node", "[0.6 MB/s] fast-node"])
        self.assertEqual(groups["手动选择"],
                         ["AUTO", "[2.3 MB/s] slow-node", "[0.6 MB/s] fast-node"])
        # Display labels must not mutate the candidate identity or connection parameters.
        original = {p["name"]: p for p in yaml.safe_load(self.candidate.read_text(encoding="utf-8"))["proxies"]}
        for published in final["proxies"]:
            original_name = published["name"].split("] ", 1)[1]
            self.assertEqual({k: v for k, v in published.items() if k != "name"},
                             {k: v for k, v in original[original_name].items() if k != "name"})
            self.assertEqual(node_fingerprint(published), self.ids[original_name])

    def test_network_quality_display_and_sort_prefer_last_two_seconds_mean(self):
        receipt = dict(self.base_receipt)
        receipt["network_quality_engine"] = "sing-box-1.14.7-tools-networkquality"

        def quality(mean_bps, steady_bps):
            return {
                "status": "measured", "idle_latency_ms": 35,
                "download_capacity_bps": mean_bps,
                "download_capacity_last_2s_bps": steady_bps,
                "upload_capacity_bps": 3000000,
                "download_rpm": 30, "upload_rpm": 25,
                "download_capacity_accuracy": "High", "upload_capacity_accuracy": "Medium",
                "download_rpm_accuracy": "Medium", "upload_rpm_accuracy": "Medium",
            }

        receipt["results"] = [
            {"node_id": self.ids["fast-node"], "status": "passed",
             "network_quality_check": quality(18000000, 3000000), "network_quality_gate": {"status": "passed"}},
            {"node_id": self.ids["slow-node"], "status": "passed",
             "network_quality_check": quality(5000000, 25000000), "network_quality_gate": {"status": "passed"}},
            {"node_id": self.ids["failed-node"], "status": "failed",
             "network_quality_check": quality(30000000, 40000000), "network_quality_gate": {"status": "failed"}},
        ]
        result = self.run_validator(receipt)
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        final = yaml.safe_load(self.output.read_text(encoding="utf-8"))
        self.assertEqual([p["name"] for p in final["proxies"]],
                         ["[3.1 MB/s] slow-node", "[0.4 MB/s] fast-node"])

    def test_network_quality_receipt_rejects_missing_or_unmeasured_metrics(self):
        receipt = dict(self.base_receipt)
        receipt["network_quality_engine"] = "sing-box-1.14.7-tools-networkquality"
        receipt["results"] = [
            {"node_id": self.ids["fast-node"], "status": "passed",
             "network_quality_gate": {"status": "passed"}},
            {"node_id": self.ids["slow-node"], "status": "passed",
             "network_quality_check": {"status": "failed", "idle_latency_ms": 20},
             "network_quality_gate": {"status": "passed"}},
            {"node_id": self.ids["failed-node"], "status": "failed"},
        ]
        result = self.run_validator(receipt)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("refusing to publish an empty subscription", (result.stderr + result.stdout).lower())
        self.assertFalse(self.output.exists())

    def test_network_quality_incompatible_receipt_fails_closed_instead_of_empty_publish(self):
        receipt = dict(self.base_receipt)
        receipt["network_quality_engine"] = "sing-box-1.14.7-tools-networkquality"
        receipt["summary"] = {"passed": 22}
        receipt["results"] = [
            {"node_id": self.ids["fast-node"], "status": "passed"},
            {"node_id": self.ids["slow-node"], "status": "passed"},
            {"node_id": self.ids["failed-node"], "status": "failed"},
        ]
        result = self.run_validator(receipt)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Network Quality receipt contains passed nodes", result.stderr + result.stdout)
        self.assertFalse(self.output.exists())

    def test_legacy_passed_node_is_not_filtered_by_backend_speed(self):
        receipt = dict(self.base_receipt)
        receipt["results"] = [dict(item) for item in self.base_receipt["results"]]
        receipt["results"][0]["download_speed_bps"] = 199999
        receipt["results"][0]["speed_category"] = "rejected"
        result = self.run_validator(receipt)
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        final = yaml.safe_load(self.output.read_text(encoding="utf-8"))
        self.assertEqual([p["name"] for p in final["proxies"]], ["fast-node", "slow-node"])


    def test_retryable_node_is_excluded_by_phone_status_not_speed(self):
        receipt = dict(self.base_receipt)
        receipt["results"] = [dict(item) for item in self.base_receipt["results"]]
        receipt["results"][0]["status"] = "temporarily_failed"
        receipt["results"][0]["download_speed_bps"] = 199999
        receipt["results"][0]["speed_category"] = "rejected"
        result = self.run_validator(receipt)
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        final = yaml.safe_load(self.output.read_text(encoding="utf-8"))
        self.assertEqual([p["name"] for p in final["proxies"]], ["slow-node"])

    def test_passed_node_at_500kbps_high_speed_threshold_is_kept(self):
        receipt = dict(self.base_receipt)
        receipt["results"] = [dict(item) for item in self.base_receipt["results"]]
        receipt["results"][0]["download_speed_bps"] = 500000
        receipt["results"][0]["speed_category"] = "high"
        result = self.run_validator(receipt)
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        final = yaml.safe_load(self.output.read_text(encoding="utf-8"))
        self.assertEqual(len(final["proxies"]), 2)

    def test_only_confirmed_dead_status_excludes_node(self):
        receipt = dict(self.base_receipt)
        receipt["results"] = [dict(item) for item in self.base_receipt["results"]]
        receipt["results"][1]["status"] = "confirmed_dead"
        result = self.run_validator(receipt)
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        final = yaml.safe_load(self.output.read_text(encoding="utf-8"))
        self.assertEqual([p["name"] for p in final["proxies"]],
                         ["fast-node"])

    def test_all_confirmed_dead_nodes_emit_empty_final_config(self):
        receipt = dict(self.base_receipt)
        receipt["results"] = [dict(item) for item in self.base_receipt["results"]]
        for item in receipt["results"]:
            item["status"] = "confirmed_dead"
        output_file = self.work / "github-output"
        old_env = os.environ.get("GITHUB_OUTPUT")
        os.environ["GITHUB_OUTPUT"] = str(output_file)
        try:
            result = self.run_validator(receipt)
        finally:
            if old_env is None:
                os.environ.pop("GITHUB_OUTPUT", None)
            else:
                os.environ["GITHUB_OUTPUT"] = old_env
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        final = yaml.safe_load(self.output.read_text(encoding="utf-8"))
        self.assertEqual(final["proxies"], [])
        self.assertIn("has_final_config=true", output_file.read_text(encoding="utf-8"))
        self.assertIn("has_final_nodes=false", output_file.read_text(encoding="utf-8"))

    def test_intermediate_stage_statuses_are_accepted_but_not_published(self):
        for status in ("tcp_passed", "singbox_passed", "application_passed", "streaming_passed", "dns_error"):
            with self.subTest(status=status):
                receipt = dict(self.base_receipt)
                receipt["network_quality_engine"] = "sing-box-1.14.11-tools-networkquality"
                receipt["results"] = [dict(item) for item in self.base_receipt["results"]]
                for item in receipt["results"]:
                    item["status"] = "failed"
                receipt["results"][0]["status"] = status
                result = self.run_validator(receipt)
                self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
                final = yaml.safe_load(self.output.read_text(encoding="utf-8"))
                self.assertEqual(final["proxies"], [])

    def test_unknown_phone_status_is_rejected(self):
        receipt = dict(self.base_receipt)
        receipt["results"] = [dict(item) for item in self.base_receipt["results"]]
        receipt["results"][0]["status"] = "maybe_dead"
        result = self.run_validator(receipt)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Unsupported phone node status", result.stderr + result.stdout)
        self.assertFalse(self.output.exists())

    def test_legacy_failed_nodes_are_excluded_but_passed_nodes_are_kept(self):
        receipt = dict(self.base_receipt)
        receipt["results"] = [
            {"node_id": self.ids["fast-node"], "status": "passed", "download_speed_bps": 199999,
             "application_checks": {app: {"status": "passed"} for app in ("youtube", "telegram", "google", "chatgpt", "github")}},
            {"node_id": self.ids["slow-node"], "status": "failed", "download_speed_bps": 0,
             "application_checks": {app: {"status": "passed"} for app in ("youtube", "telegram", "google", "chatgpt", "github")}},
            {"node_id": self.ids["failed-node"], "status": "failed", "download_speed_bps": 0,
             "application_checks": {app: {"status": "passed"} for app in ("youtube", "telegram", "google", "chatgpt", "github")}},
        ]
        result = self.run_validator(receipt)
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertTrue(self.output.exists())
        final = yaml.safe_load(self.output.read_text(encoding="utf-8"))
        self.assertEqual([p["name"] for p in final["proxies"]], ["fast-node"])


if __name__ == "__main__":
    unittest.main(verbosity=2)

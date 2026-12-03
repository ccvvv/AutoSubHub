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
        self.encrypted_output = self.work / "encrypted" / "latest.yaml"
        self.encrypted_v2ray = self.work / "encrypted" / "latest-v2raytun.txt"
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
            [sys.executable, str(VALIDATOR), str(self.candidate), str(self.manifest), str(self.receipt), str(self.output), str(self.work / "final-v2raytun.txt"), str(self.work / "security-report.json"), str(self.encrypted_output), str(self.encrypted_v2ray)],
            cwd=ROOT, text=True, capture_output=True,
        )

    def test_publishes_all_non_dead_nodes_and_emits_valid_full_config(self):
        result = self.run_validator()
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        final = yaml.safe_load(self.output.read_text(encoding="utf-8"))
        self.assertEqual([p["name"] for p in final["proxies"]],
                         ["fast-node", "slow-node", "failed-node"])
        groups = {g["name"]: g["proxies"] for g in final["proxy-groups"]}
        self.assertEqual(groups["已加密"], ["fast-node", "slow-node", "failed-node"])
        self.assertEqual(groups.get("未加密", []), [])
        self.assertEqual(final["mixed-port"], 7890)
        self.assertIn("AUTO", groups)
        self.assertIn("手动选择", groups)
        self.assertEqual(groups["手动选择"][:2], ["AUTO", "已加密"])
        self.assertEqual(final["rules"], ["MATCH,手动选择"])
        self.assertTrue(MIHOMO.exists(), f"Mihomo binary not found: {MIHOMO}")
        checked = subprocess.run([str(MIHOMO), "-t", "-f", str(self.output)], cwd=ROOT, text=True, capture_output=True)
        self.assertEqual(checked.returncode, 0, checked.stderr + checked.stdout)

    def test_separate_encrypted_subscription_contains_only_classified_encrypted_nodes(self):
        config = {"proxies": [
            {"name": "ss-encrypted", "type": "ss", "server": "127.0.0.1", "port": 443,
             "cipher": "aes-128-gcm", "password": "test-password"},
            {"name": "vless-plain", "type": "vless", "server": "127.0.0.1", "port": 444,
             "uuid": "11111111-1111-4111-8111-111111111111"},
            {"name": "vless-tls", "type": "vless", "server": "127.0.0.1", "port": 445,
             "uuid": "22222222-2222-4222-8222-222222222222", "tls": True,
             "servername": "example.com"},
            {"name": "snell-unknown", "type": "snell", "server": "127.0.0.1", "port": 446,
             "psk": "test"},
        ]}
        self.candidate.write_text(yaml.safe_dump(config, allow_unicode=True, sort_keys=False), encoding="utf-8")
        digest = hashlib.sha256(self.candidate.read_bytes()).hexdigest()
        ids = {p["name"]: node_fingerprint(p) for p in config["proxies"]}
        self.manifest.write_text(json.dumps({
            "candidate_sha256": digest,
            "nodes": [{"node_id": nid, "fingerprint": nid, "name": name} for name, nid in ids.items()],
        }), encoding="utf-8")
        receipt = {
            "status": "completed", "candidate_commit": "b" * 40, "candidate_sha256": digest,
            "results": [{"node_id": ids[name], "status": "passed", "download_speed_bps": 300000}
                        for name in ids],
        }
        result = self.run_validator(receipt)
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        encrypted = yaml.safe_load(self.encrypted_output.read_text(encoding="utf-8"))
        self.assertEqual([p["name"] for p in encrypted["proxies"]],
                         ["ss-encrypted", "vless-tls"])
        self.assertTrue(self.encrypted_v2ray.exists())
        report = json.loads((self.work / "security-report.json").read_text(encoding="utf-8"))
        self.assertEqual(report["classification"],
                         {"encrypted": 2, "unencrypted": 1, "unknown": 1, "total": 4})

    def test_empty_encrypted_subscription_is_published_when_no_nodes_are_encrypted(self):
        config = {"proxies": [
            {"name": "plain", "type": "vless", "server": "127.0.0.1", "port": 443,
             "uuid": "33333333-3333-4333-8333-333333333333"},
        ]}
        self.candidate.write_text(yaml.safe_dump(config, allow_unicode=True, sort_keys=False), encoding="utf-8")
        digest = hashlib.sha256(self.candidate.read_bytes()).hexdigest()
        nid = node_fingerprint(config["proxies"][0])
        self.manifest.write_text(json.dumps({
            "candidate_sha256": digest,
            "nodes": [{"node_id": nid, "fingerprint": nid, "name": "plain"}],
        }), encoding="utf-8")
        receipt = {"status": "completed", "candidate_commit": "c" * 40,
                   "candidate_sha256": digest,
                   "results": [{"node_id": nid, "status": "passed", "download_speed_bps": 300000}]}
        result = self.run_validator(receipt)
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        encrypted = yaml.safe_load(self.encrypted_output.read_text(encoding="utf-8"))
        self.assertEqual(encrypted["proxies"], [])
        self.assertEqual(self.encrypted_v2ray.read_text(encoding="utf-8"), "")

    def test_legacy_receipt_is_accepted_without_download_metadata(self):
        receipt = dict(self.base_receipt)
        receipt.pop("max_download_bytes")
        receipt.pop("download_url", None)
        receipt["results"] = [dict(item) for item in self.base_receipt["results"]]
        result = self.run_validator(receipt)
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        final = yaml.safe_load(self.output.read_text(encoding="utf-8"))
        self.assertEqual(len(final["proxies"]), 3)

    def test_partial_download_does_not_override_phone_node_status(self):
        receipt = dict(self.base_receipt)
        receipt["results"] = [dict(item) for item in self.base_receipt["results"]]
        receipt["results"][0]["downloaded_bytes"] = 5242879
        result = self.run_validator(receipt)
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        final = yaml.safe_load(self.output.read_text(encoding="utf-8"))
        self.assertEqual(len(final["proxies"]), 3)

    def test_untrusted_download_url_does_not_affect_phone_status_decision(self):
        receipt = dict(self.base_receipt)
        receipt.pop("max_download_bytes")
        receipt["download_url"] = "https://example.com/file?bytes=5242880"
        result = self.run_validator(receipt)
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        final = yaml.safe_load(self.output.read_text(encoding="utf-8"))
        self.assertEqual(len(final["proxies"]), 3)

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
        self.assertEqual(len(final["proxies"]), 3)

    def test_all_application_checks_failed_do_not_exclude_node(self):
        receipt = dict(self.base_receipt)
        receipt["results"] = [dict(item) for item in self.base_receipt["results"]]
        receipt["results"][0]["application_checks"] = {
            app: {"status": "failed"} for app in ("youtube", "telegram", "google", "chatgpt", "github")
        }
        result = self.run_validator(receipt)
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        final = yaml.safe_load(self.output.read_text(encoding="utf-8"))
        self.assertEqual(len(final["proxies"]), 3)


    def test_passed_node_below_minimum_download_speed_is_excluded(self):
        receipt = dict(self.base_receipt)
        receipt["results"] = [dict(item) for item in self.base_receipt["results"]]
        receipt["results"][0]["download_speed_bps"] = 199999
        receipt["results"][0]["speed_gate"] = {"status": "rejected"}
        result = self.run_validator(receipt)
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        final = yaml.safe_load(self.output.read_text(encoding="utf-8"))
        self.assertEqual([p["name"] for p in final["proxies"]],
                         ["slow-node", "failed-node"])


    def test_retryable_node_with_explicit_rejected_speed_is_excluded(self):
        receipt = dict(self.base_receipt)
        receipt["results"] = [dict(item) for item in self.base_receipt["results"]]
        receipt["results"][0]["status"] = "temporarily_failed"
        receipt["results"][0]["download_speed_bps"] = 199999
        receipt["results"][0]["speed_gate"] = {"status": "rejected"}
        result = self.run_validator(receipt)
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        final = yaml.safe_load(self.output.read_text(encoding="utf-8"))
        self.assertEqual([p["name"] for p in final["proxies"]],
                         ["slow-node", "failed-node"])

    def test_passed_node_at_minimum_download_speed_is_kept(self):
        receipt = dict(self.base_receipt)
        receipt["results"] = [dict(item) for item in self.base_receipt["results"]]
        receipt["results"][0]["download_speed_bps"] = 200000
        receipt["results"][0]["speed_gate"] = {"status": "passed"}
        result = self.run_validator(receipt)
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        final = yaml.safe_load(self.output.read_text(encoding="utf-8"))
        self.assertEqual(len(final["proxies"]), 3)

    def test_only_confirmed_dead_status_excludes_node(self):
        receipt = dict(self.base_receipt)
        receipt["results"] = [dict(item) for item in self.base_receipt["results"]]
        receipt["results"][1]["status"] = "confirmed_dead"
        result = self.run_validator(receipt)
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        final = yaml.safe_load(self.output.read_text(encoding="utf-8"))
        self.assertEqual([p["name"] for p in final["proxies"]],
                         ["fast-node", "failed-node"])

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

    def test_unknown_phone_status_is_rejected(self):
        receipt = dict(self.base_receipt)
        receipt["results"] = [dict(item) for item in self.base_receipt["results"]]
        receipt["results"][0]["status"] = "maybe_dead"
        result = self.run_validator(receipt)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Unsupported phone node status", result.stderr + result.stdout)
        self.assertFalse(self.output.exists())

    def test_legacy_failed_receipt_is_consumed_and_remains_published(self):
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
        self.assertEqual(len(final["proxies"]), 2)
        self.assertEqual([p["name"] for p in final["proxies"]],
                         ["slow-node", "failed-node"])


if __name__ == "__main__":
    unittest.main(verbosity=2)

import hashlib
import json
import unittest

from scripts.export_singbox import (
    build_lxbox_identity_manifest,
    export_lxbox_candidate,
)
from scripts.node_identity import node_fingerprint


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
        self.assertEqual(report["source_nodes"], 5)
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


    def test_identity_sidecar_covers_exported_and_unsupported_nodes(self):
        proxies = [
            {
                "name": "VLESS mobile",
                "type": "vless",
                "server": "vless.example.com",
                "port": 443,
                "uuid": "11111111-1111-4111-8111-111111111111",
            },
            {
                "name": "Hysteria v1 desktop-only",
                "type": "hysteria",
                "server": "hy.example.com",
                "port": 443,
                "auth-str": "secret",
            },
        ]
        manifest_nodes = []
        for proxy in proxies:
            fingerprint = node_fingerprint(proxy)
            manifest_nodes.append({
                "name": proxy["name"],
                "fingerprint": fingerprint,
                "node_id": fingerprint,
            })
        document, report = export_lxbox_candidate(proxies)
        candidate_sha256 = "a" * 64

        sidecar = build_lxbox_identity_manifest(
            proxies, manifest_nodes, document, report, candidate_sha256
        )

        self.assertEqual(sidecar["candidate_sha256"], candidate_sha256)
        self.assertEqual(sidecar["candidate_node_count"], 2)
        self.assertEqual(sidecar["exported_node_count"], 1)
        self.assertEqual(sidecar["unsupported_node_count"], 1)
        self.assertEqual(
            [node["node_id"] for node in sidecar["nodes"]],
            [node["node_id"] for node in manifest_nodes],
        )
        self.assertEqual(sidecar["nodes"][0]["status"], "exported")
        self.assertEqual(sidecar["nodes"][1]["status"], "unsupported")
        outbound_bytes = json.dumps(
            document["outbounds"][0],
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        self.assertEqual(
            sidecar["nodes"][0]["outbound_sha256"],
            hashlib.sha256(outbound_bytes).hexdigest(),
        )
        feed_bytes = (
            json.dumps(document, ensure_ascii=False, indent=2, sort_keys=True) + "\\n"
        ).encode("utf-8")
        self.assertEqual(
            sidecar["lxbox_feed_sha256"],
            hashlib.sha256(feed_bytes).hexdigest(),
        )

    def test_identity_sidecar_rejects_proxy_or_manifest_mismatch(self):
        proxy = {
            "name": "VLESS mobile",
            "type": "vless",
            "server": "vless.example.com",
            "port": 443,
            "uuid": "11111111-1111-4111-8111-111111111111",
        }
        fingerprint = node_fingerprint(proxy)
        manifest_nodes = [{
            "name": proxy["name"],
            "fingerprint": fingerprint,
            "node_id": fingerprint,
        }]
        document, report = export_lxbox_candidate([proxy])
        tampered = dict(proxy, server="changed.example.com")
        with self.assertRaises(ValueError):
            build_lxbox_identity_manifest(
                [tampered], manifest_nodes, document, report, "b" * 64
            )
        wrong_id = [dict(manifest_nodes[0], node_id="0" * 64)]
        with self.assertRaises(ValueError):
            build_lxbox_identity_manifest(
                [proxy], wrong_id, document, report, "b" * 64
            )


if __name__ == "__main__":
    unittest.main()

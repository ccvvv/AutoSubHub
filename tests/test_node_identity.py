import unittest

from build import unique_names
from scripts.node_identity import node_fingerprint, validate_candidate_identity
from scripts.build_incremental_candidates import canonicalize_candidate_output


class NodeIdentityTests(unittest.TestCase):
    def test_display_name_does_not_change_full_identity(self):
        first = {"name": "one", "type": "ss", "server": "example.com", "port": 443}
        renamed = {**first, "name": "renamed"}
        self.assertEqual(node_fingerprint(first), node_fingerprint(renamed))
        self.assertEqual(len(node_fingerprint(first)), 64)

    def test_android_shared_vector_nested_unicode_boolean_null_and_array(self):
        proxy = {
            "name": "节点🌐", "type": "vless", "server": "例子.example",
            "port": 8443, "uuid": "abc-123",
            "tls": {
                "enabled": True, "server_name": "xn--fsqu00a.example",
                "alpn": ["h2", "http/1.1"], "reality": None,
            },
            "udp": False, "extra": [1, 2, 3],
        }
        self.assertEqual(
            "a1d680c748b16d61f8ccfb43db48c1720858aa609103f1aca2e105c6eb40fc30",
            node_fingerprint(proxy),
        )

    def test_android_shared_vector_python_float_exponent_and_negative_zero(self):
        scientific = {
            "name": "float-small", "type": "vmess", "server": "float.example",
            "port": 443, "ratio": 1e-7, "limit": 1e16,
        }
        self.assertEqual(
            "b98c26ce97df0a6db978e6537b4319da277a350c80e5a5a98158ab9b09d4414b",
            node_fingerprint(scientific),
        )
        fixed = {
            "name": "float-plain", "type": "vmess", "server": "float.example",
            "port": 443, "ratio": 1e-4, "negative_zero": -0.0,
        }
        self.assertEqual(
            "84fd1f330bb7da93f5de4bc9dc8429595a6a7e0b899e7eed4c988037d436c8e2",
            node_fingerprint(fixed),
        )

    def test_phone_validation_requires_full_fingerprint_matching_config(self):
        proxy = {"name": "node-a", "type": "ss", "server": "example.com", "port": 443}
        fingerprint = node_fingerprint(proxy)
        manifest = {"nodes": [{
            "name": "node-a", "node_id": fingerprint, "fingerprint": fingerprint,
        }]}
        self.assertEqual(validate_candidate_identity({"proxies": [proxy]}, manifest)["node-a"], fingerprint)

    def test_full_node_id_is_self_verifying_without_duplicate_field(self):
        proxy = {"name": "node-a", "type": "ss", "server": "example.com", "port": 443}
        fingerprint = node_fingerprint(proxy)
        manifest = {"nodes": [{"name": "node-a", "node_id": fingerprint}]}
        self.assertEqual(validate_candidate_identity({"proxies": [proxy]}, manifest)["node-a"], fingerprint)

    def test_unique_names_trims_and_disambiguates_normalized_collisions(self):
        first = {"name": "Channel : @Daily_Configs ", "type": "ss", "server": "one.example", "port": 443}
        second = {"name": "Channel : @Daily_Configs", "type": "ss", "server": "two.example", "port": 443}
        result = unique_names([first, second])
        self.assertEqual([item["name"] for item in result], [
            "Channel : @Daily_Configs", "Channel : @Daily_Configs-2",
        ])
        self.assertEqual(first["name"], "Channel : @Daily_Configs ")

    def test_final_candidate_writer_normalizes_names_and_syncs_manifest(self):
        first = {"name": "Channel : @Daily_Configs ", "type": "ss", "server": "one.example", "port": 443}
        second = {"name": "Channel : @Daily_Configs", "type": "ss", "server": "two.example", "port": 443}
        proxies = [first, second]
        manifest = [{
            "node_id": node_fingerprint(proxy),
            "fingerprint": node_fingerprint(proxy),
            "name": proxy["name"],
        } for proxy in proxies]
        result = canonicalize_candidate_output(proxies, manifest)
        self.assertEqual([proxy["name"] for proxy in result], [
            "Channel : @Daily_Configs", "Channel : @Daily_Configs-2",
        ])
        self.assertEqual([node["name"] for node in manifest], [
            proxy["name"] for proxy in result
        ])
        self.assertEqual(len({proxy["name"].strip() for proxy in result}), 2)

    def test_normalizes_existing_published_snapshot_without_dropping_nodes(self):
        import json
        import tempfile
        from pathlib import Path
        import yaml
        from scripts.normalize_published_candidate import normalize_published_candidate

        proxies = [
            {"name": "Channel : @Daily_Configs ", "type": "ss", "server": "one.example", "port": 443},
            {"name": "Channel : @Daily_Configs", "type": "ss", "server": "two.example", "port": 443},
        ]
        nodes = []
        for proxy in proxies:
            fingerprint = node_fingerprint(proxy)
            nodes.append({"node_id": fingerprint, "fingerprint": fingerprint, "name": proxy["name"]})
        with tempfile.TemporaryDirectory() as tmp:
            subscription = Path(tmp) / "subscription.yaml"
            manifest = Path(tmp) / "manifest.json"
            subscription.write_text(yaml.safe_dump({"proxies": proxies}, allow_unicode=True), encoding="utf-8")
            manifest.write_text(json.dumps({"nodes": nodes}), encoding="utf-8")
            count = normalize_published_candidate(subscription, manifest)
            result = yaml.safe_load(subscription.read_text(encoding="utf-8"))["proxies"]
            result_manifest = json.loads(manifest.read_text(encoding="utf-8"))
        self.assertEqual(count, 2)
        self.assertEqual([item["name"] for item in result], ["Channel : @Daily_Configs", "Channel : @Daily_Configs-2"])
        self.assertEqual([item["name"] for item in result_manifest["nodes"]], [item["name"] for item in result])

    def test_rejects_short_or_forged_node_id(self):
        proxy = {"name": "node-a", "type": "ss", "server": "example.com", "port": 443}
        fingerprint = node_fingerprint(proxy)
        for node_id in (fingerprint[:20], "0" * 64):
            manifest = {"nodes": [{
                "name": "node-a", "node_id": node_id, "fingerprint": fingerprint,
            }]}
            with self.subTest(node_id=node_id), self.assertRaises(ValueError):
                validate_candidate_identity({"proxies": [proxy]}, manifest)


    def test_android_shared_vector_python_escaping_and_unicode_key_ordering(self):
        proxy = {
            "name": "ignored",
            "type": "ss",
            "server": "slash/quote\"backslash\\line\nend\tcontrol\u0001",
            "port": 443,
            "unicode": "😀",
            "extra": {"\ue000": "private", "\U00010000": "supplementary"},
        }
        self.assertEqual(
            "e65768d3924493e24edb028c40d24555ec833eadb32b7a53d8188febfd87a639",
            node_fingerprint(proxy),
        )


if __name__ == "__main__":
    unittest.main()

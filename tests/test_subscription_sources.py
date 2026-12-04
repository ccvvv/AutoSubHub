import json
import tempfile
import unittest
from pathlib import Path

from scripts.subscription_sources import load_subscription_sources


class SubscriptionSourcesTests(unittest.TestCase):
    def write_config(self, root, sources, schema_version=1):
        path = Path(root) / "sources.json"
        path.write_text(json.dumps({"schema_version": schema_version, "sources": sources}), encoding="utf-8")
        return path

    def source(self, source_id="source-a", url="https://example.com/a", enabled=True, name="A"):
        return {"id": source_id, "name": name, "url": url, "enabled": enabled}

    def test_loads_enabled_sources_and_keeps_stable_ids(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self.write_config(tmp, [
                self.source("source-b", "https://example.com/b"),
                self.source("source-off", "https://example.com/off", False),
                self.source("source-a", "https://example.com/a"),
            ])
            result = load_subscription_sources(path, lambda value: value)
        self.assertEqual([item["id"] for item in result], ["source-b", "source-a"])

    def test_reordering_does_not_change_ids(self):
        entries = [self.source("source-a"), self.source("source-b", "https://example.com/b")]
        with tempfile.TemporaryDirectory() as tmp:
            first = self.write_config(tmp, entries)
            first_ids = {x["url"]: x["id"] for x in load_subscription_sources(first, lambda x: x)}
            second = self.write_config(tmp, list(reversed(entries)))
            second_ids = {x["url"]: x["id"] for x in load_subscription_sources(second, lambda x: x)}
        self.assertEqual(first_ids, second_ids)

    def test_rejects_duplicate_ids_even_when_disabled(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self.write_config(tmp, [
                self.source("source-same", "https://example.com/a"),
                self.source("source-same", "https://example.com/b", False),
            ])
            with self.assertRaisesRegex(ValueError, "Duplicate subscription source id"):
                load_subscription_sources(path, lambda x: x)

    def test_rejects_duplicate_resolved_urls(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self.write_config(tmp, [
                self.source("source-a", "https://example.com/a"),
                self.source("source-b", "https://example.com/b"),
            ])
            with self.assertRaisesRegex(ValueError, "Duplicate subscription source URL"):
                load_subscription_sources(path, lambda _: "https://same.example/feed")

    def test_rejects_non_http_source_url(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self.write_config(tmp, [self.source(url="file:///tmp/feed.yaml")])
            with self.assertRaisesRegex(ValueError, "absolute HTTP"):
                load_subscription_sources(path, lambda x: x)

    def test_rejects_invalid_enabled_type(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self.write_config(tmp, [self.source(enabled="true")])
            with self.assertRaisesRegex(ValueError, "enabled must be a boolean"):
                load_subscription_sources(path, lambda x: x)

    def test_rejects_unsupported_schema(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self.write_config(tmp, [self.source()], schema_version=2)
            with self.assertRaisesRegex(ValueError, "schema_version"):
                load_subscription_sources(path, lambda x: x)

    def test_preserves_source_specific_parser_metadata(self):
        with tempfile.TemporaryDirectory() as tmp:
            entry = self.source()
            entry.update({"format": "ip_port", "proxy_type": "socks5"})
            path = self.write_config(tmp, [entry])
            result = load_subscription_sources(path, lambda value: value)
        self.assertEqual(result[0]["format"], "ip_port")
        self.assertEqual(result[0]["proxy_type"], "socks5")

    def test_rejects_unsupported_source_format(self):
        with tempfile.TemporaryDirectory() as tmp:
            entry = self.source()
            entry["format"] = "unknown"
            path = self.write_config(tmp, [entry])
            with self.assertRaisesRegex(ValueError, "unsupported source format"):
                load_subscription_sources(path, lambda value: value)

    def test_missing_config_fails_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(RuntimeError, "config is missing"):
                load_subscription_sources(Path(tmp) / "missing.json", lambda x: x)


if __name__ == "__main__":
    unittest.main()

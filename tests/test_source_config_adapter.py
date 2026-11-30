import tempfile
import unittest
from pathlib import Path

import yaml

from subscriptions.source_config_adapter import DEFAULT_SCHEMA_PATH, load_enabled_sources


class SourceConfigAdapterTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.config_path = Path(self.tmp.name) / "sources.yaml"
        self.schema_path = DEFAULT_SCHEMA_PATH
        self.valid = {
            "schema_version": 1,
            "sources": [{
                "source_id": "src_0123abcd",
                "url": "https://example.invalid/subscription",
                "enabled": True,
                "parser": "default",
                "content_limit": 1048576,
            }],
        }

    def tearDown(self):
        self.tmp.cleanup()

    def write_config(self, value):
        self.config_path.write_text(yaml.safe_dump(value), encoding="utf-8")

    def test_example_config_passes_schema_and_filters_enabled(self):
        example = Path(__file__).parents[1] / "subscriptions" / "sources.example.yaml"
        result = load_enabled_sources(enabled=True, config_path=example)
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["source_id"], "src_0123abcd")

    def test_invalid_source_id_fails(self):
        self.valid["sources"][0]["source_id"] = "source-001"
        self.write_config(self.valid)
        with self.assertRaisesRegex(ValueError, "source_id"):
            load_enabled_sources(enabled=True, config_path=self.config_path)

    def test_invalid_content_limit_fails(self):
        self.valid["sources"][0]["content_limit"] = 0
        self.write_config(self.valid)
        with self.assertRaisesRegex(ValueError, "content_limit"):
            load_enabled_sources(enabled=True, config_path=self.config_path)

    def test_disabled_mode_returns_existing_value_without_reading_files(self):
        sentinel = ["legacy-source"]
        result = load_enabled_sources(
            enabled=False,
            config_path=Path(self.tmp.name) / "does-not-exist.yaml",
            schema_path=Path(self.tmp.name) / "missing-schema.json",
            existing_sources=sentinel,
        )
        self.assertIs(result, sentinel)

    def test_enabled_mode_missing_config_fails_closed(self):
        with self.assertRaises(FileNotFoundError):
            load_enabled_sources(
                enabled=True,
                config_path=Path(self.tmp.name) / "missing.yaml",
            )


if __name__ == "__main__":
    unittest.main()

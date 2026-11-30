"""Draft, read-only source-config adapter. Not wired into production."""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import yaml
from jsonschema import Draft202012Validator, FormatChecker

DEFAULT_CONFIG_PATH = Path(__file__).with_name("sources.example.yaml")
DEFAULT_SCHEMA_PATH = Path(__file__).parent / "schema" / "sources.schema.json"
FEATURE_FLAG = "AUTOSUBHUB_SOURCE_CONFIG_ADAPTER"


def feature_enabled(value: str | None = None) -> bool:
    """Feature flag is opt-in; unset/empty/other values are disabled."""
    if value is None:
        value = os.getenv(FEATURE_FLAG, "")
    return value.strip().lower() in {"1", "true", "yes", "on"}


def load_enabled_sources(
    *,
    enabled: bool | None = None,
    config_path: str | Path = DEFAULT_CONFIG_PATH,
    schema_path: str | Path = DEFAULT_SCHEMA_PATH,
    existing_sources: Any = None,
) -> Any:
    """Return enabled source records when opted in; otherwise preserve legacy value.

    Disabled mode deliberately does not touch either file. Enabled mode fails
    closed for missing/invalid config and never falls back to legacy sources.
    """
    if enabled is None:
        enabled = feature_enabled()
    if not enabled:
        return existing_sources

    config_path = Path(config_path)
    schema_path = Path(schema_path)
    with config_path.open("r", encoding="utf-8") as handle:
        config = yaml.safe_load(handle)
    with schema_path.open("r", encoding="utf-8") as handle:
        schema = yaml.safe_load(handle)

    validator = Draft202012Validator(schema, format_checker=FormatChecker())
    errors = sorted(validator.iter_errors(config), key=lambda error: list(error.absolute_path))
    if errors:
        details = "; ".join(
            f"{'.'.join(map(str, error.absolute_path)) or '<root>'}: {error.message}"
            for error in errors
        )
        raise ValueError(f"Invalid source config: {details}")

    # Preserve configured order; return only enabled entries. No source-ID
    # generation, renumbering, network access, or repository writes occur here.
    return [source for source in config["sources"] if source["enabled"]]

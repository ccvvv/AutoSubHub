#!/usr/bin/env python3
"""Draft validator for subscription metadata; no secrets or network access."""
import argparse
import json
import re
import sys
from pathlib import Path

try:
    import jsonschema
except ImportError:
    print("missing dependency: install jsonschema", file=sys.stderr)
    raise SystemExit(2)

ROOT = Path(__file__).resolve().parents[1]
SOURCE_SCHEMA = ROOT / "subscriptions/schema/sources.schema.json"
EVENT_SCHEMA = ROOT / "subscriptions/schema/stats_event.schema.json"
LEGACY_SCHEMA = ROOT / "subscriptions/schema/legacy_source_map.schema.json"


def load_json(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"{path}: {exc}") from exc


def version_tuple(value):
    if isinstance(value, int):
        return (value,)
    if isinstance(value, str) and re.fullmatch(r"\d+(?:\.\d+)*", value):
        return tuple(int(part) for part in value.split("."))
    raise ValueError(f"unsupported version value: {value!r}")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--sources", help="optional JSON source configuration")
    parser.add_argument("--events", help="optional JSON array of stats events")
    parser.add_argument("--schemas-only", action="store_true",
                        help="check schema JSON syntax and JSON Schema self-validity only")
    args = parser.parse_args()

    paths = [SOURCE_SCHEMA, EVENT_SCHEMA, LEGACY_SCHEMA]
    try:
        schemas = {p: load_json(p) for p in paths}
    except FileNotFoundError as exc:
        print(f"missing file: {exc.filename}", file=sys.stderr)
        return 2
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 1

    errors = []
    for path, schema in schemas.items():
        try:
            jsonschema.validators.validator_for(schema).check_schema(schema)
        except jsonschema.SchemaError as exc:
            errors.append(f"{path}: invalid schema: {exc.message}")

    if args.schemas_only:
        if errors:
            print("\n".join(errors), file=sys.stderr)
            return 1
        print("schema syntax and self-validation passed")
        return 0

    source_schema = schemas[SOURCE_SCHEMA]
    event_schema = schemas[EVENT_SCHEMA]
    if args.sources:
        try:
            sources_doc = load_json(args.sources)
        except FileNotFoundError as exc:
            print(f"missing file: {exc.filename}", file=sys.stderr)
            return 2
        except ValueError as exc:
            errors.append(str(exc))
            sources_doc = None
        if sources_doc is not None:
            sources = sources_doc.get("sources", sources_doc) if isinstance(sources_doc, dict) else sources_doc
            if not isinstance(sources, list):
                errors.append("--sources must be a JSON array or an object with a sources array")
            else:
                seen = set()
                for i, source in enumerate(sources):
                    sid = source.get("source_id") if isinstance(source, dict) else None
                    if not isinstance(sid, str) or not re.fullmatch(r"src_[0-9a-f]{8}", sid):
                        errors.append(f"sources[{i}]: invalid source_id")
                    elif sid in seen:
                        errors.append(f"sources[{i}]: duplicate source_id {sid}")
                    else:
                        seen.add(sid)
                    if isinstance(source, dict) and source.get("enabled") is True and not source.get("content_limit"):
                        errors.append(f"sources[{i}]: enabled source requires content_limit")
                    for err in jsonschema.Draft202012Validator(source_schema).iter_errors(source):
                        errors.append(f"sources[{i}]: {err.message}")

    if args.events:
        try:
            events_doc = load_json(args.events)
        except FileNotFoundError as exc:
            print(f"missing file: {exc.filename}", file=sys.stderr)
            return 2
        except ValueError as exc:
            errors.append(str(exc))
            events_doc = None
        if events_doc is not None:
            events = events_doc if isinstance(events_doc, list) else [events_doc]
            for i, event in enumerate(events):
                for err in jsonschema.Draft202012Validator(event_schema).iter_errors(event):
                    errors.append(f"events[{i}]: {err.message}")
                if isinstance(event, dict):
                    eid = event.get("event_id")
                    if not isinstance(eid, str) or not re.fullmatch(r"[0-9a-f]{64}", eid):
                        errors.append(f"events[{i}]: event_id must be 64 lowercase hex characters")
                    if "schema_version" in event and "min_reader_version" in event:
                        try:
                            if version_tuple(event["min_reader_version"]) > version_tuple(event["schema_version"]):
                                errors.append(f"events[{i}]: min_reader_version exceeds schema_version")
                        except ValueError as exc:
                            errors.append(f"events[{i}]: {exc}")

    if errors:
        print("\n".join(errors), file=sys.stderr)
        return 1
    print("validation passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

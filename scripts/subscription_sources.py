"""Load and validate the dedicated subscription-sources branch configuration."""
from __future__ import annotations
import json
import re
from pathlib import Path
from urllib.parse import urlsplit

SOURCE_ID_RE = re.compile(r"^source-[a-zA-Z0-9][a-zA-Z0-9._-]{0,57}$")

def load_subscription_sources(path, resolve_url):
    """Return enabled sources with stable IDs; fail closed on malformed config."""
    config_path = Path(path)
    try:
        data = json.loads(config_path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise RuntimeError(f"Subscription source config is missing: {config_path}") from exc
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"Cannot read subscription source config: {config_path}") from exc
    if not isinstance(data, dict) or data.get("schema_version") != 1:
        raise ValueError("Unsupported subscription source config schema_version")
    entries = data.get("sources")
    if not isinstance(entries, list) or not entries:
        raise ValueError("Subscription source config must contain a non-empty sources list")
    seen_ids, seen_urls, enabled = set(), set(), []
    for index, item in enumerate(entries, 1):
        if not isinstance(item, dict):
            raise ValueError(f"Source entry #{index} must be an object")
        source_id, name, url, active = item.get("id"), item.get("name"), item.get("url"), item.get("enabled")
        if not isinstance(source_id, str) or not SOURCE_ID_RE.fullmatch(source_id):
            raise ValueError(f"Source entry #{index} has an invalid id")
        if source_id in seen_ids:
            raise ValueError(f"Duplicate subscription source id: {source_id}")
        seen_ids.add(source_id)
        if not isinstance(name, str) or not name.strip():
            raise ValueError(f"{source_id}: name must be a non-empty string")
        if not isinstance(url, str) or not url.strip():
            raise ValueError(f"{source_id}: url must be a non-empty string")
        if not isinstance(active, bool):
            raise ValueError(f"{source_id}: enabled must be a boolean")
        resolved = resolve_url(url.strip())
        if not isinstance(resolved, str) or not resolved:
            raise ValueError(f"{source_id}: URL resolution returned an empty value")
        parsed_url = urlsplit(resolved)
        if parsed_url.scheme not in {"http", "https"} or not parsed_url.netloc:
            raise ValueError(f"{source_id}: url must be an absolute HTTP(S) URL")
        if resolved in seen_urls:
            raise ValueError(f"Duplicate subscription source URL: {source_id}")
        seen_urls.add(resolved)
        source_format = item.get("format")
        proxy_type = item.get("proxy_type")
        if source_format is not None and source_format not in {"ip_port", "proxy_uri_yaml"}:
            raise ValueError(f"{source_id}: unsupported source format")
        if proxy_type is not None and proxy_type not in {"http", "socks5"}:
            raise ValueError(f"{source_id}: unsupported proxy_type")
        if source_format == "ip_port" and proxy_type not in {"http", "socks5"}:
            raise ValueError(f"{source_id}: ip_port format requires proxy_type")
        if active:
            source = {"id": source_id, "name": name.strip(), "url": resolved}
            if source_format is not None:
                source["format"] = source_format
            if proxy_type is not None:
                source["proxy_type"] = proxy_type
            enabled.append(source)
    if not enabled:
        raise ValueError("No enabled subscription sources configured")
    return enabled

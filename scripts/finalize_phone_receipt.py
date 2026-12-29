#!/usr/bin/env python3
"""Validate a phone receipt and build the final subscription from phone-owned lifecycle statuses."""
import hashlib, json, os, sys, yaml
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.node_identity import validate_candidate_identity

candidate_path = sys.argv[1]
manifest_path = sys.argv[2]
receipt_path = sys.argv[3]
out_path = sys.argv[4]

with open(candidate_path, encoding="utf-8") as f:
    candidate = yaml.safe_load(f) or {}
with open(manifest_path, encoding="utf-8") as f:
    manifest = json.load(f)
with open(receipt_path, encoding="utf-8") as f:
    receipt = json.load(f)

with open(candidate_path, "rb") as f:
    actual_hash = hashlib.sha256(f.read()).hexdigest()
candidate_commit = receipt.get("candidate_commit")
if not isinstance(candidate_commit, str) or len(candidate_commit) != 40 or any(c not in "0123456789abcdef" for c in candidate_commit):
    raise SystemExit("Receipt candidate_commit is missing or invalid; refusing to publish")
if receipt.get("candidate_sha256") != actual_hash or manifest.get("candidate_sha256") != actual_hash:
    raise SystemExit("Receipt/candidate hash mismatch; refusing to publish")
if receipt.get("status") != "completed":
    raise SystemExit("Phone receipt is not marked completed; refusing to publish")
queue_count = receipt.get("queue_candidate_count")
receipt_count = receipt.get("receipt_candidate_count")
if queue_count is not None or receipt_count is not None:
    if (type(queue_count) is not int or type(receipt_count) is not int
            or queue_count < 1 or receipt_count < 1
            or queue_count != receipt_count):
        raise SystemExit("Receipt covers only part of the cumulative queue; refusing to publish")

proxies = candidate.get("proxies")
nodes = manifest.get("nodes")
results = receipt.get("results")
if not isinstance(proxies, list) or not isinstance(nodes, list) or not isinstance(results, list):
    raise SystemExit("Invalid candidate or receipt result metadata")
try:
    validate_candidate_identity(candidate, manifest)
except ValueError as exc:
    raise SystemExit(f"Full SHA-256 fingerprint verification failed: {exc}") from exc

proxy_by_name = {p.get("name"): p for p in proxies if isinstance(p, dict) and p.get("name")}
id_to_name = {n.get("node_id"): n.get("name") for n in nodes if isinstance(n, dict)}
if (len(id_to_name) != len(nodes) or len(set(id_to_name.values())) != len(nodes)
        or set(id_to_name.values()) != set(proxy_by_name)):
    raise SystemExit("Manifest does not exactly match candidate nodes")

included_ids = set()
seen = set()
download_capacity_by_name = {}
allowed_statuses = {
    "passed", "failed", "temporarily_failed", "service_restricted",
    "test_error", "insufficient_data", "confirmed_dead", "speed_rejected",
    # Valid intermediate states emitted by the Android staged pipeline.
    # They are accepted for lifecycle accounting but never qualify for publication.
    "tcp_passed", "singbox_passed", "application_passed", "streaming_passed",
    # Download prefilter outcomes are not final passes. Preserve them for accounting.
    "prefilter_passed", "prefilter_failed", "prefilter_error",
    # Network Quality DNS preflight failures are terminal test outcomes, not publishable passes.
    "dns_error",
}
for item in results:
    if not isinstance(item, dict):
        raise SystemExit("Malformed receipt result")
    node_id = item.get("node_id")
    if not isinstance(node_id, str) or node_id not in id_to_name or node_id in seen:
        raise SystemExit("Unknown or duplicate node_id in receipt")
    status = item.get("status")
    if status not in allowed_statuses:
        raise SystemExit("Unsupported phone node status: " + repr(status))
    seen.add(node_id)
    # The phone is the sole authority for node lifecycle. Legacy v1 "failed"
    # is ambiguous, so it remains published until a newer receipt explicitly
    # marks the node confirmed_dead.
    speed = item.get("download_speed_bps")

    # Current sing-box Network Quality receipts replace the old fixed-size
    # download gate. Require both the explicit final gate and a complete,
    # measured result with sane metrics; never fall back to the legacy speed
    # threshold when this schema is present.
    network_quality = item.get("network_quality_check")
    network_quality_gate = item.get("network_quality_gate")
    is_network_quality_receipt = (
        isinstance(receipt.get("network_quality_engine"), str)
        or isinstance(network_quality, dict)
        or isinstance(network_quality_gate, dict)
    )
    if is_network_quality_receipt:
        def positive_number(value):
            return isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0

        def nonnegative_number(value):
            return isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0

        # The Android Network Quality runner intentionally uses download-only
        # mode (skip_upload=true). In that schema, zero upload capacity is
        # expected and must not invalidate a successful download measurement.
        # Keep strict upload metric validation for receipts that actually ran
        # the upload phase.
        download_metrics_ok = (
            isinstance(network_quality, dict)
            and network_quality.get("status") == "measured"
            and (
                positive_number(network_quality.get("idle_latency_ms"))
                or network_quality.get("idle_latency_skipped") is True
            )
            and positive_number(network_quality.get("download_capacity_bps"))
            and nonnegative_number(network_quality.get("download_rpm"))
            and network_quality.get("download_capacity_accuracy") in {"Low", "Medium", "High"}
            and network_quality.get("download_rpm_accuracy") in {"Low", "Medium", "High"}
        )
        if isinstance(network_quality, dict) and network_quality.get("skip_upload") is True:
            upload_metrics_ok = (
                network_quality.get("upload_capacity_bps") == 0
                and network_quality.get("upload_test_status") == "未执行（仅下载模式）"
            )
        elif isinstance(network_quality, dict):
            upload_metrics_ok = (
                positive_number(network_quality.get("upload_capacity_bps"))
                and nonnegative_number(network_quality.get("upload_rpm"))
                and network_quality.get("upload_capacity_accuracy") in {"Low", "Medium", "High"}
                and network_quality.get("upload_rpm_accuracy") in {"Low", "Medium", "High"}
            )
        else:
            upload_metrics_ok = False
        measured_ok = download_metrics_ok and upload_metrics_ok
        gate_ok = (
            isinstance(network_quality_gate, dict)
            and network_quality_gate.get("status") == "passed"
        )
        if status == "passed" and measured_ok and gate_ok:
            included_ids.add(node_id)
            # Keep download_capacity_bps as the required measured metric for
            # receipt validation, but use the phone's steady last-two-second
            # mean for display labels and ranking when available. Older
            # receipts remain compatible through the mean-capacity fallback.
            display_speed_bps = network_quality.get("download_capacity_last_2s_bps")
            if not positive_number(display_speed_bps):
                display_speed_bps = network_quality["download_capacity_bps"]
            download_capacity_by_name[id_to_name[node_id]] = display_speed_bps
    # Current bounded-download receipts explicitly disable the historical
    # speed gate. Require their declared probe to complete; never infer
    # download success from a missing measurement.
    elif receipt.get("download_speed_gate_enabled") is False:
        download = item.get("download_check")
        expected_bytes = receipt.get("download_probe_bytes")
        actual_bytes = download.get("downloaded_bytes") if isinstance(download, dict) else None
        reported_expected = download.get("expected_download_bytes") if isinstance(download, dict) else None
        # The current Apple Network Quality Small probe intentionally returns
        # a tiny non-empty response (often one byte). Its receipt schema reports
        # response_bytes, not downloaded_bytes/expected_download_bytes. Accept
        # either schema, but always require an explicit passed status and a
        # positive byte count; never infer success from a missing measurement.
        response_bytes = download.get("response_bytes") if isinstance(download, dict) else None
        legacy_complete = (
            type(actual_bytes) is int
            and type(expected_bytes) is int
            and expected_bytes > 0
            and actual_bytes >= expected_bytes
            and (reported_expected is None or reported_expected == expected_bytes)
        )
        apple_small_complete = (
            type(response_bytes) is int and response_bytes > 0
            and receipt.get("download_probe_type") == "apple_networkquality_small"
            and download.get("endpoint") == receipt.get("download_url")
        )
        download_ok = (
            isinstance(download, dict)
            and download.get("status") == "passed"
            and (legacy_complete or apple_small_complete)
        )
        if status == "passed" and download_ok:
            included_ids.add(node_id)
    else:
        # The phone is the authority for legacy receipt lifecycle status.
        # Do not apply a second backend download-speed threshold.
        if status == "passed":
            included_ids.add(node_id)

if seen != set(id_to_name):
    missing = len(set(id_to_name) - seen)
    raise SystemExit(f"Incomplete receipt: {missing} candidate nodes were not tested")
if receipt_count is not None and receipt_count != len(seen):
    raise SystemExit("Receipt tested-node count does not match its results")

# Emit a compact diagnostic summary into the Actions log. This makes a
# zero-pass receipt explainable by stage instead of reporting only an empty
# final subscription.
status_counts = Counter(str(item.get("status", "<missing>")) for item in results)
failure_stage_counts = Counter(
    str(item.get("failure_stage", "<none>"))
    for item in results if item.get("status") != "passed"
)
print("Phone receipt status counts: " + json.dumps(dict(sorted(status_counts.items())), ensure_ascii=False))
print("Phone receipt failure-stage counts: " + json.dumps(dict(sorted(failure_stage_counts.items())), ensure_ascii=False))

if is_network_quality_receipt:
    gate_counts = {}
    for field in ("application_gate", "streaming_gate", "network_quality_gate"):
        gate_counts[field] = dict(sorted(Counter(
            str((item.get(field) or {}).get("status", "<missing>"))
            if isinstance(item.get(field), dict) else "<missing>"
            for item in results
        ).items()))
    print("Phone receipt stage-gate counts: " + json.dumps(gate_counts, ensure_ascii=False))

    metric_specs = {
        "idle_latency_ms": lambda value: isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0,
        "download_capacity_bps": lambda value: isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0,
        "upload_capacity_bps": lambda value: isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0,
        "download_rpm": lambda value: isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0,
        "upload_rpm": lambda value: isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0,
    }
    metric_validity = {}
    for field, predicate in metric_specs.items():
        metric_validity[field] = sum(
            1 for item in results
            if isinstance(item.get("network_quality_check"), dict)
            and predicate(item["network_quality_check"].get(field))
        )
    for field in (
        "download_capacity_accuracy", "upload_capacity_accuracy",
        "download_rpm_accuracy", "upload_rpm_accuracy",
    ):
        metric_validity[field] = sum(
            1 for item in results
            if isinstance(item.get("network_quality_check"), dict)
            and item["network_quality_check"].get(field) in {"Low", "Medium", "High"}
        )
    print("Network Quality metric valid counts: " + json.dumps(metric_validity, ensure_ascii=False))

final_nodes = [proxy_by_name[id_to_name[nid]] for nid in id_to_name if nid in included_ids]
# Network Quality receipts carry a measured download capacity for every included node.
# Python's sort is stable, so equal-speed nodes retain their original candidate order.
final_nodes.sort(key=lambda node: download_capacity_by_name.get(node["name"], 0), reverse=True)
if not final_nodes:
    # Never turn a schema mismatch into a successful empty publication. If the
    # phone reports passed Network Quality nodes but none satisfy the backend
    # gate, fail the job so the receipt remains available for diagnosis/retry.
    if is_network_quality_receipt and any(
        isinstance(item, dict) and item.get("status") == "passed" for item in results
    ):
        raise SystemExit(
            "Network Quality receipt contains passed nodes but none passed backend "
            "metric validation; refusing to publish an empty subscription or consume the receipt."
        )
    # A genuinely empty result is emitted for lifecycle handling, but the
    # workflow's pre-publication guard prevents automatic empty publication.
    with open(out_path, "w", encoding="utf-8") as handle:
        yaml.safe_dump({"proxies": [], "proxy-groups": [], "rules": []},
                       handle, allow_unicode=True, sort_keys=False)
    output_path = os.getenv("GITHUB_OUTPUT")
    if output_path:
        with open(output_path, "a", encoding="utf-8") as handle:
            handle.write("has_final_nodes=false\n")
            handle.write("has_final_config=true\n")
    print("No phone-approved nodes met the applicable final quality gate; automatic publication is blocked.")
    raise SystemExit(0)

# Add measured download speed only to the final published display names.
# Candidate YAML, receipt names, node IDs, and fingerprints remain untouched.
# Selected Network Quality display speed is bits/second; convert to decimal MB/s.
published_nodes = []
for node in final_nodes:
    published = dict(node)
    original_name = node["name"]
    download_bps = download_capacity_by_name.get(original_name)
    if download_bps is not None:
        display_tenths = int(download_bps * 10 / 8_000_000 + 0.5)
        display_speed = f"{display_tenths / 10:.1f}"
        published["name"] = f"[{display_speed} MB/s] {original_name}"
    published_nodes.append(published)

# Selection groups reference the display names in the final subscription.
node_names = [node["name"] for node in published_nodes]
groups = [
    {"name": "AUTO", "type": "url-test", "proxies": node_names,
     "url": "https://www.gstatic.com/generate_204", "interval": 300, "tolerance": 80},
    {"name": "手动选择", "type": "select",
     "proxies": ["AUTO"] + node_names},
]
final_config = {
    "mixed-port": 7890,
    "allow-lan": False,
    "mode": "rule",
    "log-level": "warning",
    "ipv6": False,
    "proxies": published_nodes,
    "proxy-groups": groups,
    "rules": ["MATCH,手动选择"],
}



with open(out_path, "w", encoding="utf-8") as f:
    yaml.safe_dump(final_config, f, allow_unicode=True, sort_keys=False)

output_path = os.getenv("GITHUB_OUTPUT")
if output_path:
    with open(output_path, "a", encoding="utf-8") as handle:
        handle.write("has_final_nodes=true\n")
        handle.write("has_final_config=true\n")



print(f"Phone receipt accepted: {len(published_nodes)}/{len(proxies)} nodes; rejected_or_not_eligible={len(proxies)-len(published_nodes)}")

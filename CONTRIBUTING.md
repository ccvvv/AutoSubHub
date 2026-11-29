# Contributing and maintenance notes

This document is for maintainers. User-facing phone setup and probe commands remain in [docs/TERMUX_PROBE.md](docs/TERMUX_PROBE.md).

## Pipeline boundaries

1. **Candidate pipeline** (`.github/workflows/build-candidates.yml` and candidate scripts) fetches/parses sources, filters and deduplicates nodes, and publishes only pending-test candidate YAML plus its manifest under the candidate area. Candidate nodes are not final nodes and are excluded from lifecycle statistics.
2. **Phone pipeline** downloads/merges pending candidate batches, tests the combined unique set on-device through local Mihomo, and produces a receipt plus the exact candidate and manifest snapshots. The uploader writes the complete bundle to the existing `published-subscriptions` data branch.
3. **Finalization pipeline** (`.github/workflows/finalize-phone-receipt.yml`) validates the receipt against its candidate snapshot, manifest, node identities and complete test coverage. Only nodes passing the application and full-download gates can enter `final/latest.yaml`. Cloud-only final publishing is disabled.

Keep code/workflows on `main`; published candidate data, receipts, manifests and final subscriptions belong on `published-subscriptions`.

## Receipt idempotency and recovery

- A receipt is bound to the exact candidate snapshot by SHA-256 and candidate commit; the manifest must match that snapshot and full node fingerprints.
- Receipt results must cover each candidate exactly once. Partial, duplicate, unknown-node or mismatched results are rejected.
- The phone advances its queue cursor only after the receipt and matching snapshots have been uploaded successfully. On upload failure, retain the local receipt bundle and retry the upload; do not rerun the probe merely to retry delivery.
- A complete receipt with no passing nodes can be consumed, but must not replace the previous final subscription.
- Do not weaken validation or delete local recovery files to clear a stuck queue.

## Lifecycle statistics

Lifecycle tracking is updated only from a successfully generated, non-empty final subscription. Candidate-only nodes and rejected phone results do not count. Identity is SHA-256 of the proxy configuration excluding the display name, so renaming a node does not reset its identity. `first_seen_at` means first observed in a final publication after tracking was introduced; it is not reconstructed historical availability. `last_seen_at` updates when the identity appears in a final publication.

## Local tests

Use Python 3 and install repository dependencies:

```sh
python -m pip install -r requirements.txt
python -m unittest discover -s tests -v
```

The repository's test suite includes candidate processing, identity validation, receipt finalization/status, upload authentication and lifecycle updates. These are local unit tests; they do not prove live network reachability, Android background behavior, or a real GitHub upload.

For focused tests, use discovery patterns (the `tests` directory is not a Python package):

```sh
python -m unittest discover -s tests -p 'test_finalize_phone_receipt.py' -v
python -m unittest discover -s tests -p 'test_update_lifecycle.py' -v
```

Before changing receipt or publishing behavior, add/update regression tests for rejection cases (hash mismatch, incomplete/duplicate results, failed upload, empty final output) and verify that the previous final files remain unchanged on failure.

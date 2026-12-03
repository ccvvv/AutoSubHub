# Final subscriptions

Reserved for final subscriptions generated only from validated Android probe
receipts. Candidate data must never overwrite this directory.

## Published outputs

- `final/latest.yaml`: all phone-tested nodes retained by the final lifecycle
  and minimum-download-speed rules, with selectable encryption-status groups.
- `final/latest-v2raytun.txt`: V2Ray-compatible share-link encoding of the
  complete final set.
- `final/latest-security-report.json`: receipt-scoped encryption counts and
  per-node configuration evidence.
- `final/encrypted/latest.yaml`: a standalone Clash/Mihomo subscription
  containing only nodes classified as encrypted.
- `final/encrypted/latest-v2raytun.txt`: V2Ray-compatible share-link
  subscription containing only those encrypted nodes.

The encrypted-only subscription is a filtered view of the accepted final
receipt, not a generated TLS conversion. It never includes nodes classified as
unencrypted or unknown. If no encrypted nodes remain, the encrypted YAML is
published with an empty `proxies` list so an older encrypted subscription is
not accidentally left active.

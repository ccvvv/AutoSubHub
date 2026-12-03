# Proxy encryption classification

Encryption classification runs only after a complete phone receipt has been
accepted and validated. Candidate-pool generation does not classify or count
all source nodes.

The finalizer classifies only the nodes retained from that accepted receipt and
publishes:
- `final/latest.yaml`: node groups named `已加密`, `未加密`, and
  `加密状态未知` (no speed-based groups or labels).
- `final/latest-security-report.json`: receipt-scoped counts and per-node
  evidence.

The encrypted-only output is a filtered subscription, not a TLS conversion.\nNodes classified as unencrypted or unknown are deliberately excluded. When no\nencrypted nodes remain, an empty encrypted subscription is published to clear\nany stale prior content.\n\nThe classifier reads the supplied Mihomo proxy configuration. It does not
perform a live TLS handshake and does not prove that the remote server accepts
an optional TLS transport.

## Safe automatic encryption policy

The experimental finalizer does not invent TLS or REALITY parameters. It will
not set `tls: true`, SNI/servername, certificates, REALITY public keys, or
short IDs merely because a protocol could support them. The current trial
reports zero conversions when trusted server-side parameters are absent. Such
nodes retain their original configuration and are classified as unencrypted
or unknown.

A future conversion is acceptable only when server-side support and all
required parameters are established from a trusted source. Converted variants
must receive new node fingerprints and pass a complete phone-side re-test
before entering the production final subscription.

## Interpretation

- `encrypted` means the configuration selects a recognized encrypted
  protocol, cipher, TLS, or REALITY mode.
- `unencrypted` means the recognized optional encryption is not enabled
  in the supplied config.
- `unknown` means the protocol or its encryption settings cannot be
  classified safely.
- Encryption classification is separate from availability. An unencrypted or
  unknown node is not deleted solely because of its encryption status.
- `skip-cert-verify: true` is reported separately as disabled certificate
  verification; it is not treated as secure certificate authentication.

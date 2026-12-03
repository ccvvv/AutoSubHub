# Proxy encryption classification

The cloud classifier reads the supplied Mihomo proxy configuration only. It does
not perform a TLS handshake, inspect the remote server, or modify node settings.

Each node receives these independent fields in the candidate manifest:

- `classification`: compatibility label (`encrypted`, `unencrypted`, `unknown`).
- `encryption_status`: `enabled`, `not_enabled`, or `unknown` in the supplied config.
- `encryption_capability`: protocol-level capability (`native_protocol`,
  `native_cipher`, `optional_tls`, `optional_tls_or_reality`, or `unknown`).
- `server_support`: `confirmed_by_protocol`, `confirmed_by_active_config`,
  or `unknown`. An unconfigured optional TLS transport does not prove that
  the remote server supports it.
- `certificate_verification`: reports when certificate verification is
  explicitly disabled. Encryption with verification disabled is still
  encrypted transport, but is more vulnerable to man-in-the-middle attacks.
- `auto_enable_eligible`: remains false until server support and all required
  parameters can be established from a trusted source.

## Important interpretation

- "Not enabled" means the downloaded node config does not enable the encryption
  mechanism detected by this classifier. It does not mean the remote service
  definitely cannot support encryption.
- "Capability" is protocol/config capability, not proof of server-side support.
- "Enabled" means the configuration selects an encryption mechanism; it does
  not prove a successful live handshake.
- Never add `tls: true`, REALITY keys, SNI, certificates, passwords, public keys,
  or short IDs unless the server-side configuration is explicitly known.
- Do not treat a node as dead or remove it from the pool because it is
  unencrypted or has unknown encryption status. Availability and encryption
  classification are separate dimensions.

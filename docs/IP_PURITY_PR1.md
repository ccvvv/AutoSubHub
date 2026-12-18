# IP reputation PR1 — Sing-box only

PR1 performs an isolated one-shot scan against the currently published \`final/latest-singbox.json\`, using Sing-box 1.14.9 (not Mihomo).

For each published node outbound, the scanner selects that outbound through the Sing-box Clash-compatible selector API, then requests \`https://api.ipify.org?format=json\` through the local Sing-box mixed inbound. Only the actual public egress IP returned through that tunnel is sent to reputation providers. A configured node server address is never substituted.

## Independent reputation providers

The report retains each provider's raw response separately and never averages provider-native scores:

- ip-api.com: proxy/VPN/Tor and hosting/mobile classification.
- AbuseIPDB: abuse confidence score and recent report history.
- IPQualityScore: fraud score and proxy/VPN/Tor signals.
- Scamalytics: proprietary fraud score and risk classification.
- IPinfo: VPN, proxy, Tor, relay and hosting flags.
- MaxMind minFraud Insights: anonymizer and hosting-provider signals.

ip-api.com free batch requests accept up to 100 IP addresses per request, with a 15-request/minute limit. The scanner deduplicates exit IPs and uses batches of up to 100 instead of issuing one request per IP. See the official batch API documentation: https://ip-api.com/docs/api:batch

## Required optional GitHub Actions secrets

| Secret | Provider |
| --- | --- |
| \`ABUSEIPDB_API_KEY\` | AbuseIPDB |
| \`IPQUALITYSCORE_API_KEY\` | IPQualityScore |
| \`SCAMALYTICS_USERNAME\` and \`SCAMALYTICS_API_KEY\` | Scamalytics |
| \`SCAMALYTICS_API_NODE\` | \`us\` for api11 or \`eu\` for api12; account node must match sign-up |
| \`IPINFO_TOKEN\` | IPinfo |
| \`MAXMIND_ACCOUNT_ID\` and \`MAXMIND_LICENSE_KEY\` | MaxMind |

ip-api.com runs without a key. Optional providers without credentials are marked \`skipped_no_credentials\`; they are never treated as clean. Some providers require a paid plan or have limited free/test quotas. Configure only credentials for plans that permit automated lookups.

## Conservative interpretation

Provider-native scores are kept as-is and are not numerically averaged because their scales and definitions differ. A provider's explicit anonymizer/abuse flag is retained as an independent signal. Two or more independent signals produce \`severe\`; one signal produces \`moderate\`; hosting alone is not treated as proof of abuse. A node is labeled \`low\` only when at least three providers return valid, usable results without a risk signal; otherwise insufficient coverage remains \`unknown\`.

HTTP 200 alone is not accepted as a successful lookup: provider-specific success fields are validated (including IPQualityScore's \`success=true\` and Scamalytics' \`scamalytics.status=ok\`). Authentication, plan, quota and API errors are preserved as provider errors, not as clean results.

This is an IP reputation assessment, not a guarantee that a website will accept a login or connection. Phone-side five-site HTTPS checks remain a separate availability signal and are not replaced by reputation lookups.

## Safety and data flow

The report is an independent GitHub Actions artifact. No node is removed or modified; no receipt, candidate pool, or subscription is changed. Nodes whose actual egress IP cannot be established remain in the report as \`unknown\`. Duplicate egress IPs are queried once per run and results are shared among nodes using that IP. Provider errors and missing credentials are recorded per provider.

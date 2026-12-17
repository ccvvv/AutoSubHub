# IP purity PR1 — Sing-box only

PR1 performs an isolated one-shot scan against the currently published `final/latest-singbox.json`, using Sing-box 1.14.9 (not Mihomo).

For each published node outbound, the scanner selects that outbound through Sing-box's Clash-compatible selector API, then requests `https://api.ipify.org?format=json` through the local Sing-box mixed inbound. Only the actual public egress IP returned through that tunnel is sent to the IP reputation lookup. A configured server address is never substituted.

The report is an independent GitHub Actions artifact. No node is removed or modified; no receipt, candidate pool, or subscription is changed. Nodes whose egress IP cannot be established remain in the report as `unknown`.

The initial provider is ip-api.com batch lookup. Its proxy/VPN/Tor and hosting/mobile flags are risk indicators, not a comprehensive abuse blacklist or a guarantee of account-login acceptance. Duplicate egress IPs are queried once per run and their results are shared among nodes using that IP.

The one-shot workflow runs on PR1 branch updates and stores its report as an Actions artifact. PR2 and subscription integration are explicitly out of scope.

# IP purity PR1 (report-only)

This branch adds an isolated IP reputation scanner. It does not connect to node
endpoints, does not modify the existing probe pipeline, does not publish
subscriptions, and never removes nodes.

## Input requirement

The scanner must receive the **actual egress IP observed while traffic is sent
through each node's proxy tunnel**. A node's configured server address is not
its egress IP and must not be substituted.

Input JSON format:

```json
{
  "nodes": [
    {"node_id": "stable-node-fingerprint", "name": "node label", "exit_ip": "203.0.113.10"}
  ]
}
```

Rows without a valid literal IP are skipped. Unique IPs are queried in batches
of at most 100. Results are written to a separate JSON report.

## Current signal limitations

The first provider is ip-api.com batch lookup. It reports proxy/VPN/Tor and
hosting/mobile classifications, not a comprehensive abuse/blacklist history
and not whether a particular site will allow account login. A hosting-only IP
is marked moderate; a proxy/VPN/Tor flag is marked severe. Lookup failures are
unknown. These are risk indicators, not guarantees.

## One-shot run

After a JSON input file containing real egress IPs is placed at
`operations/ip-purity-input.json`, run the GitHub Actions workflow
`IP purity PR1 one-shot scan` manually on this branch. The report is uploaded
as the `ip-purity-report` artifact. No PR2 or subscription integration is
included.

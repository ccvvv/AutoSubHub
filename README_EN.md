# AutoSubHub

[简体中文](README.md) | [English](README_EN.md)

**A proxy node management and subscription publishing system based on real-world phone testing.**

AutoSubHub connects subscription-source aggregation, on-device network testing, test-receipt processing, and final subscription publishing in one clear workflow. Android devices verify nodes in their actual device and network environments. The cloud backend manages candidate data, processes receipts, sorts nodes, and generates subscriptions.

## Workflow

```text
Subscription sources
  ↓
Cloud collects and prepares candidate nodes
  ↓
Android app loads candidates and runs staged tests
  ↓
Phone test receipts are uploaded over SSH
  ↓
Cloud processes receipts, updates node status, and sorts nodes
  ↓
Final subscriptions are generated and published
```

## Components

- **Cloud backend**: manages subscription sources, candidate nodes, phone-test receipts, and final subscription publishing.
- **Android client**: [AutoSubHub Android](https://github.com/ccvvv/AutoSubHub-Android) tests candidate nodes in the phone's real network environment and uploads receipts over SSH.
- **Subscription publishing**: the cloud backend generates client-ready subscriptions from phone-test receipts.

## Public subscriptions

The following links are published from this project's subscription branch:

| Type | Format | Link |
|---|---|---|
| Candidate | Clash / Mihomo YAML | [subscription.yaml](https://raw.githubusercontent.com/ccvvv/AutoSubHub/published-subscriptions/candidate/subscription.yaml) |
| Final | Clash / Mihomo YAML | [latest.yaml](https://raw.githubusercontent.com/ccvvv/AutoSubHub/published-subscriptions/final/latest.yaml) |
| Final | sing-box JSON | [latest-singbox.json](https://ccvvv.github.io/AutoSubHub/final/latest-singbox.json) |

**Candidate and final subscriptions serve different purposes and must not be used interchangeably.** The candidate subscription is an input for phone testing; its nodes have not yet been accepted as usable. The final subscriptions are generated after phone-test receipts have been processed.

## Design principles

- **Real-device verification**: node tests run on an Android phone and its actual network, rather than relying solely on cloud connectivity checks.
- **Separation of responsibilities**: the phone performs tests; the cloud manages data, receipts, sorting, and publishing.
- **Stable identity**: node identity is kept separate from display names and speed-based ordering, so a name change alone does not redefine a node.
- **Traceable workflow**: test receipts, candidate snapshots, and published results have clearly defined data boundaries.
- **Keep it simple**: retain only the components needed to manage the node lifecycle reliably.

## Android client

Source code and releases:

- [AutoSubHub Android repository](https://github.com/ccvvv/AutoSubHub-Android)
- [Android Releases](https://github.com/ccvvv/AutoSubHub-Android/releases)

## AI-Assisted Development

AI tools are used to assist with development, code analysis, troubleshooting, documentation, and maintenance.

They help improve development efficiency, support technical analysis, and explore implementation improvements. Architecture decisions, technical choices, review of code changes, and real-world validation remain the responsibility of the project maintainer.

## Security notice

This repository and its published subscriptions are public. Anyone with a subscription link may be able to read the server addresses and credentials contained in it, and may use or redistribute that information. Do not place personal, paid, or otherwise sensitive credentials in public subscription sources unless you explicitly accept that exposure. Public content may be copied or cached; deleting the original file cannot guarantee that every copy disappears.

## Project status

This is an actively maintained personal project. Subscription contents change as source data is updated, phone-test receipts are processed, and publishing workflows run. Test results reflect the device and network conditions at the time of testing; they do not guarantee long-term node availability.

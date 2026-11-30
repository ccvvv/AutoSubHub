# AutoSubHub subscription source registry

This branch stores subscription-source configuration only. It is separate from application code and from published node/receipt data.

## Data safety

- This repository is public. Every URL committed here is publicly readable.
- Only add public source URLs. Never add personal/private subscription URLs, passwords, access tokens, API keys, or URLs containing credentials.
- The Android app must show a clear public-visibility warning and require confirmation before publishing a source URL.
- Private sources must not be written to this branch; a future private storage design is required for them.
- This branch must not contain node snapshots, node credentials, phone receipts, SSH private keys, or app secrets.

## Format

`sources.json` is the canonical source list. The `id` is stable and must not be reused after deletion. Add/delete operations must use optimistic concurrency (read current branch head/blob SHA, then update only if unchanged) and verify the resulting remote content after write.

No AutoSubHub workflow consumes this branch yet. Integration will be a separate, tested change on the code branch.

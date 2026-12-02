# AutoSubHub subscription source registry

This branch is the single source of truth for subscription-source configuration. It is separate from application code and from published node/receipt data.

## How it is consumed

- The `main` branch reads `sources.json` from this branch through the candidate-building workflow.
- The `main` branch does not write back to this branch and does not provide source-management mutations.
- All source changes (add, remove, enable, disable, rename, URL change, and ordering) must be committed to this branch only.
- Runtime reading and validation are implemented on `main`; the reader-side schema is maintained there to describe the actual configuration contract.

## Format and stable IDs

`sources.json` is the canonical source list. Its current format is `schema_version: 1`; each source uses `id`, `name`, `url`, and `enabled`.

- Keep existing IDs unchanged. The current registry uses `source-001` through `source-033`.
- Assign new IDs sequentially, starting at the next unused number (currently `source-034`).
- Never reuse an ID after its source is deleted.
- Renaming a source, changing its URL, enabling/disabling it, or reordering it must not change its ID.
- Date URL placeholders `{Ymd}`, `{Y}`, and `{mm}` are supported by the reader.

## Safe updates

Before changing this branch, read the current branch head and the target file's blob SHA. Update only if the expected head/blob SHA is still current (optimistic concurrency), then read the remote file again and verify the committed content. Do not force-push or overwrite concurrent changes.

## Data safety

- This repository is public. Every URL committed here is publicly readable.
- Only add public source URLs. Never add personal/private subscription URLs, passwords, access tokens, API keys, or URLs containing credentials.
- The Android app must show a clear public-visibility warning and require confirmation before publishing a source URL.
- Private sources must not be written to this branch; a future private storage design is required for them.
- This branch must not contain node snapshots, node credentials, phone receipts, SSH private keys, or app secrets.

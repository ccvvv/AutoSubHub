# Candidate pool lifecycle

The persistent phone-test pool contains only nodes that have passed phone probing and genuinely new node fingerprints discovered from changed subscription snapshots.

- A phone-passed node remains in the pool for the next refresh/probe cycle.
- A newly discovered fingerprint from a changed source snapshot enters the pool as pending.
- An existing pending fingerprint is not re-imported merely because it remains in an unchanged (HTTP 304 or identical HTTP 200) source snapshot.
- A failed fingerprint is excluded. A changed proxy configuration has a new fingerprint and may be discovered as a new candidate.
- Download failures, parse failures, and unchanged snapshots must not erase previously passed nodes.

The phone receipt finalizer is responsible for changing pending nodes to passed or failed based on the phone's actual probe result.

<!-- one-time full refresh trigger -->

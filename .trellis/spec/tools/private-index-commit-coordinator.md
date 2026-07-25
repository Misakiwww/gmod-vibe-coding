# Private Index / Commit Coordinator

## Scope

`tools/trellis_workspace/commit_coordinator.py` serializes commit requests while preserving parallel worktree changes and the caller's default Git index.

## Contracts

- Every request has a validated, immutable request ID and payload hash. Replaying the same payload is idempotent; reusing an ID with different content fails closed.
- Requested paths must be normalized repository-relative paths, owned by the submitting Task, and backed by valid session, lease, and checkpoint evidence.
- Staging happens only through a temporary `GIT_INDEX_FILE` initialized from the latest target ref. The default index, stash, non-target files, and unrelated dirty state remain unchanged.
- Branch refs pass `git check-ref-format --normalize` and remain under the allowed branch namespace.
- Ref publication uses compare-and-swap. A failed CAS rebuilds from the new head up to the retry limit and never overwrites a concurrent winner.
- A canonical receipt records request, tree, commit, ref transition, evidence hashes, and one persisted creation timestamp. Receipt files and database rows verify to the same content hash.
- If the ref moved but receipt persistence was interrupted, an identical receipt may be rebuilt once. Ref/receipt disagreement or tampering enters `recovery_required` without another ref update.

## Verification

```powershell
python -m pytest tools/trellis_workspace/tests/test_commit_coordinator.py
python -m pytest tools/trellis_workspace/tests/test_daemon.py tools/trellis_workspace/tests/test_db.py tools/trellis_workspace/tests/test_session.py tools/trellis_workspace/tests/test_lease.py tools/trellis_workspace/tests/test_checkpoint.py tools/trellis_workspace/tests/test_commit_coordinator.py
python -m py_compile tools/trellis_workspace/private_index.py tools/trellis_workspace/commit_coordinator.py tools/trellis_workspace/receipt.py
```


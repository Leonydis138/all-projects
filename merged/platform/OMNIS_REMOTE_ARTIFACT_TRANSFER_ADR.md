# OMNIS Remote Artifact Transfer — Architecture Decision Record

**Status:** Proposed; implementation and operational acceptance pending  
**Scope:** Isolated validation worker artifact handoff  
**Tracking:** [Issue #263](https://github.com/Leonydis138/all-projects/issues/263)

## Context

The current validation path stages a repository snapshot and patch in a private filesystem store, prepares a signed dispatch in the ledger, and publishes the queue message. The worker consumer currently constructs `FilesystemValidationArtifactStore` directly. The repository also contains a bounded HTTPS artifact transport contract and a worker-authenticated artifact service, but these components are not wired into scheduler dispatch or the consumer runtime.

The existing artifact service authorizes a **worker** against an active attempt. The scheduler cannot safely use that worker credential: doing so would let the scheduler impersonate the assigned worker and would blur the trust boundary between dispatch and execution.

## Decision

Implement remote transfer as two distinct, fail-closed trust paths. Preserve shared-filesystem mode as the default until the remote path passes isolated end-to-end acceptance.

### 1. Scheduler upload authorization is a separate principal

Add a scheduler-upload credential contract; do not broaden or reuse the worker claim/result/artifact credential.

The signed upload credential must contain exactly:
- schema and purpose identifiers dedicated to scheduler artifact upload;
- scheduler principal/key identity;
- canonical `attempt_id`;
- assigned `worker_id`;
- a unique token identifier;
- timezone-aware issue and expiry timestamps, with a maximum lifetime of 300 seconds;
- audience `omnis-validation-artifact-upload`.

The artifact ingress verifies this token against a separately provisioned scheduler-upload public-key registry. Its ledger authorizer must confirm that the attempt is in `prepared` state, the scheduler principal is authorized for that tenant/attempt, and the token's worker identity equals the worker assigned in the prepared dispatch. A worker credential must never authorize scheduler upload, and a scheduler credential must never authorize worker download.

The existing worker-facing GET path remains protected by the worker-only `omnis-validation-artifact-transfer` audience and the active-attempt worker authorizer.

### 2. Dispatch is a gated two-phase operation

The required order is:

1. Stage and validate the immutable snapshot and patch locally.
2. Create the unique attempt ID and signed manifest.
3. Persist the attempt in `prepared` state; do not publish it.
4. Issue a short-lived scheduler-upload credential scoped to that attempt and assigned worker.
5. Upload `snapshot.tar` and `patch.diff` as immutable, attempt-scoped objects.
6. Validate both server receipts: exact attempt ID, allowlisted object name, SHA-256, and byte length.
7. Record the verified artifact receipt metadata durably against the prepared attempt.
8. Publish the prepared dispatch only after both objects and receipt records are verified.
9. If any step before publication fails, do not publish. Keep the attempt non-runnable and reconcile or abandon it through an explicit idempotent operator path.

The scheduler must not automatically retry an ambiguous upload by overwriting an object. Existing immutable-object semantics are retained. A retry/reconciliation operation must first inspect the exact attempt/object receipt and either prove it matches the expected digest or abandon that attempt and create a fresh one.

### 3. Archive integrity uses receipt plus signed semantic tree digest

The signed manifest currently binds `source_tree_sha256` and `patch_sha256`, not the serialized tar bytes. Do **not** treat a TLS receipt as a replacement for the signed tree digest.

For the initial remote protocol:
- the scheduler computes SHA-256 over the exact archive bytes and requires the HTTPS service receipt to match it;
- the worker downloads the archive over verified HTTPS and validates the returned receipt, object identity, size, and byte digest;
- the worker extracts only regular files and directories into a fresh private workspace;
- extraction rejects absolute paths, parent traversal, links (symbolic and hard), devices, FIFOs, sparse/special entries, duplicate normalized paths, unsafe permission bits, excessive entry count, and excessive expanded bytes;
- after extraction, the worker computes the existing canonical snapshot digest and requires exact equality with the signed manifest's `source_tree_sha256`;
- the patch bytes are independently checked against signed `patch_sha256`.

This preserves the signed semantic identity of the source tree without making the signed protocol depend on tar implementation details. The archive digest is a transport receipt value; the signed tree digest remains the authority for the extracted source content. If future evidence requires archive-byte provenance independent of the trusted HTTPS service, introduce a versioned manifest extension rather than silently changing the current manifest field set.

### 4. Consumer runtime remains opt-in

Add a remote artifact store adapter implementing the consumer's existing `get(attempt_id)` / `delete(attempt_id)` contract. It must:
- use HTTPS only, reject redirects, enforce bounded reads, and avoid logging bearer tokens;
- obtain a fresh worker artifact-transfer credential per attempt;
- download only the two allowlisted objects for the claimed attempt;
- validate receipt identity and digests before extraction or use;
- expose the same artifact shape expected by `ValidationQueueConsumer`;
- delete local temporary material on success, failure, cancellation, and process shutdown;
- fail closed if any required setting, key, URL, receipt, or digest is invalid.

Keep `FilesystemValidationArtifactStore` as the default. Remote mode requires an explicit feature flag and a complete, validated configuration. Do not enable production worker execution as part of this change.

## Required tests

### Credential and authorization
- Scheduler upload token valid only for the prepared attempt, exact worker assignment, intended tenant/principal, audience, and lifetime.
- Worker claim/result/download credentials cannot authorize scheduler upload.
- Scheduler upload credentials cannot authorize worker download or result submission.
- Expired, future-dated, malformed, replayed, wrong-attempt, wrong-worker, and wrong-audience tokens fail closed.
- Ledger/authorizer outage returns unavailable and never permits transfer.

### Transfer and dispatch ordering
- Valid upload receipts permit publication only after both objects are present and verified.
- Missing, mismatched, duplicate, oversized, or malformed receipts prevent publication.
- Upload failure, timeout, and ambiguous response never cause a publish or overwrite.
- Prepared attempts with partial artifacts remain non-runnable and are safely reconcilable.
- Duplicate delivery and repeated cleanup remain idempotent.

### Worker extraction and verification
- Valid archive extracts and reproduces the signed tree digest.
- Reject traversal, absolute paths, symlinks, hard links, devices, FIFOs, duplicate paths, sparse entries, unsafe modes, and malformed archives.
- Enforce entry-count, expanded-byte, archive-byte, and patch-byte limits.
- Tree or patch digest mismatch prevents the validation runner from starting.
- Temporary workspaces are removed on every terminal path.

### Runtime and compatibility
- Remote mode disabled by default.
- Incomplete remote configuration prevents startup when remote mode is explicitly enabled.
- Filesystem mode behavior and existing consumer tests remain unchanged.
- No production credentials or database-owner role are available to the worker.

## Rollout and acceptance gates

1. Land the credential/authorizer and transfer protocol behind tests, with no production wiring.
2. Land the prepare-upload-receipt-publish orchestration and failure/reconciliation tests.
3. Land safe archive creation/extraction and the opt-in remote consumer adapter.
4. Run focused unit/integration tests and security tests in CI.
5. Run the isolated CircleCI VM acceptance flow and independently inspect its artifacts.
6. Verify network denial, identity policy, teardown, PostgreSQL 16 E2E, lease/cancellation behavior, signed result binding, and audit/evidence atomicity.
7. Keep production execution disabled until all Issue #263 acceptance evidence is reviewed and explicitly approved.

## Non-goals

- No automatic PR merge.
- No automatic production enablement.
- No new paid infrastructure or provider commitment.
- No scheduler impersonation of a worker.
- No weakening of the existing manifest, worker identity, or artifact authorization checks.

# OMNIS CircleCI attempt authorization

PostgresCircleCIAttemptAuthorizer is the credential-exchange authorization callback for the CircleCI pipeline dispatch ledger.

## Trust boundary

- Construct the authorizer only in the trusted credential-exchange service.
- Supply tenant and principal UUIDs from authenticated server-side context. Never accept them from the request body, CircleCI environment variables, or OIDC claims.
- The authorizer reads the exact tenant/attempt dispatch row through the forced-RLS ledger adapter.
- Only state=triggered is eligible. prepared, triggering, rejected, and uncertain fail closed.
- The OIDC project UUID must equal the persisted dispatch project UUID.
- The configured trusted worker identity must equal the `worker_id` on the referenced tenant validation dispatch; the CircleCI ledger reader obtains that assignment through the existing parent-attempt foreign key.
- The persisted pipeline UUID, not a token claim, is passed to the read-only CircleCI lineage verifier. The verifier proves workflow and job membership and checks the persisted project slug.
- CircleCI API JSON responses are bounded and reject duplicate object keys at every nesting level, avoiding ambiguous last-key-wins parsing of external evidence.
- The JSON reader also rejects non-standard `NaN`, `Infinity`, and `-Infinity` constants instead of accepting Python's permissive decoder extensions.
- Exponent-form JSON numbers that overflow Python's finite float range (for example, `1e999`) are rejected; finite exponent values remain supported.
- Configure one exact expected CircleCI worker job name in trusted service configuration; never derive it from the request or OIDC token. Credential exchange additionally requires the matching CircleCI API job record to report `status=running`, preventing another job in the same workflow or a completed job from reusing the exchange callback.
- Only after all checks succeed does the callback return the configured trusted worker identity.

## Remaining integration

This callback is deliberately not wired into an HTTP route, token issuer, scheduler runtime, or production environment. The service still needs an authenticated tenant-context resolver, trusted JWKS retrieval/cache, a short-lived credential issuer, and explicit runtime configuration. Keep the CircleCI trigger and scheduler disabled until those components and live PostgreSQL/RLS acceptance are independently verified.

Contract tests use fake ledger/API implementations; they do not constitute live CircleCI or database acceptance.

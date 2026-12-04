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

## HTTPS credential-exchange route

`omnis.circleci_credential_exchange.create_circleci_credential_exchange_router` now exposes `POST /internal/validation/circleci/credential` as an opt-in, dependency-injected FastAPI router. It accepts only a canonical `attempt_id` and a CircleCI OIDC bearer token. The route rejects non-HTTPS requests, duplicate JSON keys, oversized bodies/tokens, extra tenant/worker/pipeline selectors, and malformed authenticated scope. It obtains tenant/principal exclusively from the injected server-side scope resolver, verifies the OIDC signature before resolving tenant context, invokes the tenant-scoped `PostgresCircleCIAttemptAuthorizer`, and issues a 120-second (configurable, maximum 300 seconds) credential using the existing worker-credential protocol and its dispatch-claim audience.

The host must provide a trusted mTLS/transport identity resolver, a `CircleCIOIDCVerifier` configured for V3 with exact checkout/config provenance and a trusted JWKS provider, an authorizer factory that constructs the PostgreSQL ledger using the resolved tenant/principal, and a worker Ed25519 private key whose public key and worker mapping are independently provisioned at the claim service. The route deliberately has no environment-variable auto-wiring and is not mounted by the ordinary API application.

## Remaining integration and acceptance

The CircleCI trigger is still not invoked by the scheduler runtime. The new route factory is not mounted in production, and no trusted JWKS cache, authenticated tenant-context resolver, worker signing-key provisioning, HTTP ingress, or live PostgreSQL/RLS acceptance has been configured. Contract tests use fake ledger/API/verifier implementations; they do not constitute live CircleCI or database acceptance. Keep the CircleCI trigger and scheduler disabled until these pieces are provisioned and independently verified.

# OMNIS Command security notes

## Tenant credential endpoint binding

A tenant API credential is valid only for the OMNIS API endpoint against which the operator authenticated it.

The browser client therefore:
- Records the configured API base URL when tenant authentication begins.
- Refuses tenant-authenticated requests if the configured base URL no longer matches that session binding.
- Clears the tenant token, tenant UUID, permissions, identity snapshot, and tenant-scoped UI state before switching to a different API endpoint through Connection settings.
- Clears the endpoint binding on disconnect or failed authentication.
- Invalidates in-flight tenant requests when a session is disconnected or replaced, so late responses cannot repopulate tenant-scoped UI state.
- Keeps credentials in page memory only; it does not persist them in local or session storage.

This is a client-side containment control, not a substitute for server-side tenant authentication, authorization, TLS, or credential revocation. The API must continue to derive and verify tenant access from the authenticated principal and must not trust the client-supplied tenant header as authorization.

## Manual regression checks

1. Connect to endpoint A with a valid tenant credential. Confirm identity and permissions load.
2. Change the API base URL to endpoint B and select **Test and connect**. Confirm the tenant session is cleared before any tenant-scoped request can be made.
3. Attempt to refresh proposals, inspect evidence, or run governance without reconnecting. Confirm the controls remain disabled.
4. Reconnect using credentials issued for endpoint B. Confirm requests target B and the tenant UI becomes available only after identity authentication succeeds.
5. Disconnect. Confirm the token, tenant ID, permissions, identity, proposal list, and tenant data displays are cleared.
6. Reload the page. Confirm no API or tenant credential is restored from browser storage.

## Production boundary

OMNIS Command is an operator interface. It does not execute submitted repository code, run validation workers, apply patches, or write to protected branches. Proposal approval is an auditable governance decision, not permission to bypass the isolated validation and repository-write controls described in the root roadmap.

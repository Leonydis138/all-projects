# OMNIS Command

OMNIS Command is a responsive operator application for the unified ALL-PROJECTS platform.

## Run

Start the OMNIS API using the instructions in [the platform README](../../../merged/platform/README.md), then open:

`/sites/omnis-command/`

For local development, serve the repository through OMNIS at `http://127.0.0.1:8080`. The app defaults to the current origin when served over HTTP(S), or to that local endpoint when opened directly.

## Capabilities

- Live API health and configured inference-provider metadata.
- Searchable project catalog from `GET /v1/catalog`.
- Tenant identity and permission discovery through `GET /v1/identity/me`.
- Tenant-scoped engineering proposal creation, listing and human approval/rejection.
- Tenant-scoped static code intelligence for Python, JavaScript/TypeScript, Java, Go, Rust, C/C++, C#, Ruby, PHP, SQL and shell source, with bounded UTF-8 input, deterministic findings, source digests and append-only history. Submitted source is not executed, modified or retained in the ledger.
- Tenant evidence and audit listing and chain verification.
- Tenant governance evaluation through COVENANT.
- Tenant usage and administrative overview where the principal has permission.

## Security model

- Legacy API token and tenant credentials remain in page memory only; they are not written to browser storage.
- Tenant requests send both `Authorization: Bearer` and `X-OMNIS-Tenant`, omit cookies, reject redirects, and require HTTPS for remote credentials (localhost is allowed for development).
- The interface uses server-returned identity permissions to enable actions. The API remains the authority and independently enforces authentication, authorization, tenant isolation, audit and policy checks.
- User-controlled content is rendered with DOM text APIs, not interpolated into HTML.
- Proposal approval records a human decision. It does not execute code, dispatch a worker, or write to a repository.
- Code analysis requires both the engineering-proposal and governance permissions for submission; history requires engineering-read permission. The backend independently enforces these checks and COVENANT policy.
- Analysis records retain source digests, bounded metadata and findings only; the original submitted source is not persisted.
- Unavailable endpoints are reported as unavailable; no sample jobs, fake telemetry, or simulated health are presented.

## Current production boundary

The application is an operator client, not a worker runtime. Durable queue consumption, remote worker transport, isolated-host validation, evidence collection from real execution, and exact-patch approval before repository writes remain separate deployment and acceptance gates.

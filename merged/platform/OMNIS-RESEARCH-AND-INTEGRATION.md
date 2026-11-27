# OMNIS: Evidence-first integration roadmap

## Objective

OMNIS is the integration layer for the source projects in this repository. The monorepo is the source archive; platform services expose selected capabilities through explicit contracts. A project is not considered integrated merely because it appears in the catalogue.

## Non-negotiable data policy

- Production endpoints must consume caller-supplied or independently retrieved real data.
- No fabricated business records, synthetic research findings, placeholder credentials, or mock integrations may be presented as production results.
- Test fixtures must be isolated from production storage and visibly identified as test-only.
- Missing external credentials or unavailable source systems produce an explicit unavailable/error state. They must never silently fall back to invented data.
- Every research claim must identify its source material, method, assumptions, code revision, environment, and reproducibility instructions.
- A hash proves byte integrity relative to a recorded digest; it does not prove who created the bytes or whether a claim is true.

## Integration boundaries

1. **COVENANT**: policy evaluation and action authorization. Gateway-generated evidence must not be represented as independent source verification.
2. **AEON / autonomous agents**: reasoning and decision services. Agent output is a proposal until validated by policy and evidence.
3. **Quantum Flow / Neural Sovereign / OmniGPT**: user-facing intelligence experiences; integrate behind versioned API contracts rather than merging their UI runtimes blindly.
4. **Project Genesis / CodeEvolve / Codegenie**: controlled research and software-engineering workers. Code execution requires isolated workspaces, resource limits, provenance, and review.
5. **GCD-PvsNP / circuit lower bounds / UUMA**: research workspaces. Hypotheses, proof attempts, computational experiments, and peer-reviewed results must be separate states.
6. **Vantage-ARS / Site Mirror / commerce and static sites**: business and web capabilities remain independently deployable services with explicit data ownership.
7. **Synapse OS and mobile clients**: clients consume authenticated APIs; secrets never ship in mobile binaries.

## Evidence and audit milestones delivered

- Append-only evidence records retain source URI, SHA-256 content digest, timezone-aware acquisition timestamp, acquisition method, declared licence, and submitter. SQLite remains the local default; PostgreSQL is selected explicitly through `OMNIS_DATABASE_URL`.
- PostgreSQL evidence writes and their audit events commit in one transaction. PostgreSQL audit and evidence ledgers are hash chained, append-only, and explicitly verifiable.
- Every `/v1/` request except the read-only `GET /v1/audit` endpoint now receives a request-start audit event before route dispatch and a completion event with the response status. A failed start write blocks route execution; a failed completion write marks the response `X-OMNIS-Audit-Status: incomplete`.
- Request lifecycle events record method, path, and status only; they do not copy request bodies, query strings, or bearer tokens into the audit trail.
- Hash integrity verifies retained records; it does not prove source authenticity or actor identity, and cannot detect deletion of a final suffix without an independently retained checkpoint.

The evidence verification endpoint checks ledger integrity only. Source authenticity remains explicitly unverified unless an independently trusted publisher identity/signature is validated.

- The controlled HTTPS acquisition connector is available at `POST /v1/source/fetch`. It requires exact-host allowlisting, public-IP DNS validation with the selected address pinned to the TLS socket, verified TLS, no redirects, no URL query/fragment or credentials, an 8-second timeout, and a 2 MiB response limit.
- Each acquired record includes an Ed25519-signed canonical observation of the fetch and content digest. The attestation is itself included in the SQLite/PostgreSQL evidence hash chain and is cryptographically checked before append.
- The connector stores the digest and attestation, not the fetched body. Its signature identifies an OMNIS fetch observation only; it is not a publisher signature and does not validate source claims or caller-declared licensing. The evidence status remains `unverified` / `not_established`.
- The signing public key is exposed at `GET /v1/source/attestation-key`; clients must pin its fingerprint out-of-band. The private key is configured only through the deployment secret store.

## CodeEvolve / OMNIS code-intelligence integration

The original CodeEvolve application remains in `apps/web/codeevolve-ai` as a
source project. Its legacy Express/Neon interface is not the OMNIS trust
boundary and must not be treated as production-integrated merely because the
application exists in the monorepo.

The first OMNIS integration slice is exposed through the tenant API:

- `POST /v1/tenant/code-analysis` accepts bounded source text and returns
  deterministic static findings. `GET /v1/tenant/code-analysis` lists the
  authenticated tenant's prior records.
- Python analysis uses the standard-library AST for syntax and selected
  dangerous-call checks. JavaScript/TypeScript analysis uses narrowly scoped
  static signatures. Findings are advisory signals, not proof of exploitability
  or a complete security audit.
- Analysis never imports or executes submitted code, never rewrites it, and
  emits no synthetic performance/readability/security scores.
- Migration 028 stores only source SHA-256, filename, language, findings, and
  actor/timestamp metadata in an append-only table with forced tenant RLS.
  Submitted source text is not retained.
- The write path is tenant-authenticated, permission-gated, COVENANT-governed,
  and transactionally audited. Missing PostgreSQL configuration fails closed.
- This slice does not yet provide parser-complete language coverage, semantic
  optimization, benchmark execution, research-paper ingestion, or model-based
  analysis. Those capabilities require separate versioned workers and evidence
  contracts; model output remains a proposal, never an automatic patch.

The legacy CodeEvolve application currently contains demonstration behavior
including regex source rewrites, random scores, and mock AI/research fallbacks.
Those paths must be removed or isolated as explicitly labelled test fixtures
before the legacy UI is connected to production OMNIS APIs.

## TITAN Ω workspace integration

The standalone TITAN Ω browser workspace is maintained at
`apps/web/titan-omega` and served by the OMNIS static gateway at
`/sites/titan-omega/`. Its root project metadata is merged into the live
`/v1/catalog` response so projects added after the immutable
`merged/sources` inventory snapshot remain discoverable without inventing
inventory metrics.

TITAN Ω remains a local-first browser application. Its persisted workspace is
in browser localStorage; it is not yet connected to tenant identity, durable
cloud workspace storage, or cross-device sync. The upstream private-workspace
design is a reference for future work, not a deployed capability.

The integrated Code Editor does not execute entered source in the page origin.
The upstream same-origin `new Function` runner was disabled because it could
access the TITAN browser storage. The virtual terminal is not a host shell.
Local AI/weather/presence/system-monitor demo values remain simulations.

See `docs/TITAN-OMEGA-INTEGRATION.md` for provenance, architecture, security,
and future sync acceptance criteria.

## Research quality gate

A research result is publishable only when the repository records:
- a falsifiable question and pre-registered method where appropriate;
- raw inputs and their provenance/licensing;
- exact code commit, dependency lock and execution environment;
- deterministic seeds where randomness is methodologically required;
- complete outputs, failed runs and uncertainty estimates;
- independent reproduction and adversarial review.

No claim of a P-vs-NP resolution, new complexity lower bound, or Nobel-level discovery is made by this platform without a valid mathematical proof and independent expert verification.

## Next integration stages

- Add publisher-side signature and identity verification (for example, trusted document signatures or signed release metadata); keep it distinct from the platform's fetch-observation signature.
- Add a durable trust registry for pinned source-signing keys, key revocation, and rotation history.
- Add PostgreSQL-backed identity, tenancy, permissions, and event processing.
- Split long-running research and agent workloads into isolated workers.
- Integrate each source project only after its own build, tests, licence, secrets, and runtime contract are audited.
- Establish end-to-end tests against real configured services; absent credentials must fail closed.

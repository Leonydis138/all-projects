# OMNIS production deployment

This deployment runs the FastAPI API and Caddy for automatic HTTPS. PostgreSQL remains in Neon, and model inference is provided by OpenRouter over HTTPS. No local inference service or model weights are deployed.

## Prerequisites

- A Linux host with Docker Engine and Docker Compose v2.24+.
- A DNS A/AAAA record for the API hostname pointing to the host.
- Inbound TCP 80/443 (and optionally UDP 443) permitted by the host firewall.
- Neon migrations 001–042 applied, including migration 040's five service LOGIN identities and migration 041's sixth, narrowly scoped dispatch-claim LOGIN identity. The generic dispatch-claim identity has only forced-RLS lookup reads, dispatch SELECT, `state`/`started_at` updates, and one-time credential consumption; it cannot update `completed_at` or delete rows. Passwords for scheduler, queue consumer, collector, artifact service, CircleCI credential exchange, CircleCI worker claim, and generic dispatch claim must be provisioned out-of-band and stored only in their respective service secret stores; do not put worker or scheduler DSNs in the general API service.
- The dedicated non-owner `omnis_app` database role and exact least-privilege grants from [migrations/README.md](./migrations/README.md).

## Isolated validation service processes

The general API must run only `uvicorn omnis.api:app --host 0.0.0.0 --port $PORT`. It must not receive worker, scheduler, collector, artifact-service, or CircleCI exchange DSNs or signing keys.

Deploy internal worker endpoints as separate Render web services (or equivalent isolated processes), each with root directory `merged/platform` and only its own service credentials:

| Service | ASGI target |
|---|---|
| CircleCI OIDC credential exchange | `omnis.circleci_credential_exchange_app:app` |
| CircleCI attempt-only worker claim | `omnis.circleci_worker_claim_app:app` |
| Generic validation worker claim | `omnis.validation_worker_claim_app:app` |
| Signed validation result collector | `omnis.validation_worker_result_app:app` |
| Private validation artifact transfer | `omnis.validation_artifact_app:app` |

Use `uvicorn <target> --host 0.0.0.0 --port $PORT --proxy-headers --forwarded-allow-ips=*` as the start command for each Render web service. Render terminates TLS at its edge and forwards HTTP to the process; Uvicorn must trust the forwarded scheme for the routes' HTTPS checks. The wildcard is only appropriate when the service is reachable exclusively through Render's edge proxy; for self-hosted deployments, replace it with the exact trusted proxy CIDRs and never trust arbitrary forwarded headers. Each app returns HTTP 503 from `/health` until its own complete, explicitly enabled configuration is present; partial configurations fail closed. Do not enable any service until its dedicated LOGIN password, signing keyrings, HTTPS termination, private artifact volume, and service-to-service allowlist are configured and tested. Keep the scheduler and queue consumer as separate non-HTTP processes. These services are intentionally not provisioned by this repository guide; confirm the Render plan and cost before creating additional services.

- A trusted secret manager or protected host-side environment file.
- Enough disk space for the API container, logs, and Caddy state.

## CircleCI one-attempt worker

The repository now defines the API-triggered `omnis-validation-attempt` machine job and `omnis.circleci_validation_worker_runtime`. The pipeline runs only when the scheduler sends the attempt parameters, sets `run_omnis_circleci_attempt=true`, and includes the explicit `I_CONFIRMED_CIRCLECI_FREE_CREDITS` acknowledgement. The isolated worker uses CircleCI's `CIRCLE_OIDC_TOKEN_V3`, exchanges it for a 120-second attempt-bound claim credential, claims one persisted attempt, downloads the signed snapshot and patch, executes the fixed digest-pinned Docker policy, and submits the signed result. It has no database DSN.

Before enabling the scheduler's CircleCI mode, create the CircleCI context `omnis-validation-worker` and provision these values there (never in Render's general API service):

- `OMNIS_CIRCLECI_WORKER_ENABLED=true`
- `OMNIS_CIRCLECI_WORKER_CREDENTIAL_EXCHANGE_URL=https://<exchange-service>/v1/internal/validation/circleci/credential`
- `OMNIS_CIRCLECI_WORKER_EXCHANGE_TRANSPORT_SECRET` (32–512 random characters; must match the credential-exchange service)
- `OMNIS_CIRCLECI_WORKER_CLAIM_URL=https://<claim-service>/v1/internal/validation/circleci/dispatch/claim`
- `OMNIS_CIRCLECI_WORKER_RESULT_URL=https://<result-service>/v1/internal/validation/results`
- `OMNIS_CIRCLECI_WORKER_ARTIFACT_BASE_URL=https://<artifact-service>/v1`
- `OMNIS_CIRCLECI_WORKER_ARTIFACT_ROOT=/tmp/omnis-circleci-worker-artifacts`
- `OMNIS_CIRCLECI_WORKER_ID` and `OMNIS_CIRCLECI_WORKER_JOB_NAME=omnis-validation-attempt`
- `OMNIS_CIRCLECI_WORKER_RESULT_CREDENTIAL_PRIVATE_KEY_B64`
- `OMNIS_CIRCLECI_WORKER_ARTIFACT_CREDENTIAL_PRIVATE_KEY_B64`
- `OMNIS_CIRCLECI_WORKER_RESULT_SIGNING_PRIVATE_KEY_B64`
- `OMNIS_CIRCLECI_WORKER_SCHEDULER_PUBLIC_KEYS_JSON`
- `OMNIS_CIRCLECI_WORKER_RESULT_WORKER_IDS_JSON`
- `OMNIS_CIRCLECI_WORKER_PROFILES_JSON`

The scheduler process separately requires `OMNIS_VALIDATION_SCHEDULER_CIRCLECI_MACHINE_COST_ACK=I_CONFIRMED_CIRCLECI_FREE_CREDITS` before it can enable CircleCI dispatch. The credential-exchange service must use `OMNIS_CIRCLECI_CREDENTIAL_EXCHANGE_DATABASE_URL` with the function-only `omnis_validation_circleci_exchange_login` identity (no direct tenant-table privileges), and also requires `OMNIS_CIRCLECI_PIPELINE_DEFINITION_ID`, which must exactly match the scheduler's `OMNIS_VALIDATION_SCHEDULER_CIRCLECI_PIPELINE_DEFINITION_ID`; it does not accept tenant or principal IDs from environment variables. Migration 042 stores the scheduler principal immutably on each dispatch and resolves the active tenant/principal from the verified attempt, pinned project, pipeline definition, and worker identity. Apply migration 042 before enabling the exchange route. All tenants using this resolver must use the same server-pinned CircleCI organization/project; do not accept project IDs or tenant selectors from the job request. This is a deliberate cost gate; do not set it until the CircleCI machine-executor credit use is approved. The worker context and the exchange/claim/result/artifact services are not yet provisioned, so this job is implemented but not yet live or end-to-end accepted.

### Optional Docker Compose validation-service overlay

For a self-hosted OCI or other Docker host, the repository now includes an
opt-in overlay that deploys the six isolated ASGI endpoints separately from
the general API. It uses per-service optional environment files under
`.env.validation/`, a dedicated Docker network shared only with Caddy, and
path-specific reverse-proxy routes. The general `omnis` container continues
to receive only `.env.production`; worker DSNs and signing keys are not
passed to it.

Create each required `.env.validation/<service>.env` file from the secret
manager as described in [`.env.validation/README.md`](.env.validation/README.md).
Then validate and start the profile:

```bash
docker compose --env-file .env.production \
  -f docker-compose.production.yml \
  -f docker-compose.validation.yml \
  --profile validation-services config --quiet

docker compose --env-file .env.production \
  -f docker-compose.production.yml \
  -f docker-compose.validation.yml \
  --profile validation-services up -d --build

docker compose --env-file .env.production \
  -f docker-compose.production.yml \
  -f docker-compose.validation.yml \
  --profile validation-services exec caddy \
  caddy validate --config /etc/caddy/Caddyfile
```

The overlay uses Docker Compose v2.24+ for optional per-service `env_file`
entries. Its default edge subnet is `172.31.240.0/24` with Caddy at
`172.31.240.2`; change both `OMNIS_EDGE_SUBNET` and
`OMNIS_CADDY_EDGE_IP` together if that range conflicts with the host network.
The six endpoints remain unhealthy (HTTP 503) until their individual
configuration is complete. Caddy trusts forwarded HTTPS headers only from its
fixed edge-network address.

The overlay also includes an operator-only, one-shot scheduler CLI service
under the separate `validation-scheduler` profile. Run its `check` subcommand
to validate the isolated scheduler configuration without dispatching. Its
`dispatch` subcommand requires `--confirm-dispatch`; CircleCI machine mode
additionally requires `--confirm-circleci-free-credits` after independently
verifying free-credit eligibility and balance. PostgreSQL queue mode requires
`--confirm-queue-consumer-available` after a separate queue consumer is
provisioned and healthy.

A separate `docker-compose.worker.yml` and
`Dockerfile.validation-consumer` are provided for a dedicated disposable
worker VM. The consumer runs as UID 10001, receives the host Docker socket via
a supplementary socket group, and processes at most one queue delivery. The
worker VM bootstrap script installs Docker Engine/Compose and mounts a private
no-exec tmpfs workspace at the same absolute path visible to both the consumer
container and host Docker daemon. This is necessary because Docker bind-mount
sources are resolved on the host, not inside the consumer container.

**Never run the worker Compose file on the general API host or a machine with
unrelated workloads.** Docker socket access is effectively host-root access.
Untrusted code runs only in child containers with no network, no Docker socket,
a read-only root filesystem, dropped capabilities, and bounded resources. The
VM must be dedicated and destroyed after the one-attempt process exits.

The worker Compose file and bootstrap script do not provision or destroy OCI
instances. A provider adapter with guaranteed teardown, credential injection,
and evidence collection is still required. These files do not constitute
end-to-end worker acceptance. Keep the profiles disabled until all service
credentials, HTTPS termination, artifact storage, and the scheduler/worker
execution path have been independently reviewed.

## Configure

```bash
cd merged/platform
cp .env.production.example .env.production
chmod 600 .env.production
```

Edit `.env.production` on the host. Set:

- `OMNIS_DOMAIN`: DNS hostname that resolves to this server.
- `ACME_EMAIL`: certificate renewal contact.
- `OMNIS_DATABASE_URL`: Neon DSN for `omnis_app`, with TLS verification. Never use the owner/provisioning DSN.
- `OMNIS_API_KEY_PEPPER`: random secret of at least 32 characters; it must match the pepper used when owner credentials are issued.
- `OMNIS_API_TOKEN`: independent high-entropy token for legacy non-tenant routes. Do not reuse the tenant bearer credential.

Use a secret manager to inject values where available. Do not commit `.env.production`, paste secrets into chat, or place credentials in shell command arguments.

## Issue the initial owner credential

Do this only after the API pepper is configured in the production secret manager and the database is reachable. The issuer needs a separate owner/provisioning DSN; that DSN must never be added to the API container or `.env.production`.

Run the issuer from a trusted administrative shell with `OMNIS_PROVISIONING_DATABASE_URL` supplied by the secret manager and `OMNIS_API_KEY_PEPPER` set to the exact same value used by the API:

```bash
cd merged/platform
python -m omnis.issue_owner_credential \
  --tenant-id '<tenant-uuid>' \
  --email '<owner-email>' \
  --label 'initial-owner' \
  --expires-in-days 90
```

The command emits the bearer token once. Capture it directly into the approved secret manager; do not paste it into chat, commit it, add it to shell history, or leave it in CI logs. The API runtime uses only the `omnis_app` DSN. Unset the provisioning DSN after issuance.

## Start

```bash
docker compose --env-file .env.production -f docker-compose.production.yml config
docker compose --env-file .env.production -f docker-compose.production.yml up -d --build
docker compose --env-file .env.production -f docker-compose.production.yml ps
docker compose --env-file .env.production -f docker-compose.production.yml logs --tail=100 omnis caddy
```

The API reads `OPENROUTER_API_KEY` from its server-side environment and uses `OPENROUTER_MODEL` (default `openrouter/free`). Caddy obtains and renews HTTPS certificates automatically; certificate issuance requires public DNS and reachable ports 80/443.

## Browser client CORS

If the web client is hosted on a different origin from the API, set
`OMNIS_CORS_ORIGINS` in `.env.production` to a comma-separated list of exact
origins, including scheme and port where applicable, for example:

```env
OMNIS_CORS_ORIGINS=https://chat.example.com
```

Do not use a wildcard. The API permits only the required methods and headers,
and does not enable cookie credentials. An origin is not an authentication
mechanism: every tenant API request still requires a valid tenant bearer
credential and matching `X-OMNIS-Tenant` header. Restart the API after changing
the allowlist.

## Verify

```bash
curl --fail --show-error https://$OMNIS_DOMAIN/health
```

Then, after the owner credential has been issued securely, test tenant identity without putting the token in shell history:

```bash
read -rsp 'OMNIS tenant API token: ' OMNIS_API_KEY; echo
curl --fail --show-error \
  -H "Authorization: Bearer $OMNIS_API_KEY" \
  -H "X-OMNIS-Tenant: $OMNIS_TENANT_ID" \
  "https://$OMNIS_DOMAIN/v1/identity/me"
unset OMNIS_API_KEY
```

Set `OMNIS_TENANT_ID` in the shell to the tenant UUID before the identity check. Do not print the token. A successful `/health` check proves the HTTP process is responsive; a successful `/v1/identity/me` proves the PostgreSQL tenant credential path works. Test the assistant conversation endpoints separately to verify OpenRouter inference and PostgreSQL persistence.

## Operations

- Update: `docker compose --env-file .env.production -f docker-compose.production.yml pull && docker compose --env-file .env.production -f docker-compose.production.yml up -d --build`.
- Logs: `docker compose --env-file .env.production -f docker-compose.production.yml logs -f omnis`.
- Restart: `docker compose --env-file .env.production -f docker-compose.production.yml restart omnis`.
- Back up the Neon database using Neon-supported backup/PITR procedures; back up the Docker named volumes for Caddy state as appropriate.
- `docker compose down` stops services but preserves volumes. Do not use `down -v` unless intentionally deleting persistent data.
- Keep the host patched, restrict SSH, enable a firewall, and monitor disk, memory, database availability, and TLS renewal.

## Deployment boundary

These files make the backend deployable but do not provision a host, configure DNS/firewall, or install production secrets. Those actions require access to the actual server and domain. No paid compute is provisioned by this repository change. Engineering validation workers remain a separate, not-yet-production-deployed service; do not interpret ordinary API health as worker readiness.

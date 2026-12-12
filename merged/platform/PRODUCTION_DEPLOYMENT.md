# OMNIS production deployment

This deployment runs the FastAPI API and Caddy for automatic HTTPS. PostgreSQL remains in Neon, and model inference is provided by OpenRouter over HTTPS. No local inference service or model weights are deployed.

## Prerequisites

- A Linux host with Docker Engine and Docker Compose v2.24+.
- A DNS A/AAAA record for the API hostname pointing to the host.
- Inbound TCP 80/443 (and optionally UDP 443) permitted by the host firewall.
- Neon migrations 001–041 applied, including migration 040's five service LOGIN identities and migration 041's sixth, narrowly scoped dispatch-claim LOGIN identity. The generic dispatch-claim identity has only forced-RLS lookup reads, dispatch SELECT, `state`/`started_at` updates, and one-time credential consumption; it cannot update `completed_at` or delete rows. Passwords for scheduler, queue consumer, collector, artifact service, CircleCI worker claim, and generic dispatch claim must be provisioned out-of-band and stored only in their respective service secret stores; do not put worker or scheduler DSNs in the general API service.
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

Use `uvicorn <target> --host 0.0.0.0 --port $PORT` as the start command for each service. Each app returns HTTP 503 from `/health` until its own complete, explicitly enabled configuration is present; partial configurations fail closed. Do not enable any service until its dedicated LOGIN password, signing keyrings, HTTPS termination, private artifact volume, and service-to-service allowlist are configured and tested. Keep the scheduler and queue consumer as separate non-HTTP processes. These services are intentionally not provisioned by this repository guide; confirm the Render plan and cost before creating additional services.

- A trusted secret manager or protected host-side environment file.
- Enough disk space for the API container, logs, and Caddy state.
- A trusted secret manager or protected host-side environment file.
- Enough disk space for the API container, logs, and Caddy state.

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
  --tenant-id '5a5c20af-b1f0-4c97-8917-169011ed294b' \
  --email 'juanlouw.greyling@gmail.com' \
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

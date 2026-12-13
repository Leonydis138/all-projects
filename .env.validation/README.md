# OMNIS validation service environment files

These files are optional, service-specific secret inputs for the Docker Compose
overlay `docker-compose.validation.yml`. They are ignored by Git. Never copy
these values into `.env.production` or the general `omnis` API service.

Create the following files from an approved secret manager before enabling the
`validation-services` profile:

- `circleci-credential-exchange.env`
  - `OMNIS_CIRCLECI_CREDENTIAL_EXCHANGE_ENABLED=true`
  - `OMNIS_CIRCLECI_CREDENTIAL_EXCHANGE_HTTPS_TERMINATION_CONFIRMED=true`
  - `OMNIS_CIRCLECI_CREDENTIAL_EXCHANGE_TRANSPORT_SECRET`
  - `OMNIS_CIRCLECI_CREDENTIAL_EXCHANGE_DATABASE_URL` (LOGIN role: `omnis_validation_circleci_exchange_login`)
  - `OMNIS_CIRCLECI_ORGANIZATION_ID`, `OMNIS_CIRCLECI_PROJECT_ID`, `OMNIS_CIRCLECI_PIPELINE_DEFINITION_ID`, `OMNIS_CIRCLECI_PROJECT_SLUG`
  - `OMNIS_CIRCLECI_CHECKOUT_SOURCE`, `OMNIS_CIRCLECI_CHECKOUT_REF`, `OMNIS_CIRCLECI_CONFIG_SOURCE`, `OMNIS_CIRCLECI_CONFIG_REF`
  - `OMNIS_CIRCLECI_WORKER_ID`, `OMNIS_CIRCLECI_WORKER_JOB_NAME`, `OMNIS_CIRCLECI_READ_API_TOKEN`
  - `OMNIS_CIRCLECI_WORKER_CREDENTIAL_PRIVATE_KEY_B64`, `OMNIS_CIRCLECI_WORKER_PUBLIC_KEYS_JSON`, `OMNIS_CIRCLECI_WORKER_IDS_JSON`
- `circleci-worker-claim.env`
  - `OMNIS_CIRCLECI_WORKER_CLAIM_ENABLED=true`
  - `OMNIS_CIRCLECI_WORKER_CLAIM_HTTPS_TERMINATION_CONFIRMED=true`
  - `OMNIS_CIRCLECI_WORKER_CLAIM_DATABASE_URL` (LOGIN role: `omnis_validation_worker_claim_login`)
  - `OMNIS_CIRCLECI_WORKER_PUBLIC_KEYS_JSON`, `OMNIS_CIRCLECI_WORKER_IDS_JSON`
- `validation-worker-claim.env`
  - `OMNIS_VALIDATION_WORKER_CLAIM_ENABLED=true`
  - `OMNIS_VALIDATION_WORKER_HTTPS_TERMINATION_CONFIRMED=true`
  - `OMNIS_VALIDATION_DISPATCH_DATABASE_URL` (LOGIN role: `omnis_validation_dispatch_claim_login`)
  - `OMNIS_VALIDATION_DISPATCH_PRINCIPAL_ID`, `OMNIS_VALIDATION_WORKER_PUBLIC_KEYS_JSON`, `OMNIS_VALIDATION_WORKER_IDS_JSON`
- `validation-worker-result.env`
  - `OMNIS_VALIDATION_RESULT_SUBMIT_ENABLED=true`
  - `OMNIS_VALIDATION_RESULT_SUBMIT_HTTPS_TERMINATION_CONFIRMED=true`
  - `OMNIS_VALIDATION_RESULT_DATABASE_URL` (LOGIN role: `omnis_validation_collector_login`)
  - `OMNIS_VALIDATION_RESULT_COLLECTOR_PRINCIPAL_ID`
  - `OMNIS_VALIDATION_RESULT_CREDENTIAL_PUBLIC_KEYS_JSON`, `OMNIS_VALIDATION_RESULT_CREDENTIAL_WORKER_IDS_JSON`
  - `OMNIS_VALIDATION_RESULT_WORKER_PUBLIC_KEYS_JSON`, `OMNIS_VALIDATION_RESULT_SCHEDULER_PUBLIC_KEYS_JSON`
  - `OMNIS_VALIDATION_RESULT_WORKER_IDS_JSON`, `OMNIS_VALIDATION_RESULT_ALLOWED_PROFILES_JSON`
- `validation-artifact.env`
  - `OMNIS_VALIDATION_ARTIFACT_TRANSFER_ENABLED=true`
  - `OMNIS_VALIDATION_ARTIFACT_HTTPS_TERMINATION_CONFIRMED=true`
  - `OMNIS_VALIDATION_ARTIFACT_DATABASE_URL` (LOGIN role: `omnis_validation_artifact_service_login`, with `sslmode=verify-full`)
  - `OMNIS_VALIDATION_ARTIFACT_STORE_ROOT=/var/lib/omnis-validation-artifacts`
  - `OMNIS_VALIDATION_ARTIFACT_WORKER_PUBLIC_KEYS_JSON`, `OMNIS_VALIDATION_ARTIFACT_WORKER_IDS_JSON`
- `scheduler-artifact-upload.env`
  - `OMNIS_VALIDATION_SCHEDULER_ARTIFACT_UPLOAD_ENABLED=true`
  - `OMNIS_VALIDATION_SCHEDULER_ARTIFACT_UPLOAD_HTTPS_TERMINATION_CONFIRMED=true`
  - `OMNIS_VALIDATION_SCHEDULER_ARTIFACT_UPLOAD_DATABASE_URL` (LOGIN role: `omnis_validation_artifact_service_login`, with `sslmode=verify-full`)
  - `OMNIS_VALIDATION_SCHEDULER_ARTIFACT_UPLOAD_STORE_ROOT=/var/lib/omnis-validation-artifacts`
  - `OMNIS_VALIDATION_SCHEDULER_ARTIFACT_UPLOAD_PUBLIC_KEYS_JSON` (key ID to base64url Ed25519 public key)
  - `OMNIS_VALIDATION_SCHEDULER_ARTIFACT_UPLOAD_SCHEDULER_IDS_JSON` (matching key ID to scheduler ID)
- `scheduler.env`
  - `OMNIS_VALIDATION_SCHEDULER_ENABLED=true`
  - `OMNIS_VALIDATION_SCHEDULER_DATABASE_URL` (LOGIN role: `omnis_validation_scheduler_login`)
  - `OMNIS_VALIDATION_SCHEDULER_PRINCIPAL_ID`
  - `OMNIS_VALIDATION_SCHEDULER_PRIVATE_KEY_B64`
  - `OMNIS_VALIDATION_SCHEDULER_ALLOWED_PROFILES_JSON`, `OMNIS_VALIDATION_SCHEDULER_ALLOWED_REPOSITORIES_JSON`, `OMNIS_VALIDATION_SCHEDULER_WORKER_IDS_JSON`
  - `OMNIS_VALIDATION_SCHEDULER_ARTIFACT_BASE_URL` (HTTPS origin only, e.g. `https://omnis.example.test`; do not append `/v1`)
  - `OMNIS_VALIDATION_SCHEDULER_ARTIFACT_PRIVATE_KEY_B64` (must be distinct from the manifest signing key)
  - `OMNIS_VALIDATION_SCHEDULER_ARTIFACT_SCHEDULER_ID`
  - Optional `OMNIS_VALIDATION_GITHUB_TOKEN` for private repository archive intake
  - For CircleCI mode only: `OMNIS_VALIDATION_SCHEDULER_CIRCLECI_ENABLED=true`, `OMNIS_CIRCLECI_PROJECT_ID`, `OMNIS_CIRCLECI_PROJECT_SLUG`, `OMNIS_CIRCLECI_PIPELINE_DEFINITION_ID`, `OMNIS_CIRCLECI_CHECKOUT_SOURCE`, `OMNIS_CIRCLECI_CHECKOUT_REF`, `OMNIS_CIRCLECI_CONFIG_SOURCE`, `OMNIS_CIRCLECI_CONFIG_REF`, `OMNIS_CIRCLECI_API_TOKEN`, and `OMNIS_VALIDATION_SCHEDULER_CIRCLECI_MACHINE_COST_ACK=I_CONFIRMED_CIRCLECI_FREE_CREDITS`

Each ASGI service fails closed: without its complete settings it returns
HTTP 503 from `/health` and does not mount its protected routes. The optional
`env_file` entries are not created automatically. Do not start this profile
until every file is complete and independently reviewed.

The overlay places worker endpoints on a dedicated Docker bridge network that
is separate from the general API network. Caddy is the only service attached
to both networks and is assigned a fixed IP; each Uvicorn worker trusts only
that Caddy IP for forwarded HTTPS headers. If the default subnet conflicts
with the host/VCN, set both `OMNIS_EDGE_SUBNET` and `OMNIS_CADDY_EDGE_IP`
to a non-overlapping subnet/address pair before deployment.

This overlay provisions the five isolated worker HTTP endpoints and the
separate scheduler-artifact upload endpoint. The operator-only scheduler CLI
is a separate one-shot Compose service under the `validation-scheduler`
profile. Run its `check` command before dispatch. Its `dispatch` command
requires `--confirm-dispatch`; CircleCI mode additionally requires
`--confirm-circleci-free-credits` after independently verifying free-credit
eligibility and balance. PostgreSQL queue mode requires
`--confirm-queue-consumer-available` after a separate queue consumer is
provisioned and healthy.

The overlay still does not provision the queue consumer or per-attempt VM, and
does not prove worker acceptance. Do not interpret healthy HTTP services or a
successful scheduler configuration check as validation-worker production
readiness.


## Scheduler CLI

The scheduler is not an HTTP endpoint and is not loaded by the general API.
It runs as a one-shot operator command with its own DSN and signing keys.

First verify configuration without dispatching:

```bash
docker compose --env-file .env.production \
  -f merged/platform/docker-compose.production.yml \
  -f merged/platform/docker-compose.validation.yml \
  --profile validation-services --profile validation-scheduler \
  run --rm validation-scheduler check
```

Dispatch only a persisted, reviewed proposal after the worker execution path
is available:

```bash
docker compose --env-file .env.production \
  -f merged/platform/docker-compose.production.yml \
  -f merged/platform/docker-compose.validation.yml \
  --profile validation-services --profile validation-scheduler \
  run --rm validation-scheduler dispatch \
  --tenant-id <tenant-uuid> \
  --principal-id <principal-uuid> \
  --job-id <engineering-job-uuid> \
  --worker-id <registered-worker-id> \
  --profile-id <approved-profile-id> \
  --confirm-dispatch --confirm-circleci-free-credits
```

Use `--confirm-circleci-free-credits` only after confirming the CircleCI
organization's free-credit eligibility and remaining balance. In PostgreSQL
queue mode, use `--confirm-queue-consumer-available` only after independently
verifying the isolated queue consumer is provisioned, healthy, and reachable.
Do not use either flag as a substitute for checking the actual provider state.

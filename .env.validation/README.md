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

This overlay provisions only the five isolated HTTP endpoints. It does not
provision the scheduler process, queue consumer, per-attempt VM, or prove
worker acceptance. Do not interpret healthy HTTP services as validation-worker
production readiness.

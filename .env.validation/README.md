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
- `consumer.env` (inject only into a disposable, dedicated worker VM)
  - `OMNIS_VALIDATION_CONSUMER_ENABLED=true`
  - `OMNIS_VALIDATION_CONSUMER_DATABASE_URL` (LOGIN role: `omnis_validation_queue_consumer_login`, with `sslmode=verify-full`)
  - `OMNIS_VALIDATION_CONSUMER_TENANT_ID`, `OMNIS_VALIDATION_CONSUMER_PRINCIPAL_ID`
  - `OMNIS_VALIDATION_CONSUMER_WORKER_ID`, `OMNIS_VALIDATION_CONSUMER_ID`
  - `OMNIS_VALIDATION_CONSUMER_CLAIM_URL=https://<control-plane-domain>/v1/internal/validation/dispatch/claim`
  - `OMNIS_VALIDATION_CONSUMER_RESULT_URL=https://<control-plane-domain>/v1/internal/validation/results`
  - `OMNIS_VALIDATION_CONSUMER_ARTIFACT_BASE_URL=https://<control-plane-domain>` (HTTPS origin only)
  - `OMNIS_VALIDATION_CONSUMER_CLAIM_CREDENTIAL_PRIVATE_KEY_B64`
  - `OMNIS_VALIDATION_CONSUMER_RESULT_CREDENTIAL_PRIVATE_KEY_B64`
  - `OMNIS_VALIDATION_CONSUMER_ARTIFACT_CREDENTIAL_PRIVATE_KEY_B64`
  - `OMNIS_VALIDATION_CONSUMER_RESULT_SIGNING_PRIVATE_KEY_B64`
  - `OMNIS_VALIDATION_CONSUMER_SCHEDULER_PUBLIC_KEYS_JSON`
  - `OMNIS_VALIDATION_CONSUMER_RESULT_WORKER_IDS_JSON`
  - `OMNIS_VALIDATION_CONSUMER_PROFILES_JSON`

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


## No-external-VM acceptance fallback: CircleCI hosted machine executor

For a bounded one-attempt acceptance run, prefer the existing `omnis-validation-attempt` CircleCI workflow before provisioning a separate OCI or DigitalOcean VM. The job uses CircleCI's managed Ubuntu machine executor, obtains its V3 OIDC identity from the job runtime, runs the fixed OMNIS validation worker, and exits with the attempt result. The machine is managed by CircleCI; this path avoids a customer-managed VM, cloud-provider API token, boot-volume lifecycle, and external VM billing account.

This is an execution fallback, not proof that the separate PostgreSQL queue consumer, provider-neutral VM provisioner, provider TTL/reaper, or external VM teardown implementation is production-ready. The job still requires the protected `omnis-validation-worker` CircleCI context and all required worker/control-plane configuration to be provisioned and verified. It must remain API-triggered and opt-in. Check the CircleCI Free-plan eligibility and remaining credits before setting `confirm_omnis_circleci_attempt_costs=I_CONFIRMED_CIRCLECI_FREE_CREDITS`; do not infer available balance from a green skipped workflow status. CircleCI advertises a Free plan with no credit card requirement and a monthly compute allowance; actual account eligibility and balance are account-specific.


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


## Disposable queue-worker VM

The queue consumer runs on a separate, dedicated worker VM. It has access to
the host Docker socket and can therefore control that VM's Docker daemon. This
is a privileged orchestrator boundary: never run it on the API host or on a
machine that hosts unrelated workloads. Untrusted validation code runs only in
child containers created with `--network none`, a read-only root filesystem,
no capabilities, bounded memory/CPU/PIDs, and no Docker socket mount.

1. Provision a disposable Ubuntu 24.04 worker VM in a private subnet with
   no public IP and no inbound application ports. For OCI, use OCI Bastion for
   administrative SSH and a NAT egress route for outbound HTTPS to package
   registries and the OMNIS control plane; restrict the worker NSG to Bastion
   ingress only. Inject `.env.validation/consumer.env` through the provider's
   secret mechanism; do not commit or copy it into the general API host.
2. Copy `merged/platform/worker.env.example` to
   `merged/platform/worker.env`, then set the actual Docker socket group GID.
3. Run `scripts/bootstrap_omnis_worker_host.sh` as root. It installs Docker
   Engine/Compose, verifies the daemon, and mounts a 1 GB tmpfs workspace at
   `/var/lib/omnis-validation-workspaces`.
4. Build and run one attempt:

```bash
docker compose --env-file merged/platform/worker.env \
  -f merged/platform/docker-compose.worker.yml build

docker compose --env-file merged/platform/worker.env \
  -f merged/platform/docker-compose.worker.yml \
  run --rm omnis-validation-consumer
```

The consumer waits up to 900 seconds for one queue delivery, processes at most
one attempt, emits only the attempt ID and terminal state, and exits. The
provisioner must collect stdout/stderr and destroy the VM after the process
exits, including non-zero exits and timeouts. Teardown must delete the compute
instance and its boot volume (not preserve the boot volume), detach/delete any
temporary VNIC/NSG resources, and delete temporary secret objects. Verify the
instance and boot volume are absent before marking teardown complete. The VM's
Docker socket access, workspace tmpfs, local image cache, and any transient
credentials must not survive teardown. The bootstrap prints the host architecture; every approved
validation image digest must support that architecture (for example,
`linux/arm64` on an OCI Ampere A1 instance). Docker will not transparently
run an x86-only validation image on an ARM host without an explicitly approved
emulation strategy.

The OCI VM provisioner and guaranteed provider-side teardown are still
separate outstanding work; this Compose file alone does not prove
ephemeral-worker acceptance.

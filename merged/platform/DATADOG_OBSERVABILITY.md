# OMNIS Datadog APM

OMNIS includes opt-in `ddtrace` auto-instrumentation for the FastAPI API process.
It is disabled by default and does not change API behavior unless explicitly enabled.

## Render API service configuration

Configure these non-secret environment values on the Render service that runs
`merged/platform`:

| Variable | Value |
| --- | --- |
| `DD_TRACE_ENABLED` | `true` |
| `DD_SERVICE` | `omnis-api` |
| `DD_ENV` | `production` |
| `DD_VERSION` | the deployed Git commit SHA (or release version) |
| `DD_TRACE_AGENT_URL` | reachable Datadog Agent trace endpoint, normally `http://<agent-host>:8126` |

The Datadog Agent must be reachable from the Render service and configured to
accept APM traces. The API process does not contain or receive a Datadog API key;
the Agent owns authentication and forwards telemetry to the Datadog site. Do not
put an API key in `DD_TRACE_AGENT_URL` or commit it to the repository.

If no reachable Agent endpoint exists, leave `DD_TRACE_ENABLED` unset/false.
A running tracer without a reachable Agent does not constitute verified telemetry.
Do not use a public unauthenticated trace receiver.

## Data minimization

The integration uses the upstream `ddtrace.auto` instrumentation for supported
FastAPI and outbound-client integrations. OMNIS does not attach request bodies,
Authorization headers, tenant IDs, API tokens, evidence payloads, or SQL parameters
as custom span attributes. Do not enable header capture or query-string capture
without a separate privacy review. Review the service's Datadog retention and
access controls before enabling production trace collection.

## Verification

1. Confirm the Render deployment contains this change and the service starts with
   `DD_TRACE_ENABLED=true`.
2. Send a normal, non-secret request to `/health` and an approved API request.
3. In Datadog APM, filter `service:omnis-api env:production` and confirm fresh
   traces with the deployed `version`.
4. Confirm the trace contains route, method, status and duration, but no request
   body, authorization header, tenant identifier, or sensitive query values.
5. Only after fresh traces are visible should monitors and dashboards be built
   against the observed service and metric names.

The tracer is opt-in so that a deployment without a Datadog Agent does not
silently change startup behavior or claim to have telemetry.

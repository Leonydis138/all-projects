# OMNIS Datadog APM

OMNIS supports opt-in OpenTelemetry tracing from the FastAPI API process directly
to Datadog's OTLP/HTTP trace intake. A Datadog Agent or sidecar is not required.
Tracing is disabled by default. The accompanying `service.datadog.yaml` defines the
OMNIS API Service Catalog metadata using Datadog's v2.2 service-definition schema.

## Render API service configuration

Set these values on the Render service running `merged/platform`:

| Variable | Value |
| --- | --- |
| `DD_TRACE_ENABLED` | `true` |
| `DD_API_KEY` | Datadog API key stored as a Render secret; never commit or paste it into chat |
| `DD_SITE` | `datadoghq.com` for this US1 organization |
| `DD_SERVICE` | `omnis-api` |
| `DD_ENV` | `production` |
| `DD_VERSION` | deployed Git commit SHA (optional; falls back to `RENDER_GIT_COMMIT`) |

The default endpoint is `https://otlp.<DD_SITE>/v1/traces`. An HTTPS
override can be supplied with `OTEL_EXPORTER_OTLP_TRACES_ENDPOINT`. The
exporter sends `dd-api-key` and `compute_stats=true` headers over TLS;
the API key is not put in the URL or attached to spans.

## Data minimization

- Only inbound FastAPI request tracing is enabled by this integration.
- `/health` is excluded to avoid noisy health-check spans.
- The early ASGI request hook does not export raw URL paths because they can
  contain tenant/resource identifiers before routing. URL fields are set to a
  constant root path and query attributes are cleared.
- Framework-generated `http.route` templates may identify route shape without
  exporting concrete path values.
- No request bodies, authorization headers, tenant IDs, evidence payloads, or SQL
  parameters are added as custom span attributes.
- Do not enable header capture or additional instrumentation without a separate
  privacy review.

## Service Catalog ingestion

The repository definition is source-controlled metadata; creating the file does not
prove that Datadog has ingested it. Enable the Datadog GitHub integration for this
repository with Service Catalog metadata ingestion, or submit the definition through
the Service Definition API using an appropriately scoped credential. Verify that
`omnis-api` appears in the Service Catalog and that its repository link and tags are
correct. Do not claim catalog registration until it is visible in Datadog.

## Verification

1. Merge and deploy the change through the normal CI and production release gates.
2. Add the Render variables above; keep `DD_API_KEY` in Render's secret store.
3. Send a normal, non-secret request to an authenticated API route.
4. In Datadog APM, filter `service:omnis-api env:production` and confirm fresh
   traces with the deployed version.
5. Inspect a trace to confirm route template, method, status and duration are present
   and raw paths, query values, request bodies, authorization headers and tenant IDs
   are absent.
6. Only after traces arrive should dashboards and monitors be created against
   observed APM metrics and the exact service tags.

If tracing is not enabled or the API key is missing, behavior is explicit:
tracing remains off unless `DD_TRACE_ENABLED=true`; when enabled, a missing
key, invalid endpoint, or missing OpenTelemetry dependencies causes startup to
fail rather than silently claiming telemetry is active.

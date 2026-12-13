# OMNIS hosted inference runtime

OMNIS supports hosted model inference through OpenRouter by default, with an
optional anonymous BlockRun route for explicitly public, non-sensitive prompts.
No local Ollama daemon, model weights, GPU, or separate inference server is needed.

## Default: OpenRouter

Set these variables only in the backend's secret environment:

```sh
OMNIS_INFERENCE_PROVIDER=openrouter
OPENROUTER_API_KEY=sk-or-v1-REPLACE_IN_SECRET_MANAGER
OPENROUTER_MODEL=openrouter/free
OPENROUTER_TIMEOUT_SECONDS=120
```

The default `openrouter/free` route selects an available free model. A specific
model can be selected by setting `OPENROUTER_MODEL` to its OpenRouter model ID.
Never expose the key to browser JavaScript, mobile builds, logs, or source control.

## Optional: BlockRun anonymous free inference

BlockRun documents a no-account, no-signup, no-key endpoint for nine open-weight
models. This is not a production-safe destination for confidential or tenant
data. Its free-tier terms may allow prompts to be used to improve the service.
Use this mode only for public, non-sensitive content after reviewing the current
provider privacy policy and terms.

The mode is opt-in and fails closed unless the operator explicitly declares
that all prompts sent through this assistant are public-only. In addition, each
individual request to `POST /v1/assistant` must include `public_data_only: true`.
The tenant conversation endpoint never sets this flag and therefore cannot use
BlockRun. OpenRouter requests do not require this per-request flag:

```sh
OMNIS_INFERENCE_PROVIDER=blockrun
OMNIS_BLOCKRUN_PUBLIC_DATA_ONLY=true
OMNIS_BLOCKRUN_MODEL=nvidia/nemotron-3.5-lightning
OMNIS_BLOCKRUN_TIMEOUT_SECONDS=60
```

No API key or billing setup is required for the BlockRun free models. The
gateway enforces a limit of 10 requests/minute and 100 requests/hour per source
IP; free capacity can also be temporarily unavailable. There is no uptime SLA.
The provider may serve a different free model when the requested model is busy.
OMNIS currently returns the completion text rather than provider response metadata,
so callers must not rely on a particular underlying model identity.

**Do not enable anonymous mode for tenant assistant conversations, personal
information, confidential business data, credentials, audit/evidence payloads,
or any other restricted data.** The configuration flag is an operator
acknowledgment, not an automatic content-classification or redaction system.
OpenRouter remains the default and is not automatically used as a fallback for
BlockRun failures.

## Verification

1. Confirm `GET /v1/assistant/provider` reports the selected provider and model
   without revealing credentials. BlockRun must report `data_policy=public_only`.
2. Send only a synthetic, non-sensitive request to `POST /v1/assistant` with
   `public_data_only: true`; omitting it must fail before network access.
3. Confirm a non-empty completion. The current OMNIS API returns completion text only, so it does not expose BlockRun fallback-model metadata; do not assume the requested model was the one that served the response.
4. Confirm the normal authenticated OMNIS audit/usage path remains intact.
5. Verify rate-limit handling and fail-closed behavior when the public-only
   acknowledgment is absent.

Both providers use the OpenAI-compatible `/chat/completions` shape.
Provider credentials, where required, are read only from the server environment.

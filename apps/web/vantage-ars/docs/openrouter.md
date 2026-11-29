# OpenRouter provider setup

Vantage-ARS can route its existing server-side agent inference through
[OpenRouter](https://openrouter.ai/). The integration uses the OpenAI-compatible
chat-completions API and preserves the office's existing cost admission,
retry, usage telemetry, audit, and action-governance pipeline.

## Configure the host

Set these variables in the Vercel project environment (or the environment
where the Node server runs):

| Variable | Required | Value |
| --- | --- | --- |
| `AI_PROVIDER` | yes | `openrouter` |
| `OPENROUTER_API_KEY` | yes | Secret key created in OpenRouter |
| `OPENROUTER_MODEL` | no | Model slug; defaults to `openai/gpt-4o-mini` |

Add the variables to the appropriate Vercel environments and redeploy. The
key is read only by server code. Never add it to a `VITE_*` variable, client
bundle, source file, committed `.env`, or browser request.

OpenRouter is opt-in: merely adding `OPENROUTER_API_KEY` does not change the
currently selected provider. Set `AI_PROVIDER=openrouter` to select it.
If OpenRouter is selected without its key, provider resolution fails closed
instead of silently billing another configured provider.

## Verify

Run the offline checks from `apps/web/vantage-ars`:

```sh
npm test
npm run cf:check
```

Then inspect `/api/ai/status`. It reports the selected provider, model, and
whether an OpenRouter credential is present; it never returns the key. A
successful live agent call is the end-to-end verification.

## Cost controls

OpenRouter model pricing varies. Before an OpenRouter call can be made, the
office requires both `AI_INPUT_CENTS_PER_MILLION` and
`AI_OUTPUT_CENTS_PER_MILLION` to be configured as positive values. Missing,
zero, or invalid rates fail closed before database admission or provider
network access. Set conservative rates for the selected model. These settings
are platform-wide estimates, not live OpenRouter price discovery. Verify the selected model's current price and your OpenRouter
spending limits in its dashboard. The existing usage telemetry records token
counts and estimated cost; it does not replace provider-side billing limits.

OpenRouter is not a free-model guarantee. Some model routes may be paid,
rate-limited, unavailable, or subject to provider-specific data policies.
Review the model and provider terms before sending customer or personal data.

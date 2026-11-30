# OpenRouter inference runtime

OMNIS uses [OpenRouter](https://openrouter.ai/) for hosted model inference. No
Ollama daemon, local model weights, GPU, or separate inference server is needed.

## Server configuration

Set these variables only in the backend's secret environment:

```sh
OPENROUTER_API_KEY=sk-or-v1-REPLACE_IN_SECRET_MANAGER
OPENROUTER_MODEL=openrouter/free
OPENROUTER_TIMEOUT_SECONDS=120
```

The default `openrouter/free` route selects an available free model. A specific
model can be selected by setting `OPENROUTER_MODEL` to its OpenRouter model ID.
Never expose the key to browser JavaScript, mobile builds, logs, or source control.

## Free-tier limits

OpenRouter's free model variants are currently limited to 20 requests/minute
and 50 requests/day. Availability and provider capacity vary; free routing does
not provide an uptime SLA. Check current model pricing and data policies before
changing the model. Failed attempts may count toward the daily limit.

## Verify

1. Confirm `GET /v1/assistant/provider` reports `provider=openrouter`,
   the configured model, and `status=configured` without revealing credentials.
2. Send a governed assistant message through the authenticated OMNIS route.
3. Confirm a non-empty completion and the corresponding tenant audit/usage
   records. A configured key alone is not proof that inference works.

OpenRouter API endpoint: `https://openrouter.ai/api/v1/chat/completions`.
The OMNIS backend sends the bearer key server-side and parses the standard
OpenAI-compatible `choices[0].message.content` response.

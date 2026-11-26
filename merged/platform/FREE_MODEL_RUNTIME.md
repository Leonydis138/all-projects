# Free local AI runtime

OMNIS uses a self-hosted [Ollama](https://ollama.com/) runtime for assistant inference. The platform does not call a paid hosted-model API and does not require an OpenAI or Anthropic key.

## Install and prepare the model

Install Ollama on the same host as OMNIS (or on a private network reachable only by the OMNIS service), then pull the configured model:

```sh
ollama pull qwen2.5:3b
ollama list
```

The default runtime is `http://127.0.0.1:11434`. Configure it through the server environment:

```sh
OMNIS_OLLAMA_BASE_URL=http://127.0.0.1:11434
OMNIS_OLLAMA_MODEL=qwen2.5:3b
OMNIS_OLLAMA_TIMEOUT_SECONDS=90
```

If OMNIS runs in a container, `127.0.0.1` refers to that container, not the host. Put Ollama and OMNIS on a private container network and set the base URL to the Ollama service name. Do not expose Ollama's unauthenticated API to the public internet.

## Verify

Start OMNIS using the existing platform instructions, authenticate to the console, and request:

`GET /v1/assistant/provider`

It reports the provider, model, and self-hosted mode without disclosing the configured endpoint or credentials. Send a message through the existing governed assistant route to verify live inference. A configured provider does not mean that the Ollama daemon is running or that the model is already downloaded; inference returns a sanitized 503 when the runtime is unavailable.

## Operational notes

- Model weights are downloaded and executed by the operator-managed Ollama runtime.
- Hardware capacity, model latency, and model quality depend on the host and selected model.
- Tenant conversation persistence, request metering, COVENANT governance, and audit behavior remain platform responsibilities.
- Never put model endpoints or secrets in browser code. Keep Ollama on a trusted private network.

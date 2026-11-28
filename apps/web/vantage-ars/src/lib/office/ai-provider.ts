export type ModelTarget = {
  provider: "workers-ai" | "xai" | "huggingface" | "openrouter";
  url: string;
  key: string;
  model: string;
};

/**
 * Chooses the reasoning model.
 *
 * Explicit AI_PROVIDER selections take precedence. Without an explicit
 * selection, the office prefers Cloudflare Workers AI, then xAI, then
 * Hugging Face. OpenRouter is opt-in so adding its credential cannot
 * unexpectedly change an existing deployment's provider or billing.
 */
export function resolveModelTarget(env: Record<string, string | undefined>): ModelTarget | null {
  const account = env.CLOUDFLARE_ACCOUNT_ID?.trim();
  const token = env.CLOUDFLARE_API_TOKEN?.trim();
  const xai = env.XAI_API_KEY?.trim();
  const openrouter = env.OPENROUTER_API_KEY?.trim();
  const hfModel = env.HUGGINGFACE_MODEL?.trim();
  const hfToken = env.HUGGINGFACE_API_KEY?.trim() || env.HF_TOKEN?.trim();
  const wanted = env.AI_PROVIDER?.trim().toLowerCase();

  if (wanted === "openrouter") {
    if (!openrouter) return null;
    return {
      provider: "openrouter",
      url: "https://openrouter.ai/api/v1/chat/completions",
      key: openrouter,
      model: env.OPENROUTER_MODEL?.trim() || "openai/gpt-4o-mini",
    };
  }

  if (wanted === "xai" && xai) {
    return {
      provider: "xai",
      url: "https://api.x.ai/v1/chat/completions",
      key: xai,
      model: env.XAI_MODEL?.trim() || "grok-4.5",
    };
  }

  if (wanted === "huggingface") {
    const model = hfModel || "google/gemma-2-2b-it";
    return {
      provider: "huggingface",
      url: `https://api-inference.huggingface.co/models/${model}`,
      key: hfToken || "",
      model,
    };
  }

  if (wanted !== "xai" && wanted !== "huggingface" && account && token && /^[a-f0-9]{32}$/i.test(account)) {
    return {
      provider: "workers-ai",
      url: `https://api.cloudflare.com/client/v4/accounts/${account}/ai/v1/chat/completions`,
      key: token,
      model: env.WORKERS_AI_MODEL?.trim() || "@cf/meta/llama-3.3-70b-instruct-fp8-fast",
    };
  }

  if (xai) {
    return {
      provider: "xai",
      url: "https://api.x.ai/v1/chat/completions",
      key: xai,
      model: env.XAI_MODEL?.trim() || "grok-4.5",
    };
  }

  if (hfModel || hfToken) {
    const model = hfModel || "google/gemma-2-2b-it";
    return {
      provider: "huggingface",
      url: `https://api-inference.huggingface.co/models/${model}`,
      key: hfToken || "",
      model,
    };
  }

  return null;
}

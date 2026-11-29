import assert from "node:assert/strict";
import { describe, it } from "node:test";
import { resolveModelTarget } from "./ai-provider.ts";

const ACCOUNT = "0123456789abcdef0123456789abcdef";

describe("model provider", () => {
  it("prefers Cloudflare Workers AI when account and token are set", () => {
    const t = resolveModelTarget({
      CLOUDFLARE_ACCOUNT_ID: ACCOUNT,
      CLOUDFLARE_API_TOKEN: "tok",
      XAI_API_KEY: "x",
    });
    assert.equal(t?.provider, "workers-ai");
    assert.equal(
      t?.url,
      `https://api.cloudflare.com/client/v4/accounts/${ACCOUNT}/ai/v1/chat/completions`,
    );
    assert.equal(t?.model, "@cf/meta/llama-3.3-70b-instruct-fp8-fast");
  });
  it("lets AI_PROVIDER=xai override", () => {
    const t = resolveModelTarget({
      CLOUDFLARE_ACCOUNT_ID: ACCOUNT,
      CLOUDFLARE_API_TOKEN: "tok",
      XAI_API_KEY: "x",
      AI_PROVIDER: "xai",
    });
    assert.equal(t?.provider, "xai");
  });
  it("falls back to xAI, and to nothing when no keys are set", () => {
    assert.equal(resolveModelTarget({ XAI_API_KEY: "x" })?.provider, "xai");
    assert.equal(resolveModelTarget({}), null);
  });
  it("honours the configured xAI model", () => {
    const t = resolveModelTarget({ XAI_API_KEY: "x", XAI_MODEL: "grok-custom" });
    assert.equal(t?.model, "grok-custom");
  });
  it("ignores a malformed account id rather than building a bad URL", () => {
    assert.equal(
      resolveModelTarget({ CLOUDFLARE_ACCOUNT_ID: "../evil", CLOUDFLARE_API_TOKEN: "tok" }),
      null,
    );
  });
  it("honours a model override", () => {
    const t = resolveModelTarget({
      CLOUDFLARE_ACCOUNT_ID: ACCOUNT,
      CLOUDFLARE_API_TOKEN: "t",
      WORKERS_AI_MODEL: "@cf/x/y",
    });
    assert.equal(t?.model, "@cf/x/y");
    const xai = resolveModelTarget({ XAI_API_KEY: "x", XAI_MODEL: "grok-test" });
    assert.equal(xai?.model, "grok-test");
  });
  it("supports Hugging Face free models when selected", () => {
    const t = resolveModelTarget({
      AI_PROVIDER: "huggingface",
      HUGGINGFACE_MODEL: "google/gemma-2-2b-it",
      HUGGINGFACE_API_KEY: "hf_demo",
    });
    assert.equal(t?.provider, "huggingface");
    assert.equal(t?.url, "https://api-inference.huggingface.co/models/google/gemma-2-2b-it");
    assert.equal(t?.model, "google/gemma-2-2b-it");
  });
  it("uses OpenRouter only when explicitly selected", () => {
    const t = resolveModelTarget({
      OPENROUTER_API_KEY: "or-test-secret",
      AI_PROVIDER: "openrouter",
    });
    assert.equal(t?.provider, "openrouter");
    assert.equal(t?.url, "https://openrouter.ai/api/v1/chat/completions");
    assert.equal(t?.model, "openai/gpt-4o-mini");
    assert.equal(t?.key, "or-test-secret");
  });
  it("honours an OpenRouter model override", () => {
    const t = resolveModelTarget({
      OPENROUTER_API_KEY: "or-test-secret",
      OPENROUTER_MODEL: "anthropic/claude-3.5-haiku",
      AI_PROVIDER: "openrouter",
    });
    assert.equal(t?.model, "anthropic/claude-3.5-haiku");
  });
  it("does not silently fall back when OpenRouter is explicitly selected without a key", () => {
    assert.equal(
      resolveModelTarget({
        AI_PROVIDER: "openrouter",
        CLOUDFLARE_ACCOUNT_ID: ACCOUNT,
        CLOUDFLARE_API_TOKEN: "tok",
      }),
      null,
    );
  });
  it("does not switch providers just because an OpenRouter key is present", () => {
    const t = resolveModelTarget({
      OPENROUTER_API_KEY: "or-test-secret",
      CLOUDFLARE_ACCOUNT_ID: ACCOUNT,
      CLOUDFLARE_API_TOKEN: "tok",
    });
    assert.equal(t?.provider, "workers-ai");
  });
  it("fails closed for every explicit provider with missing credentials", () => {
    assert.equal(resolveModelTarget({ AI_PROVIDER: "xai", CLOUDFLARE_ACCOUNT_ID: ACCOUNT, CLOUDFLARE_API_TOKEN: "tok" }), null);
    assert.equal(resolveModelTarget({ AI_PROVIDER: "huggingface", XAI_API_KEY: "x" }), null);
    assert.equal(resolveModelTarget({ AI_PROVIDER: "workers-ai", XAI_API_KEY: "x" }), null);
  });
  it("does not route an unknown explicit provider to a configured fallback", () => {
    assert.equal(resolveModelTarget({ AI_PROVIDER: "worker-ai", XAI_API_KEY: "x" }), null);
  });
  it("requires a Hugging Face token for an explicit selection", () => {
    assert.equal(resolveModelTarget({ AI_PROVIDER: "huggingface", HUGGINGFACE_MODEL: "google/gemma-2-2b-it" }), null);
  });
});

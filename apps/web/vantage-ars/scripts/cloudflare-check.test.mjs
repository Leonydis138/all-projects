import assert from "node:assert/strict";
import { describe, it } from "node:test";
import { join } from "node:path";
import {
  ACCOUNT_RE,
  accountStatus,
  resolveProvider,
  tokenStatus,
  wranglerSecretsCheck,
} from "./cloudflare-check.mjs";

const ACCOUNT = "8501d3eeac693b7ada630058ee5e081a";

describe("cloudflare account id", () => {
  it("accepts the configured 32-hex account id", () => {
    assert.match(ACCOUNT, ACCOUNT_RE);
    assert.equal(accountStatus(ACCOUNT).state, "ok");
  });
  it("rejects missing and malformed ids", () => {
    assert.equal(accountStatus("").state, "missing");
    assert.equal(accountStatus("  ").state, "missing");
    assert.equal(accountStatus("../evil").state, "malformed");
    assert.equal(accountStatus("short").state, "malformed");
  });
  it("never reports token values, only presence", () => {
    assert.equal(tokenStatus("").state, "missing");
    const ok = tokenStatus("super-secret-value");
    assert.equal(ok.state, "ok");
    assert.ok(!ok.detail.includes("super-secret-value"));
  });
});

describe("AI provider resolution", () => {
  it("picks workers-ai when account and token are set", () => {
    const r = resolveProvider({ CLOUDFLARE_ACCOUNT_ID: ACCOUNT, CLOUDFLARE_API_TOKEN: "tok" });
    assert.equal(r.provider, "workers-ai");
    assert.equal(r.model, "@cf/meta/llama-3.3-70b-instruct-fp8-fast");
  });
  it("reports none when AI is unwired", () => {
    assert.equal(resolveProvider({}).provider, "none");
    assert.equal(resolveProvider({ CLOUDFLARE_ACCOUNT_ID: ACCOUNT }).provider, "none");
  });
  it("honours the configured xAI model", () => {
    assert.deepEqual(resolveProvider({ XAI_API_KEY: "x", XAI_MODEL: "grok-custom" }), {
      provider: "xai",
      model: "grok-custom",
    });
  });
  it("selects OpenRouter only when explicitly requested", () => {
    assert.deepEqual(
      resolveProvider({ AI_PROVIDER: "openrouter", OPENROUTER_API_KEY: "or-secret" }),
      { provider: "openrouter", model: "openai/gpt-4o-mini" },
    );
  });
  it("honours an OpenRouter model override", () => {
    assert.deepEqual(
      resolveProvider({
        AI_PROVIDER: "openrouter",
        OPENROUTER_API_KEY: "or-secret",
        OPENROUTER_MODEL: "anthropic/claude-3.5-haiku",
      }),
      { provider: "openrouter", model: "anthropic/claude-3.5-haiku" },
    );
  });
  it("does not fall back when OpenRouter is explicitly selected without a key", () => {
    assert.deepEqual(
      resolveProvider({
        AI_PROVIDER: "openrouter",
        CLOUDFLARE_ACCOUNT_ID: ACCOUNT,
        CLOUDFLARE_API_TOKEN: "tok",
      }),
      { provider: "none", model: null },
    );
  });
});

describe("wrangler.jsonc secret guard", () => {
  it("holds no secret-bearing keys", () => {
    const root = new URL("..", import.meta.url).pathname;
    assert.equal(wranglerSecretsCheck(root).state, "ok");
  });
  it("flags API keys embedded in wrangler.jsonc", async () => {
    const { mkdtempSync, writeFileSync } = await import("node:fs");
    const { tmpdir } = await import("node:os");
    const dir = mkdtempSync(join(tmpdir(), "wrangler-guard-"));
    writeFileSync(
      join(dir, "wrangler.jsonc"),
      '{"vars": {"OPENROUTER_API_KEY": "do-not-commit"}}',
    );
    assert.equal(wranglerSecretsCheck(dir).state, "leak");
  });
});

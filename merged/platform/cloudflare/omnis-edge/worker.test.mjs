import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import worker from "./worker.mjs";

const EDGE = "https://omnis-edge.greylingjuanlouw-850.workers.dev";
const ORIGIN = "https://omnis-api-p51m.onrender.com";

async function withFetch(stub, callback) {
  const original = globalThis.fetch;
  globalThis.fetch = stub;
  try {
    return await callback();
  } finally {
    globalThis.fetch = original;
  }
}

test("rejects authority overrides and malformed encoded paths before fetching", async () => {
  const invalidPaths = [
    "//example.com/",
    "///example.com/",
    "/%2F%2Fexample.com/",
    "/%5C%5Cexample.com/",
    "/%ZZ",
    "/%00"
  ];
  let fetchCalls = 0;

  await withFetch(async () => {
    fetchCalls += 1;
    throw new Error("fetch must not run for a rejected path");
  }, async () => {
    for (const path of invalidPaths) {
      const response = await worker.fetch(new Request(EDGE + path));
      assert.equal(response.status, 400, path);
      assert.equal(await response.text(), "Bad Request", path);
    }
  });

  assert.equal(fetchCalls, 0);
});

test("pins normal requests to the Render origin and forwards only allowlisted headers", async () => {
  let upstreamRequest;
  await withFetch(async (request) => {
    upstreamRequest = request;
    return new Response("upstream-ok", {
      status: 200,
      headers: { "content-type": "text/plain" }
    });
  }, async () => {
    const request = new Request(EDGE + "/health?check=1", {
      headers: {
        authorization: "Bearer test-token",
        cookie: "session=must-not-forward",
        origin: "https://console.example.test",
        "x-omnis-tenant": "tenant-test",
        "x-forwarded-host": "attacker.example",
        "x-forwarded-proto": "http",
        forwarded: "for=127.0.0.1;host=attacker.example"
      }
    });
    const response = await worker.fetch(request);

    assert.equal(response.status, 200);
    assert.equal(await response.text(), "upstream-ok");
    assert.equal(new URL(upstreamRequest.url).origin, ORIGIN);
    assert.equal(upstreamRequest.url, ORIGIN + "/health?check=1");
    assert.equal(upstreamRequest.headers.get("authorization"), "Bearer test-token");
    assert.equal(upstreamRequest.headers.get("x-omnis-tenant"), "tenant-test");
    assert.equal(upstreamRequest.headers.get("origin"), "https://console.example.test");
    assert.equal(upstreamRequest.headers.get("cookie"), null);
    assert.equal(upstreamRequest.headers.get("forwarded"), null);
    assert.equal(upstreamRequest.headers.get("x-forwarded-host"), new URL(EDGE).host);
    assert.equal(upstreamRequest.headers.get("x-forwarded-proto"), "https");
    assert.equal(response.headers.get("x-omnis-edge"), "cloudflare");
    assert.equal(response.headers.get("cache-control"), "no-store");
    assert.equal(response.headers.get("x-content-type-options"), "nosniff");
  });
});

test("preserves streamed POST bodies while keeping the upstream origin fixed", async () => {
  let upstreamRequest;
  await withFetch(async (request) => {
    upstreamRequest = request;
    return new Response("accepted", { status: 202 });
  }, async () => {
    const request = new Request(EDGE + "/v1/assistant/message", {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ prompt: "test" })
    });
    const response = await worker.fetch(request);

    assert.equal(response.status, 202);
    assert.equal(upstreamRequest.method, "POST");
    assert.equal(new URL(upstreamRequest.url).origin, ORIGIN);
    assert.equal(
      await upstreamRequest.text(),
      JSON.stringify({ prompt: "test" })
    );
  });
});


test("Wrangler config pins the account and privacy-preserving observability settings", () => {
  const config = readFileSync(new URL("./wrangler.toml", import.meta.url), "utf8");
  assert.match(config, /^name = "omnis-edge"$/m);
  assert.match(config, /^main = "worker.mjs"$/m);
  assert.match(config, /^compatibility_date = "2026-12-13"$/m);
  assert.match(config, /^account_id = "8501d3eeac693b7ada630058ee5e081a"$/m);
  assert.equal((config.match(/^workers_dev = true$/gm) ?? []).length, 1);
  assert.match(config, /^preview_urls = false$/m);
  assert.match(config, /^logpush = false$/m);
  assert.match(config, /^redact_query_string = true$/m);
  assert.match(config, /^invocation_logs = true$/m);
  assert.match(config, /^persist = true$/m);
  assert.match(config, /^\[observability\.traces\]$/m);
  assert.match(config, /^enabled = false$/m);
});

import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { test } from "node:test";

const source = await readFile(new URL("./worker.js", import.meta.url), "utf8");
const moduleUrl = `data:text/javascript;base64,${Buffer.from(source).toString("base64")}`;
const worker = (await import(moduleUrl)).default;
const EDGE = "https://omnis-edge.example.workers.dev";

test("rejects network-path and ambiguous path forms without fetching", async () => {
  const originalFetch = globalThis.fetch;
  let fetchCount = 0;
  globalThis.fetch = async () => {
    fetchCount += 1;
    return new Response("unexpected");
  };
  try {
    for (const path of [
      "//example.com/",
      "///example.com/",
      "/%2F%2Fexample.com/",
      "/%2f%2fexample.com/",
      "/%2F%2Fexample.com:443/",
      "/%2e%2e//example.com/",
      "/%5Cexample.com/",
      "/%5C%5Cexample.com/",
      "/%00example.com/",
      "/%ZZ"
    ]) {
      const response = await worker.fetch(new Request(EDGE + path));
      assert.equal(response.status, 400, path);
    }
    assert.equal(fetchCount, 0);
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test("routes normal API requests to the fixed origin and preserves required auth", async () => {
  const originalFetch = globalThis.fetch;
  let upstream;
  globalThis.fetch = async (request) => {
    upstream = request;
    return new Response("ok", { status: 200 });
  };
  try {
    const request = new Request(EDGE + "/v1/identity/me?probe=1", {
      headers: {
        authorization: "Bearer test-token",
        "x-omnis-tenant": "tenant-test",
        accept: "application/json",
        cookie: "session=must-not-forward",
        "x-api-key": "must-not-forward"
      }
    });
    const response = await worker.fetch(request);
    assert.equal(response.status, 200);
    assert.equal(await response.text(), "ok");
    assert.equal(upstream.url, "https://omnis-api-p51m.onrender.com/v1/identity/me?probe=1");
    assert.equal(upstream.headers.get("authorization"), "Bearer test-token");
    assert.equal(upstream.headers.get("x-omnis-tenant"), "tenant-test");
    assert.equal(upstream.headers.get("cookie"), null);
    assert.equal(upstream.headers.get("x-api-key"), null);
    assert.equal(response.headers.get("x-omnis-edge"), "cloudflare");
    assert.equal(response.headers.get("cache-control"), "no-store");
  } finally {
    globalThis.fetch = originalFetch;
  }
});

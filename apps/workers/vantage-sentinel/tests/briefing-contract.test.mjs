import assert from "node:assert/strict";
import test from "node:test";

import { unwrapBriefingResponse } from "../src/briefing.js";
import worker from "../src/worker.js";

const briefing = {
  createdAt: "2026-11-30T03:00:00.000Z",
  capturedAt: "2026-11-30T02:45:00.000Z",
  provider: "openai",
  model: "gpt-4o-mini",
  status: "generated",
  text: JSON.stringify({
    headline: "Service desk operational",
    summary: "All observed checks are passing.",
    actions: [],
  }),
  errorCode: "",
};

test("dashboard unwraps the successful API envelope", () => {
  assert.deepEqual(unwrapBriefingResponse({ ok: true, briefing }), briefing);
});

test("dashboard handles a successful empty-state envelope", () => {
  assert.equal(unwrapBriefingResponse({ ok: false, briefing: null }), null);
});

test("dashboard handles an unavailable/error envelope without treating it as a record", () => {
  assert.equal(
    unwrapBriefingResponse({ ok: false, error: "Database unavailable" }),
    null,
  );
});

test("dashboard continues to accept a direct briefing record", () => {
  assert.deepEqual(unwrapBriefingResponse(briefing), briefing);
});

test("GET /api/briefing returns the documented envelope for a record", async () => {
  const env = {
    DB: {
      prepare() {
        return {
          async first() {
            return {
              created_at: briefing.createdAt,
              captured_at: briefing.capturedAt,
              provider: briefing.provider,
              model: briefing.model,
              status: briefing.status,
              text: briefing.text,
              error_code: briefing.errorCode,
            };
          },
        };
      },
    },
  };

  const response = await worker.fetch(
    new Request("https://sentinel.example/api/briefing"),
    env,
  );
  assert.equal(response.status, 200);
  assert.deepEqual(await response.json(), { ok: true, briefing });
});

test("GET /api/briefing returns a null briefing when no record exists", async () => {
  const response = await worker.fetch(
    new Request("https://sentinel.example/api/briefing"),
    {},
  );
  assert.equal(response.status, 200);
  assert.deepEqual(await response.json(), { ok: false, briefing: null });
});

test("GET /api/briefing returns a safe 500 response when D1 is unavailable", async () => {
  const env = {
    DB: {
      prepare() {
        return {
          async first() {
            throw new Error("database internals must not leak");
          },
        };
      },
    },
  };

  const response = await worker.fetch(
    new Request("https://sentinel.example/api/briefing"),
    env,
  );
  assert.equal(response.status, 500);
  assert.deepEqual(await response.json(), {
    ok: false,
    error: "The control plane could not complete this request.",
  });
});

test("POST /api/refresh rejects requests without the operator bearer token", async () => {
  const response = await worker.fetch(
    new Request("https://sentinel.example/api/refresh", { method: "POST" }),
    { SENTINEL_ADMIN_TOKEN: "configured-token" },
  );
  assert.equal(response.status, 401);
  assert.deepEqual(await response.json(), {
    ok: false,
    error: "Unauthorized",
  });
});

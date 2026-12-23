import test from "node:test";
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { fileURLToPath } from "node:url";

const sourcePath = fileURLToPath(new URL("../src/lib/office/api.ts", import.meta.url));

test("public office cron response exposes only classified non-sensitive fields", async () => {
  const source = await readFile(sourcePath, "utf8");
  const start = source.indexOf("export const runOfficeCron =");
  const end = source.indexOf("/** Constant-time string compare", start);
  assert.notEqual(start, -1, "runOfficeCron must exist");
  assert.notEqual(end, -1, "runOfficeCron block must be bounded");
  const handler = source.slice(start, end);

  assert.match(handler, /status: "completed"/);
  assert.match(handler, /reason: "unauthorized"/);
  assert.match(handler, /reason: "autonomy_disabled"/);
  assert.match(handler, /reason: "run_failed"/);
  assert.match(handler, /return \{ ok: true, status: "completed" \}/);
  assert.match(handler, /appendAudit\("office_tick".*result\.detail/);
  assert.doesNotMatch(handler, /ranAt:|planned:|executed:|escalated:|blocked:|failed:|owner:|note:|detail: result\.detail/);
  assert.doesNotMatch(handler, /reason: result\.detail|error\.message/);
});

test("cron HTTP route never serializes detailed execution data", async () => {
  const routePath = fileURLToPath(new URL("../src/routes/api/cron/floor.ts", import.meta.url));
  const route = await readFile(routePath, "utf8");

  assert.match(route, /Response\.json\(\{ ok: true, status: "completed" \}\)/);
  assert.match(route, /reason: "run_failed"/);
  assert.doesNotMatch(route, /result\.(ranAt|planned|executed|escalated|blocked|failed|ran|detail)/);
  assert.doesNotMatch(route, /owner:|note:/);
});

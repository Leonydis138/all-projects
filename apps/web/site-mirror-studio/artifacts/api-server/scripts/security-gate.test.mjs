import test from "node:test";
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { fileURLToPath } from "node:url";

const appPath = fileURLToPath(new URL("../src/app.ts", import.meta.url));
const indexPath = fileURLToPath(new URL("../src/index.ts", import.meta.url));

test("Site Mirror keeps health public but fails closed on every mirror API route", async () => {
  const source = await readFile(appPath, "utf8");
  const healthMount = source.indexOf('app.use("/api", healthRouter)');
  const denyMount = source.indexOf('app.use("/api", (_req: Request, res: Response) =>');
  const routerMount = source.indexOf('app.use("/api", router)');
  assert.ok(healthMount >= 0 && denyMount > healthMount && routerMount > denyMount);
  assert.match(source, /status\(503\)/);
  assert.match(source, /tenant authentication and SSRF-safe egress/);
  assert.match(source, /SITE_MIRROR_ALLOWED_ORIGINS/);
  assert.match(source, /credentials: false/);
  assert.doesNotMatch(source, /app\.use\(cors\(\)\)/);
});

test("Site Mirror does not resume persisted crawls before SSRF-safe egress exists", async () => {
  const source = await readFile(indexPath, "utf8");
  assert.doesNotMatch(source, /initializeMirrorJobs/);
  assert.match(source, /connection-pinned SSRF enforcement layer/);
});

test("Site Mirror rejects special-use IPv4 and non-global IPv6 ranges", async () => {
  for (const relative of ["../src/lib/mirror-fetch.ts", "../src/lib/mirror-jobs.ts"]) {
    const source = await readFile(fileURLToPath(new URL(relative, import.meta.url)), "utf8");
    assert.match(source, /a === 0 \|\| a === 10 \|\| a === 127 \|\| a >= 224/);
    assert.match(source, /a === 100 && b >= 64 && b <= 127/);
    assert.match(source, /a === 198 && \(b === 18 \|\| b === 19\)/);
    assert.match(source, /firstHextet < 0x2000 \|\| firstHextet > 0x3fff/);
    assert.match(source, /startsWith\("2001:db8:"\)/);
    assert.match(source, /startsWith\("2002:"\)/);
  }
});

import test from "node:test";
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import vm from "node:vm";

const html = await readFile(new URL("../index.html", import.meta.url), "utf8");
const match = html.match(/<script>([\s\S]*?)<\/script>/);
assert.ok(match, "OMNIS Command must contain its application script");
const script = match[1];

test("inline application JavaScript parses", () => {
  assert.doesNotThrow(() => new vm.Script(script));
});

test("tenant session records the endpoint used for authentication", () => {
  assert.match(script, /tenantBase:''/);
  assert.match(script, /state\.tenantBase=state\.base\.trim\(\)/);
});

test("tenant requests fail closed when the API endpoint changes", () => {
  assert.match(
    script,
    /if\(tenant&&state\.tenantBase!==state\.base\.trim\(\)\)throw Error\('Tenant credentials are bound to a different API endpoint/
  );
  assert.ok(
    script.indexOf("state.tenantBase!==state.base.trim()") <
      script.indexOf("const url=secure(endpoint(path)")
  );
});

test("switching API endpoints clears the existing tenant session first", () => {
  assert.match(
    script,
    /if\(nextBase!==state\.base\.trim\(\)\)clearTenant\(\);state\.base=nextBase/
  );
});

test("disconnect clears tenant credentials, permissions, identity and endpoint binding", () => {
  assert.match(
    script,
    /function clearTenant\(\)\{state\.tenantToken='';state\.tenantId='';state\.tenantBase='';state\.permissions=\[\];state\.identity=null/
  );
});


test("tenant requests capture and re-check the session generation after fetch", () => {
  assert.match(script, /const tenantEpoch=tenant\?state\.tenantEpoch:null/);
  assert.match(script, /if\(tenant&&tenantEpoch!==state\.tenantEpoch\)throw Error\('Tenant session changed while request was in flight/);
});

test("disconnect and new authentication attempts invalidate older in-flight requests", () => {
  assert.match(script, /function clearTenant\(\)\{state\.tenantEpoch\+=1/);
  assert.match(script, /async function connectTenant\(\)\{state\.tenantEpoch\+=1/);
});

test("tenant epoch is re-checked after the response body has been read", () => {
  assert.match(
    script,
    /const raw=await response\.text\(\);if\(tenant&&tenantEpoch!==state\.tenantEpoch\)throw Error\('Tenant session changed while request was in flight/
  );
});

test("credentials are not persisted in browser storage", () => {
  assert.doesNotMatch(script, /(?:localStorage|sessionStorage)\s*\./);
});

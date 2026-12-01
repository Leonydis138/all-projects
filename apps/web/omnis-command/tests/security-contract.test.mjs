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
    /function clearTenant\(\)\{state\.tenantEpoch\+=1;state\.tenantToken='';state\.tenantId='';state\.tenantBase='';state\.permissions=\[\];state\.identity=null/
  );
});

test("tenant responses are rejected when the session changes before or during body consumption", () => {
  assert.match(script, /tenantEpoch:0/);
  assert.match(script, /const tenantEpoch=tenant\?state\.tenantEpoch:null/);
  assert.match(script, /const response=await fetch\([\s\S]*?if\(tenant&&tenantEpoch!==state\.tenantEpoch\)throw Error\('Tenant session changed while request was in flight\.?'\);const raw=await response\.text\(\);if\(tenant&&tenantEpoch!==state\.tenantEpoch\)throw Error/);
});

test("disconnect and replacement authentication invalidate previous in-flight requests", () => {
  assert.match(script, /function clearTenant\(\)\{state\.tenantEpoch\+=1/);
  assert.match(script, /async function connectTenant\(\)\{state\.tenantEpoch\+=1/);
});

test("credentials are not persisted in browser storage", () => {
  assert.doesNotMatch(script, /(?:localStorage|sessionStorage)\s*\./);
});

test("tenant controls are disabled until the authenticated principal grants their permissions", () => {
  assert.match(html, /data-permission="evidence:read" disabled/);
  assert.match(html, /data-permission="audit:read" disabled/);
  assert.match(script, /state\.permissions\.includes\(value\)/);
  assert.match(script, /button\.disabled=!allowed/);
});

test("static code analysis requires both engineering and governance authority", () => {
  assert.match(html, /data-permissions="engineering:propose,governance:execute" disabled/);
  assert.match(script, /required\.every\(value=>state\.permissions\.includes\(value\)\)/);
  assert.match(script, /request\('\/v1\/tenant\/code-analysis',\{method:'POST'/);
  assert.match(script, /request\('\/v1\/tenant\/code-analysis',\{tenant:true\}\)/);
});

test("tenant reconnect clears old authority before authentication completes", () => {
  assert.match(script, /state\.permissions=\[\];state\.identity=null;state\.jobs=\[\];clearAnalysisDraft\(\);syncPermissionControls\(\)/);
  assert.match(script, /clearTenant\(\);setStatus\('tenantIdentity','Tenant connection failed:/);
});

test("code analysis enforces UTF-8 byte limits and never injects returned findings as HTML", () => {
  assert.match(script, /new TextEncoder\(\)\.encode\(code\)\.length/);
  assert.match(script, /bytes>65536/);
  assert.doesNotMatch(script, /\.innerHTML\s*=/);
  assert.match(script, /source_executed!==false/);
  assert.match(script, /source_modified!==false/);
});

test("operator language choices cover every backend static-analysis adapter", () => {
  for (const language of ["python", "javascript", "typescript", "jsx", "tsx", "java", "go", "rust", "c", "cpp", "csharp", "ruby", "php", "sql", "shell"]) {
    assert.match(html, new RegExp(`<option value="${language}"`));
  }
});

test("disconnect and tenant reconnect clear source drafts from the previous session", () => {
  assert.match(script, /function clearAnalysisDraft\(\)\{\$\('analysisCode'\)\.value='';/);
  assert.match(script, /function clearTenant\(\)[\s\S]*?clearAnalysisDraft\(\)/);
  assert.match(script, /async function connectTenant\(\)[\s\S]*?clearAnalysisDraft\(\)/);
});

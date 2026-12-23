import test from "node:test";
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { fileURLToPath } from "node:url";
import path from "node:path";

const workflowPath = fileURLToPath(
  new URL("../.github/workflows/office-scheduler.yml", import.meta.url),
);

test("office scheduler never logs response bodies or forwards bearer tokens across redirects", async () => {
  const workflow = await readFile(workflowPath, "utf8");

  assert.match(workflow, /--max-redirs 0/);
  assert.doesNotMatch(workflow, /curl[^\n]*\s-L\b/);
  assert.doesNotMatch(workflow, /cat\s+response\.txt/);
  assert.doesNotMatch(workflow, /response\.txt\s*>>\s*\$GITHUB_STEP_SUMMARY/);
  assert.match(workflow, /mktemp/);
  assert.match(workflow, /trap .*rm -f/);
});

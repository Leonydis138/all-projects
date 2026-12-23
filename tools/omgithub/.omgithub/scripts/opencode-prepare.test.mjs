import test from 'node:test';
import assert from 'node:assert/strict';
import { prepareRequest } from './opencode-prepare.mjs';

const repository = 'example/project';
const issue = {
  number: 1,
  state: 'open',
  title: 'Trusted automation request',
  body: 'Run the requested task safely.',
  user: { login: 'requester' },
  labels: [{ name: 'OpenCode' }],
};
const event = {
  repository: { full_name: repository },
  action: 'opened',
  issue,
  sender: { login: 'dispatcher' },
};
const baseEnv = {
  GITHUB_REPOSITORY: repository,
  GITHUB_EVENT_NAME: 'issues',
  GITHUB_REF: 'refs/heads/main',
  GH_TOKEN: 'test-token',
};

function fakeGitHub({ permissions = {}, labels = issue.labels } = {}) {
  const calls = [];
  const fetcher = async (input) => {
    const url = new URL(input);
    calls.push(url.pathname);
    if (url.pathname === `/repos/${repository}`) {
      return Response.json({ full_name: repository, default_branch: 'main' });
    }
    if (url.pathname === `/repos/${repository}/issues/1`) {
      return Response.json({ ...issue, labels });
    }
    if (url.pathname.startsWith(`/repos/${repository}/collaborators/`)) {
      const login = decodeURIComponent(url.pathname.split('/').at(-2));
      return Response.json({ permission: permissions[login] || 'read' });
    }
    if (url.pathname === `/repos/${repository}/branches/main`) {
      return Response.json({ commit: { sha: 'a'.repeat(40) } });
    }
    throw new Error(`Unexpected GitHub API request: ${url.pathname}`);
  };
  return { fetcher, calls };
}

test('requires the OpenCode label before authorizing a request', async () => {
  const { fetcher, calls } = fakeGitHub({ labels: [] });
  const result = await prepareRequest(event, baseEnv, fetcher);
  assert.equal(result.approved, 'false');
  assert.equal(calls.some(path => path.includes('/collaborators/')), false);
});

test('rejects an untrusted issue author even when dispatched by a trusted collaborator', async () => {
  const { fetcher } = fakeGitHub({ permissions: { dispatcher: 'write', requester: 'read' } });
  await assert.rejects(
    prepareRequest(event, baseEnv, fetcher),
    /Only trusted repository collaborators with write access may start OpenCode/,
  );
});

test('rejects an untrusted dispatcher even when the issue author is trusted', async () => {
  const { fetcher } = fakeGitHub({ permissions: { dispatcher: 'read', requester: 'write' } });
  await assert.rejects(
    prepareRequest(event, baseEnv, fetcher),
    /Only trusted repository collaborators with write access may start OpenCode/,
  );
});

test('approves only when both requester and dispatcher are trusted collaborators', async () => {
  const { fetcher } = fakeGitHub({ permissions: { dispatcher: 'maintain', requester: 'write' } });
  const result = await prepareRequest(event, baseEnv, fetcher);
  assert.equal(result.approved, 'true');
  assert.equal(result.issue_number, '1');
  assert.equal(result.target_sha, 'a'.repeat(40));
});

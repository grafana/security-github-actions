import assert from 'node:assert/strict';
import { test } from 'node:test';
import { prepareRelease } from './prepare-release.mjs';

const sha = 'a'.repeat(40);
const notFound = () => {
  throw Object.assign(new Error('Not found'), { status: 404 });
};

function fixture(overrides = {}) {
  const writes = [];
  let mainReads = 0;
  const checks = overrides.checks ?? [
    {
      name: 'Release tooling tests',
      app: { slug: 'github-actions' },
      status: 'completed',
      conclusion: 'success',
      check_suite: { id: 1 },
    },
    {
      name: 'Prepare draft release',
      status: 'in_progress',
      conclusion: null,
      check_suite: { id: 2 },
    },
  ];
  const listChecks = Symbol('listChecks');
  const listStatuses = Symbol('listStatuses');
  const listReleases = Symbol('listReleases');
  const github = {
    rest: {
      git: {
        getRef: async ({ ref }) => {
          if (ref === 'heads/main') {
            mainReads += 1;
            return { data: { object: { sha: overrides.main?.(mainReads) ?? sha } } };
          }
          if (overrides.tagError) {
            throw overrides.tagError;
          }
          if (overrides.tagExists) {
            return { data: { object: { sha } } };
          }
          return notFound();
        },
      },
      actions: {
        getWorkflowRun: async () => ({ data: { check_suite_id: 2 } }),
      },
      checks: { listForRef: listChecks },
      repos: {
        listReleases,
        listCommitStatusesForRef: listStatuses,
        createRelease: async (release) => {
          writes.push(release);
          return { data: { ...release, html_url: 'https://example.com/release' } };
        },
      },
    },
    paginate: async (endpoint, options) => {
      assert.equal(options.per_page, 100);
      if (endpoint === listChecks) {
        assert.equal(options.filter, 'latest');
        assert.equal(options.ref, sha);
        return checks;
      }
      if (endpoint === listStatuses) {
        return overrides.statuses ?? [];
      }
      assert.equal(endpoint, listReleases);
      return overrides.releases ?? [];
    },
  };
  return {
    writes,
    input: {
      github,
      context: {
        repo: { owner: 'grafana', repo: 'security-github-actions' },
        ref: 'refs/heads/main',
        eventName: 'workflow_dispatch',
        sha,
        runId: 123,
        ...overrides.context,
      },
      version: 'v1.0.0',
      sha,
    },
  };
}

test('creates only a draft for the exact main commit with generated notes', async () => {
  const { input, writes } = fixture();
  const release = await prepareRelease(input);
  assert.equal(writes.length, 1);
  assert.deepEqual(writes[0], {
    owner: 'grafana',
    repo: 'security-github-actions',
    tag_name: 'v1.0.0',
    target_commitish: sha,
    name: 'v1.0.0',
    body: `Target commit: ${sha}\n\nVerify release immutability is enabled before publishing. Publishing does not promote organization rulesets.`,
    draft: true,
    prerelease: false,
    generate_release_notes: true,
  });
  assert.equal(release.html_url, 'https://example.com/release');
});

for (const version of ['v1', 'v1.0', '1.0.0', 'v01.0.0', 'v1.0.0-rc.1', 'v1.0.0\n', '', undefined]) {
  test(`rejects invalid version ${JSON.stringify(version)} without writing`, async () => {
    const { input, writes } = fixture();
    await assert.rejects(prepareRelease({ ...input, version }), /exact version/);
    assert.equal(writes.length, 0);
  });
}

for (const invalidSha of ['main', 'abc1234', 'A'.repeat(40), `${sha}\n`, undefined]) {
  test(`rejects invalid SHA ${JSON.stringify(invalidSha)} without writing`, async () => {
    const { input, writes } = fixture();
    await assert.rejects(prepareRelease({ ...input, sha: invalidSha }), /40-character/);
    assert.equal(writes.length, 0);
  });
}

const rejectedCases = [
  ['a different branch', { context: { ref: 'refs/heads/feature' } }, /from main/],
  ['a tag ref', { context: { ref: 'refs/tags/v1.0.0' } }, /from main/],
  ['an automatic event', { context: { eventName: 'push' } }, /workflow_dispatch/],
  ['an old commit', { main: () => 'b'.repeat(40) }, /current main/],
  ['a stale workflow run', { context: { sha: 'b'.repeat(40) } }, /workflow commit/],
  ['main changing during validation', { main: (reads) => reads === 1 ? sha : 'b'.repeat(40) }, /current main/],
  ['an existing tag', { tagExists: true }, /tag already exists/],
  ['a tag lookup permission error', { tagError: Object.assign(new Error('Forbidden'), { status: 403 }) }, /Forbidden/],
  ['an existing draft', { releases: [{ tag_name: 'v1.0.0', draft: true }] }, /already uses/],
  ['an existing release', { releases: [{ tag_name: 'v1.0.0', draft: false }] }, /already uses/],
  ['no checks', { checks: [] }, /successful Release tooling tests/],
  ['pending commit status', { statuses: [{ context: 'external-ci', state: 'pending' }] }, /commit status/],
  ['failed commit status', { statuses: [{ context: 'external-ci', state: 'failure' }] }, /commit status/],
];
for (const [name, overrides, message] of rejectedCases) {
  test(`rejects ${name} without writing`, async () => {
    const { input, writes } = fixture(overrides);
    await assert.rejects(prepareRelease(input), message);
    assert.equal(writes.length, 0);
  });
}

for (const [status, conclusion] of [
  ['queued', null],
  ['in_progress', null],
  ['completed', 'failure'],
  ['completed', 'cancelled'],
  ['completed', 'timed_out'],
  ['completed', 'action_required'],
]) {
  test(`rejects an additional check with ${status}/${conclusion}`, async () => {
    const { input, writes } = fixture();
    const paginate = input.github.paginate;
    input.github.paginate = async (endpoint, options) => {
      const result = await paginate(endpoint, options);
      if (endpoint === input.github.rest.checks.listForRef) {
        return [...result, { status, conclusion, check_suite: { id: 3 } }];
      }
      return result;
    };
    await assert.rejects(prepareRelease(input), /every target check/);
    assert.equal(writes.length, 0);
  });
}

test('does not accept skipped tests or a check from another app', async () => {
  for (const change of [{ conclusion: 'skipped' }, { app: { slug: 'another-app' } }]) {
    const { input, writes } = fixture({
      checks: [{
        name: 'Release tooling tests',
        app: { slug: 'github-actions' },
        status: 'completed',
        conclusion: 'success',
        check_suite: { id: 1 },
        ...change,
      }],
    });
    await assert.rejects(prepareRelease(input), /successful Release tooling tests/);
    assert.equal(writes.length, 0);
  }
});

test('uses the latest status for each context, not a superseded failure', async () => {
  const { input, writes } = fixture({
    statuses: [
      { context: 'external-ci', state: 'success' },
      { context: 'external-ci', state: 'failure' },
    ],
  });
  await prepareRelease(input);
  assert.equal(writes.length, 1);
});

test('allows neutral and skipped ancillary checks after the tests succeed', async () => {
  const { input, writes } = fixture();
  const paginate = input.github.paginate;
  input.github.paginate = async (endpoint, options) => {
    const result = await paginate(endpoint, options);
    if (endpoint === input.github.rest.checks.listForRef) {
      return [
        ...result,
        ...['neutral', 'skipped'].map((conclusion) => ({
          status: 'completed', conclusion, check_suite: { id: 3 },
        })),
      ];
    }
    return result;
  };
  await prepareRelease(input);
  assert.equal(writes.length, 1);
});

export async function prepareRelease({ github, context, version, sha }) {
  if (context.ref !== 'refs/heads/main' || context.eventName !== 'workflow_dispatch') {
    throw new Error('Prepare releases only with workflow_dispatch from main.');
  }
  if (!/^v(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$/.test(version ?? '')) {
    throw new Error('Use an exact version such as v1.0.0, without a prerelease or moving alias.');
  }
  if (!/^[a-f0-9]{40}$/.test(sha ?? '')) {
    throw new Error('Use a full lowercase 40-character commit SHA.');
  }

  const repo = context.repo;
  const assertCurrentMain = async () => {
    const { data: main } = await github.rest.git.getRef({ ...repo, ref: 'heads/main' });
    if (main.object.sha !== sha || context.sha !== sha) {
      throw new Error('The target must match both current main and the workflow commit. Start a new run.');
    }
  };
  await assertCurrentMain();

  const assertMissing = async (request, message) => {
    try {
      await request();
    } catch (error) {
      if (error.status === 404) {
        return;
      }
      throw error;
    }
    throw new Error(message);
  };
  await assertMissing(
    () => github.rest.git.getRef({ ...repo, ref: `tags/${version}` }),
    'This tag already exists. Choose a new version; tags are never overwritten.',
  );
  const releases = await github.paginate(github.rest.repos.listReleases, {
    ...repo,
    per_page: 100,
  });
  if (releases.some((release) => release.tag_name === version)) {
    throw new Error('A draft or published release already uses this version. Choose a new version.');
  }

  const { data: run } = await github.rest.actions.getWorkflowRun({
    ...repo,
    run_id: context.runId,
  });
  const checks = await github.paginate(github.rest.checks.listForRef, {
    ...repo,
    ref: sha,
    filter: 'latest',
    per_page: 100,
  });
  const candidateChecks = checks.filter((check) => check.check_suite.id !== run.check_suite_id);
  if (!candidateChecks.some((check) =>
    check.name === 'Release tooling tests' &&
    check.app?.slug === 'github-actions' &&
    check.status === 'completed' &&
    check.conclusion === 'success'
  )) {
    throw new Error('The target needs successful Release tooling tests from GitHub Actions.');
  }
  if (candidateChecks.some((check) =>
    check.status !== 'completed' || !['success', 'neutral', 'skipped'].includes(check.conclusion)
  )) {
    throw new Error('Wait until every target check completes without failure.');
  }
  const statuses = await github.paginate(github.rest.repos.listCommitStatusesForRef, {
    ...repo,
    ref: sha,
    per_page: 100,
  });
  const latestStatuses = new Map();
  for (const status of statuses) {
    if (!latestStatuses.has(status.context)) {
      latestStatuses.set(status.context, status);
    }
  }
  if ([...latestStatuses.values()].some((status) => status.state !== 'success')) {
    throw new Error('Wait until every target commit status succeeds.');
  }

  await assertCurrentMain();
  const { data: release } = await github.rest.repos.createRelease({
    ...repo,
    tag_name: version,
    target_commitish: sha,
    name: version,
    body: `Target commit: ${sha}\n\nVerify release immutability is enabled before publishing. Publishing does not promote organization rulesets.`,
    draft: true,
    prerelease: false,
    generate_release_notes: true,
  });
  return release;
}

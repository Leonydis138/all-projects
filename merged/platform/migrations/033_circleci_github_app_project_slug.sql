-- Accept CircleCI GitHub App project slugs as well as legacy VCS slugs.
-- The recommended Pipeline Run API uses circleci/{organization UUID}/{project UUID}
-- for GitHub App projects; migration 032 initially constrained this column to gh/ only.
ALTER TABLE omnis.tenant_circleci_pipeline_dispatch
  DROP CONSTRAINT IF EXISTS tenant_circleci_pipeline_dispatch_circleci_project_slug_check;

ALTER TABLE omnis.tenant_circleci_pipeline_dispatch
  ADD CONSTRAINT tenant_circleci_pipeline_dispatch_circleci_project_slug_check
  CHECK (
    circleci_project_slug ~ '^(gh|github|bitbucket|bb)/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$'
    OR circleci_project_slug ~
      '^circleci/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
  );

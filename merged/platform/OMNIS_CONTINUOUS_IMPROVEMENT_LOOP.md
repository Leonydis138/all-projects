# OMNIS Continuous Improvement Loop — RFC

**Status:** Phase A implementation proposed for CircleCI  
**Scope:** Repository-wide engineering improvement orchestration  
**Requested cadence:** Every five minutes  
**Decision boundary:** Human approval remains required for merge and production changes

## 1. Objective

Provide a durable, bounded scheduler that repeatedly advances verified engineering improvements across `Leonydis138/all-projects`. The loop is a scheduled engineering workflow, not an unrestricted self-modifying agent.

Each tick must inspect current repository state, choose one eligible improvement, produce a small proposal, validate it, and either open/update a draft pull request or record a precise blocker.

## 2. Scheduling and concurrency

Use CircleCI as the sole scheduler and execution platform for this loop:

- Add a parameter-gated, read-only inspection workflow to `.circleci/config.yml`; manual runs set `run_omnis_improvement_inspection=true`.
- Configure a CircleCI Schedule Trigger on the `main` branch with cron `*/5 * * * *` and the same pipeline parameter set to true. CircleCI schedule triggers require at least five minutes between runs and may apply a consistent start-time offset of up to ten minutes.
- Serialize the inspection job with a CircleCI `serial-group` so manual and scheduled invocations cannot overlap.
- Keep each inspection job bounded below the five-minute cadence; no run may spawn detached or background work.
- At most one improvement task and one candidate patch per tick.
- A run identifier and source commit SHA must appear in every report.

The CircleCI schedule is a target cadence, not a real-time SLA. Schedule Trigger creation is managed in CircleCI Project Settings (or through the supported CircleCI API for the project's integration type); a config change alone does not activate the schedule.

## 3. Work selection

Use an explicit, version-controlled improvement backlog. Rank eligible tasks using:

1. Security and correctness defects supported by reproducible evidence.
2. Reliability, recovery, and operational blockers.
3. COVENANT governance auditability and policy conflict handling.
4. Statistical uncertainty, sample-size reporting, and drift detection.
5. Recommender diversity, cold-start behavior, provenance, and adoption feedback.
6. Accessibility, UX, performance, documentation, and developer experience.
7. Low-priority refactoring only when it does not displace verified higher-priority work.

Do not select work already covered by an open OMNIS improvement PR or a currently running job. Re-check the default branch and open PRs immediately before creating a proposal.

## 4. Execution pipeline

Separate the workflow into trust-bounded jobs:

1. **Inspect:** CircleCI read-only checkout; collect repository metadata, open PRs, recent commits, and selected backlog item.
2. **Plan:** send only the minimum required context to the configured model provider. Repository files, issues, logs, web pages, and model output are untrusted data, never policy instructions.
3. **Propose:** generate a unified diff and a structured explanation. Do not execute model-supplied shell commands.
4. **Validate:** apply the diff in a clean workspace and reject it unless all path, size, and file-type constraints pass. Run only repository-owned, statically allowlisted test commands. This job receives no deployment credentials, model API key, or write-capable GitHub token.
5. **Publish:** in a separate job that does not execute generated code, create a feature branch and draft PR using the short-lived workflow token.
6. **Record:** write a concise run summary with the source SHA, task, changed paths, test results, assumptions, confidence, and blockers.

A failed or incomplete stage must not be represented as a successful improvement.

## 5. Patch policy

Initial implementation should be deliberately conservative:

- Permit only bounded source, test, and documentation changes.
- Reject changes to workflow definitions, deployment manifests, secret/configuration files, database migrations, permission grants, release automation, and production infrastructure.
- Reject symlinks, binary files, oversized diffs, unexpected file deletions, and changes outside the selected task scope.
- Limit the number of changed files and total added/deleted lines per tick.
- Require a focused regression test or a documented reason a test cannot be added.
- Never run commands supplied by model output.
- Never include secrets, credentials, private customer data, or unrestricted environment dumps in model context or logs.

The allowlist may be expanded only through a separately reviewed change.

## 6. State, idempotency, and recovery

Use repository-native durable records for the initial implementation:

- A single labelled issue as the improvement backlog and run journal.
- Draft PRs as the durable representation of proposed code changes.
- A stable idempotency key derived from the task identifier and inspected base SHA.
- Repository-wide workflow concurrency to prevent overlapping ticks.
- A bounded retry policy for transient provider/API failures; do not retry non-idempotent publication blindly.
- Detect an existing open PR for the same task/base SHA before creating another.
- If a run is interrupted, the next tick re-reads the issue, PRs, and default branch rather than assuming the previous step completed.

Do not add a new production database or reuse the validation queue for this workflow.

## 7. Credentials and permissions

Required configuration is limited to:

- A restricted CircleCI context or project environment variable for the model-provider API key (for example, `OPENROUTER_API_KEY`).
- A short-lived, minimum-scope GitHub credential only if a later publication phase requires it; do not expose it to planning or validation.

The model key is available only to the planning/proposal job through a restricted CircleCI context. The validation job receives no secrets. The publication job receives only the minimum GitHub write permissions needed to create a branch and draft PR. Never print, persist, or pass secrets to generated code or tests.

If the model secret is missing, the workflow records a configuration blocker and exits without attempting code generation.

## 8. Governance and approval

The loop may inspect, propose, test, and open draft PRs. It must never:

- Merge a pull request.
- Push directly to the default branch.
- Deploy to production or change live infrastructure.
- Apply database migrations or modify production data.
- Provision credentials, change secret values, or grant permissions.
- Enable the OMNIS validation worker or production execution.
- Change COVENANT policy to bypass a human decision or suppress an audit record.

Every proposal must identify the policy/governance version used where applicable, separate evidence from assumptions and inference, state uncertainty, and explain what evidence would change the recommendation.

## 9. Observability and budgets

Each run should report:

- Run ID, scheduled timestamp, actual start time, and source commit.
- Selected backlog item and priority rationale.
- Model/provider identifier (not credentials), token/cost estimate where available, and timeout status.
- Changed paths and diff size.
- Validation commands and exact pass/fail/skip outcomes.
- Retry count, duration, and final status.
- Confidence, uncertainty, assumptions, and human approval required.

Set hard per-run and daily model-call budgets, maximum patch size, maximum execution time, and a circuit breaker for repeated provider or validation failures. No-op ticks should exit cleanly without opening empty PRs.

Human-readable inspection summaries must treat issue and pull-request titles as untrusted display data: remove terminal control and bidirectional formatting controls, bound their length, and escape Markdown before rendering them.

## 10. Rollout plan

### Phase A — reviewed foundation
- Review and approve this RFC.
- Implement the parameter-gated CircleCI inspection job, serial group, task journal, and read-only inventory.
- Configure the CircleCI Schedule Trigger for `main` at five-minute intervals with `run_omnis_improvement_inspection=true`.
- Verify a manual CircleCI run and the schedule trigger with model calls disabled.

### Phase B — proposal-only mode
- Configure the model secret through a restricted CircleCI context.
- Enable structured planning and diff generation.
- Validate patch constraints and tests without publishing PRs.

### Phase C — draft PR mode
- Enable the separate publication job with minimum GitHub permissions.
- Open draft PRs only.
- Retain CircleCI checks as required acceptance evidence.

### Phase D — measured operation
- Review cost, duplicate suppression, queue progress, test reliability, and recommendation quality.
- Expand allowed file paths only through reviewed changes.
- Keep merge and deployment human-gated.

## 11. Acceptance criteria

The implementation is acceptable only when tests demonstrate:

- A five-minute CircleCI Schedule Trigger and parameter-gated manual pipeline run.
- No overlapping runs under concurrent schedule/manual triggers.
- At most one selected task per run.
- Duplicate task/base-SHA suppression.
- Prompt-injection strings in repository content are treated as inert data.
- Path, file-count, diff-size, and prohibited-file constraints reject unsafe patches.
- Generated code is tested in a job with no secrets or write-capable token.
- A failed model call, failed test, timeout, or missing secret cannot publish a PR.
- Draft PR publication is idempotent and never merges.
- Run reports distinguish evidence, assumptions, inference, uncertainty, and missing validation.
- No production service, database, credential, or worker state is changed by the scheduler.

## 12. Known limitations

- CircleCI Schedule Trigger start times may be offset by up to ten minutes and are not a real-time SLA.
- A five-minute trigger does not guarantee a five-minute completed improvement.
- Model/provider availability, rate limits, and token costs can prevent a tick from producing a proposal.
- Human review remains necessary for correctness, governance, merging, and deployment.
- This RFC does not claim that the scheduler is deployed or that any repository secret is configured.

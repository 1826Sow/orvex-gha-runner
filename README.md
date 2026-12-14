# ORVEX CI — on-demand Render runner

**Scope:** dedicated CI infrastructure for the private `1826Sow/Orvex` repository only. This public repository contains runner infrastructure, not ORVEX application code.

## Architecture v2: webhook dispatcher + disposable One-Off Job

The always-on runner loop has been replaced by this flow:

1. GitHub sends the `workflow_job` webhook when a job is queued.
2. The small Render web service verifies GitHub's HMAC signature, exact repository, private-repository flag, `orvex-ci` label, and trusted `main` branch.
3. The dispatcher calls Render's Create One-Off Job API.
4. Render starts a separate job instance from the latest successful image build. The job registers one `--ephemeral` runner, accepts one job, and exits.
5. Render deprovisions the One-Off Job instance after its command exits. There is no continuously-idle runner.

Render documents that One-Off Jobs use the base service's latest successful build and environment configuration, do not access its persistent disk, are billed per second while running, and are deprovisioned when the command exits. The dispatcher is the only continuously running service. Check current Render pricing before deployment.

## Security model and limits

- The Render web service holds the GitHub PAT, Render API key, and webhook secret. They are never printed.
- The runner supervisor runs as root and strips all three credentials from the environment passed to UID 1000 workflow processes.
- The runner installation is writable by UID 1000, but each One-Off Job is a separate disposable instance; no runner filesystem is intentionally reused between jobs.
- The dispatcher accepts only signed `workflow_job: queued` events for private `1826Sow/Orvex`, with `orvex-ci` label and `head_branch == main`; it then queries GitHub's workflow-run API and verifies `head_repository.full_name == 1826Sow/Orvex` before creating a job.
- Initial duplicate suppression is in-memory. A dispatcher restart can lose this cache; add durable idempotency before enabling high-volume or production-critical CI.
- This is not a claim that arbitrary untrusted code is safe. Keep untrusted PRs and fork workflows on GitHub-hosted runners. Protect `main`, require review, and restrict workflow-file changes.
- The Render API's documented Create Job body exposes `startCommand` and optional `planId`; job environment is inherited from the base service. The supervisor therefore must scrub privileged variables before launching the runner process.

## Required Render configuration

Create the web service from this repository's Blueprint, then set these secrets in the Render dashboard (never in Git):

- `GITHUB_PAT`: fine-grained PAT, resource owner `1826Sow`, selected repository only `Orvex`, Repository permissions `Administration: Read and write`, short expiry.
- `GITHUB_WEBHOOK_SECRET`: a long random secret; use the same value in the GitHub webhook configuration.
- `RENDER_API_KEY`: Render API key limited to the required workspace/service scope if available.
- `RENDER_BASE_SERVICE_ID`: ID of the deployed `orvex-ci-dispatcher` service (the base service for One-Off Jobs).

Add a GitHub repository webhook on `1826Sow/Orvex` pointing to `https://<render-service-host>/github-webhook`, with the same secret and only the `Workflow jobs` event selected. Do not share any secret in chat.

## Workflow routing

Only a trusted workflow on `main` should request the runner:

```yaml
runs-on: [self-hosted, linux, x64, orvex-ci]
```

The dispatcher refuses jobs whose head branch is not `main`. Do not send pull-request or fork code to this runner.

## Validation status

Static checks can validate syntax and policy wiring, but they do not prove a Render build, webhook delivery, GitHub registration, Podman operation, or successful workflow. Before production use, verify:

1. Docker image build succeeds and the runner release checksum remains correct.
2. Dispatcher health check returns 200.
3. Invalid webhook signatures return 401; unrelated repos, branches, events, and labels are rejected.
4. A trusted queued job creates exactly one Render One-Off Job.
5. The job runs as UID 1000, cannot read root supervisor environment, completes one harmless job, and is deprovisioned.
6. Rootless Podman build/run works on the chosen Render plan.
7. Job timeout, failed workflow, cancellation, and dispatcher restart behavior are tested.
8. GitHub webhook delivery retries do not create duplicate jobs in the production configuration; replace in-memory dedupe with durable idempotency before broad rollout.

No Render service has been deployed and no credentials have been created or stored by this repository.

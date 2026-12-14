# ORVEX CI — on-demand Render runner

**Scope:** dedicated CI infrastructure for the private `1826Sow/Orvex` repository only. This public repository contains runner infrastructure, not ORVEX application code.

## Architecture v3: webhook dispatcher + disposable One-Off Job

1. GitHub sends a `workflow_job` webhook when a job is queued.
2. The Render web service verifies the HMAC signature, exact private repository, `orvex-ci` label, and `main` branch.
3. It queries GitHub's workflow-run API and confirms either a push to `main` or a same-repository `pull_request` targeting `main`; fork PRs and other events are rejected.
4. It atomically reserves the GitHub workflow-job ID in Render Key Value (Redis-compatible) using `SET NX`.
5. It calls Render's Create One-Off Job API.
6. Each job instance registers one `--ephemeral` runner, accepts one job, exits, and is deprovisioned.

Render One-Off Jobs use the base service's latest successful build and environment snapshot, are billed per second while running, and are deprovisioned when the command exits. The dispatcher remains active; runner compute is created only for queued jobs. See Render's One-Off Jobs documentation.

## Persistent idempotency and delivery semantics

- The dispatcher requires `REDIS_URL` pointing to a Render Key Value instance in the same region.
- Use a **paid** Key Value plan with **Journal + Snapshot** persistence. Free Key Value has no persistence and is not acceptable for the production deduplication guarantee.
- The dispatcher reserves each `workflow_job.id` atomically for seven days. Duplicate webhook deliveries and concurrent dispatcher requests cannot create a second runner for the same job ID.
- If Render returns any definite 4xx rejection (including 429), the reservation is released so an operator can safely redeliver the failed GitHub webhook. **GitHub does not automatically redeliver failed webhook deliveries.** Failed deliveries must be redelivered manually (or through a separately configured recovery workflow/API process). If the network or a 5xx response leaves the create outcome ambiguous, the reservation is retained to avoid duplicate runners. Such cases require inspection of Render's One-Off Jobs page before manually clearing the Redis key; do not blindly delete it.
- This is at-most-once dispatch protection, not a fully transactional cross-provider exactly-once guarantee. GitHub and Render do not share a transaction coordinator.

## Compute plan

The dispatcher uses the current small web plan `0.5c-512mb`. One-Off Jobs request `2c-4g` (2 CPU / 4 GB RAM) for the runner, based on Render's current compute-plan identifiers. The image pins GitHub Actions runner `2.339.0` and verifies the Linux x64 archive against its SHA-256 checksum during the build. This is a starting point, not proof that rootless Podman will work; verify resource sizing and pricing in the Render dashboard before creating paid resources.

## Required Render configuration

Create the web service from this Blueprint and set these secrets only in Render:

- `GITHUB_PAT`: fine-grained PAT restricted to repository `Orvex`; Repository permissions **Administration: Read and write** and **Actions: Read-only**.
- `GITHUB_WEBHOOK_SECRET`: long random secret, also used in the GitHub webhook configuration.
- `RENDER_API_KEY`: Render API key with permission to create One-Off Jobs for the dispatcher service only, where supported.
- `RENDER_BASE_SERVICE_ID`: ID of the deployed `orvex-ci-dispatcher` web service.
- `REDIS_URL`: internal connection URL of a **paid, persistent** Render Key Value instance in Oregon. Create it with Journal + Snapshot persistence and a non-evicting policy. Do not expose its external URL.

Create the Key Value instance separately in Render before enabling the dispatcher. It is intentionally not auto-provisioned by this Blueprint to avoid silently creating a recurring paid resource. Use the same region (Oregon) and keep external access disabled. If internal authentication is enabled, use the authenticated internal URL.

Add a GitHub repository webhook on `1826Sow/Orvex` pointing to `https://<render-service-host>/github-webhook`, with the same secret and only the `Workflow jobs` event selected. Do not share secrets in chat.

## Workflow routing

Only trusted workflows on `main` should request the runner:

```yaml
runs-on: [self-hosted, linux, x64, orvex-ci]
```

Only same-repository pull requests targeting `main` and trusted pushes to `main` are accepted. Fork-origin pull requests and all other events are rejected. Keep workflow permissions read-only, do not expose application or production secrets to jobs, protect `main`, require review, and restrict workflow-file changes. The runner is one-off and is destroyed after one job.

## Credential boundary

The dispatcher and one-off job inherit the base service environment. The root supervisor requires the GitHub PAT to mint runner registration tokens, but removes `GITHUB_PAT`, `RENDER_API_KEY`, `GITHUB_WEBHOOK_SECRET`, `REDIS_URL`, and Render service identifiers from the environment passed to UID 1000 workflow processes. The runner account cannot access the root supervisor's process environment by design; verify this with a live security test before production.

## Validation status and release gate

Fourteen automated unit tests cover signature rejection, repository/branch/label policy, duplicate suppression, trusted push and same-repository pull-request source verification, fork/non-main-base rejection, rate-limit retry behavior, and ambiguous Render failures using mocked external services. They do not prove a real Docker build or cloud integration.

Before production:
1. Build the image on Render and confirm the pinned runner archive SHA-256.
2. The runner now performs a rootless Podman preflight and refuses to accept a workflow if Render's kernel/user-namespace restrictions do not support it; verify that this preflight succeeds on the chosen Render plan.
3. Verify secrets are absent from workflow process environments.
4. Send a real test webhook; confirm exactly one One-Off Job is created and a duplicate delivery is suppressed across a dispatcher restart.
5. Run one harmless trusted-branch job and verify runner deprovisioning.
6. Test Render 429/5xx/network ambiguity, webhook retry, timeout, cancellation, and Key Value restart recovery.
7. Confirm actual service and Key Value prices in the workspace before enabling billing. Current public list pricing is approximately $7/month for the `0.5c-512mb` web dispatcher and $10/month for the 256 MB paid Key Value tier, before runner usage; the `2c-4g` one-off runner is billed per second while active. Recheck the live workspace pricing before provisioning.

No Render service, Key Value instance, webhook, PAT, or API key has been created by this repository.

# ORVEX GitHub Actions runner for Render

**Scope:** CI worker dedicated to the private `1826Sow/Orvex` repository. This runner-infrastructure repository is currently public and contains no ORVEX application code or credentials. The runner is not intended to execute workflows from this infrastructure repository.

## Status and security boundary

This is a self-hosted CI worker prototype. Do not deploy it for untrusted pull-request code or workflows until the isolation and persistence review is complete. A one-job GitHub runner registration does **not** by itself guarantee that the Render worker container is destroyed after the job. The worker may retain modified files between jobs.

The supervisor runs as root to keep the repository administration credential out of the workflow process environment. Workflow commands run as the unprivileged `runner` user. This reduces credential exposure but is not a substitute for a fresh VM/container per job and must be validated on Render.

## Configuration

The Blueprint targets only `1826Sow/Orvex` and registers with the labels:

```text
self-hosted,linux,x64,orvex-ci
```

The Render worker is continuously running and billed while idle. It is configured for one worker / one job at a time. Confirm the current Render plan price and resource limits in the dashboard before deploying; the Standard plan is retained as a starting point for container builds.

## GitHub credential

Create a **fine-grained personal access token** in GitHub:
- Resource owner: `1826Sow`
- Repository access: **Only select repositories** → `Orvex`
- Repository permissions: **Administration: Read and write**
- Use the shortest practical expiration and rotate it before expiry.

The token is required because the supervisor calls the repository runner registration-token and remove-token REST endpoints. Do not use a token limited to `Actions: write`; that permission alone does not authorize these endpoints. Do not commit the token, put it in workflow YAML, or send it in chat.

In Render, add it as the secret environment variable `GITHUB_PAT`. The Blueprint intentionally leaves this value unsynchronized.

## Workflow integration

Only after isolation, build, runner registration, Podman, and cleanup tests pass, assign a dedicated trusted job to:

```yaml
runs-on: [self-hosted, linux, x64, orvex-ci]
```

Do not route pull requests (including same-repository branches unless explicitly trusted), fork pull requests, or other untrusted code to this runner. Configure the runner only for trusted branch workflows, protect the target branch with review requirements, and restrict who can change workflow files. Start with one harmless diagnostic job on a trusted branch. Do not change all ORVEX workflows at once.

## Required validation before production use

1. Confirm the worker starts and registers only in `1826Sow/Orvex`.
2. Verify workflow steps run as UID 1000 and cannot read the supervisor's `GITHUB_PAT` environment.
3. Test whether a job can alter the supervisor, runner installation, or state used by the next job. The current image places the runner installation in a directory writable by the runner account; therefore treat same-container reuse as a known isolation gap until a per-job disposable environment or verified reset is implemented.
4. Determine whether Render provides a fresh isolated execution environment for each job. If not, replace the loop-in-one-container design with a disposable worker per job before allowing sensitive workflows.
5. Test rootless Podman with `podman run --rm hello-world` and a small `podman build`.
6. Test failed jobs, repeated registration, SIGTERM, and cleanup.
7. Only then change one selected trusted-branch workflow to the `orvex-ci` label and observe the result.

**Important:** GitHub explicitly warns that self-hosted runners are not guaranteed to use clean ephemeral VMs and can be persistently compromised by untrusted workflow code. Keep untrusted PR workflows on GitHub-hosted runners or do not run them.

## Cost and concurrency

This background worker does not scale to zero in this configuration, so it incurs continuous compute charges even when idle. It handles one job at a time. Check current Render pricing before creating the service.

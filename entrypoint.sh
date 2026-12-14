#!/usr/bin/env bash
# ORVEX CI: one disposable Render One-Off Job handles exactly one GitHub job.
set -Eeuo pipefail

: "${GITHUB_PAT:?required}"
: "${GITHUB_REPO:?required}"

RUNNER_NAME_PREFIX="${RUNNER_NAME_PREFIX:-orvex-runner}"
RUNNER_LABELS="${RUNNER_LABELS:-self-hosted,linux,x64,orvex-ci}"
RUNNER_WORKDIR="${RUNNER_WORKDIR:-/opt/actions-runner/_work}"
RUNNER_NAME="${RUNNER_NAME_PREFIX}-$(hostname)-$$"
CONFIGURED=false
CHILD_PID=""

as_runner() {
  # Secrets stay in this root supervisor. Workflow processes receive only a clean env.
  env -u GITHUB_PAT -u RENDER_API_KEY -u GITHUB_WEBHOOK_SECRET \
    -u RENDER_BASE_SERVICE_ID -u RENDER_SERVICE_ID -u REDIS_URL \
    runuser -u runner -- env \
    HOME=/home/runner USER=runner LOGNAME=runner \
    XDG_RUNTIME_DIR=/run/user/1000 \
    PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin \
    "$@"
}

mint_token() {
  local endpoint="$1"
  curl --fail --silent --show-error --retry 3 -X POST \
    -H "Authorization: Bearer ${GITHUB_PAT}" \
    -H "Accept: application/vnd.github+json" \
    -H "X-GitHub-Api-Version: 2022-11-28" \
    "https://api.github.com/repos/${GITHUB_REPO}/actions/runners/${endpoint}" \
    | jq -er '.token'
}

deregister() {
  local rm_token
  rm_token="$(mint_token remove-token)" || return 1
  as_runner ./config.sh remove --token "${rm_token}"
  CONFIGURED=false
}

cleanup() {
  local status=$?
  trap - EXIT INT TERM
  if [ -n "$CHILD_PID" ] && kill -0 "$CHILD_PID" 2>/dev/null; then
    kill -TERM "$CHILD_PID" 2>/dev/null || true
    wait "$CHILD_PID" || true
  fi
  if [ "$CONFIGURED" = true ]; then
    deregister || echo "Runner cleanup warning: GitHub may already have removed this ephemeral runner."
  fi
  exit "$status"
}
trap cleanup EXIT
trap 'exit 143' TERM
trap 'exit 130' INT

echo "Checking rootless Podman support before accepting workflow code..."
PODMAN_ROOTLESS="$(as_runner podman info --format '{{.Host.Security.Rootless}}')"
if [ "$PODMAN_ROOTLESS" != "true" ]; then
  echo "Rootless Podman is unavailable in this Render job environment; refusing to run workflow."
  exit 78
fi

echo "Registering one ephemeral runner for ${GITHUB_REPO}..."
REG_TOKEN="$(mint_token registration-token)"
as_runner ./config.sh --unattended --ephemeral \
  --url "https://github.com/${GITHUB_REPO}" \
  --token "${REG_TOKEN}" \
  --name "${RUNNER_NAME}" \
  --labels "${RUNNER_LABELS}" \
  --work "${RUNNER_WORKDIR}"
CONFIGURED=true

echo "Waiting for exactly one ORVEX CI job (maximum 6 hours)..."
set +e
as_runner timeout --signal=TERM --kill-after=60s 6h ./run.sh --once &
CHILD_PID=$!
wait "$CHILD_PID"
RUN_EXIT=$?
CHILD_PID=""
set -e

# GitHub removes a successfully-used --ephemeral runner. On timeout or runner
# failure, leave CONFIGURED=true so the EXIT trap attempts explicit cleanup.
if [ "$RUN_EXIT" -eq 0 ]; then
  CONFIGURED=false
fi
echo "One-off runner finished with exit code ${RUN_EXIT}; Render will destroy this job instance."
exit "$RUN_EXIT"

#!/usr/bin/env bash
set -euo pipefail

: "${GITHUB_PAT:?required}"
: "${GITHUB_REPO:?required}"

RUNNER_NAME_PREFIX="${RUNNER_NAME_PREFIX:-orvex-runner}"
RUNNER_LABELS="${RUNNER_LABELS:-self-hosted,linux,x64,orvex-ci}"
RUNNER_WORKDIR="${RUNNER_WORKDIR:-/opt/actions-runner/_work}"
RUNNER_NAME="${RUNNER_NAME_PREFIX}-$(hostname)-$$"
CONFIGURED=false
CHILD_PID=""

as_runner() {
  # Keep the repository administration credential in the root supervisor only.
  # The runner user receives only the minimum environment needed to execute jobs.
  env -u GITHUB_PAT runuser -u runner -- env \
    HOME=/home/runner USER=runner LOGNAME=runner \
    XDG_RUNTIME_DIR=/run/user/1000 \
    PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin \
    "$@"
}

cleanup() {
  if [ -n "$CHILD_PID" ] && kill -0 "$CHILD_PID" 2>/dev/null; then
    echo "Stopping runner process (pid $CHILD_PID)..."
    kill -TERM "$CHILD_PID" 2>/dev/null || true
    wait "$CHILD_PID" || true
  fi
  if [ "$CONFIGURED" = true ]; then
    echo "Deregistering runner ${RUNNER_NAME}..."
    deregister || echo "Warning: deregistration failed"
  fi
  exit 0
}
trap cleanup SIGTERM SIGINT

mint_token() {
  local endpoint="$1"
  local token
  token="$(curl --fail --silent --show-error --retry 3 \
    -X POST \
    -H "Authorization: Bearer ${GITHUB_PAT}" \
    -H "Accept: application/vnd.github+json" \
    -H "X-GitHub-Api-Version: 2022-11-28" \
    "https://api.github.com/repos/${GITHUB_REPO}/actions/runners/${endpoint}" \
    | jq -er '.token')"
  [ -n "$token" ] || { echo "GitHub returned an empty token" >&2; return 1; }
  printf '%s' "$token"
}

register() {
  local reg_token
  reg_token="$(mint_token registration-token)"
  as_runner ./config.sh --unattended --ephemeral \
    --url "https://github.com/${GITHUB_REPO}" \
    --token "${reg_token}" \
    --name "${RUNNER_NAME}" \
    --labels "${RUNNER_LABELS}" \
    --work "${RUNNER_WORKDIR}" \
    --replace
  CONFIGURED=true
}

deregister() {
  local rm_token
  rm_token="$(mint_token remove-token)"
  as_runner ./config.sh remove --token "${rm_token}"
  CONFIGURED=false
}

FAILURES=0
while true; do
  if ! register; then
    FAILURES=$((FAILURES + 1))
    backoff=$(( FAILURES > 6 ? 300 : 5 * (2 ** (FAILURES - 1)) ))
    echo "Registration failed (${FAILURES}); retrying in ${backoff}s..."
    sleep "$backoff"
    continue
  fi

  as_runner ./run.sh --once &
  CHILD_PID=$!
  if wait "$CHILD_PID"; then
    RUN_EXIT=0
  else
    RUN_EXIT=$?
  fi
  CHILD_PID=""
  CONFIGURED=false

  if [ "$RUN_EXIT" -ne 0 ]; then
    FAILURES=$((FAILURES + 1))
    backoff=$(( FAILURES > 6 ? 300 : 5 * (2 ** (FAILURES - 1)) ))
    echo "run.sh exited ${RUN_EXIT} (${FAILURES} consecutive failures); retrying in ${backoff}s..."
    sleep "$backoff"
  else
    FAILURES=0
  fi
done
